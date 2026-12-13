"""Regression tests for the 2026-11 security and reliability review."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from app.core import security
from app.core.config import (
    DEFAULT_ENCRYPTION_KEY,
    DEFAULT_JWT_SECRET,
    Settings,
    get_settings,
    resolve_secrets,
)
from app.core.rate_limit import limiter
from app.db.models import CloudResource, GitConnection, Job, Organization, RemediationPR, User, WasteFinding
from app.db.session import tenant_session
from app.main import create_app
from app.services import github_oauth, jobs, ledger
from app.services.auto_pr import open_auto_prs
from app.services.common import now_utc
from app.services.notifications import is_slack_webhook
from sqlalchemy import select, update

from .conftest import register, set_role
from .test_rbac_tenancy import seed_finding

PASSWORD = "correct-horse-battery"


async def _update(org_id: str, model: Any, **values: Any) -> None:
    oid = uuid.UUID(org_id)
    column = model.id if model is Organization else model.org_id
    async with tenant_session(oid) as s:
        await s.execute(update(model).where(column == oid).values(**values))


@pytest.fixture
def stuck_jobs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Jobs are accepted but never finish, so concurrency is deterministic."""

    async def never(*_: Any, **__: Any) -> None:
        await asyncio.sleep(3600)

    monkeypatch.setattr(jobs, "execute_job", never)


# --- sessions and passwords ------------------------------------------------------------------


async def test_logout_revokes_the_token(client: httpx.AsyncClient) -> None:
    s = await register(client)
    assert (await client.get("/auth/me", headers=s["headers"])).status_code == 200
    assert (await client.post("/auth/logout", headers=s["headers"])).status_code == 204
    revoked = await client.get("/auth/me", headers=s["headers"])
    assert revoked.status_code == 401 and revoked.json()["detail"]["code"] == "token_revoked"
    again = await client.post("/auth/login", json={"email": s["email"], "password": PASSWORD})
    fresh = {"Authorization": f"Bearer {again.json()['access_token']}"}
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=fresh)).status_code == 200


async def test_login_hashes_once_for_known_and_unknown_accounts(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await register(client)
    calls: list[bool] = []
    real = security.verify_password

    def counting(password: str, password_hash: str | None) -> bool:
        calls.append(password_hash is not None)
        return real(password, password_hash)

    monkeypatch.setattr(security, "verify_password", counting)
    for email in (s["email"], "nobody@example.com"):
        calls.clear()
        resp = await client.post("/auth/login", json={"email": email, "password": "wrong-password"})
        assert resp.status_code == 401 and len(calls) == 1


async def _login_from(address: str, email: str, password: str) -> int:
    transport = httpx.ASGITransport(app=create_app(get_settings()), client=(address, 40000))
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as other:
        return (await other.post("/auth/login", json={"email": email, "password": password})).status_code


async def test_one_address_cannot_lock_the_owner_out(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await register(client)
    limiter.reset()
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "auth_rate_limit_per_minute", 10_000)
    codes = [await _login_from("10.0.0.1", s["email"], "wrong") for _ in range(130)]
    assert codes[:10] == [401] * 10 and set(codes[10:]) == {429}
    assert await _login_from("10.0.0.2", s["email"], PASSWORD) == 200
    limiter.reset()


async def test_guessing_from_many_addresses_is_still_bounded(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await register(client)
    limiter.reset()
    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    monkeypatch.setattr(get_settings(), "auth_account_global_limit_per_15_min", 20)
    codes = [await _login_from(f"10.1.0.{i}", s["email"], "wrong") for i in range(23)]
    assert codes == [401] * 20 + [429] * 3
    limiter.reset()


async def test_change_password(client: httpx.AsyncClient) -> None:
    s = await register(client)
    url, new = "/auth/change-password", "a-brand-new-password"
    wrong = await client.post(url, json={"current_password": "nope", "new_password": new}, headers=s["headers"])
    assert wrong.status_code == 403 and wrong.json()["detail"]["code"] == "wrong_password"
    same = await client.post(url, json={"current_password": PASSWORD, "new_password": PASSWORD}, headers=s["headers"])
    assert same.status_code == 422
    short = await client.post(url, json={"current_password": PASSWORD, "new_password": "short"}, headers=s["headers"])
    assert short.status_code == 422
    done = await client.post(url, json={"current_password": PASSWORD, "new_password": new}, headers=s["headers"])
    assert done.status_code == 200, done.text
    client.cookies.clear()
    assert (await client.get("/auth/me", headers=s["headers"])).status_code == 401  # other sessions end
    fresh = {"Authorization": f"Bearer {done.json()['access_token']}"}
    assert (await client.get("/auth/me", headers=fresh)).status_code == 200
    assert (await client.post("/auth/login", json={"email": s["email"], "password": PASSWORD})).status_code == 401
    assert (await client.post("/auth/login", json={"email": s["email"], "password": new})).status_code == 200


async def test_demo_workspaces_cannot_set_a_password(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    demo_session = (await client.post("/auth/demo-session", json={})).json()
    client.cookies.clear()
    resp = await client.post(
        "/auth/change-password",
        json={"current_password": "anything-at-all", "new_password": "a-brand-new-password"},
        headers={"Authorization": f"Bearer {demo_session['access_token']}"},
    )
    assert resp.status_code == 403


@pytest.mark.parametrize("field", ["org_name", "full_name"])
@pytest.mark.parametrize("value", ["      ", "ab\x00cd"])
async def test_register_rejects_blank_and_control_characters(
    client: httpx.AsyncClient, field: str, value: str
) -> None:
    body = {"org_name": "Org", "full_name": "Name", "email": f"{uuid.uuid4().hex}@example.com", "password": PASSWORD}
    assert (await client.post("/auth/register", json={**body, field: value})).status_code == 422


def test_public_secrets_are_never_used(tmp_path: Any) -> None:
    local = Settings(
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'a.db').as_posix()}", task_mode="inline",
        cookie_secure=False, jwt_secret=DEFAULT_JWT_SECRET, encryption_key=DEFAULT_ENCRYPTION_KEY,
    )
    resolved = resolve_secrets(local)
    assert resolved.jwt_secret != DEFAULT_JWT_SECRET and resolved.encryption_key != DEFAULT_ENCRYPTION_KEY
    assert len(resolved.master_key()) == 32
    again = resolve_secrets(local.model_copy(update={"jwt_secret": "", "encryption_key": ""}))
    assert again.jwt_secret == resolved.jwt_secret  # persisted, so sessions survive a restart
    server = Settings(database_url="postgresql+asyncpg://u:p@db/x", jwt_secret=DEFAULT_JWT_SECRET)
    with pytest.raises(RuntimeError, match="SNIPOPS_JWT_SECRET"):
        resolve_secrets(server)


# --- request handling ------------------------------------------------------------------------


async def test_body_limit_headers_and_docs(client: httpx.AsyncClient) -> None:
    huge = b'{"email":"a@example.com","password":"' + b"A" * 2_000_000 + b'"}'
    resp = await client.post("/auth/login", content=huge, headers={"Content-Type": "application/json"})
    assert resp.status_code == 413 and resp.json()["detail"]["code"] == "payload_too_large"

    async def chunks() -> Any:
        for _ in range(30):
            yield b"x" * 100_000

    assert (await client.post("/auth/login", content=chunks())).status_code == 413
    health = await client.get("/health")
    assert health.headers["content-security-policy"].startswith("default-src 'none'")
    assert health.headers["cache-control"] == "no-store"
    assert health.headers["x-content-type-options"] == "nosniff"
    assert (await client.get("/docs")).status_code == 404
    assert (await client.get("/openapi.json")).status_code == 404


async def test_huge_numbers_and_wildcards(client: httpx.AsyncClient) -> None:
    s = await register(client)
    await seed_finding(s["org"]["id"])
    for path in ("/findings", "/prs", "/ledger/entries", "/audit-logs"):
        resp = await client.get(path, params={"offset": 10**30}, headers=s["headers"])
        assert resp.status_code == 422, path
    resp = await client.post(
        "/git-connections/github/callback", json={"installation_id": 10**30}, headers=s["headers"]
    )
    assert resp.status_code == 422
    # "_" is literal: it matches gp2_to_gp3, while "d_ta" no longer matches "data".
    for q, total in (("%", 0), ("_", 1), ("d_ta", 0), ("data", 1)):
        assert (await client.get("/findings", params={"q": q}, headers=s["headers"])).json()["total"] == total, q


async def test_policy_limits_and_slack_allow_list(client: httpx.AsyncClient) -> None:
    s = await register(client)
    base = {"min_monthly_savings_usd": 25, "min_safety_score_auto_pr": 0.92, "min_safety_score_manual_pr": 0.85}
    for bad in (
        {"protected_tags": {f"k{i}": "v" for i in range(51)}},
        {"protected_tags": {"k": "v" * 257}},
        {"slack_webhook_url": "https://127.0.0.1:9/x"},
        {"slack_webhook_url": "https://169.254.169.254/latest/meta-data"},
        {"slack_webhook_url": "https://hooks.slack.com.evil.example/x"},
        {"slack_webhook_url": "https://hooks.slack.com@127.0.0.1/x"},
    ):
        resp = await client.put("/policies", json={**base, **bad}, headers=s["headers"])
        assert resp.status_code == 422, bad
    assert is_slack_webhook("https://hooks.slack.com/services/T/B/X")


async def test_ledger_csv_neutralises_formulas(client: httpx.AsyncClient) -> None:
    from app.db.models import SavingsLedger

    s = await register(client)
    ids = await seed_finding(s["org"]["id"])
    await _update(s["org"]["id"], CloudResource, name='=HYPERLINK("http://evil.example","x")')
    async with tenant_session(uuid.UUID(s["org"]["id"])) as session:
        session.add(SavingsLedger(
            org_id=uuid.UUID(s["org"]["id"]), pr_id=uuid.UUID(ids["pr_id"]), verification_window="T+7d",
            predicted_monthly_usd=1.0, verified_monthly_usd=1.0, variance_pct=-1.5, method="m", simulated=True,
            cost_explorer_proof={},
        ))
    csv_text = (await client.get("/ledger/export?format=csv", headers=s["headers"])).text
    assert "'=HYPERLINK" in csv_text and ",=HYPERLINK" not in csv_text and ',"=HYPERLINK' not in csv_text
    assert ",-1.5," in csv_text  # numbers stay numbers


async def test_signed_but_malformed_webhooks_are_400(client: httpx.AsyncClient) -> None:
    for payload in (
        {"action": "x", "pull_request": "s", "repository": {}},
        {"action": "closed", "pull_request": {"number": 1}, "repository": {"full_name": "a/b"}, "sender": "bob"},
        {"action": "closed", "pull_request": {"number": 10**20}, "repository": {"full_name": "a/b"}},
    ):
        body = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
        resp = await client.post(
            "/webhooks/github", content=body,
            headers={"X-Hub-Signature-256": sig, "X-GitHub-Event": "pull_request"},
        )
        assert resp.status_code == 400, payload


# --- safety gate -----------------------------------------------------------------------------


async def test_current_policy_governs_the_safety_gate(client: httpx.AsyncClient) -> None:
    s = await register(client)
    h = s["headers"]
    ids = await seed_finding(s["org"]["id"], safety=0.90, with_pr=False)
    path = f"/findings/{ids['finding_id']}"
    assert (await client.get(path, headers=h)).json()["requires_override"] is False
    policy = {"min_monthly_savings_usd": 25, "min_safety_score_auto_pr": 0.99, "min_safety_score_manual_pr": 0.95}
    assert (await client.put("/policies", json=policy, headers=h)).status_code == 200
    assert (await client.get(path, headers=h)).json()["requires_override"] is True
    blocked = await client.post(f"{path}/remediate", json={}, headers=h)
    assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "safety_blocked"
    await set_role(uuid.UUID(s["user"]["id"]), uuid.UUID(s["org"]["id"]), "engineer")
    assert (await client.post(f"{path}/remediate", json={}, headers=h)).status_code == 403


async def test_blocked_status_and_protected_tags_apply(client: httpx.AsyncClient) -> None:
    s = await register(client)
    h = s["headers"]
    ids = await seed_finding(s["org"]["id"], safety=0.99, with_pr=False)
    path = f"/findings/{ids['finding_id']}/remediate"
    await _update(s["org"]["id"], WasteFinding, status="blocked_safety")  # a blocking check, high score
    resp = await client.post(path, json={}, headers=h)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "safety_blocked"
    await _update(s["org"]["id"], CloudResource, tags={"finops-ignore": "true"})
    resp = await client.post(path, json={"override_safety": True, "override_reason": "please"}, headers=h)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "protected_resource"


# --- concurrency -----------------------------------------------------------------------------


async def test_one_remediation_per_finding(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    s = await register(client)
    h = s["headers"]
    ids = await seed_finding(s["org"]["id"], with_pr=False)
    path = f"/findings/{ids['finding_id']}"
    codes = [r.status_code for r in await asyncio.gather(
        *(client.post(f"{path}/remediate", json={}, headers=h) for _ in range(6))
    )]
    assert sorted(codes) == [200, 409, 409, 409, 409, 409]
    dismiss = await client.post(f"{path}/dismiss", json={"reason": "no"}, headers=h)
    assert dismiss.status_code == 409 and dismiss.json()["detail"]["code"] == "remediation_in_progress"


async def test_scan_fails_fast_when_the_queue_is_down(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    s = await register(client)
    h = s["headers"]
    await seed_finding(s["org"]["id"], with_pr=False)
    monkeypatch.setattr(get_settings(), "task_mode", "celery")
    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0")

    resp = await client.post("/scans/trigger", json={}, headers=h)

    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "queue_unavailable"
    db_org = uuid.UUID(s["org"]["id"])
    async with tenant_session(db_org) as db:
        held = (await db.execute(select(Job).where(Job.org_id == db_org, Job.lock_key.is_not(None)))).scalars().first()
    assert held is None  # no job left holding the lock


async def test_scan_releases_its_lock_when_queueing_fails(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.core import broker
    from worker.celery_app import celery_app

    s = await register(client)
    h = s["headers"]
    await seed_finding(s["org"]["id"], with_pr=False)

    async def reachable(_: str) -> None:
        return None

    def broken(*_: Any, **__: Any) -> None:
        raise ConnectionError("broker went away")

    monkeypatch.setattr(get_settings(), "task_mode", "celery")
    monkeypatch.setattr(jobs, "ping_redis", reachable)
    monkeypatch.setattr(broker, "ping_redis", reachable)
    monkeypatch.setattr(celery_app, "send_task", broken)

    for _ in range(2):  # the second try is not refused as "already running"
        resp = await client.post("/scans/trigger", json={}, headers=h)
        assert resp.status_code == 503
    db_org = uuid.UUID(s["org"]["id"])
    async with tenant_session(db_org) as db:
        queued = (await db.execute(select(Job).where(Job.org_id == db_org, Job.error == "Task queue unavailable"))).scalars().all()
        held = (await db.execute(select(Job).where(Job.org_id == db_org, Job.lock_key.is_not(None)))).scalars().first()
    assert len(queued) == 2 and {j.status for j in queued} == {"failed"} and held is None


async def test_one_scan_per_org_and_stale_locks_expire(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    s = await register(client)
    h = s["headers"]
    await seed_finding(s["org"]["id"], with_pr=False)
    codes = [r.status_code for r in await asyncio.gather(
        *(client.post("/scans/trigger", json={}, headers=h) for _ in range(5))
    )]
    assert sorted(codes) == [202, 409, 409, 409, 409]
    busy = await client.post("/scans/trigger", json={}, headers=h)
    assert busy.json()["detail"]["code"] == "scan_in_progress"
    await _update(s["org"]["id"], Job, created_at=now_utc() - timedelta(hours=2))
    assert (await client.post("/scans/trigger", json={}, headers=h)).status_code == 202
    assert await jobs.recover_interrupted_jobs() >= 1
    assert (await client.post("/scans/trigger", json={}, headers=h)).status_code == 202


async def test_concurrent_simulated_merges(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_verification(*_: Any, **__: Any) -> list[Any]:
        return []

    monkeypatch.setattr(ledger, "verify_pr", no_verification)
    s = await register(client)
    ids = await seed_finding(s["org"]["id"])
    await _update(s["org"]["id"], Organization, is_demo_mode=True)
    await _update(s["org"]["id"], RemediationPR, pr_state="simulated_open")
    codes = [r.status_code for r in await asyncio.gather(
        *(client.post(f"/prs/{ids['pr_id']}/simulate-merge", headers=s["headers"]) for _ in range(5))
    )]
    assert sorted(codes) == [200, 409, 409, 409, 409]


# --- auto-PR ---------------------------------------------------------------------------------


async def test_auto_pr_honours_policy(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    s = await register(client)
    org_id = s["org"]["id"]
    oid = uuid.UUID(org_id)
    await seed_finding(org_id, safety=0.97, with_pr=False)
    await _update(org_id, WasteFinding, auto_pr_eligible=True, manual_pr_allowed=True)
    assert await open_auto_prs(oid) == []  # no repository connected
    async with tenant_session(oid) as session:
        session.add(GitConnection(org_id=oid, installation_id=1, repo_full_name="acme/infra"))
    assert await open_auto_prs(oid) == []  # prod needs manual approval by default
    await _update(org_id, CloudResource, environment="dev")
    await _update(org_id, Organization, is_demo_mode=True)
    assert await open_auto_prs(oid) == []  # demo organizations stay manual
    await _update(org_id, Organization, is_demo_mode=False)
    assert len(await open_auto_prs(oid)) == 1
    assert await open_auto_prs(oid) == []  # already running
    async with tenant_session(oid) as session:
        job = (await session.execute(select(Job).where(Job.org_id == oid))).scalar_one()
        user = (await session.execute(select(User).where(User.org_id == oid))).scalar_one()
    assert job.kind == "remediation" and job.created_by is None and user.token_version == 0


# --- GitHub installation ownership -----------------------------------------------------------


async def test_installation_must_be_proven(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from app.routers import connections

    settings = get_settings()
    for name in ("github_app_id", "github_app_private_key", "github_client_id", "github_client_secret"):
        monkeypatch.setattr(settings, name, "configured")

    async def owns(_: Settings, code: str, installation_id: int) -> bool:
        return code == "owner-code" and installation_id == 4242

    async def repos(_: Settings, __: int) -> list[dict[str, Any]]:
        return [{"full_name": "victim-corp/private-infra", "default_branch": "main", "private": True}]

    monkeypatch.setattr(github_oauth, "user_can_access_installation", owns)
    monkeypatch.setattr(connections, "_installation_repos", repos)
    victim, attacker = await register(client), await register(client)
    callback = "/git-connections/github/callback"
    repo = {"installation_id": 4242, "repo_full_name": "victim-corp/private-infra"}

    for body in ({"installation_id": 4242}, {"installation_id": 4242, "code": "guess"}):
        resp = await client.post(callback, json=body, headers=attacker["headers"])
        assert resp.status_code == 403 and "repositories" not in resp.json()
    assert (await client.post("/git-connections", json=repo, headers=attacker["headers"])).status_code == 403

    ok = await client.post(callback, json={"installation_id": 4242, "code": "owner-code"}, headers=victim["headers"])
    assert ok.status_code == 200
    grant = ok.json()["grant"]
    stolen = await client.post("/git-connections", json={**repo, "grant": grant}, headers=attacker["headers"])
    assert stolen.status_code == 403
    as_session = await client.get("/auth/me", headers={"Authorization": f"Bearer {grant}"})
    assert as_session.status_code == 401
    mine = await client.post("/git-connections", json={**repo, "grant": grant}, headers=victim["headers"])
    assert mine.status_code == 201, mine.text


# --- shared rate limits and remaining review items ---------------------------------------------


async def test_redis_limits_are_shared_between_processes() -> None:
    import fakeredis
    from app.core.rate_limit import RateLimiter, RedisWindow

    server = fakeredis.FakeServer()
    first, second = RateLimiter(), RateLimiter()  # two API processes
    first.use_redis(RedisWindow(fakeredis.FakeAsyncRedis(server=server)))
    second.use_redis(RedisWindow(fakeredis.FakeAsyncRedis(server=server)))
    results = [await (first if i % 2 else second).check("login:1.2.3.4", 5) for i in range(8)]
    assert results[:5] == [None] * 5 and all(w is not None and w > 0 for w in results[5:])
    await first.forget("login:1.2.3.4")
    assert await second.check("login:1.2.3.4", 5) is None


async def test_redis_outage_falls_back_to_memory() -> None:
    from app.core.rate_limit import RateLimiter, RedisWindow

    class Down:
        def pipeline(self, **_: Any) -> Any:
            raise ConnectionError("redis is down")

    limiter_ = RateLimiter()
    limiter_.use_redis(RedisWindow(Down()))
    assert [await limiter_.check("k", 2) is None for _ in range(3)] == [True, True, False]


async def test_teardown_that_breaks_terraform_cannot_be_overridden(client: httpx.AsyncClient) -> None:
    s = await register(client)
    ids = await seed_finding(s["org"]["id"], safety=0.3, with_pr=False)
    await _update(s["org"]["id"], WasteFinding, status="blocked_safety", safety_breakdown=[
        {"check": "downstream_tf_refs", "impact": -0.4, "passed": False, "blocking": True,
         "detail": "1 Terraform dependent would break: aws_route53_record.failover."},
    ])
    path = f"/findings/{ids['finding_id']}"
    assert "aws_route53_record.failover" in (await client.get(path, headers=s["headers"])).json()["override_blocked_reason"]
    resp = await client.post(f"{path}/remediate", json={"override_safety": True, "override_reason": "really"},
                             headers=s["headers"])
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "breaks_terraform"


async def test_demo_capacity(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, stuck_jobs: None) -> None:
    from app.services import demo

    monkeypatch.setattr(get_settings(), "demo_max_active", await demo.active_demo_count())
    resp = await client.post("/auth/demo-session", json={})
    assert resp.status_code == 503 and resp.json()["detail"]["code"] == "demo_capacity"


# --- shared patches (count / for_each instances) ----------------------------------------------


def _signed_pr_event(action: str, number: int, merged: bool) -> tuple[bytes, dict[str, str]]:
    payload = {"action": action, "number": number, "repository": {"full_name": "acme/infra"},
               "pull_request": {"number": number, "merged": merged, "merged_at": "2026-12-11T10:00:00Z"}}
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(b"test-webhook-secret", body, hashlib.sha256).hexdigest()
    return body, {"X-Hub-Signature-256": sig, "X-GitHub-Event": "pull_request"}


async def _status(org_id: uuid.UUID, finding_id: str) -> str:
    async with tenant_session(org_id) as session:
        return str((await session.execute(
            select(WasteFinding.status).where(WasteFinding.id == uuid.UUID(finding_id))
        )).scalar_one())


async def test_shared_patch_gets_one_pull_request(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    """Two instances of one looped block need the same edit: one PR covers both, and they move together."""
    s = await register(client)
    org_id = s["org"]["id"]
    oid = uuid.UUID(org_id)
    a = await seed_finding(org_id, safety=0.97, with_pr=False)
    b = await seed_finding(org_id, safety=0.97, with_pr=False)
    await _update(org_id, WasteFinding, auto_pr_eligible=True, manual_pr_allowed=True)
    await _update(org_id, CloudResource, environment="dev")
    async with tenant_session(oid) as session:
        session.add(GitConnection(org_id=oid, installation_id=1, repo_full_name="acme/infra"))
    assert len(await open_auto_prs(oid)) == 1  # not one per instance

    # Finding a got the PR: b is covered by it and cannot get a second one.
    async with tenant_session(oid) as session:
        session.add(RemediationPR(
            org_id=oid, finding_id=uuid.UUID(a["finding_id"]), repo_full_name="acme/infra", pr_number=41,
            pr_url="https://github.com/acme/infra/pull/41", branch_name="finops/x", title="t",
            hcl_diff="d", rollback_script="#!/usr/bin/env bash\n", pr_state="open",
        ))
    await _update(org_id, WasteFinding, status="pr_created")
    resp = await client.post(f"/findings/{b['finding_id']}/remediate", json={}, headers=s["headers"])
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "already_remediated"
    async with tenant_session(oid) as session:
        await session.execute(
            update(WasteFinding).where(WasteFinding.id == uuid.UUID(b["finding_id"])).values(status="open")
        )
    resp = await client.post(f"/findings/{b['finding_id']}/remediate", json={}, headers=s["headers"])
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "covered_by_pr"

    # Closing the PR reopens both; the next scan's auto-PR leaves both alone (one had a PR).
    async with tenant_session(oid) as session:
        await session.execute(
            update(WasteFinding).where(WasteFinding.id == uuid.UUID(b["finding_id"])).values(status="pr_created")
        )
    body, headers = _signed_pr_event("closed", 41, merged=False)
    assert (await client.post("/webhooks/github", content=body, headers=headers)).status_code == 200
    assert await _status(oid, a["finding_id"]) == await _status(oid, b["finding_id"]) == "open"
    assert await open_auto_prs(oid) == []

    # Reopened, then merged: the sibling follows each time.
    body, headers = _signed_pr_event("reopened", 41, merged=False)
    await client.post("/webhooks/github", content=body, headers=headers)
    assert await _status(oid, b["finding_id"]) == "pr_created"
    body, headers = _signed_pr_event("closed", 41, merged=True)
    await client.post("/webhooks/github", content=body, headers=headers)
    assert await _status(oid, a["finding_id"]) == await _status(oid, b["finding_id"]) == "merged"


async def test_shared_patch_respects_a_held_instance(client: httpx.AsyncClient, stuck_jobs: None) -> None:
    s = await register(client)
    org_id = s["org"]["id"]
    oid = uuid.UUID(org_id)
    a = await seed_finding(org_id, safety=0.97, with_pr=False)
    b = await seed_finding(org_id, safety=0.97, with_pr=False)
    await _update(org_id, WasteFinding, auto_pr_eligible=True, manual_pr_allowed=True)
    await _update(org_id, CloudResource, environment="dev")
    async with tenant_session(oid) as session:
        session.add(GitConnection(org_id=oid, installation_id=1, repo_full_name="acme/infra"))
        await session.execute(
            update(WasteFinding).where(WasteFinding.id == uuid.UUID(b["finding_id"])).values(status="dismissed")
        )
    assert await open_auto_prs(oid) == []
    resp = await client.post(f"/findings/{a['finding_id']}/remediate", json={}, headers=s["headers"])
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "shared_with_held"
