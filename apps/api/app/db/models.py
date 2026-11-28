"""SQLAlchemy 2 async models for the SPEC §10 schema (+ ``jobs`` and documented extensions).

Types are portable: ``Uuid``, JSON (JSONB on PostgreSQL), ``TextArray`` (ARRAY(Text) on PostgreSQL,
JSON on SQLite), tz-aware timestamps and float-backed ``Numeric`` money columns.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    TypeDecorator,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

JSONType = JSON().with_variant(JSONB(), "postgresql")


def utcnow() -> datetime:
    return datetime.now(UTC)


class TextArray(TypeDecorator[list[str]]):
    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(ARRAY(Text()))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: list[str] | None, dialect: Any) -> list[str] | None:
        return None if value is None else list(value)

    def process_result_value(self, value: Any, dialect: Any) -> list[str] | None:
        return None if value is None else list(value)


class UTCDateTime(TypeDecorator[datetime]):
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is not None and value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value


def Money(precision: int = 12, scale: int = 2) -> Numeric[float]:
    return Numeric(precision, scale, asdecimal=False)


class Base(DeclarativeBase):
    pass


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, primary_key=True, default=uuid.uuid4)


def _org_fk() -> Mapped[uuid.UUID]:
    return mapped_column(Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False)


class Organization(Base):
    __tablename__ = "organizations"
    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(Text, nullable=False)
    slug: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    is_demo_mode: Mapped[bool] = mapped_column(Boolean, default=False)
    billing_plan: Mapped[str] = mapped_column(Text, default="starter", nullable=False)
    savings_share_pct: Mapped[float] = mapped_column(Money(5, 2), default=20.0)
    external_id: Mapped[str | None] = mapped_column(Text)
    demo_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    email: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    password_hash: Mapped[str | None] = mapped_column(Text)
    full_name: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(Text, default="engineer", nullable=False)
    # Bumped on logout; session tokens carrying an older value are rejected.
    token_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class CloudAccount(Base):
    __tablename__ = "cloud_accounts"
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    provider: Mapped[str] = mapped_column(Text, default="aws", nullable=False)
    display_name: Mapped[str] = mapped_column(Text, nullable=False)
    account_id: Mapped[str] = mapped_column(Text, nullable=False)
    role_arn: Mapped[str] = mapped_column(Text, nullable=False)
    external_id: Mapped[str] = mapped_column(Text, nullable=False)
    regions: Mapped[list[str]] = mapped_column(TextArray, default=lambda: ["us-east-1"], nullable=False)
    tf_state_bucket: Mapped[str | None] = mapped_column(Text)
    tf_state_prefix: Mapped[str | None] = mapped_column(Text, default="")
    last_scanned_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(Text, default="connected", nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text)
    spend_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class GitConnection(Base):
    __tablename__ = "git_connections"
    __table_args__ = (UniqueConstraint("org_id", "repo_full_name"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    provider: Mapped[str] = mapped_column(Text, default="github", nullable=False)
    installation_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    repo_full_name: Mapped[str] = mapped_column(Text, nullable=False)
    default_branch: Mapped[str] = mapped_column(Text, default="main", nullable=False)
    iac_tool: Mapped[str] = mapped_column(Text, default="terraform", nullable=False)
    root_dir: Mapped[str | None] = mapped_column(Text, default=".")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class OrgPolicy(Base):
    __tablename__ = "org_policies"
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("organizations.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    min_monthly_savings_usd: Mapped[float] = mapped_column(Money(10, 2), default=25.0)
    min_safety_score_auto_pr: Mapped[float] = mapped_column(Money(4, 3), default=0.92)
    min_safety_score_manual_pr: Mapped[float] = mapped_column(Money(4, 3), default=0.85)
    auto_pr_enabled_types: Mapped[list[str]] = mapped_column(TextArray, default=lambda: ["gp2_to_gp3"])
    protected_tags: Mapped[dict[str, str]] = mapped_column(JSONType, default=lambda: {"finops-ignore": "true"})
    prod_requires_manual_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    slack_webhook_url_encrypted: Mapped[str | None] = mapped_column(Text)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class CloudResource(Base):
    __tablename__ = "cloud_resources"
    __table_args__ = (
        UniqueConstraint("cloud_account_id", "resource_arn"),
        Index("idx_resources_org_type", "org_id", "resource_type"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    cloud_account_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cloud_accounts.id", ondelete="CASCADE"), nullable=False
    )
    resource_arn: Mapped[str] = mapped_column(Text, nullable=False)
    resource_id: Mapped[str] = mapped_column(Text, nullable=False)
    name: Mapped[str | None] = mapped_column(Text)
    resource_type: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[str] = mapped_column(Text, nullable=False)
    environment: Mapped[str] = mapped_column(Text, default="unknown")
    tags: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    specs: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    monthly_cost_usd: Mapped[float] = mapped_column(Money(12, 2), default=0.0, nullable=False)
    metrics_summary: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WasteFinding(Base):
    __tablename__ = "waste_findings"
    __table_args__ = (
        UniqueConstraint("org_id", "finding_key"),
        Index("idx_findings_org_status_savings", "org_id", "status", "monthly_savings_usd"),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    resource_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cloud_resources.id", ondelete="CASCADE"), nullable=False
    )
    finding_key: Mapped[str] = mapped_column(String(255), nullable=False)
    finding_type: Mapped[str] = mapped_column(Text, nullable=False)
    workload_class: Mapped[str] = mapped_column(Text, nullable=False)
    current_monthly_usd: Mapped[float] = mapped_column(Money(), nullable=False)
    projected_monthly_usd: Mapped[float] = mapped_column(Money(), nullable=False)
    monthly_savings_usd: Mapped[float] = mapped_column(Money(), nullable=False)
    recommended_action: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    safety_score: Mapped[float] = mapped_column(Money(4, 3), nullable=False)
    safety_breakdown: Mapped[list[Any]] = mapped_column(JSONType, nullable=False)
    blast_radius_graph: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    intent_flags: Mapped[list[str]] = mapped_column(TextArray, default=list)
    intent_explanation: Mapped[str | None] = mapped_column(Text)
    iac_mapping: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    candidate: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    runtime: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    intent: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    safety: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    patch_preview: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    patch_preview_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    auto_pr_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    manual_pr_allowed: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(Text, default="open", nullable=False)
    dismissed_reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class RemediationPR(Base):
    __tablename__ = "remediation_prs"
    __table_args__ = (Index("idx_prs_org_state", "org_id", "pr_state"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    finding_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("waste_findings.id", ondelete="CASCADE"), nullable=False
    )
    repo_full_name: Mapped[str] = mapped_column(Text, nullable=False)
    pr_number: Mapped[int | None] = mapped_column(Integer)
    pr_url: Mapped[str | None] = mapped_column(Text)
    branch_name: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    body_markdown: Mapped[str] = mapped_column(Text, default="", nullable=False)
    hcl_diff: Mapped[str] = mapped_column(Text, nullable=False)
    rollback_script: Mapped[str] = mapped_column(Text, nullable=False)
    files_changed: Mapped[list[str]] = mapped_column(JSONType, default=list)
    commit_sha: Mapped[str | None] = mapped_column(Text)
    validation: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    validation_passed: Mapped[bool] = mapped_column(Boolean, default=False)
    validation_logs: Mapped[str | None] = mapped_column(Text)
    pr_state: Mapped[str] = mapped_column(Text, default="open", nullable=False)
    merged_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class SavingsLedger(Base):
    __tablename__ = "savings_ledger"
    __table_args__ = (Index("idx_ledger_org_verified", "org_id", "verified_at"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    pr_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("remediation_prs.id", ondelete="CASCADE"), nullable=False
    )
    verification_window: Mapped[str] = mapped_column(Text, nullable=False)
    predicted_monthly_usd: Mapped[float] = mapped_column(Money(), nullable=False)
    verified_monthly_usd: Mapped[float] = mapped_column(Money(), nullable=False)
    variance_pct: Mapped[float | None] = mapped_column(Money(6, 2))
    method: Mapped[str] = mapped_column(Text, default="ce_resource_level", nullable=False)
    simulated: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    cost_explorer_proof: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    verified_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AwsPricingCache(Base):
    __tablename__ = "aws_pricing_cache"
    __table_args__ = (UniqueConstraint("service_code", "region", "sku_key"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    service_code: Mapped[str] = mapped_column(Text, nullable=False)
    region: Mapped[str] = mapped_column(Text, nullable=False)
    sku_key: Mapped[str] = mapped_column(Text, nullable=False)
    specs: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    hourly_usd: Mapped[float] = mapped_column(Numeric(12, 6, asdecimal=False), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("idx_audit_org_time", "org_id", "created_at"),)
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    action: Mapped[str] = mapped_column(Text, nullable=False)
    target_id: Mapped[str | None] = mapped_column(Text)
    meta: Mapped[dict[str, Any]] = mapped_column("metadata", JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Job(Base):
    __tablename__ = "jobs"
    __table_args__ = (
        Index("idx_jobs_org_created", "org_id", "created_at"),
        Index("uq_jobs_org_lock", "org_id", "lock_key", unique=True),
    )
    id: Mapped[uuid.UUID] = _uuid_pk()
    org_id: Mapped[uuid.UUID] = _org_fk()
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, default="queued", nullable=False)
    # Set while the job is queued/running; unique per org, so the same work cannot run twice at once.
    lock_key: Mapped[str | None] = mapped_column(Text)
    current_step: Mapped[str | None] = mapped_column(Text)
    progress_pct: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    steps: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    error: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(Uuid, ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


TENANT_TABLES = (
    "users",
    "cloud_accounts",
    "git_connections",
    "org_policies",
    "cloud_resources",
    "waste_findings",
    "remediation_prs",
    "savings_ledger",
    "audit_logs",
    "jobs",
)
