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
