# SnipOps — Progress & Handover

> Living document: what is built, what is verified, what is left, and how to pick the work up.
> Last updated: 2026-12-03 (CI fixes verified locally, real AWS/GitHub still unverified).

## 1. Where things stand

| Area | Status | Evidence |
|---|---|---|
| Engines: pricing, ML, detectors, IaC mapping, safety, remediation, ledger | ✅ verified | 2026-12-03: worker 240 passed; API 49 passed, 8 skipped on SQLite |
| Go `hcl-patcher` | ✅ verified | `go test` passes |
| API + task runners | ✅ verified | 57 API tests incl. the full demo flow, on SQLite and on PostgreSQL with RLS |
| Web: landing, security, auth, dashboard, findings, PRs, ledger, onboarding, settings | ✅ verified in a browser | against the Docker stack: no console or CSP errors, axe clean |
| README + media | ✅ done | screenshots and `docs/media/demo.gif` captured from the running app |
| Live AWS provider, IAM templates | ⚠️ stub-tested only | never run against a real AWS account |
| GitHub App provider | ⚠️ mock-tested only | no real app registered |
| Docker Compose stack | ✅ verified (isolated copy) | 12.5 s demo scan; all 22 remediable demo findings opened a PR with every validation step passing |
| CI workflow | ✅ green on GitHub | CI #19 and Docker images #19, commit `32a481a` |
| Postgres row-level security | ✅ verified on PostgreSQL 16 | 8 isolation tests + the whole API suite run as the restricted `snipops_app` role |

Legend: ✅ done & verified · ⚠️ needs attention

## 1a. Run it locally (Windows)

| Command | What it does |
|---|---|
| `run.bat` | Installs anything missing, rebuilds `hcl-patcher`, starts API (:8000) and web (:3100, `WEB_PORT`), opens the browser |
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
* Docker Desktop is available. For Postgres tests without it: the portable server from the `pgserver` wheel in `.cache/pg`, then set `SNIPOPS_TEST_POSTGRES_URL` (its `public` schema is wiped).

## 4. Next steps (ordered)

1. CI is green as of `32a481a`; continue with the items below.
2. Real AWS + GitHub App trial. Demo orgs always use the simulated repo, so this needs a registered org with its
   own AWS account.
3. Public hosted demo (HTTPS, real secrets).
4. Product gaps before real customers: forgotten-password reset and email verification (need an email service),
   teammate invites, billing, privacy policy and terms (need real legal text), monitoring and backups, hosted
   CloudFormation template, external security review.

Docker notes: set `POSTGRES_PORT` in `.env` if 5432 is taken; the first build needs about 15 GB of disk. A stack
started before these fixes needs `docker compose down && docker compose up -d --build`.

## 4a. Known issues / follow-ups

* A full-history gitleaks scan reports 2 hits in `demo-data/seed_generator.py` (commits `a92e137`, `d7be0cf`):
  a made-up target group id in demo data. govulncheck is unpinned (`@latest`).
* Default Terraform validation ("local" runner) blocks remote module downloads with a dead proxy and no git
  transports. This is not a sandbox (loopback is not covered); the `--network none` validator container is.
  Repos with remote modules get `terraform init/validate` reported as skipped and rely on fmt and the native checks.
* Registration reveals whether an e-mail is already used (`409 email_taken`).
* Logout signs out every device. The login response also returns the token in its body (for API clients).
* Styles still allow `unsafe-inline`; every page now renders per request (cost of the nonce CSP).
* Pricing tiers are shown, but there is no billing.
* The web app has no automated tests in the repo (CI runs lint, type check and build only).
* Behind a load balancer set `SNIPOPS_TRUSTED_PROXY_HOPS`, or every visitor shares one rate-limit address.
* The dev web server warns that `next start` and `output: standalone` do not match (screenshots only).
* Detector thresholds follow `SPEC.md` (idle NAT 14 d, idle RDS 21 d). The min-savings filter also keeps EIPs
  and finding types whose fleet total reaches the threshold.
* Safety gate adds `runtime_lookup_failed` −0.15 beyond SPEC §7.3, and skips the short-window deduction for
  configuration-only findings (gp2→gp3, stale snapshots).

## 4b. Hard test and fixes, 2026-11-28/29 — 58/100 → 88 (round 1) → 89 (round 2, marked more strictly)

Round 1 (committed, `6bf036f`):

* Ctrl/⌘+K crash; safety override buttons wired to the wrong field.
* Safety gate uses the org's current threshold and the `blocked_safety` status; protected tags apply without a rescan.
* GitHub installations need proof of access (OAuth code at install, then a signed grant tied to the org).
* `X-Forwarded-For` ignored unless sent by a trusted proxy; per-account login limit; global caps on sign-up and demos.
* Open redirect; logout revokes tokens; constant-time login; argon2 off the event loop.
* One job per finding / per scan; atomic simulated merge; auto-PR after each scan (real orgs only).
* Slack host allow-list; CSV escaping; body and input size limits; security headers; no public default secrets.
* UI fixes: mobile layout, OG image, robots/sitemap, labels, contrast.

Round 2 (committed, `a9709eb`):

* **Terraform validation fetched remote modules** named in a repo (outbound requests to any address). Blocked.
* **Marketing claims corrected**: air-gapped `--network none`, "zero source retention", "only minimal HCL goes to
  the LLM" and "never patched below 0.85" did not match the code. Added `/security` (facts, not legal terms).
* Demo scan 59-64 s → 7.5-12.8 s (O(1) changepoint segment cost, identical results).
* Rate limits shared through Redis in celery mode; demo workspace cap (`SNIPOPS_DEMO_MAX_ACTIVE`).
* Login limit is 10/15 min per account *and address*, 100 across addresses, so one stranger cannot lock the owner out.
* Change password in Settings (`POST /auth/change-password`, ends other sessions).
* Per-request nonce CSP (no inline-script allowance).
* No override button where a teardown would break Terraform (`409 breaks_terraform`).
* Go 1.23 (no longer supported) → 1.27 in Dockerfiles and CI; mypy and ruff clean and enforced in CI.

## 4c. CI fixes, 2026-12-03

* `golang.org/x/text` 0.25.0 → 0.39.0 (GO-2026-5970); `go.mod` now requires Go 1.25.
* `cross-spawn` lock entry updated (`npm audit fix`).
* `docker.yml` compose check supplies throwaway secrets, since `.env.example` leaves them blank.
* Verified locally: ruff, mypy, pytest (API on PostgreSQL 16: 57 passed), go vet/test, govulncheck, npm audit,
  lint, type check, web build, pip-audit (local venv), Terraform, tflint, cfn-lint, all four image builds,
  compose config. Not run: `go test -race`, the pull-request-only validator smoke test.

## 4d. Real AWS + GitHub trial (started 2026-12-03)

* Done: IAM user `snipops-platform` (assume-role only), GitHub App `snipops-trial-ash` (webhook off), values in
  `.env`, stack on web :3100 / database :5433. GitHub accepts the App ID + key; AWS accepts the access key.
* Done: CloudFormation stack `snipops-readonly` (eu-north-1) created and the real AWS role verified in onboarding.
* Done: GitHub App installed on `snipops-trial` only and the repository connected (branch `main`, root `.`).
* Done: first scan of the real account completed (17 s, 0 resources, 0 findings). Warning:
  `ce:GetCostAndUsage` AccessDenied although the role allows it (likely Cost Explorer not yet enabled).
* Incident: the first scan click returned 500 because a stale Redis container (28 Nov) had no `redis` network
  name. Fixed with `docker compose up -d --force-recreate --no-deps redis`.
* Fixed: `/api/v1/health` pings Redis in celery mode and returns 503 `degraded` when it is
  unreachable; checked on the stack by stopping Redis. Tests no longer pick up GitHub App values from `.env`.
  API tests on SQLite: 52 passed, 8 skipped (PostgreSQL not rerun).
* Follow-up: starting a scan while Redis is down still ends in a bare 500; it should fail fast with a 503.
* Done 2026-12-10: test resources in eu-north-1 via CloudShell: volume `vol-079fc42f90b0844f0`, snapshot
  `snap-0beb06b984b004a69`, Elastic IP `eipalloc-0ce86ac07adb25ad5` (all tagged `snipops-test-*`). The Elastic IP was
  released the same day (cost); volume and snapshot stay. Scan again around 2026-12-24 for the first real EBS finding.
* 2026-12-10: Cost Explorer opened for the first time (AWS prepares data within 24 h); this should clear the
  `ce:GetCostAndUsage` AccessDenied warning. Check on the next scan.
* 2026-12-10 scan on the Docker stack: 0 candidates. The account was set to us-east-1 only (regions now
  `{us-east-1,eu-north-1}`, changed in the database), and the detectors need age: EIP 7 d, EBS 14 d, snapshot 180 d.
  Fixed: regions can now be edited on Onboarding (`PATCH /cloud-accounts/{id}`, admin only); the scan popup says
  "No waste, yet." when a scan finds nothing; after a scan the dashboard empty state explains the age rules
  instead of asking for a first scan.
* Done 2026-12-10: Terraform test. `snipops-trial` keeps one gp2 volume (`vol-0cca795926a7435a2`, us-east-1, 20 GiB),
  applied from CloudShell with state in `snipops-trial-tfstate-135080595996` (`trial/terraform.tfstate`); stack
  `snipops-readonly` updated with `TfStateBucket`. Account `tf_state_bucket` and org min savings ($0, trial only) set
  in the database. Scan: gp2_to_gp3 finding, $0.40/mo, safety 1.000, Tier 1 `main.tf` via tfstate.
* Fixed 2026-12-11: amounts under $10 now show cents across the app (Quick Wins, dashboard, PR pages); $0.40 no longer reads "$0".
* Fixed 2026-12-10: "Open verified PR" failed with `terraform_init` because the repo pins `hashicorp/aws ~> 5.0` and
  the offline mirror held only 6.74.0. Both images now mirror 5.100.0 too, and an init that fails only because a
  provider version is missing is reported as skipped (like remote modules), not failed.
* Webhook: secret set in `.env`; cloudflared (`.tools/cloudflared`) quick tunnel to the API on :8000 worked this
  time. The URL changes on every tunnel restart.
* Done 2026-12-10: PR `ash41106/snipops-trial#1` opened from the real finding (validated, rollback.sh attached).
* Bugs seen on it: the PR title reads "snipops-trial-volume 20 → gp3 (−$0/mo)" (should say gp2 and $0.40), and
  "Predicted savings / mo" shows $0 (whole-dollar rounding again; both fixed 2026-12-11).
* 2026-12-11 module test: `snipops-trial` gained `modules/disk` (count = 2) called from `disks.tf` with for_each
  (alpha, beta): 4 gp2 volumes, applied from CloudShell together with the merged gp3 change to the main volume.
  Scan mapped all 4 through Terraform state to the full address (e.g. `module.data_disks["alpha"].aws_ebs_volume.this[1]`,
  Tier 1, confidence 1.0) and planned the patch in `modules/disk/main.tf`. The main volume, now gp3, raised no new
  finding. Bug: auto-PR opened 4 separate PRs (#2-#5) that all change the same shared line; one PR (or a grouped
  one) should cover findings with the same patch, and its blast radius should say the change hits every instance.
* Fixed 2026-12-11: findings whose patch is the same edit (same repo and patch plan) now share one PR. Auto-PR opens
  one per patch and never one for a sibling of a finding that had a PR; a manual request on a covered sibling gets
  409 `covered_by_pr`, and one held back (dismissed, ignored, blocked) stops the shared PR (`shared_with_held`). The PR
  body has a "Shared Change" table and combined savings; webhooks move siblings with the PR. PR titles now compare
  the same attribute (gp2 → gp3, not "20 → gp3") and show cents under $10. PRs #2-#5 closed on GitHub and in SnipOps.
* Verified 2026-12-11: one manual PR from snipops-trial-alpha-0 opened PR #6 "+3 more gp2 → gp3 (−$0.08/mo)" and moved all
  four module disks to `pr_created`. Two fixes on the way: the finding page now offers "Open verified PR" again when
  its last PR is closed, and PR branches carry the time (`-YYYYMMDD-HHMMSS`) so a second PR the same day does not hit
  the closed PR's branch.
* Done 2026-12-11: PR #6 merged on GitHub (webhook recorded it; all four module findings `merged`), then
  `terraform apply` in CloudShell changed the four 1 GiB volumes gp2 → gp3 in place (0 added, 4 changed, 0 destroyed).
  The CloudShell copy of the trial repo is not a git clone, so merged changes are applied there by hand.
* Done 2026-12-11: Cost Explorer resource-level data at daily granularity turned on for EC2-Other only (EBS volumes
  bill there); hourly left off. AWS says data arrives within 48 hours; settings are locked until 2026-12-13.
* Slow network (about 24 kB/s) broke three image rebuilds; pip now waits 120 s with 10 retries. The running api and
  worker images were patched by layering the changed files on the old images; rebuild properly when the network allows.
* Done 2026-12-10: webhook set on the GitHub App (pull_request events). Ping 200; merging PR #1 sent a webhook,
  SnipOps logged `pr_merged` and the finding is now `merged`. Savings verification against Cost Explorer is still to
  check, and only means something once someone runs `terraform apply` (SnipOps never applies).
* `WEB_PORT` sets the web port in compose and `run.bat` (default 3100 there).

## 4e. Differentiator features (branch `feat/differentiators`, started 2026-12-11)

Built on a separate branch so the live trial checks (T+7 on ~2026-12-18, scan on ~2026-12-24) run on the
untouched `main` code. Rules: no database migrations (new data lives in existing JSON columns), do not
rebuild the Docker images or merge into `main` until both checks are done, test in `run.bat` (SQLite demo).

* Done: **#2 Shadow load replay** (`apps/worker/worker/ml/replay.py`). EC2 and RDS rightsize findings replay
  every telemetry sample against the target (CPU, memory when the agent is present, network baseline,
  burstable CPU credits). Stored as `evidence.replay`; a failed replay adds an advisory; PRs get a
  "Load Replay" section. Tests: `apps/worker/tests/test_replay.py`.
* Done: **#5 Owner detective** (`apps/worker/worker/iac/owner.py`). After the safety gate each finding gets
  `evidence.owner`: owner/team tag, then the last matching CODEOWNERS rule for the mapped file, then the most
  frequent recent committer to that file, then the CloudTrail creator. Advisory only (score unchanged); PRs get a
  "Suggested Owner" section. Tests: `apps/worker/tests/test_owner.py`.
* Done: **#12 Hidden-tax eliminator** (`apps/worker/worker/detectors/hidden_tax.py`).
  - `log_no_retention`: new resource type `log_group` (discovery via `logs:DescribeLogGroups`); a group with no
    retention, older than 30 days and not audit/CloudTrail/compliance/security gets a PR adding
    `retention_in_days = 30` (patch planner `add_attribute`; rollback runs `aws logs delete-retention-policy`).
    Savings = share of stored data older than 30 days (steady ingestion assumed) x $0.03/GB-month.
  - `nat_gateway_endpoint`: advisory (never a PR) when a NAT processed >= 10 GB in 30 days and its VPC has no S3 /
    DynamoDB gateway endpoint (`ec2:DescribeVpcEndpoints`); savings shown as an upper bound plus a ready
    `aws_vpc_endpoint` snippet. Says nothing when endpoints cannot be listed.
  - IAM: both permissions added to `infra/customer-iam-template.yaml` and `infra/customer-iam-module.tf`. The live
    trial role does not have them yet: the scan logs a warning and carries on (update the stack after the tests).
  - Demo data now has 4 CloudWatch log groups (one without retention, one ClickOps). Demo scan: 46 resources, 36 findings, $17.8k waste. README and marketing numbers updated.
  - Demo scream test: a simulated merge skips the wait, and the demo sandbox reports the instance as stopped.
* Done: **#19 MCP server** (`apps/mcp/snipops_mcp.py`, standard library only, README alongside). Coding agents
  get six tools: list findings, findings for a Terraform file, finding evidence (replay, owner), safety check,
  exact patch, and open a validated PR (the only write; nothing changes in AWS). Auth by token, login or demo.
  Tests: `apps/mcp/test_snipops_mcp.py` (also run by `run.bat test`). Not yet tried against a running API
  (the Docker stack holds the live trial data; try it on run.bat later).
* Done: **#6 Negotiator** (`apps/worker/worker/safety/team_rules.py`, webhook `issue_comment`). A reply
  `/snipops keep|ignore <reason> [until YYYY-MM-DD]` on a SnipOps PR stores a rule (audit log action
  `intent_rule_added`, no migration), dismisses the finding and answers in the thread with a counter-proposal
  (scheduled scaling for seasonal reasons, pilot-light for DR). Bots are ignored. Every scan loads the learned
  rules plus `.snipops/intent.yaml` from the repo; a match sets the finding to `ignored_by_policy` with a
  `team_rule` breakdown item quoting the reason (score unchanged); rules with `until` expire. Closing a PR no
  longer reopens a finding that a rule dismissed.
  - To use it live, the GitHub App needs the **Issue comments** event and **Issues: read & write** (for the
    reply). Not changed on `snipops-trial-ash` yet (after the tests).
* Done: **#9 Telemetry-backed PR cost gate** (`apps/worker/worker/costgate.py`, `POST /api/v1/cost-gate`,
  Action template `infra/github-action/snipops-cost-gate.yml`). The Action runs `terraform plan`, posts the JSON
  plan, and posts or updates one PR comment. New or resized `aws_instance` / `aws_db_instance` are compared with
  the org's scanned peers in the same environment (their P99.9 CPU / memory converted to the planned size, then
  the normal rightsizing engine); gp2 volumes get gp3; log groups without retention get a retention. Advisory,
  never blocks a merge. Tests: `test_costgate.py`, `test_webhooks.py::test_cost_gate_endpoint`.
  - Long-lived **API tokens** (2026-12-11): Settings > Organization > API tokens, or `POST/GET/DELETE
    /api/v1/auth/api-tokens`. JWTs with `kind = "api"`, 1-365 days (UI: 90), role viewer or engineer (never above
    the creator's role). They survive sign-out, are revoked explicitly (audit `api_token_revoked`, checked on every
    request), are shown once, and cannot create or revoke tokens. Tests: `apps/api/tests/test_api_tokens.py`.
* Done: **#1 Scream test** (`apps/worker/worker/remediation/scream.py`, `apps/api/app/services/scream.py`, UI card
  `apps/web/src/components/app/findings/scream-card.tsx`). For a zombie EC2 instance that is one top-level
  `aws_instance` (not in a module or loop):
  1. `POST /findings/{id}/scream-test {wait_days 3-60}` opens a **stop PR** that appends an
     `aws_ec2_instance_state` block (`state = "stopped"`) next to the instance (branch `finops/scream-stop-...`,
     rollback = git revert / start-instances).
  2. After merge, `GET /findings/{id}/scream-test` reports `waiting` until the wait ends, `screamed` if a later
     scan sees it running, `awaiting_scan` until a scan after the wait confirms it is stopped, then `ready`.
  3. `POST /findings/{id}/scream-test/finish` (only when `ready`) opens the **delete PR** that removes the instance
     and the stop block together.
  State comes from the PRs and audit log (`scream_test_started`), no migration. New Go patcher op `append_block`
  (refuses a different block at the same address; identical block is a no-op). Checked end to end on a temp repo:
  stop PR patched and validated (fmt, tflint, references; init/validate skipped without the provider mirror).
  Not yet clicked through in the browser. Demo mode: simulated merges do not stop the demo instance, so the demo
  shows `screamed` after a merge (known gap).

* Review fixes (2026-12-11):
  - Negotiator: only OWNER/MEMBER/COLLABORATOR comments teach rules (others audit-logged as `intent_rule_skipped`); only open/pr_created/blocked_safety findings get dismissed; repeat deliveries or comment ids are ignored.
  - Scream test: the delete PR re-runs protected-tag, safety-gate, Terraform-reference and team-rule checks in the route and the job; blocked/ignored/dismissed/protected/override-needed findings show the scream test as unavailable with the reason (UI card shows it; new `blocked` stage).
  - API tokens: non-admins list and revoke only their own tokens (admins see and revoke all); the panel notes that tokens survive sign-out-everywhere and password change.
  - Cost gate: malformed plan entries are skipped (422 for a non-object plan, never 500); a size suggestion needs at least 3 peers with the same instance family or service/Name tag (fewer = low confidence, cost only); numeric-string retention like "0" counts; table cells are escaped.
  - MCP server: any error in a request becomes isError (bad params/arguments get -32602, non-object messages -32600) and the server never exits; finding ids must be UUIDs and are URL-quoted; initialize answers with a version it supports; file lookup matches whole path segments (a bare main.tf means the root file).
  - Owner detective: SnipOps bot and *[bot] commits no longer count; CODEOWNERS `*` stays inside one path segment and `**` crosses them. Worker scream test skips when hcl-patcher is not built.
  - Hidden tax: log groups tagged retention/keep/legal-hold/compliance (or with audit/SOX/PCI/HIPAA-style tag values) are skipped; stored-log price is per region (fallback $0.03/GB-month). Live discovery does not fetch log-group tags yet (needs logs:ListTagsForResource), so tags apply when the provider supplies them.
  - Hidden tax (round 2): keep-words only count as whole words under purpose/classification-style keys (housekeeping, legal-tech, security-platform no longer skip); falsy values like compliance=false never protect a group.
  - Cost gate (round 2): peers with negative, NaN or non-numeric P99.9 CPU/memory are dropped (values over 100% clamped).
  - Scream test (round 2): `supported` reflects start-time checks only; if a check trips while a test is running the card keeps its stage and shows `guard_warning` (delete blocked, revert or close the stop PR).
  - Negotiator (round 4): an impossible or past `until` date is rejected with a reply in the PR (audit `intent_rule_rejected`, no rule saved); commands inside code blocks, inline code or `>` quotes are ignored.
  - Load replay (round 4): a smaller-RAM target with no memory metric is INCONCLUSIVE (not passed; PR section shows a warning, advisory added); NetworkIn/NetworkOut are converted with their own periods on a per-minute grid.
  - MCP (round 4): docstring recommends the long-lived API token (as the README does); list limit clamped to 1-100; API URL must be http(s). Also fixed a NameError in the replay network check left by the previous commit (test added).
  - API (round 4): cost gate enforces the 5 MiB body limit (413, header and streamed bytes; bad JSON 422); at most 20 active API tokens per user (409); test that a demoted user's engineer token gets 403 on remediate.
  - Owner/hidden tax (round 4): CloudTrail creator skips root, AWSServiceRoleFor*, AWS-service and CI/Terraform/automation sessions; a timezone-less log-group created_at is read as UTC and a missing one records `specs.retention_skip_reason`.
  - Cost-gate Action (round 4): fully advisory. A failed plan, missing secrets, curl failure or non-200 answer posts a "SnipOps unreachable"/skipped note and exits 0; the comment step never fails the build.
  - Scream test (round 4): tests for a concurrent double start (one job, one 409) and a finish refused after a mid-wait `/snipops keep`; demo-only `POST /findings/{id}/scream-test/demo-scream` plus a card button marks the stopped instance running again to show the "screamed" path (audit `scream_demo_restarted`; demo numbers unchanged). Demo e2e asserts the /acme/prod/api-access retention finding (~$66.6/mo) and that the demo zombies explain why a scream test is unavailable. Known gap: since the round-1 guard, the demo has no scream-eligible instance (DR standby is blocked_safety, ETL workers use count), so a full demo start-merge-rescan-ready run needs one new top-level zombie instance in the demo data (changes the 46/36/$17.8k numbers; owner decision).
  - Demo scream showcase (approved): new zombie `staging-report-builder` (i-0b6c1d2e3f4a5b609, m5.xlarge, idle all window, own SG, no LB/protected tags) at `envs/staging/reports.tf` `aws_instance.report_builder`; roster 43, staging tfstate serial 98, build_demo_repo commit added. Demo scan now: 47 resources, 37 findings, $17,938.61/mo waste (≈$17.9k), ≈$57.2k spend; README, Hero, Pipeline, Sections, CONTRACTS and SPEC updated. Demo e2e covers scan, scream start, simulated merge, rescan, ready, finish (delete PR) and the demo-scream "screamed" path. Finish now skips removing the stop block when it is not in the repo (simulated merges never change it). Note: `seed_generator.py --write-tfstate` would drop the hand-added prod log groups, so only the staging state was regenerated.
  - Low items: rejected `/snipops` commands are deduped on redelivery too; the cost-gate Action says "plan too large to check" on 413; the API-token cap is checked and recorded in one transaction under the user's row lock (concurrent burst test).
  - Scream finish: the stop-block removal is skipped only when the stop PR was `simulated_merged` (flag passed API -> job payload). On a live repo a missing `aws_ec2_instance_state` block fails the job with "stop block not found on the base branch; the stop PR may have been reverted" and opens no PR. The PR text says it removes the stop block only when it does.
  - Demo numbers pinned: CONTRACTS.md now states 47 resources / 37 findings / ≈$57k spend / ≈$17.9k waste, and `test_demo_flow.py` asserts dashboard resources 47, findings 37 (all statuses), waste rounds to $17.9k, spend to $57k. API-token cap is race-safe on SQLite too: the transaction starts with a no-op UPDATE of the user row (row lock on Postgres, write lock like BEGIN IMMEDIATE on SQLite); an interleaving test fails without it.
  - Test gaps: explicit concurrent token test (`test_two_simultaneous_creates_at_19_tokens_give_one_200_and_one_409`, asyncio.gather on SQLite); opt-in Playwright UI smoke test `tests/e2e/test_demo_scream_ui.py` (SNIPOPS_E2E=1; API on 8011 with temp SQLite and inline tasks, web on 3111 with 4 GB Node heap): demo launch, report builder, start scream test, simulated merge, "Demo: someone screamed" button, screamed stage visible. Passed locally (about 40-55 s); servers are killed and tsconfig restored afterwards.

**Before rebuilding the Docker images** (planned after the 2026-12-24 scan): run `git checkout main` first, unless
this branch has been merged on purpose. Images built from this branch would carry all of the above into the trial.

## 5. Open decisions for the owner

* **License** — not chosen yet (all rights reserved by default). Options: MIT/Apache-2.0 (open core), BSL/ELv2 (source-available SaaS).
* **GitHub App** — register the app (permissions per SPEC §3.2), enable "Request user authorization (OAuth) during installation" with callback `<web>/onboarding`, and set `SNIPOPS_GITHUB_APP_ID`, `SNIPOPS_GITHUB_APP_PRIVATE_KEY`, `SNIPOPS_GITHUB_WEBHOOK_SECRET`, `SNIPOPS_GITHUB_CLIENT_ID`, `SNIPOPS_GITHUB_CLIENT_SECRET`, `NEXT_PUBLIC_GITHUB_APP_SLUG`.
* **SnipOps AWS principal** — the AWS account/role that assumes customer roles (`SnipOpsAccountId` in the CloudFormation template).
* **Anthropic key** — set `ANTHROPIC_API_KEY` to enable Tier-3 resolution, the intent guardrail LLM pass and PR summaries (otherwise deterministic heuristics are used and labelled as such).
