"""Slack notifications (incoming webhook stored encrypted per organization)."""

from __future__ import annotations

import logging
import uuid
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from app.core.crypto import get_crypto
from app.db.models import OrgPolicy
from app.db.session import tenant_session

logger = logging.getLogger(__name__)


SLACK_HOSTS = {"hooks.slack.com", "hooks.slack-gov.com"}


def is_slack_webhook(url: str) -> bool:
    """Only Slack itself: anything else would let a tenant make the server call internal addresses."""
    if any(ch.isspace() or ch == "\\" for ch in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "https"
        and (parts.hostname or "") in SLACK_HOSTS
        and port in (None, 443)
        and "@" not in parts.netloc
        and len(parts.path) > 1
    )


async def notify_slack(org_id: uuid.UUID, text: str) -> bool:
    """Best-effort: never raises. Returns True when Slack accepted the message."""
    try:
        async with tenant_session(org_id) as s:
            token = (
                await s.execute(select(OrgPolicy.slack_webhook_url_encrypted).where(OrgPolicy.org_id == org_id))
            ).scalar_one_or_none()
        if not token:
            return False
        url = get_crypto().decrypt(token, aad=str(org_id).encode())
        if not is_slack_webhook(url):  # stored before the allow-list existed
            logger.warning("slack notification skipped: stored webhook is not a Slack URL")
            return False
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json={"text": text})
        return resp.status_code < 300
    except Exception as exc:
        logger.warning("slack notification failed: %s", type(exc).__name__)
        return False
