#!/usr/bin/env bash
# Start SnipOps in zero-dependency local mode (SQLite + inline tasks, no Docker/Redis).
#
#   scripts/dev.sh                 # API on :8000 + web on :3000
#   API_PORT=8001 scripts/dev.sh --api-only
#
# Ctrl+C stops both processes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
API_PORT="${API_PORT:-8000}"
WEB_PORT="${WEB_PORT:-3000}"
MODE="all"
case "${1:-}" in
  --api-only) MODE="api" ;;
  --web-only) MODE="web" ;;
  "") ;;
  *) echo "usage: $0 [--api-only|--web-only]" >&2; exit 2 ;;
esac

if [[ -x "$ROOT/.venv/bin/python" ]]; then
  PYTHON="$ROOT/.venv/bin/python"
elif [[ -x "$ROOT/.venv/Scripts/python.exe" ]]; then
  PYTHON="$ROOT/.venv/Scripts/python.exe"
else
  PYTHON="$(command -v python3 || true)"
fi

step() { printf '\033[36m==> %s\033[0m\n' "$*"; }

build_patcher() {
  local ext="" bin go
  [[ "${OS:-}" == "Windows_NT" ]] && ext=".exe"
  bin="$ROOT/packages/hcl-patcher/bin/hcl-patcher$ext"
  [[ -x "$bin" ]] && return 0
  go="$ROOT/.tools/go/bin/go$ext"
  [[ -x "$go" ]] || go="$(command -v go || true)"
  if [[ -z "$go" ]]; then
    echo "warning: Go not found; hcl-patcher not built (PR patching will report it as missing)" >&2
    return 0
  fi
  step "Building hcl-patcher"
  (cd "$ROOT/packages/hcl-patcher" && "$go" build -o "$bin" .)
}

export SNIPOPS_TASK_MODE=inline
export SNIPOPS_PUBLIC_WEB_URL="http://localhost:$WEB_PORT"
export SNIPOPS_CORS_ORIGINS="http://localhost:$WEB_PORT"
export SNIPOPS_API_ORIGIN="http://127.0.0.1:$API_PORT"
mkdir -p "$ROOT/.snipops"

API_PID=""
cleanup() {
  if [[ -n "$API_PID" ]] && kill -0 "$API_PID" 2>/dev/null; then
    step "Stopping API"
    kill "$API_PID" 2>/dev/null || true
    wait "$API_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM

if [[ "$MODE" != "web" ]]; then
  [[ -n "$PYTHON" ]] || { echo "error: no Python found (create .venv and install apps/worker + apps/api)" >&2; exit 1; }
  build_patcher
  step "Starting API on http://127.0.0.1:$API_PORT (SQLite, inline tasks)"
  (cd "$ROOT" && exec "$PYTHON" -m uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" \
    --reload --reload-dir apps/api/app --reload-dir apps/worker/worker) &
  API_PID=$!
fi

if [[ "$MODE" == "api" ]]; then
  wait "$API_PID"
  exit $?
fi

cd "$ROOT/apps/web"
if [[ ! -d node_modules ]]; then
  step "Installing web dependencies"
  npm ci --no-audit --no-fund
fi
step "Starting web on http://localhost:$WEB_PORT"
npx next dev --turbopack --port "$WEB_PORT"
