from __future__ import annotations

import httpx
import pytest
from app import main
from app.core.config import get_settings
from app.core.rate_limit import limiter

from .conftest import register


async def test_health(client: httpx.AsyncClient) -> None:
    resp = await client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok" and body["db"] == "ok" and body["mode"] == "inline"
    assert body["version"]
    assert "redis" not in body  # inline mode does not use it


@pytest.mark.parametrize("url", ["redis://127.0.0.1:1/0", "redis://redis.invalid:6379/0"])
async def test_health_reports_unreachable_redis(
    client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    monkeypatch.setattr(get_settings(), "task_mode", "celery")
    monkeypatch.setattr(get_settings(), "redis_url", url)

    resp = await client.get("/health")

    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "degraded" and body["redis"] == "error" and body["db"] == "ok"


async def test_health_reports_reachable_redis(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def answers(_: str) -> None:
        return None

    monkeypatch.setattr(get_settings(), "task_mode", "celery")
    monkeypatch.setattr(main, "ping_redis", answers)

    resp = await client.get("/health")

    assert resp.status_code == 200 and resp.json()["redis"] == "ok"


async def test_register_login_me_logout(client: httpx.AsyncClient) -> None:
    session = await register(client, org="Globex")
    assert session["token_type"] == "bearer"
    assert session["user"]["role"] == "admin"
    assert session["org"]["is_demo_mode"] is False

    me = await client.get("/auth/me", headers=session["headers"])
    assert me.status_code == 200
    assert me.json()["org"]["name"] == "Globex"

    login = await client.post("/auth/login", json={"email": session["email"], "password": "correct-horse-battery"})
    assert login.status_code == 200
    assert "snipops_session" in login.cookies
    assert (await client.get("/auth/me")).status_code == 200  # cookie auth

    out = await client.post("/auth/logout")
    assert out.status_code == 204
    client.cookies.clear()
    assert (await client.get("/auth/me")).status_code == 401


async def test_bad_credentials_and_duplicate_email(client: httpx.AsyncClient) -> None:
    session = await register(client)
    bad = await client.post("/auth/login", json={"email": session["email"], "password": "wrong-password"})
    assert bad.status_code == 401
    assert bad.json() == {"detail": {"code": "invalid_credentials", "message": "Incorrect email or password"}}
    dup = await client.post(
        "/auth/register",
        json={"org_name": "Dup", "full_name": "X", "email": session["email"], "password": "correct-horse-battery"},
    )
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "email_taken"


async def test_error_shapes(client: httpx.AsyncClient) -> None:
    unauth = await client.get("/findings")
    assert unauth.status_code == 401
    assert set(unauth.json()["detail"]) == {"code", "message"}
    assert unauth.json()["detail"]["code"] == "not_authenticated"

    garbage = await client.get("/findings", headers={"Authorization": "Bearer not-a-jwt"})
    assert garbage.status_code == 401
    assert garbage.json()["detail"]["code"] == "invalid_token"

    invalid = await client.post("/auth/register", json={"email": "nope"})
    assert invalid.status_code == 422
    detail = invalid.json()["detail"]
    assert detail["code"] == "validation_error" and isinstance(detail["message"], str)

    session = await register(client)
    missing = await client.get("/findings/00000000-0000-0000-0000-000000000000", headers=session["headers"])
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "not_found"
    assert (await client.get("/prs/not-a-uuid", headers=session["headers"])).status_code == 404

    unknown = await client.get("/no-such-route")
    assert unknown.status_code == 404
    assert unknown.json()["detail"]["code"] == "not_found"


async def test_auth_rate_limit(client: httpx.AsyncClient) -> None:
    settings = get_settings()
    limiter.reset()
    settings.rate_limit_enabled = True
    try:
        codes = []
        for _ in range(settings.auth_rate_limit_per_minute + 2):
            resp = await client.post("/auth/login", json={"email": "nobody@example.com", "password": "x"})
            codes.append(resp.status_code)
        assert codes[0] == 401
        assert codes[-1] == 429
    finally:
        settings.rate_limit_enabled = False
        limiter.reset()


async def test_demo_reset_rejected_for_regular_org(client: httpx.AsyncClient) -> None:
    session = await register(client)
    resp = await client.post("/demo/reset", headers=session["headers"])
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == "forbidden"
