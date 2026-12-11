"""FastAPI application factory (``uvicorn app.main:app``)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.core.broker import ping_redis
from app.core.config import VERSION, Settings, get_settings
from app.core.errors import install_error_handlers
from app.core.http import BodyLimitMiddleware, SecurityHeadersMiddleware
from app.core.rate_limit import limiter
from app.db.session import close_db, get_db, init_db
from app.routers import analytics, auth, connections, costgate, findings, jobs, prs, settings, webhooks
from app.services.demo import cleanup_expired_demos
from app.services.jobs import recover_interrupted_jobs, runner

logger = logging.getLogger(__name__)

API_PREFIX = "/api/v1"
RATE_LIMIT_EXEMPT = (f"{API_PREFIX}/health", f"{API_PREFIX}/webhooks/")


def _install_rate_limit(app: FastAPI, cfg: Settings) -> None:
    """Per-client sliding-window limit across the API (auth routes have their own, stricter limit)."""
    @app.middleware("http")
    async def _rate_limit(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        path = request.url.path
        if cfg.rate_limit_enabled and path.startswith(API_PREFIX) and not path.startswith(RATE_LIMIT_EXEMPT):
            client = request.client.host if request.client else "unknown"
            wait = await limiter.check(f"api:{client}", cfg.api_rate_limit_per_minute)
            if wait is not None:
                return JSONResponse(
                    {"detail": {"code": "rate_limited", "message": f"Too many requests; retry in {int(wait) + 1}s"}},
                    status_code=429,
                    headers={"Retry-After": str(int(wait) + 1)},
                )
        return await call_next(request)


async def _local_housekeeping(interval_seconds: float = 1800.0) -> None:
    """Inline mode has no Celery beat, so expired demo organizations are removed from here."""
    while True:
        try:
            await cleanup_expired_demos()
        except Exception:
            logger.exception("demo cleanup failed")
        await asyncio.sleep(interval_seconds)


def create_app(cfg: Settings | None = None) -> FastAPI:
    cfg = cfg or get_settings()

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        init_db(cfg.database_url)
        if cfg.run_migrations_on_startup:
            from app.db.migrate import run_migrations

            await run_migrations()
            logger.info("database schema is at head (%s)", "sqlite" if cfg.is_sqlite else "postgresql")
        logger.info("SnipOps API %s ready (task mode: %s)", VERSION, cfg.task_mode)
        housekeeping: asyncio.Task[None] | None = None
        if cfg.task_mode == "inline":
            await recover_interrupted_jobs()
            housekeeping = asyncio.create_task(_local_housekeeping())
        try:
            yield
        finally:
            if housekeeping is not None:
                housekeeping.cancel()
            await runner.cancel_all()
            await close_db()

    app = FastAPI(
        title="SnipOps API",
        version=VERSION,
        description="Snip cloud waste. Ship the PR.",
        lifespan=lifespan,
        docs_url=f"{API_PREFIX}/docs" if cfg.api_docs_enabled else None,
        openapi_url=f"{API_PREFIX}/openapi.json" if cfg.api_docs_enabled else None,
        redoc_url=None,
    )
    install_error_handlers(app)
    _install_rate_limit(app, cfg)
    app.add_middleware(
        BodyLimitMiddleware,
        limit=cfg.max_request_body_bytes,
        overrides={f"{API_PREFIX}/webhooks/": webhooks.MAX_BODY_BYTES, f"{API_PREFIX}/cost-gate": costgate.MAX_BODY_BYTES},
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.cors_origin_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Requested-With"],
        expose_headers=["Content-Disposition", "Retry-After"],
    )
    app.add_middleware(SecurityHeadersMiddleware, hsts=cfg.cookie_secure, docs_prefix=f"{API_PREFIX}/docs")

    api = APIRouter(prefix=API_PREFIX)

    @api.get("/health", tags=["health"])
    async def health() -> JSONResponse:
        db_status = "ok"
        try:
            async with get_db().engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as exc:
            logger.warning("health check: database unavailable (%s)", type(exc).__name__)
            db_status = "error"
        checks = {"db": db_status}
        if cfg.task_mode == "celery":  # inline mode runs jobs in this process and needs no Redis
            try:
                await ping_redis(cfg.redis_url)
                checks["redis"] = "ok"
            except Exception as exc:
                logger.warning("health check: Redis unavailable (%s)", type(exc).__name__)
                checks["redis"] = "error"
        healthy = all(value == "ok" for value in checks.values())
        body: dict[str, Any] = {"status": "ok" if healthy else "degraded", **checks,
                                "mode": cfg.task_mode, "version": VERSION}
        return JSONResponse(body, status_code=200 if healthy else 503)

    for module in (auth, analytics, findings, jobs, prs, settings, connections, webhooks, costgate):
        api.include_router(module.router)
    app.include_router(api)
    return app


app = create_app()
