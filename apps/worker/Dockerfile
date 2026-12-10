# syntax=docker/dockerfile:1.7
# SnipOps Celery worker / beat. Build from the repository root:
#   docker build -f apps/worker/Dockerfile -t snipops/worker .
# The image carries terraform + tflint + an offline provider mirror so validation runs locally
# ("local" runner) when the hardened tf-validator container cannot be launched from inside compose.

ARG PYTHON_VERSION=3.12
ARG GO_VERSION=1.27
ARG TERRAFORM_VERSION=1.17.2
ARG TFLINT_VERSION=0.66.0
ARG AWS_PROVIDER_VERSION=6.74.0
# Many repos still pin the 5.x provider (~> 5.0); mirror its last release too.
ARG AWS_PROVIDER_VERSION_V5=5.100.0

FROM golang:${GO_VERSION}-alpine AS hcl-patcher
WORKDIR /src
COPY packages/hcl-patcher/go.mod packages/hcl-patcher/go.sum ./
RUN go mod download
COPY packages/hcl-patcher/ ./
RUN CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/hcl-patcher .

FROM alpine:3.22 AS tf-tools
ARG TERRAFORM_VERSION
ARG TFLINT_VERSION
ARG AWS_PROVIDER_VERSION
ARG AWS_PROVIDER_VERSION_V5
ARG TARGETARCH=amd64
RUN apk add --no-cache curl unzip coreutils
WORKDIR /dl
RUN set -eu; \
    tf="terraform_${TERRAFORM_VERSION}_linux_${TARGETARCH}.zip"; \
    curl -fsSLO "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/${tf}"; \
    curl -fsSLO "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_SHA256SUMS"; \
    grep " ${tf}\$" "terraform_${TERRAFORM_VERSION}_SHA256SUMS" | sha256sum -c -; \
    unzip -q "${tf}" terraform; \
    tl="tflint_linux_${TARGETARCH}.zip"; \
    curl -fsSLO "https://github.com/terraform-linters/tflint/releases/download/v${TFLINT_VERSION}/${tl}"; \
    curl -fsSLO "https://github.com/terraform-linters/tflint/releases/download/v${TFLINT_VERSION}/checksums.txt"; \
    grep " ${tl}\$" checksums.txt | sha256sum -c -; \
    unzip -q "${tl}" tflint; \
    chmod 0555 terraform tflint; \
    for v in "${AWS_PROVIDER_VERSION}" "${AWS_PROVIDER_VERSION_V5}"; do \
      rm -rf /mirror-src; mkdir -p /mirror-src; \
      printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n  }\n}\n' \
        "$v" > /mirror-src/main.tf; \
      (cd /mirror-src && /dl/terraform providers mirror -platform=linux_${TARGETARCH} /providers); \
    done

# Unpacked mirror layout: `terraform init` then links to the plugin instead of extracting ~775 MB into
# the workspace, which lives on a noexec tmpfs at runtime (the plugin could not be executed there).
RUN set -eu; \
    cd /providers/registry.terraform.io/hashicorp/aws; \
    for v in "${AWS_PROVIDER_VERSION}" "${AWS_PROVIDER_VERSION_V5}"; do \
      out="$v/linux_${TARGETARCH}"; mkdir -p "$out"; \
      unzip -q "terraform-provider-aws_${v}_linux_${TARGETARCH}.zip" -d "$out"; \
    done; \
    rm -f terraform-provider-aws_*.zip ./*.json; \
    chmod -R a+rX /providers

FROM python:${PYTHON_VERSION}-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /src
COPY apps/worker/ apps/worker/
COPY apps/api/ apps/api/
# The worker image also installs the API package: Celery tasks persist results through its services.
RUN pip install ./apps/worker ./apps/api

FROM python:${PYTHON_VERSION}-slim AS runtime
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates tini \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --system --gid 10001 snipops \
 && useradd --system --uid 10001 --gid snipops --home-dir /app --shell /usr/sbin/nologin snipops
COPY --from=build /opt/venv /opt/venv
COPY --from=hcl-patcher /out/hcl-patcher /usr/local/bin/hcl-patcher
COPY --from=tf-tools /dl/terraform /dl/tflint /usr/local/bin/
COPY --from=tf-tools /providers /opt/terraform/providers
WORKDIR /app
COPY --chown=root:root demo-data/ demo-data/
RUN mkdir -p /app/var /tmp/finops-sandbox && chown snipops:snipops /app/var /tmp/finops-sandbox
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/app/var \
    SNIPOPS_DEMO_DATA_DIR=/app/demo-data \
    SNIPOPS_DEMO_CACHE_DIR=/tmp/demo-git \
    SNIPOPS_HCL_PATCHER_BIN=/usr/local/bin/hcl-patcher \
    SNIPOPS_TERRAFORM_BIN=/usr/local/bin/terraform \
    SNIPOPS_TFLINT_BIN=/usr/local/bin/tflint \
    SNIPOPS_TF_PROVIDERS_MIRROR=/opt/terraform/providers \
    SNIPOPS_SANDBOX_ROOT=/tmp/finops-sandbox \
    CHECKPOINT_DISABLE=1 \
    TF_IN_AUTOMATION=1
USER 10001:10001
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
  CMD ["sh", "-c", "celery -A worker.celery_app inspect ping -d celery@$HOSTNAME --timeout 8 >/dev/null"]
ENTRYPOINT ["tini", "--"]
CMD ["celery", "-A", "worker.celery_app", "worker", "-l", "info", "-Q", "jobs,beat", "--concurrency", "4"]
