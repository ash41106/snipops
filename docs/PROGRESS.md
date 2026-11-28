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
| Docker Compose stack | ✅ verified locally | demo scan, PR with all 7 validation steps, simulated merge, ledger on Postgres + Redis + Celery |
| CI workflow | ✅ green on GitHub (run #9, commit 533508c, incl. PostgreSQL step) | Ruff, pytest, Go, web build, Terraform and cfn-lint on Linux |
| Postgres row-level security | ✅ verified on PostgreSQL 16 | 8 isolation tests + the whole API suite run as the restricted `snipops_app` role |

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
* No Docker / Redis / gh CLI. For Postgres tests: portable server from the `pgserver` wheel in `.cache/pg` (port 5499), then set `SNIPOPS_TEST_POSTGRES_URL` (its `public` schema is wiped).

## 4. Next steps (ordered)

1. Real AWS + GitHub App trial. Demo orgs always use the simulated repo, so this needs a registered org with its
   own AWS account.
2. Public hosted demo (HTTPS, real secrets).
3. Product gaps before real customers: password reset, email verification, invites, billing, monitoring, legal,
   hosted CloudFormation template, security review.

Docker notes: set `POSTGRES_PORT` in `.env` if 5432 is taken; the first build needs about 15 GB of disk.

## 4a. Known issues / follow-ups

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
