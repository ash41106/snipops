# syntax=docker/dockerfile:1.7
# Hardened, air-gapped Terraform validation runner (SPEC §8.4 / §13.4).
# Run with: docker run --rm --network none --read-only --cap-drop=ALL \
#   --security-opt no-new-privileges --pids-limit 256 --memory 512m --cpus 1 --tmpfs /tmp \
#   -v <repo>:/workspace:ro snipops/tf-validator --dir /workspace/<module>
# Network is only used at *build* time to fetch checksummed binaries and the provider mirror.

ARG ALPINE_VERSION=3.22
ARG TERRAFORM_VERSION=1.17.2
ARG TFLINT_VERSION=0.66.0
ARG AWS_PROVIDER_VERSION=6.74.0
# Many repos still pin the 5.x provider (~> 5.0); mirror its last release too.
ARG AWS_PROVIDER_VERSION_V5=5.100.0

FROM alpine:${ALPINE_VERSION} AS fetch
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
    chmod 0555 terraform tflint
# Offline provider mirror (hashes verified by terraform against the registry signatures).
RUN set -eu; mkdir -p /mirror-src; \
    printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n    random = { source = "hashicorp/random" }\n    null = { source = "hashicorp/null" }\n    tls = { source = "hashicorp/tls" }\n    local = { source = "hashicorp/local" }\n    archive = { source = "hashicorp/archive" }\n  }\n}\n' \
      "${AWS_PROVIDER_VERSION}" > /mirror-src/main.tf; \
    cd /mirror-src && /dl/terraform providers mirror -platform=linux_${TARGETARCH} /providers; \
    mkdir -p /mirror-v5; \
    printf 'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n      version = "%s"\n    }\n  }\n}\n' \
      "${AWS_PROVIDER_VERSION_V5}" > /mirror-v5/main.tf; \
    cd /mirror-v5 && /dl/terraform providers mirror -platform=linux_${TARGETARCH} /providers

FROM alpine:${ALPINE_VERSION}
ARG TERRAFORM_VERSION
ARG TFLINT_VERSION
LABEL org.opencontainers.image.title="snipops-tf-validator" \
      org.opencontainers.image.description="Air-gapped terraform fmt/validate + tflint runner" \
      io.snipops.terraform.version="${TERRAFORM_VERSION}" \
      io.snipops.tflint.version="${TFLINT_VERSION}"
RUN apk add --no-cache python3 ca-certificates \
 && addgroup -S -g 10001 validator && adduser -S -D -H -u 10001 -G validator validator \
 && mkdir -p /etc/tflint
COPY --from=fetch /dl/terraform /dl/tflint /usr/local/bin/
COPY --from=fetch /providers /opt/terraform/providers
COPY --chmod=0444 tflint.hcl /etc/tflint/.tflint.hcl
COPY --chmod=0444 terraformrc /etc/terraformrc
COPY --chmod=0555 entrypoint.py /usr/local/bin/tf-validator
ENV TF_CLI_CONFIG_FILE=/etc/terraformrc \
    TF_DATA_DIR=/tmp/tfdata \
    TF_IN_AUTOMATION=1 \
    TF_INPUT=0 \
    CHECKPOINT_DISABLE=1 \
    TFLINT_PLUGIN_DIR=/tmp/tflint-plugins \
    HOME=/tmp \
    TMPDIR=/tmp \
    PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
WORKDIR /tmp
HEALTHCHECK NONE
ENTRYPOINT ["python3", "/usr/local/bin/tf-validator"]
