"""Application settings (``SNIPOPS_`` prefixed environment variables)."""

from __future__ import annotations

import base64
import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

VERSION = "1.0.0"
REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_JWT_SECRET = "dev-insecure-jwt-secret-change-me-please-0123456789"
DEFAULT_ENCRYPTION_KEY = base64.b64encode(b"snipops-dev-only-master-key-0123").decode()


def _default_database_url() -> str:
    return "sqlite+aiosqlite:///" + (REPO_ROOT / ".snipops" / "snipops.db").as_posix()


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SNIPOPS_", env_file=".env", extra="ignore")

    database_url: str = Field(default_factory=_default_database_url)
    migration_database_url: str | None = None
    redis_url: str = "redis://localhost:6379/0"
    task_mode: Literal["inline", "celery"] = "inline"
    jwt_secret: str = DEFAULT_JWT_SECRET
    jwt_ttl_minutes: int = 720
    encryption_key: str = DEFAULT_ENCRYPTION_KEY
    cookie_secure: bool = False
    cors_origins: str = "http://localhost:3000,http://localhost:5173"
    public_web_url: str = "http://localhost:3000"
    demo_data_dir: str = str(REPO_ROOT / "demo-data")
    sandbox_root: str | None = None
    demo_ttl_hours: int = 24
    run_migrations_on_startup: bool = True
    rate_limit_enabled: bool = True
    auth_rate_limit_per_minute: int = 20
    api_rate_limit_per_minute: int = 600
    aws_region: str = "us-east-1"

    github_app_id: str | None = None
    github_app_private_key: str | None = None
    github_webhook_secret: str | None = None
    snipops_aws_account_id: str = "123456789012"
    cfn_template_url: str = "https://snipops-public.s3.amazonaws.com/customer-iam-template.yaml"
    infra_dir: str = str(REPO_ROOT / "infra")
    llm_model: str = "claude-sonnet-5-5"
    anthropic_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("SNIPOPS_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY")
    )

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def master_key(self) -> bytes:
        key = base64.b64decode(self.encryption_key)
        if len(key) != 32:
            raise ValueError("SNIPOPS_ENCRYPTION_KEY must be base64 of exactly 32 bytes")
        return key


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if settings.jwt_secret == DEFAULT_JWT_SECRET:
        logger.warning("SNIPOPS_JWT_SECRET is the insecure development default; set it in production")
    if settings.encryption_key == DEFAULT_ENCRYPTION_KEY:
        logger.warning("SNIPOPS_ENCRYPTION_KEY is the insecure development default; set it in production")
    settings.master_key()
    return settings
