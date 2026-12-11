from __future__ import annotations

import httpx

from .conftest import register


async def test_api_token_lifecycle(client: httpx.AsyncClient) -> None:
    session = await register(client)
    h = session["headers"]
    resp = await client.post("/auth/api-tokens", json={"name": "ci cost gate", "days": 365}, headers=h)
    assert resp.status_code == 200, resp.text
    tok = resp.json()
    api = {"Authorization": f"Bearer {tok['token']}"}
    assert tok["role"] == "viewer"

    # Works for reads, survives the browser session ending, and stays viewer-only.
    assert (await client.get("/findings", headers=api)).status_code == 200
    assert (await client.post("/auth/logout", headers=h)).status_code == 204
    assert (await client.get("/findings", headers=api)).status_code == 200
    plan = {"resource_changes": []}
    assert (await client.post("/cost-gate", json={"plan": plan}, headers=api)).status_code == 200

    # An API token cannot mint or revoke tokens.
    assert (await client.post("/auth/api-tokens", json={"name": "x"}, headers=api)).status_code == 403
    assert (await client.delete(f"/auth/api-tokens/{tok['id']}", headers=api)).status_code == 403

    fresh = (await client.post("/auth/login", json={"email": session["email"], "password": "correct-horse-battery"})).json()
    h2 = {"Authorization": f"Bearer {fresh['access_token']}"}
    items = (await client.get("/auth/api-tokens", headers=h2)).json()["items"]
    assert [(t["name"], t["revoked"]) for t in items] == [("ci cost gate", False)]
    assert "token" not in items[0]  # the secret is shown once only
    assert (await client.delete(f"/auth/api-tokens/{tok['id']}", headers=h2)).status_code == 204
    assert (await client.get("/findings", headers=api)).status_code == 401
    assert (await client.get("/auth/api-tokens", headers=h2)).json()["items"][0]["revoked"] is True
    assert (await client.delete("/auth/api-tokens/nope", headers=h2)).status_code == 404


async def test_api_token_role_is_capped(client: httpx.AsyncClient) -> None:
    session = await register(client)
    resp = await client.post("/auth/api-tokens", json={"name": "agent", "role": "engineer"}, headers=session["headers"])
    assert resp.status_code == 200 and resp.json()["role"] == "engineer"  # the owner is admin
    assert (await client.post("/auth/api-tokens", json={"name": "a", "role": "admin"},
                              headers=session["headers"])).status_code == 422


async def test_non_admins_see_and_revoke_only_their_own_tokens(client: httpx.AsyncClient) -> None:
    import uuid as _uuid

    from app.core.config import get_settings
    from app.core.security import create_access_token
    from app.db.models import User
    from app.db.session import tenant_session

    admin = await register(client)
    oid = _uuid.UUID(admin["org"]["id"])
    eng_id = _uuid.uuid4()
    async with tenant_session(oid) as s:
        s.add(User(id=eng_id, org_id=oid, email=f"eng-{eng_id.hex[:8]}@example.com", full_name="Eng", role="engineer"))
    eng_token, _ = create_access_token(get_settings(), user_id=eng_id, org_id=oid, role="engineer")
    eng = {"Authorization": f"Bearer {eng_token}"}

    admin_tok = (await client.post("/auth/api-tokens", json={"name": "ci"}, headers=admin["headers"])).json()["id"]
    eng_tok = (await client.post("/auth/api-tokens", json={"name": "mine"}, headers=eng)).json()["id"]

    eng_ids = [t["id"] for t in (await client.get("/auth/api-tokens", headers=eng)).json()["items"]]
    assert eng_ids == [eng_tok]
    admin_ids = {t["id"] for t in (await client.get("/auth/api-tokens", headers=admin["headers"])).json()["items"]}
    assert admin_ids == {admin_tok, eng_tok}

    assert (await client.delete(f"/auth/api-tokens/{admin_tok}", headers=eng)).status_code == 404
    assert (await client.delete(f"/auth/api-tokens/{eng_tok}", headers=eng)).status_code == 204
    # Admins can revoke anyone's token.
    eng_tok2 = (await client.post("/auth/api-tokens", json={"name": "two"}, headers=eng)).json()["id"]
    assert (await client.delete(f"/auth/api-tokens/{eng_tok2}", headers=admin["headers"])).status_code == 204


async def test_active_token_cap_per_user(client: httpx.AsyncClient) -> None:
    from app.routers.auth import MAX_ACTIVE_API_TOKENS

    session = await register(client)
    h = session["headers"]
    ids = []
    for i in range(MAX_ACTIVE_API_TOKENS):
        resp = await client.post("/auth/api-tokens", json={"name": f"t{i}"}, headers=h)
        assert resp.status_code == 200, resp.text
        ids.append(resp.json()["id"])
    over = await client.post("/auth/api-tokens", json={"name": "one too many"}, headers=h)
    assert over.status_code == 409 and over.json()["detail"]["code"] == "too_many_tokens"
    assert (await client.delete(f"/auth/api-tokens/{ids[0]}", headers=h)).status_code == 204
    assert (await client.post("/auth/api-tokens", json={"name": "after revoke"}, headers=h)).status_code == 200


async def test_demoted_user_loses_engineer_token_powers(client: httpx.AsyncClient) -> None:
    import uuid as _uuid

    from .conftest import set_role
    from .test_rbac_tenancy import seed_finding

    session = await register(client)
    ids = await seed_finding(session["org"]["id"])
    tok = (await client.post("/auth/api-tokens", json={"name": "agent", "role": "engineer"},
                             headers=session["headers"])).json()["token"]
    api = {"Authorization": f"Bearer {tok}"}
    await set_role(_uuid.UUID(session["user"]["id"]), _uuid.UUID(session["org"]["id"]), "viewer")
    resp = await client.post(f"/findings/{ids['finding_id']}/remediate", headers=api)
    assert resp.status_code == 403, resp.text
    assert (await client.get("/findings", headers=api)).status_code == 200  # still a viewer


async def test_concurrent_token_creation_respects_the_cap(client: httpx.AsyncClient) -> None:
    import asyncio

    from app.routers.auth import MAX_ACTIVE_API_TOKENS

    session = await register(client)
    h = session["headers"]
    for i in range(MAX_ACTIVE_API_TOKENS - 1):
        assert (await client.post("/auth/api-tokens", json={"name": f"t{i}"}, headers=h)).status_code == 200
    burst = await asyncio.gather(*[client.post("/auth/api-tokens", json={"name": f"b{i}"}, headers=h) for i in range(4)])
    assert sorted(r.status_code for r in burst) == [200, 409, 409, 409]
    active = [t for t in (await client.get("/auth/api-tokens", headers=h)).json()["items"] if not t["revoked"]]
    assert len(active) == MAX_ACTIVE_API_TOKENS


async def test_token_cap_holds_when_requests_interleave(client: httpx.AsyncClient, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import asyncio

    from app.routers.auth import MAX_ACTIVE_API_TOKENS
    from app.services import api_tokens

    session = await register(client)
    h = session["headers"]
    for i in range(MAX_ACTIVE_API_TOKENS - 1):
        assert (await client.post("/auth/api-tokens", json={"name": f"t{i}"}, headers=h)).status_code == 200
    real = api_tokens.list_tokens

    async def slow_list(*args, **kwargs):  # type: ignore[no-untyped-def]
        out = await real(*args, **kwargs)
        await asyncio.sleep(0.2)  # widen the read-then-write window
        return out

    monkeypatch.setattr(api_tokens, "list_tokens", slow_list)
    burst = await asyncio.gather(*[client.post("/auth/api-tokens", json={"name": f"b{i}"}, headers=h) for i in range(3)])
    assert sorted(r.status_code for r in burst) == [200, 409, 409], [r.text for r in burst]


async def test_two_simultaneous_creates_at_19_tokens_give_one_200_and_one_409(client: httpx.AsyncClient) -> None:
    """Truly concurrent: both requests are in flight together (asyncio.gather) against SQLite."""
    import asyncio

    from app.routers.auth import MAX_ACTIVE_API_TOKENS

    session = await register(client)
    h = session["headers"]
    for i in range(MAX_ACTIVE_API_TOKENS - 1):  # 19 active
        assert (await client.post("/auth/api-tokens", json={"name": f"t{i}"}, headers=h)).status_code == 200
    a, b = await asyncio.gather(client.post("/auth/api-tokens", json={"name": "a"}, headers=h),
                                client.post("/auth/api-tokens", json={"name": "b"}, headers=h))
    assert sorted([a.status_code, b.status_code]) == [200, 409], (a.text, b.text)
    active = [t for t in (await client.get("/auth/api-tokens", headers=h)).json()["items"] if not t["revoked"]]
    assert len(active) == MAX_ACTIVE_API_TOKENS == 20
