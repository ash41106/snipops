"""Reachability of the Redis broker that carries jobs to the Celery workers."""

from __future__ import annotations

import asyncio

from redis.asyncio import Redis

TIMEOUT_SECONDS = 2.0


async def ping_redis(url: str) -> None:
    """Raise if Redis does not answer a PING in time. A new connection each call, so DNS is checked too."""
    client = Redis.from_url(url, socket_timeout=TIMEOUT_SECONDS, socket_connect_timeout=TIMEOUT_SECONDS)
    try:
        # The overall limit also covers a slow name lookup and the client's own retries.
        async with asyncio.timeout(TIMEOUT_SECONDS):
            await client.execute_command("PING")
    finally:
        await client.aclose()
