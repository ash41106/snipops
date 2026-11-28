# SnipOps — Progress & Handover

> Living document: what is built, what is verified, what is left, and how to pick the work up.
> Last updated: 2026-11-28 (sprint 2: detectors and safety gate landed; IaC, API, web and infra streams still running).

## 1. Where things stand

| Area | Path | Status | Notes |
|---|---|---|---|
| Product spec | `SPEC.md` | ✅ done | Source of truth for behaviour. |
| Module contracts | `docs/CONTRACTS.md` | ✅ done | Binding interfaces, 42-resource demo roster, REST contract, design tokens. |
| Shared domain model | `apps/worker/worker/domain.py` | ✅ done | Pydantic v2 models shared by every engine and the API. |
| Provider interfaces | `apps/worker/worker/providers/base.py` | ✅ done | `ICloudProvider` / `IVCSProvider` exactly per SPEC §3.1. |
| Pricing catalog | `apps/worker/worker/pricing/` | ✅ done, 19 tests | Dated On-Demand snapshot (120 EC2 types, 54 RDS classes, EBS/NAT/IPv4) + live refresh hook. |
| Go `hcl-patcher` | `packages/hcl-patcher/` | 🚧 in progress | Comment-preserving `hclwrite` CLI: update/add/remove, inspect, fmt, validate, refs, JSON batch mode. |
| Demo world | `demo-data/`, `providers/demo_*.py` | 🚧 in progress | Acme Cloud Corp: 42 resources, 90-day hourly telemetry, real Terraform repo, tfstate bucket, scripted git history. |
| Discovery, telemetry, ML, detectors | `apps/worker/worker/{discovery,telemetry}.py`, `ml/`, `detectors/` | ✅ detectors verified | All detectors + `run_all_detectors`; 18 tests on the demo world. |
| IaC mapping + LLM + safety gate | `apps/worker/worker/{iac,llm,safety}/` | 🚧 safety done, IaC in progress | `evaluate_finding`, intent guardrail, scoring, policy: 47 tests. `map_finding` still being written. |
| Remediation, GitHub App, ledger | `apps/worker/worker/{remediation,ledger}/`, `providers/github_live.py` | 🚧 in progress | Patch runner, sandboxed validation, rollback generator, PR builder, Cost Explorer verifier. |
| API | `apps/api/` | 🚧 in progress | Core, DB, auth, services committed. `main.py`, remaining routers and tests are being written. |
| Web: landing + auth | `apps/web/src/app/(marketing)`, `(auth)` | 🚧 in progress | Porcelain/iridescent design from the client reference, WebGL ribbon. |
| Web: product core | `apps/web/src/app/(app)/{dashboard,findings}` | 🚧 in progress | Shell, ⌘K, live scan overlay, dashboard, findings explorer, workbench. |
| Web: PRs, ledger, onboarding, settings | `apps/web/src/app/(app)/{prs,ledger,onboarding,settings}` | 🚧 in progress | Pages being written; build/type check not yet verified. |
| AWS live provider, infra, Docker, CI | `providers/aws_live.py`, `infra/`, `docker-compose.yml`, `.github/` | 🚧 in progress | Onboarding templates, compose, Dockerfiles and CI files appearing; unverified. |
| README + media | `README.md`, `docs/media/` | 🚧 banner done | Screenshots/GIF captured from the running app at the end. |

Legend: ✅ done & verified · 🚧 being built · ⏳ queued · ⚠️ needs attention

## 1a. Run it locally (Windows)

| Command | What it does |
|---|---|
| `run.bat` | Installs anything missing, builds `hcl-patcher`, starts API (:8000) and web (:3000), opens the browser |
| `run.bat setup` | Install and build only |
| `run.bat check` | Report what is installed, change nothing (verified on this machine) |
| `run.bat test` | pytest (worker + API), `go test`, web type check |

Local mode uses SQLite and in-process tasks. Starting the full app is **not yet verified**; it depends on
the in-progress work above.

## 2. How the work is organised

* The repo follows SPEC §2.3. Each engine owns a folder; cross-module calls go only through the
  signatures in `docs/CONTRACTS.md` §2 and the models in `domain.py`.
* Two runtime modes: **production** (Postgres 16 + RLS, Redis, Celery, Docker validator) and
  **zero-dependency local** (SQLite, `SNIPOPS_TASK_MODE=inline`, local terraform → native validation
  fallback). The demo sandbox runs the identical pipeline against the seeded Acme world.

## 3. Local toolchain notes (this machine)

* Python venv: `.venv` (Python 3.12). Editable installs: `apps/worker` (`worker`), `apps/api` (`app`).
* Portable toolchains (gitignored): `.tools/go` (Go 1.27.4), `.tools/terraform` (1.17.2), `.tools/tflint` (0.66).
* No Docker / Postgres / Redis / gh CLI locally — Postgres-only tests are marked `@pytest.mark.postgres` and run in CI.

## 4. Next steps (ordered)

1. Review and test each of the six work streams, then commit per stream.
2. Wire `worker/pipeline.py` end to end: demo-session → scan → findings → remediate → simulated PR → simulate merge → ledger.
3. `run.bat test` green, then `run.bat` smoke test in a browser.
4. Playwright screenshots + demo GIF, then `README.md` (none exists yet).
5. Confirm CI passes on GitHub.

## 4a. Known issues / follow-ups

* DR standby root volume: its gp2→gp3 finding is superseded by the instance teardown before the safety gate runs,
  so it disappears even though the teardown is later blocked. Fix in `pipeline.py` (apply supersede after the gate).
* Detector thresholds follow `SPEC.md` (idle NAT 14 d, idle RDS 21 d). The min-savings filter also keeps EIPs and
  finding types whose fleet total reaches the threshold; otherwise most gp2→gp3 findings would vanish.
* Safety gate adds one deduction beyond SPEC §7.3: `runtime_lookup_failed` −0.15.

## 5. Open decisions for the owner

* **License** — not chosen yet (all rights reserved by default). Options: MIT/Apache-2.0 (open core), BSL/ELv2 (source-available SaaS).
* **GitHub App** — register the app (permissions per SPEC §3.2) and set `SNIPOPS_GITHUB_APP_ID`, `SNIPOPS_GITHUB_APP_PRIVATE_KEY`, `SNIPOPS_GITHUB_WEBHOOK_SECRET`, `NEXT_PUBLIC_GITHUB_APP_SLUG`.
* **SnipOps AWS principal** — the AWS account/role that assumes customer roles (`SnipOpsPrincipalArn` in the CloudFormation template).
* **Anthropic key** — set `ANTHROPIC_API_KEY` to enable Tier-3 resolution, the intent guardrail LLM pass and PR summaries (otherwise deterministic heuristics are used and labelled as such).
