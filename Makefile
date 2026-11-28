# SnipOps developer tasks. Works with GNU make on Linux/macOS and on Windows (Git Bash / MSYS2).
# On Windows without make, use: powershell -ExecutionPolicy Bypass -File scripts\dev.ps1

ifeq ($(OS),Windows_NT)
  EXE := .exe
  PYTHON ?= .venv/Scripts/python.exe
else
  EXE :=
  PYTHON ?= .venv/bin/python
endif

GO        ?= $(if $(wildcard .tools/go/bin/go$(EXE)),$(abspath .tools/go/bin/go$(EXE)),go)
TERRAFORM ?= $(if $(wildcard .tools/terraform/terraform$(EXE)),.tools/terraform/terraform$(EXE),terraform)
PATCHER   := packages/hcl-patcher/bin/hcl-patcher$(EXE)
VALIDATOR_IMAGE ?= snipops/tf-validator:1.17.2

.PHONY: help dev api web patcher install lint fmt test test-worker test-api test-go web-check \
        tf-validate validate ci images validator-image up down logs clean

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

dev: patcher ## Zero-dependency local mode: API (SQLite, inline tasks) + web
	bash scripts/dev.sh

api: patcher ## API only (local mode)
	bash scripts/dev.sh --api-only

web: ## Web only (expects the API on :8000)
	bash scripts/dev.sh --web-only

patcher: $(PATCHER) ## Build the Go hcl-patcher CLI

$(PATCHER): $(wildcard packages/hcl-patcher/*.go packages/hcl-patcher/patcher/*.go) packages/hcl-patcher/go.mod
	cd packages/hcl-patcher && $(GO) build -o bin/hcl-patcher$(EXE) .

install: ## Install Python packages (editable) and web dependencies
	$(PYTHON) -m pip install -e "apps/worker[test]" -e "apps/api[test]" ruff
	cd apps/web && npm ci --no-audit --no-fund

lint: ## Ruff (Python) + ESLint (web)
	$(PYTHON) -m ruff check apps/worker apps/api infra/tf-validator
	cd apps/web && npm run lint

fmt: ## Format Python + Terraform
	$(PYTHON) -m ruff format apps/worker apps/api infra/tf-validator
	$(TERRAFORM) fmt infra/customer-iam-module.tf

test: test-worker test-api test-go ## All test suites

test-worker: patcher ## Worker pytest
	$(PYTHON) -m pytest apps/worker/tests -q

test-api: ## API pytest (Postgres tests run when SNIPOPS_TEST_POSTGRES_URL is set)
	$(PYTHON) -m pytest apps/api/tests -q

test-go: ## hcl-patcher go test
	cd packages/hcl-patcher && $(GO) test ./...

web-check: ## Web lint + typecheck + production build
	cd apps/web && npm run lint && npx tsc --noEmit && npm run build

tf-validate: ## Validate the customer onboarding Terraform module (offline when the mirror exists)
	bash scripts/tf-validate.sh

validate: lint test tf-validate ## Everything CI runs except the web build

ci: validate web-check ## Full CI locally

validator-image: ## Build the hardened tf-validator image
	docker build -t $(VALIDATOR_IMAGE) infra/tf-validator

images: validator-image ## Build all images
	docker compose build

up: ## docker compose stack (Postgres, Redis, API, worker, beat, web)
	docker compose up --build -d

down: ## Stop the compose stack
	docker compose down

logs: ## Tail compose logs
	docker compose logs -f --tail=200

clean: ## Remove local build output and the dev database
	rm -rf packages/hcl-patcher/bin .snipops apps/web/.next
