"""Sliding-window rate limits for auth and API endpoints.

One process: counted in memory. Several API processes (``celery`` mode, or
``SNIPOPS_RATE_LIMIT_BACKEND=redis``): counted in Redis so the limits hold across all of them.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Request

from app.core.config import get_settings
from app.core.errors import ApiError

logger = logging.getLogger(__name__)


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


class RedisWindow:
    """The same sliding window as a Redis sorted set per key, shared by every API process."""

    def __init__(self, client: Any, prefix: str = "snipops:rl:") -> None:
        self._redis = client
        self._prefix = prefix

    async def check(self, key: str, limit: int, window_seconds: float) -> float | None:
        now = time.time()
        name = self._prefix + key
        member = f"{now:.6f}:{uuid.uuid4().hex}"
        async with self._redis.pipeline(transaction=True) as pipe:
            pipe.zremrangebyscore(name, 0, now - window_seconds)
            pipe.zadd(name, {member: now})
            pipe.zcard(name)
            pipe.zrange(name, 0, 0, withscores=True)
            pipe.expire(name, int(window_seconds) + 1)
            _, _, count, oldest, _ = await pipe.execute()
        if count <= limit:
            return None
        await self._redis.zrem(name, member)  # a refused attempt does not extend the wait
        first = float(oldest[0][1]) if oldest else now
        return max(0.0, window_seconds - (now - first))

    async def forget(self, key: str) -> None:
        await self._redis.delete(self._prefix + key)


class RateLimiter:
    """Uses Redis when configured, and falls back to memory if Redis cannot be reached."""

    def __init__(self) -> None:
        self.memory = SlidingWindowLimiter()
        self._redis: RedisWindow | None = None
        self._redis_url: str | None = None
        self._warned = False

    def use_redis(self, window: RedisWindow | None) -> None:
        self._redis, self._redis_url = window, None

    def _shared(self) -> RedisWindow | None:
        settings = get_settings()
        backend = settings.rate_limit_backend
        if backend == "auto":
            backend = "redis" if settings.task_mode == "celery" else "memory"
        if backend != "redis":
            return self._redis if self._redis_url is None else None
        if self._redis is None or self._redis_url != settings.redis_url:
            from redis.asyncio import Redis

            client = Redis.from_url(settings.redis_url, socket_timeout=1.0, socket_connect_timeout=1.0)
            self._redis, self._redis_url = RedisWindow(client), settings.redis_url
        return self._redis

    def _degraded(self, exc: Exception) -> None:
        if not self._warned:
            logger.warning("rate limits fell back to memory: Redis unavailable (%s)", type(exc).__name__)
            self._warned = True

    async def check(self, key: str, limit: int, window_seconds: float = 60.0) -> float | None:
        shared = self._shared()
        if shared is not None:
            try:
                return await shared.check(key, limit, window_seconds)
            except (OSError, ConnectionError, TimeoutError) as exc:
                self._degraded(exc)
            except Exception as exc:  # redis.exceptions.RedisError and friends
                if type(exc).__module__.startswith("redis"):
                    self._degraded(exc)
                else:
                    raise
        return self.memory.check(key, limit, window_seconds)

    async def forget(self, key: str) -> None:
        self.memory.forget(key)
        shared = self._shared()
        if shared is not None:
            try:
                await shared.forget(key)
            except Exception as exc:
                self._degraded(exc)

    def reset(self) -> None:
        self.memory.reset()


limiter = RateLimiter()


def _too_many(wait: float) -> ApiError:
    return ApiError(429, "rate_limited", f"Too many attempts; retry in {int(wait) + 1}s")


def client_host(request: Request) -> str:
    return request.client.host if request.client else "unknown"


async def check_account_attempt(email: str, host: str) -> None:
    """Count a password attempt against one account, per client address and across all of them."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    account = f"account:{email.lower()}"
    # Per address first: attempts refused there never use up the account-wide allowance.
    wait = await limiter.check(f"{account}:{host}", settings.auth_account_limit_per_15_min, 900.0)
    if wait is None:
        wait = await limiter.check(account, settings.auth_account_global_limit_per_15_min, 900.0)
    if wait is not None:
        raise _too_many(wait)


async def clear_account_attempts(email: str, host: str) -> None:
    account = f"account:{email.lower()}"
    await limiter.forget(f"{account}:{host}")
    await limiter.forget(account)


def auth_rate_limit(name: str, global_setting: str | None = None) -> Callable[[Request], Awaitable[None]]:
    async def dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.rate_limit_enabled:
            return
        host = client_host(request)
        wait = await limiter.check(f"{name}:{host}", settings.auth_rate_limit_per_minute)
        if wait is None and global_setting:
            wait = await limiter.check(f"{name}:*", getattr(settings, global_setting))
        if wait is not None:
            raise _too_many(wait)

    return dependency
