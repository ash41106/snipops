"""In-memory sliding-window rate limiter (per process) for auth and API endpoints."""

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
        self._calls = 0

    def check(self, key: str, limit: int, window_seconds: float = 60.0) -> float | None:
        """Record a hit; return seconds to wait if the limit is exceeded, else None."""
        now = time.monotonic()
        self._calls += 1
        if self._calls % 1000 == 0:
            self._evict(now)
        hits = self._hits[key]
        while hits and now - hits[0] >= window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            return max(0.0, window_seconds - (now - hits[0]))
        hits.append(now)
        return None

    def _evict(self, now: float, idle_seconds: float = 3600.0) -> None:
        """Drop idle keys so that rotating client addresses cannot grow memory without bound."""
        for key in [k for k, hits in self._hits.items() if not hits or now - hits[-1] >= idle_seconds]:
            del self._hits[key]

    def forget(self, key: str) -> None:
        self._hits.pop(key, None)

    def reset(self) -> None:
        self._hits.clear()


limiter = SlidingWindowLimiter()


def _too_many(wait: float) -> ApiError:
    return ApiError(429, "rate_limited", f"Too many attempts; retry in {int(wait) + 1}s")


def check_account_attempt(email: str) -> None:
    """Count a password attempt against one account, whatever address it comes from."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    wait = limiter.check(f"account:{email.lower()}", settings.auth_account_limit_per_15_min, 900.0)
    if wait is not None:
        raise _too_many(wait)


def clear_account_attempts(email: str) -> None:
    limiter.forget(f"account:{email.lower()}")


def auth_rate_limit(name: str, global_setting: str | None = None) -> Callable[[Request], Awaitable[None]]:
    async def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        host = request.client.host if request.client else "unknown"
        wait = limiter.check(f"{name}:{host}", settings.auth_rate_limit_per_minute)
        if wait is None and global_setting:
            wait = limiter.check(f"{name}:*", getattr(settings, global_setting))
        if wait is not None:
            raise _too_many(wait)

    return dependency
