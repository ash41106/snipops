#!/usr/bin/env bash
# Validate the customer onboarding Terraform module (fmt, init -backend=false, validate, tflint).
# Runs in a throwaway copy so no .terraform/ or lock file lands in infra/. Uses the repo-local
# offline provider mirror (.tools/tf-providers-mirror) when present, otherwise the registry.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ext=""
[[ "${OS:-}" == "Windows_NT" ]] && ext=".exe"
TERRAFORM="${SNIPOPS_TERRAFORM_BIN:-}"
[[ -n "$TERRAFORM" ]] || { [[ -x "$ROOT/.tools/terraform/terraform$ext" ]] && TERRAFORM="$ROOT/.tools/terraform/terraform$ext"; } || true
[[ -n "$TERRAFORM" ]] || TERRAFORM="$(command -v terraform)"
TFLINT="${SNIPOPS_TFLINT_BIN:-}"
[[ -n "$TFLINT" ]] || { [[ -x "$ROOT/.tools/tflint/tflint$ext" ]] && TFLINT="$ROOT/.tools/tflint/tflint$ext"; } || true
[[ -n "$TFLINT" ]] || TFLINT="$(command -v tflint || true)"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
cp "$ROOT/infra/customer-iam-module.tf" "$WORK/"
cd "$WORK"

init_args=(-backend=false -input=false -no-color)
if [[ -d "$ROOT/.tools/tf-providers-mirror" ]]; then
  init_args+=("-plugin-dir=$ROOT/.tools/tf-providers-mirror")
fi

echo "==> terraform fmt";      "$TERRAFORM" fmt -check -diff
echo "==> terraform init";     "$TERRAFORM" init "${init_args[@]}" >/dev/null
echo "==> terraform validate"; "$TERRAFORM" validate -no-color
if [[ -n "$TFLINT" ]]; then
  echo "==> tflint"; "$TFLINT" --no-color
else
  echo "==> tflint not found; skipped"
fi
echo "OK: infra/customer-iam-module.tf is valid"
