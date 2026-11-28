"""Session revocation (``users.token_version``) and job locks (``jobs.lock_key``).

Revision ID: 0002
Revises: 0001

0001 builds tables from the current models, so on a new database the columns already exist.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def _indexes(table: str) -> set[str | None]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if "token_version" not in _columns("users"):
        op.add_column("users", sa.Column("token_version", sa.Integer(), server_default="0", nullable=False))
    if "lock_key" not in _columns("jobs"):
        op.add_column("jobs", sa.Column("lock_key", sa.Text(), nullable=True))
    if "uq_jobs_org_lock" not in _indexes("jobs"):
        op.create_index("uq_jobs_org_lock", "jobs", ["org_id", "lock_key"], unique=True)


def downgrade() -> None:
    if "uq_jobs_org_lock" in _indexes("jobs"):
        op.drop_index("uq_jobs_org_lock", table_name="jobs")
    if "lock_key" in _columns("jobs"):
        op.drop_column("jobs", "lock_key")
    if "token_version" in _columns("users"):
        op.drop_column("users", "token_version")
