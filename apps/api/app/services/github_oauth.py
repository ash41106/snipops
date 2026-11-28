"""Proof that the person connecting a GitHub App installation can actually see it on GitHub.

Installation ids are small sequential integers, so knowing one proves nothing. GitHub redirects back
after installation with an OAuth ``code`` ("Request user authorization during installation"); that code
yields a user token whose ``/user/installations`` lists only the installations this person may access.
A short-lived signed grant then ties the verified installation to one SnipOps organization.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import httpx
import jwt

from app.core.config import Settings
from app.core.errors import ApiError

TOKEN_URL = "https://github.com/login/oauth/access_token"
INSTALLATIONS_URL = "https://api.github.com/user/installations"
GRANT_TTL = timedelta(minutes=30)
_GRANT_TYPE = "github_installation"
MAX_PAGES = 20


def require_configured(settings: Settings) -> None:
    if not (
        settings.github_app_id
        and settings.github_app_private_key
        and settings.github_client_id
        and settings.github_client_secret
    ):
        raise ApiError(
            503,
            "github_not_configured",
            "GitHub App is not configured (SNIPOPS_GITHUB_APP_ID, SNIPOPS_GITHUB_APP_PRIVATE_KEY, "
            "SNIPOPS_GITHUB_CLIENT_ID, SNIPOPS_GITHUB_CLIENT_SECRET)",
        )


async def user_can_access_installation(settings: Settings, code: str, installation_id: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            exchange = await client.post(
                TOKEN_URL,
                data={
                    "client_id": settings.github_client_id,
                    "client_secret": settings.github_client_secret,
                    "code": code,
                },
                headers={"Accept": "application/json"},
            )
            token = exchange.json().get("access_token") if exchange.status_code == 200 else None
            if not token:
                return False
            headers = {"Accept": "application/vnd.github+json", "Authorization": f"Bearer {token}"}
            for page in range(1, MAX_PAGES + 1):
                resp = await client.get(INSTALLATIONS_URL, params={"per_page": 100, "page": page}, headers=headers)
                resp.raise_for_status()
                items = resp.json().get("installations", [])
                if any(item.get("id") == installation_id for item in items):
                    return True
                if len(items) < 100:
                    break
    except (httpx.HTTPError, ValueError) as exc:
        raise ApiError(502, "github_error", f"Could not verify the installation with GitHub: {type(exc).__name__}") from exc
    return False


def issue_grant(settings: Settings, org_id: uuid.UUID, installation_id: int) -> str:
    payload = {
        "typ": _GRANT_TYPE,
        "grant_org": str(org_id),
        "installation_id": installation_id,
        "exp": int((datetime.now(UTC) + GRANT_TTL).timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def check_grant(settings: Settings, grant: str, org_id: uuid.UUID, installation_id: int) -> None:
    try:
        data = jwt.decode(grant, settings.jwt_secret, algorithms=["HS256"], options={"require": ["exp"]})
    except jwt.InvalidTokenError:
        data = {}
    if (
        data.get("typ") != _GRANT_TYPE
        or data.get("grant_org") != str(org_id)
        or data.get("installation_id") != installation_id
    ):
        raise ApiError(
            403, "installation_not_verified", "Authorize this GitHub installation again before connecting a repository"
        )
