"""Programmatic Alembic runner (used on startup in local mode and by tests)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config

API_DIR = Path(__file__).resolve().parents[2]


def alembic_config(url: str | None = None) -> Config:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    cfg.attributes["configure_logger"] = False
    if url:
        cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


def upgrade_sync(url: str | None = None, revision: str = "head") -> None:
    command.upgrade(alembic_config(url), revision)


def downgrade_sync(url: str | None = None, revision: str = "base") -> None:
    command.downgrade(alembic_config(url), revision)


async def run_migrations(url: str | None = None) -> None:
    """Upgrade to head in a worker thread (Alembic's async env needs its own event loop)."""
    from app.core.config import get_settings

    settings = get_settings()
    target = url or settings.migration_database_url or settings.database_url
    await asyncio.to_thread(upgrade_sync, target)
