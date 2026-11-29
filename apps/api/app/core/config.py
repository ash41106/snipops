"""Application settings (``SNIPOPS_`` prefixed environment variables)."""

from __future__ import annotations

import base64
import json
import logging
import os
import secrets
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
# Values that are public (shipped in this repository) and therefore never usable as secrets.
PUBLIC_JWT_SECRETS = {"", DEFAULT_JWT_SECRET, "change-me-to-a-long-random-secret-at-least-32-chars"}
PUBLIC_ENCRYPTION_KEYS = {"", DEFAULT_ENCRYPTION_KEY}


def _default_database_url() -> str:
    return "sqlite+aiosqlite:///" + (REPO_ROOT / ".snipops" / "snipops.db").as_posix()


class Settings(BaseSettings):
    # The repository .env first, then one in the working directory (later files win).
    model_config = SettingsConfigDict(
        env_prefix="SNIPOPS_", env_file=(str(REPO_ROOT / ".env"), ".env"), extra="ignore"
    )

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
    # Live demo workspaces at once (about 3 MB each); further visitors get a 503.
    demo_max_active: int = 300
    run_migrations_on_startup: bool = True
    rate_limit_enabled: bool = True
    # auto = Redis in celery mode (several processes), memory otherwise.
    rate_limit_backend: Literal["auto", "memory", "redis"] = "auto"
    auth_rate_limit_per_minute: int = 20
    api_rate_limit_per_minute: int = 600
    # Password attempts per account: tight from one client address (so one stranger cannot lock the
    # owner out), looser across all addresses (so rotating them does not allow unlimited guesses).
    auth_account_limit_per_15_min: int = 10
    auth_account_global_limit_per_15_min: int = 100
    # Across all clients: caps anonymous creation of organizations and demo scans.
    register_global_limit_per_minute: int = 60
    demo_global_limit_per_minute: int = 30
    max_request_body_bytes: int = 1_000_000
    api_docs_enabled: bool = False
    auto_pr_max_per_scan: int = 5
    aws_region: str = "us-east-1"

    github_app_id: str | None = None
    github_app_private_key: str | None = None
    github_webhook_secret: str | None = None
    github_client_id: str | None = None
    github_client_secret: str | None = None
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


def _is_local_mode(settings: Settings) -> bool:
    """Single-machine mode: SQLite, in-process tasks and plain HTTP."""
    return settings.is_sqlite and settings.task_mode == "inline" and not settings.cookie_secure


def _local_secrets(settings: Settings) -> dict[str, str]:
    """Random secrets generated once and kept next to the local SQLite database."""
    database = settings.database_url.split(":///", 1)[-1]
    folder = Path(database).parent if database and database != ":memory:" else REPO_ROOT / ".snipops"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "local-secrets.json"
    if not path.exists():
        generated = {
            "jwt_secret": secrets.token_urlsafe(48),
            "encryption_key": base64.b64encode(os.urandom(32)).decode(),
        }
        try:
            with path.open("x", encoding="utf-8") as handle:
                json.dump(generated, handle)
            path.chmod(0o600)
        except FileExistsError:
            pass  # another process created it first; read theirs
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return data


def resolve_secrets(settings: Settings) -> Settings:
    """Never run on a secret that is public: generate one locally, refuse to start otherwise."""
    missing = [
        name
        for name, value, public in (
            ("jwt_secret", settings.jwt_secret, PUBLIC_JWT_SECRETS),
            ("encryption_key", settings.encryption_key, PUBLIC_ENCRYPTION_KEYS),
        )
        if value in public
    ]
    if not missing:
        return settings
    env_names = ", ".join(f"SNIPOPS_{name.upper()}" for name in missing)
    if not _is_local_mode(settings):
        raise RuntimeError(f"Set {env_names} to private random values before starting SnipOps")
    stored = _local_secrets(settings)
    for name in missing:
        setattr(settings, name, stored[name])
    logger.warning("%s not set; using random local secrets", env_names)
    return settings


@lru_cache
def get_settings() -> Settings:
    settings = resolve_secrets(Settings())
    settings.master_key()
    return settings
