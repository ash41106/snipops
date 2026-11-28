#!/bin/sh
# Creates the least-privilege runtime role used by the API and workers. Migrations run as the
# database owner and grant table/function privileges to this role (RLS stays enforced for it).
set -eu

: "${SNIPOPS_APP_DB_PASSWORD:?SNIPOPS_APP_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$SNIPOPS_APP_DB_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE snipops_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'snipops_app')
\gexec
ALTER ROLE snipops_app WITH PASSWORD :'app_password';
SQL
