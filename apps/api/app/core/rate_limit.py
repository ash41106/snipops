"""In-memory sliding-window rate limiter for unauthenticated auth endpoints."""

from __future__ import annotations

import time
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import ApiError


class SlidingWindowLimiter:
    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: float = 60.0) -> float | None:
        """Record a hit; return seconds to wait if the limit is exceeded, else None."""
        now = time.monotonic()
        hits = self._hits[key]
        while hits and now - hits[0] >= window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            return max(0.0, window_seconds - (now - hits[0]))
        hits.append(now)
        return None

    def reset(self) -> None:
        self._hits.clear()


limiter = SlidingWindowLimiter()


def auth_rate_limit(name: str) -> Callable[[Request], Awaitable[None]]:
    async def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        host = request.client.host if request.client else "unknown"
        wait = limiter.check(f"{name}:{host}", settings.auth_rate_limit_per_minute)
        if wait is not None:
            raise ApiError(429, "rate_limited", f"Too many attempts; retry in {int(wait) + 1}s")

    return dependency
