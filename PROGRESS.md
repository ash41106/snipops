# SnipOps — Progress & Handover

> Living document: what is built, what is verified, what is left, and how to pick the work up.
> Last updated: 2026-11-28 (demo works end to end; production integrations still unverified).

## 1. Where things stand

| Area | Status | Evidence |
|---|---|---|
| Engines: pricing, ML, detectors, IaC mapping, safety, remediation, ledger | ✅ verified | worker test suite (232+ tests) |
| Go `hcl-patcher` | ✅ verified | `go test` passes |
| API + task runners | ✅ verified | 22 API tests incl. the full demo flow |
| Web: landing, auth, dashboard, findings, PRs, ledger, onboarding, settings | ✅ verified in a browser | production build; demo walkthrough with no page or API errors |
| README + media | ✅ done | screenshots and `docs/media/demo.gif` captured from the running app |
| Live AWS provider, IAM templates | ⚠️ stub-tested only | never run against a real AWS account |
| GitHub App provider | ⚠️ mock-tested only | no real app registered |
| Docker images | ✅ build in GitHub Actions | `docker compose up` itself still unverified |
| CI workflow | ✅ green on GitHub (run #7, commit f2a8903) | Ruff, pytest, Go, web build, Terraform and cfn-lint on Linux |
| Postgres row-level security | ⚠️ untested | no Postgres test exists yet, and Postgres is not available locally |

Legend: ✅ done & verified · ⚠️ needs attention

## 1a. Run it locally (Windows)

| Command | What it does |
|---|---|
| `run.bat` | Installs anything missing, rebuilds `hcl-patcher`, starts API (:8000) and web (:3000), opens the browser |
| `run.bat setup` | Install and build only (verified) |
| `run.bat check` | Report what is installed (verified) |
| `run.bat test` | pytest (worker + API), `go test`, web type check |

Local mode uses SQLite and in-process tasks. Heavy test runs need a few GB of free memory.

## 2. How the work is organised

* The repo follows SPEC §2.3. Each engine owns a folder; cross-module calls go only through the
  signatures in `docs/CONTRACTS.md` §2 and the models in `domain.py`.
* Two runtime modes: **production** (Postgres 16 + RLS, Redis, Celery, Docker validator) and
  **zero-dependency local** (SQLite, `SNIPOPS_TASK_MODE=inline`, local terraform → native validation
  fallback). The demo sandbox runs the identical pipeline against the seeded Acme world.

## 3. Local toolchain notes (this machine)

* Python venv: `.venv` (Python 3.12). Editable installs: `apps/worker` (`worker`), `apps/api` (`app`).
* Portable toolchains (gitignored): `.tools/go` (Go 1.27.4), `.tools/terraform` (1.17.2), `.tools/tflint` (0.66).
* No Docker / Postgres / Redis / gh CLI locally.

## 4. Next steps (ordered)

1. Add a Postgres row-level security test (CI already starts a Postgres service).
2. `docker compose up` on a machine with Docker.
3. Trial against a sandbox AWS account and a real GitHub App.
4. Public hosted demo.

## 4a. Known issues / follow-ups

* Telemetry chart badges show raw byte values for network metrics (e.g. `P50 172298425.99`).
* First demo scan takes about 20 s.
* The dev web server warns that `next start` and `output: standalone` do not match (screenshots only).
* Detector thresholds follow `SPEC.md` (idle NAT 14 d, idle RDS 21 d). The min-savings filter also keeps EIPs
  and finding types whose fleet total reaches the threshold.
* Safety gate adds `runtime_lookup_failed` −0.15 beyond SPEC §7.3, and skips the short-window deduction for
  configuration-only findings (gp2→gp3, stale snapshots).

## 5. Open decisions for the owner

* **License** — not chosen yet (all rights reserved by default). Options: MIT/Apache-2.0 (open core), BSL/ELv2 (source-available SaaS).
* **GitHub App** — register the app (permissions per SPEC §3.2) and set `SNIPOPS_GITHUB_APP_ID`, `SNIPOPS_GITHUB_APP_PRIVATE_KEY`, `SNIPOPS_GITHUB_WEBHOOK_SECRET`, `NEXT_PUBLIC_GITHUB_APP_SLUG`.
* **SnipOps AWS principal** — the AWS account/role that assumes customer roles (`SnipOpsAccountId` in the CloudFormation template).
* **Anthropic key** — set `ANTHROPIC_API_KEY` to enable Tier-3 resolution, the intent guardrail LLM pass and PR summaries (otherwise deterministic heuristics are used and labelled as such).
