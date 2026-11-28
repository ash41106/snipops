"""Initial schema: 11 SPEC tables + jobs, indexes and PostgreSQL row-level security.

Revision ID: 0001
Revises:
"""

from __future__ import annotations

from alembic import op
from app.db.models import TENANT_TABLES, Base

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

APP_ROLE = "snipops_app"
SYSTEM_ROLE = "snipops_system"

_ORG_EXPR = "NULLIF(current_setting('app.current_org_id', true), '')::uuid"

# Cross-tenant lookups. They run as the function owner, which must bypass RLS (superuser or a
# BYPASSRLS role such as ``snipops_system``); everything else stays tenant-scoped.
_FUNCTIONS = {
    "snipops_login_lookup(p_email text)": (
        "RETURNS SETOF users",
        "SELECT * FROM users WHERE email = lower(p_email) LIMIT 1",
    ),
    "snipops_pr_lookup(p_repo text, p_number integer)": (
        "RETURNS TABLE(id uuid, org_id uuid)",
        "SELECT r.id, r.org_id FROM remediation_prs r "
        "WHERE r.repo_full_name = p_repo AND r.pr_number = p_number LIMIT 1",
    ),
    "snipops_list_orgs()": (
        "RETURNS TABLE(id uuid, is_demo_mode boolean, demo_expires_at timestamptz)",
        "SELECT o.id, o.is_demo_mode, o.demo_expires_at FROM organizations o",
    ),
    "snipops_list_cloud_accounts()": (
        "RETURNS TABLE(org_id uuid, id uuid)",
        "SELECT c.org_id, c.id FROM cloud_accounts c",
    ),
    "snipops_merged_prs()": (
        "RETURNS TABLE(org_id uuid, id uuid)",
        "SELECT r.org_id, r.id FROM remediation_prs r WHERE r.pr_state = 'merged'",
    ),
}


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    if not _is_pg():
        return

    op.execute(
        f"""
        DO $$ BEGIN
          IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{SYSTEM_ROLE}') THEN
            BEGIN
              CREATE ROLE {SYSTEM_ROLE} NOLOGIN BYPASSRLS;
            EXCEPTION WHEN insufficient_privilege THEN
              RAISE NOTICE 'cannot create {SYSTEM_ROLE}; SECURITY DEFINER functions stay owned by the migrator';
            END;
          END IF;
        END $$;
        """
    )
    for table in ("organizations", *TENANT_TABLES):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        column = "id" if table == "organizations" else "org_id"
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation ON {table} USING ({column} = {_ORG_EXPR}) "
            f"WITH CHECK ({column} = {_ORG_EXPR})"
        )

    for signature, (returns, body) in _FUNCTIONS.items():
        name = signature.split("(")[0]
        op.execute(
            f"CREATE OR REPLACE FUNCTION {signature} {returns} LANGUAGE sql STABLE SECURITY DEFINER "
            f"SET search_path = public AS $fn$ {body} $fn$"
        )
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(
            f"""
            DO $$ BEGIN
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{SYSTEM_ROLE}') THEN
                EXECUTE 'GRANT USAGE ON SCHEMA public TO {SYSTEM_ROLE}';
                EXECUTE 'GRANT SELECT ON users, remediation_prs, organizations, cloud_accounts TO {SYSTEM_ROLE}';
                EXECUTE 'ALTER FUNCTION {signature} OWNER TO {SYSTEM_ROLE}';
              END IF;
              IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                EXECUTE 'GRANT EXECUTE ON FUNCTION {signature} TO {APP_ROLE}';
              END IF;
            END $$;
            """
        )
        del name

    append_only = ("audit_logs", "savings_ledger")
    op.execute(
        f"""
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
            GRANT USAGE ON SCHEMA public TO {APP_ROLE};
            GRANT SELECT, INSERT, UPDATE, DELETE ON organizations, users, cloud_accounts, git_connections,
              org_policies, cloud_resources, waste_findings, remediation_prs, jobs, aws_pricing_cache
              TO {APP_ROLE};
            GRANT SELECT, INSERT ON {", ".join(append_only)} TO {APP_ROLE};
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if _is_pg():
        for signature in _FUNCTIONS:
            op.execute(f"DROP FUNCTION IF EXISTS {signature}")
        for table in ("organizations", *TENANT_TABLES):
            op.execute(f"DROP POLICY IF EXISTS tenant_isolation ON {table}")
    Base.metadata.drop_all(bind=bind)
