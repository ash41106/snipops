from __future__ import annotations

import hashlib
import hmac
import subprocess
from pathlib import Path

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from remediation_fixtures import git, make_bare_repo
from worker.providers.base import ProviderError
from worker.providers.github_live import GitHubAppVCSProvider, verify_webhook_signature

API = "https://api.github.com"


@pytest.fixture(scope="module")
def keys() -> tuple[str, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return priv, pub


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.t

    async def sleep(self, s: float) -> None:
        self.sleeps.append(s)


def _provider(keys: tuple[str, str], clock: Clock, **kw: object) -> GitHubAppVCSProvider:
    return GitHubAppVCSProvider(app_id=12345, private_key_pem=keys[0], installation_id=99, clock=clock,
                                sleep=clock.sleep, **kw)  # type: ignore[arg-type]


def _token_route(expires: str = "2027-01-15T09:00:00Z", token: str = "ghs_tok") -> respx.Route:
    return respx.post(f"{API}/app/installations/99/access_tokens").mock(
        return_value=httpx.Response(201, json={"token": token, "expires_at": expires}))


def test_jwt_claims(keys: tuple[str, str]) -> None:
    clock = Clock()
    token = _provider(keys, clock).app_jwt()
    assert jwt.get_unverified_header(token)["alg"] == "RS256"
    claims = jwt.decode(token, keys[1], algorithms=["RS256"], options={"verify_exp": False, "verify_iat": False})
    assert claims == {"iat": int(clock.t) - 60, "exp": int(clock.t) + 540, "iss": "12345"}


@respx.mock
async def test_token_cached_then_refreshed_five_minutes_early(keys: tuple[str, str]) -> None:
    clock = Clock()
    expires = "2027-01-15T08:00:00Z"
    exp_ts = 1_800_000_000.0 + 3600
    from datetime import datetime
    clock.t = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp() - 3600
    route = _token_route(expires)
    p = _provider(keys, clock)
    assert await p.installation_token() == "ghs_tok" and await p.installation_token() == "ghs_tok"
    assert route.call_count == 1
    assert route.calls[0].request.headers["authorization"].startswith("Bearer ")
    clock.t += 3600 - 299  # inside the 5 minute margin
    await p.installation_token()
    assert route.call_count == 2
    del exp_ts


@respx.mock
async def test_retries_honor_retry_after_and_ratelimit_reset(keys: tuple[str, str]) -> None:
    clock = Clock()
    _token_route()
    route = respx.get(f"{API}/repos/o/r/commits")
    route.side_effect = [
        httpx.Response(429, headers={"retry-after": "7"}),
        httpx.Response(403, headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(clock.t) + 12)}),
        httpx.Response(502),
        httpx.Response(200, json=[]),
    ]
    p = _provider(keys, clock)
    assert await p.get_recent_commits("o/r", "a.tf") == []
    assert clock.sleeps[0] == 7.0 and clock.sleeps[1] == 13.0 and clock.sleeps[2] == 4.0


@respx.mock
async def test_non_retryable_and_exhausted_errors(keys: tuple[str, str]) -> None:
    clock = Clock()
    _token_route()
    respx.get(f"{API}/repos/o/r/commits").mock(return_value=httpx.Response(404, json={"message": "nf"}))
    with pytest.raises(ProviderError) as ei:
        await _provider(keys, clock).get_recent_commits("o/r", "a.tf")
    assert ei.value.code == "github_404" and not ei.value.retryable and not clock.sleeps
    respx.get(f"{API}/repos/o/r/commits").mock(return_value=httpx.Response(503))
    with pytest.raises(ProviderError) as ei2:
        await _provider(keys, clock, max_retries=2).get_recent_commits("o/r", "a.tf")
    assert ei2.value.retryable and len(clock.sleeps) == 2


@respx.mock
async def test_get_recent_commits_returns_per_file_patch(keys: tuple[str, str]) -> None:
    _token_route()
    respx.get(f"{API}/repos/o/r/commits", params={"path": "a.tf", "per_page": "2"}).mock(return_value=httpx.Response(200, json=[
        {"sha": "s1", "commit": {"message": "bump", "author": {"name": "Ann", "date": "2026-01-02T03:04:05Z"}}},
        {"sha": "s2", "commit": {"message": "old", "author": {"name": "Bo", "date": "2025-12-01T00:00:00Z"}}},
    ]))
    respx.get(f"{API}/repos/o/r/commits/s1").mock(return_value=httpx.Response(200, json={"files": [
        {"filename": "other.tf", "patch": "NO"}, {"filename": "a.tf", "patch": "@@ -1 +1 @@"}]}))
    respx.get(f"{API}/repos/o/r/commits/s2").mock(return_value=httpx.Response(200, json={"files": []}))
    out = await _provider(keys, Clock()).get_recent_commits("o/r", "a.tf", limit=2)
    assert [c["sha"] for c in out] == ["s1", "s2"] and out[0]["patch"] == "@@ -1 +1 @@" and out[1]["patch"] == ""
    assert out[0]["author"] == "Ann" and out[0]["message"] == "bump" and out[0]["date"].startswith("2026-01-02")


@respx.mock
async def test_list_installation_repositories_paginates(keys: tuple[str, str]) -> None:
    respx.post(f"{API}/app/installations/55/access_tokens").mock(
        return_value=httpx.Response(201, json={"token": "t55", "expires_at": "2027-01-15T09:00:00Z"}))
    page2 = f"{API}/installation/repositories?per_page=100&page=2"
    # respx matches params as a subset, so the more specific page-2 route must come first.
    r2 = respx.get(page2).mock(return_value=httpx.Response(
        200, json={"repositories": [{"id": 2, "full_name": "o/b", "private": False, "default_branch": "dev"}]}))
    respx.get(f"{API}/installation/repositories", params={"per_page": "100"}).mock(return_value=httpx.Response(
        200, headers={"link": f'<{page2}>; rel="next", <{page2}>; rel="last"'},
        json={"repositories": [{"id": 1, "full_name": "o/a", "private": True, "default_branch": "main"}]}))
    out = await _provider(keys, Clock()).list_installation_repositories(55)
    assert [r["full_name"] for r in out] == ["o/a", "o/b"] and out[1]["default_branch"] == "dev"
    assert r2.calls[0].request.headers["authorization"] == "Bearer t55"


@respx.mock
async def test_create_pull_request_pushes_without_leaking_token(keys: tuple[str, str], tmp_path: Path) -> None:
    bare = make_bare_repo(tmp_path)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", str(bare), str(clone)], check=True, capture_output=True)
    git(["checkout", "-b", "finops/x"], clone)
    (clone / "n.txt").write_text("hi")
    git(["add", "-A"], clone)
    git(["commit", "-m", "c"], clone)
    _token_route(token="ghs_SECRET")
    pulls = respx.post(f"{API}/repos/o/r/pulls").mock(return_value=httpx.Response(201, json={
        "number": 42, "html_url": "https://github.com/o/r/pull/42", "head": {"sha": "abc"}}))
    labels = respx.post(f"{API}/repos/o/r/issues/42/labels").mock(return_value=httpx.Response(403))
    p = _provider(keys, Clock(), git_base=bare.parent.as_posix())
    p._repo_url = lambda repo: bare.as_posix()  # type: ignore[method-assign]
    pr = await p.create_pull_request("o/r", "finops/x", "main", "T", "B", str(clone))
    assert pr == {"number": 42, "url": "https://github.com/o/r/pull/42", "state": "open", "head_sha": "abc",
                  "simulated": False}
    assert git(["rev-parse", "finops/x"], bare) == git(["rev-parse", "HEAD"], clone)
    assert b'"head":"finops/x"' in pulls.calls[0].request.content.replace(b" ", b"")
    assert labels.called  # best effort: its 403 did not fail the PR
    assert "ghs_SECRET" not in (clone / ".git" / "config").read_text()


@respx.mock
async def test_existing_pr_is_reused_on_422(keys: tuple[str, str], tmp_path: Path) -> None:
    bare = make_bare_repo(tmp_path)
    clone = tmp_path / "c2"
    subprocess.run(["git", "clone", str(bare), str(clone)], check=True, capture_output=True)
    git(["checkout", "-b", "b1"], clone)
    _token_route()
    respx.post(f"{API}/repos/o/r/pulls").mock(return_value=httpx.Response(422, json={"message": "exists"}))
    respx.get(f"{API}/repos/o/r/pulls", params={"head": "o:b1", "state": "open"}).mock(return_value=httpx.Response(
        200, json=[{"number": 5, "html_url": "u", "head": {"sha": "z"}}]))
    respx.post(f"{API}/repos/o/r/issues/5/labels").mock(return_value=httpx.Response(200, json=[]))
    p = _provider(keys, Clock())
    p._repo_url = lambda repo: bare.as_posix()  # type: ignore[method-assign]
    assert (await p.create_pull_request("o/r", "b1", "main", "T", "B", str(clone)))["number"] == 5


def test_webhook_signature() -> None:
    body = b'{"action":"closed"}'
    good = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert verify_webhook_signature("s3cret", body, good)
    assert not verify_webhook_signature("s3cret", body + b" ", good)
    assert not verify_webhook_signature("other", body, good)
    assert not verify_webhook_signature("s3cret", body, None)
    assert not verify_webhook_signature("s3cret", body, good.replace("sha256=", "sha1="))
