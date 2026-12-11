# syntax=docker/dockerfile:1.7
# SnipOps API (FastAPI + Alembic). Build from the repository root:
#   docker build -f apps/api/Dockerfile -t snipops/api .

ARG PYTHON_VERSION=3.12
ARG GO_VERSION=1.27

FROM golang:${GO_VERSION}-alpine AS hcl-patcher
WORKDIR /src
COPY packages/hcl-patcher/go.mod packages/hcl-patcher/go.sum ./
RUN go mod download
COPY packages/hcl-patcher/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/hcl-patcher .

FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_DEFAULT_TIMEOUT=120 PIP_RETRIES=10
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY apps/worker/ apps/worker/
COPY apps/api/ apps/api/
RUN pip install ./apps/worker ./apps/api

FROM python:${PYTHON_VERSION}-slim AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 snipops \
 && useradd --system --uid 10001 --gid snipops --home-dir /app --shell /usr/sbin/nologin snipops
COPY --from=build /opt/venv /opt/venv
COPY --from=hcl-patcher /out/hcl-patcher /usr/local/bin/hcl-patcher
WORKDIR /app
COPY --chown=root:root apps/api/alembic.ini apps/api/alembic.ini
# Alembic resolves script_location relative to alembic.ini; models import from the installed package.
COPY --chown=root:root apps/api/app/db/migrations/ apps/api/app/db/migrations/
COPY --chown=root:root demo-data/ demo-data/
COPY --chown=root:root infra/customer-iam-template.yaml infra/customer-iam-module.tf infra/
RUN mkdir -p /app/var /tmp/finops-sandbox && chown snipops:snipops /app/var /tmp/finops-sandbox
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    SNIPOPS_DEMO_DATA_DIR=/app/demo-data \
    SNIPOPS_DEMO_CACHE_DIR=/tmp/demo-git \
    SNIPOPS_INFRA_DIR=/app/infra \
    SNIPOPS_HCL_PATCHER_BIN=/usr/local/bin/hcl-patcher \
    SNIPOPS_SANDBOX_ROOT=/tmp/finops-sandbox \
    SNIPOPS_DATABASE_URL=sqlite+aiosqlite:////app/var/snipops.db
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD ["python", "-c", "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status == 200 else 1)"]
ENTRYPOINT ["tini", "--"]
# X-Forwarded-For is trusted only from the addresses in FORWARDED_ALLOW_IPS (default 127.0.0.1).
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
