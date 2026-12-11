# SnipOps — Engineering Contracts (binding for every contributor)

`SPEC.md` is the product spec. This file pins down the **interfaces between modules** so many
engineers can build in parallel without drifting. If you must change a contract, make the change
additive (new optional field / new function) and note it in `PROGRESS.md`.

Product name: **SnipOps** — "Snip cloud waste. Ship the PR."

---

## 0. Global conventions

* **Python 3.12**, Pydantic v2, full type hints, `from __future__ import annotations`, async-first.
  Shared venv: `d:\Snipops\.venv` (`.venv\Scripts\python.exe`). Both apps are installed editable
  (`apps/api` → import `app`, `apps/worker` → import `worker`). Do **not** run concurrent pip installs;
  if you truly need a new dependency, install it with
  `.venv\Scripts\uv.exe pip install --python .venv\Scripts\python.exe <pkg>` and add it to the owning
  `pyproject.toml`.
* Shared domain models: `apps/worker/worker/domain.py`. Provider interfaces:
  `apps/worker/worker/providers/base.py`. Both are the source of truth; import from them.
* No TODOs, no stubs, no `pass` placeholders in production paths. Real error handling, retries with
  exponential backoff (`tenacity`) for network calls, pagination everywhere AWS/GitHub paginate.
* Logging: stdlib `logging.getLogger(__name__)`; never log secrets, tokens, or customer source code.
* Windows + Linux portability: use `pathlib`, `tempfile.gettempdir()`, never hardcode `/tmp`
  (default sandbox root = `Path(tempfile.gettempdir()) / "finops-sandbox"`, overridable by
  `SNIPOPS_SANDBOX_ROOT`). Binaries get `.exe` on Windows.
* Tests: `pytest` (+`pytest-asyncio`, `asyncio_mode = "auto"`). Worker tests in `apps/worker/tests/`,
  API tests in `apps/api/tests/`. Run with `.venv\Scripts\python.exe -m pytest apps/worker/tests -q`.
  Tests must not need network, Docker, Postgres or an Anthropic key (mark the ones that do with
  `@pytest.mark.postgres`, `@pytest.mark.docker`, `@pytest.mark.llm` and skip when unavailable).
* Git: contributors never commit or push; the lead engineer does. No AI/assistant attribution text
  anywhere (code, comments, docs, commit messages).
* Local tools (not on PATH): Go `d:\Snipops\.tools\go\bin\go.exe`, Terraform
  `d:\Snipops\.tools\terraform\terraform.exe`, TFLint `d:\Snipops\.tools\tflint\tflint.exe`.
  Runtime resolution order for binaries: env var (`SNIPOPS_HCL_PATCHER_BIN`, `SNIPOPS_TERRAFORM_BIN`,
  `SNIPOPS_TFLINT_BIN`) → repo-local `.tools/` / `packages/hcl-patcher/bin/` → `PATH`.

## 1. Runtime modes (must all work)

| Concern | Production (docker compose) | Zero-dependency local dev (Windows laptop, no Docker) |
|---|---|---|
| DB | PostgreSQL 16 + RLS (`postgresql+asyncpg://`) | SQLite file (`sqlite+aiosqlite:///./snipops.db`) — app-level tenant scoping still enforced |
| Tasks | Celery 5 + Redis 7 + Beat | `SNIPOPS_TASK_MODE=inline` → same task functions run in-process (asyncio background tasks) |
| TF validation | Hardened `tf-validator` container (`--network none`) | local `terraform`/`tflint` binaries (dead proxy, no git transports: remote modules are never downloaded; `init` reports skipped) → native `hcl-patcher validate` fallback (report which runner ran — never fake a pass) |
| LLM | Claude (`ANTHROPIC_API_KEY`, model `SNIPOPS_LLM_MODEL`, default `claude-sonnet-5-5`) | if no key: deterministic heuristic resolver/guardrail, clearly labeled `analyzer: "regex+heuristic"` / `resolver: "heuristic"` |

Key env vars (all `SNIPOPS_` prefixed, read via `pydantic-settings` in `app/core/config.py`):
`DATABASE_URL`, `REDIS_URL`, `TASK_MODE` (`celery`|`inline`), `JWT_SECRET`, `ENCRYPTION_KEY`
(base64 32 bytes, AES-256-GCM), `DEMO_DATA_DIR` (default `<repo>/demo-data`), `SANDBOX_ROOT`,
`HCL_PATCHER_BIN`, `TERRAFORM_BIN`, `TFLINT_BIN`, `TF_VALIDATOR_IMAGE`, `GITHUB_APP_ID`,
`GITHUB_APP_PRIVATE_KEY` (PEM or path), `GITHUB_WEBHOOK_SECRET`, `ANTHROPIC_API_KEY` (unprefixed is
also accepted), `LLM_MODEL`, `CORS_ORIGINS`, `PUBLIC_WEB_URL`.

## 2. Module ownership & entry points

| Area | Files | Owner |
|---|---|---|
| Go patcher | `packages/hcl-patcher/**` | Go engineer |
| Demo dataset + demo providers | `demo-data/**`, `worker/providers/demo_sandbox.py`, `worker/providers/demo_vcs.py` | Demo-data engineer |
| Discovery, telemetry, ML, pricing, detectors | `worker/discovery.py`, `worker/telemetry.py`, `worker/pricing/**`, `worker/ml/**`, `worker/detectors/**` | ML & detection engineer |
| IaC mapping + LLM client | `worker/iac/**`, `worker/llm/**` | IaC engineer |
| Safety gate | `worker/safety/**` | Safety engineer |
| Remediation + GitHub provider + ledger engine | `worker/remediation/**`, `worker/providers/github_live.py`, `worker/ledger/**` | Remediation engineer |
| AWS live provider + infra + Docker + CI | `worker/providers/aws_live.py`, `infra/**`, `docker-compose.yml`, `**/Dockerfile`, `.github/workflows/**`, `scripts/**` | Cloud/DevOps engineer |
| API, DB, auth, services, Celery wiring, pipeline orchestrator | `apps/api/**`, `worker/celery_app.py`, `worker/tasks.py`, `worker/pipeline.py`, `worker/providers/factory.py` | Backend engineer |
| Web app | `apps/web/**` | Frontend engineers |

### 2.1 Discovery & telemetry (`worker/discovery.py`, `worker/telemetry.py`)
```python
async def discover_inventory(cloud: ICloudProvider, *, account_id: str, regions: list[str],
                             catalog: PricingCatalog, now: datetime) -> list[DiscoveredResource]
# environment inference: tag Environment/env/Env/stage → prod|staging|dev; else name/path prefix; else unknown.

async def fetch_resource_metrics(cloud: ICloudProvider, resource: DiscoveredResource, *,
                                 start: datetime, end: datetime) -> dict[str, MetricSeries]
# Metric plan: EC2 CPUUtilization, NetworkIn, NetworkOut (AWS/EC2) + mem_used_percent (CWAgent, optional);
# RDS CPUUtilization, DatabaseConnections, FreeableMemory, ReadIOPS, WriteIOPS;
# NAT BytesOutToDestination, BytesInFromSource, ActiveConnectionCount; EBS VolumeReadOps, VolumeWriteOps.
```

### 2.2 Pricing (`worker/pricing/catalog.py` + bundled `worker/pricing/data/aws_pricing_snapshot.json`)
```python
class InstanceSpec(BaseModel): type, family, size, generation, vcpu, ram_gb, arch, processor_vendor,
    burstable: bool, net_gbps_baseline: float, net_gbps_peak: float, hourly_usd: float
class PricingCatalog:
    @classmethod
    def load_default(cls) -> "PricingCatalog"            # bundled snapshot (dated, documented source)
    @classmethod
    async def refresh_from_provider(cls, cloud: ICloudProvider, regions: list[str]) -> "PricingCatalog"
    def ec2(self, region: str, instance_type: str) -> InstanceSpec | None
    def ec2_candidates(self, region: str) -> list[InstanceSpec]
    def rds(self, region: str, instance_class: str, engine: str = "postgres") -> InstanceSpec | None
    def rds_candidates(self, region: str, engine: str = "postgres") -> list[InstanceSpec]
    def ebs_monthly(self, region: str, volume_type: str, size_gib: float, iops: int | None = None,
                    throughput: int | None = None) -> float
    def snapshot_monthly(self, region: str, size_gib: float) -> float
    def nat_monthly(self, region: str, gb_processed: float = 0.0) -> float
    def public_ipv4_monthly(self, region: str) -> float
    def rds_storage_monthly(self, region: str, storage_type: str, size_gib: float) -> float
    def to_cache_rows(self) -> list[dict]                 # rows for aws_pricing_cache
```

### 2.3 ML (`worker/ml/`)
```python
# stl_analyzer.py
def analyze_series(metric: str, timestamps: Sequence[datetime], values: Sequence[float], *,
                   percent_metric: bool = True) -> SeriesStats
# changepoint.py
def detect_changepoints(timestamps: Sequence[datetime], values: Sequence[float], *,
                        resample_hours: int = 6, penalty: float | None = None) -> ChangepointResult
def analyze_workload(resource: DiscoveredResource, series: dict[str, MetricSeries], *,
                     now: datetime) -> WorkloadAnalysis        # STL + FFT + PELT + 4-state classifier
# pricing_optimizer.py
def recommend_instance(*, catalog: PricingCatalog, kind: Literal["ec2", "rds"], region: str,
                       current_type: str, cpu_p999_pct: float, mem_p999_pct: float | None,
                       net_p999_gbps: float = 0.0, environment: Environment = Environment.UNKNOWN,
                       engine: str = "postgres", max_size_steps: int = 2,
                       min_savings_pct: float = 20.0) -> RightsizingRecommendation | None
```
Optimizer policy: same arch (never x86↔arm in a PR — Graviton goes to `alternatives`), current-gen
families only as targets, same processor vendor by default (AMD/Graviton listed as alternatives),
burstable `t*` targets only if the current type is burstable, ≤2 size steps down, ≥20 % savings,
tie-break → newer generation. For RDS, memory from `FreeableMemory`: `mem_used_pct = 100 - free_pct`.

### 2.4 Detectors (`worker/detectors/`)
```python
@dataclass
class DetectionContext:
    cloud: ICloudProvider
    resources: list[DiscoveredResource]
    series: dict[str, dict[str, MetricSeries]]   # resource_id -> metric -> series
    analyses: dict[str, WorkloadAnalysis]        # compute/DB resources only
    catalog: PricingCatalog
    now: datetime
    policy: PolicyConfig
    cloudtrail: dict[str, list[dict]]            # resource_id -> events (prefetched, 90 d)

# each of ebs.py, ec2.py, rds.py, nat.py, eip_snapshots.py:
async def detect(ctx: DetectionContext) -> list[CandidateFinding]
# __init__.py:
async def run_all_detectors(ctx: DetectionContext) -> list[CandidateFinding]
#   - dedup/supersede: gp2→gp3 on a volume attached to an instance with a teardown finding is
#     marked superseded_by (and excluded); BURSTY_CRON never yields a resize; RDS never yields TEARDOWN.
#   - findings below policy.min_monthly_savings_usd are dropped, except advisories (savings 0).
```

### 2.5 IaC mapping (`worker/iac/`)
```python
@dataclass
class IacContext:
    repo_full_name: str | None
    repo_dir: Path | None                 # ephemeral clone (owned by caller; deleted in finally)
    state_index: StateIndex               # tier 1 (state_mapper.py)
    ast_index: AstIndex                   # tier 2 (ast_indexer.py)
    llm: LLMClient | None                 # tier 3 (llm_resolver.py)
async def build_iac_context(*, cloud: ICloudProvider, vcs: IVCSProvider | None, config: ScanConfig,
                            workspace_dir: Path) -> IacContext
async def map_finding(ctx: IacContext, resource: DiscoveredResource,
                      finding: CandidateFinding) -> IacMapping      # waterfall T1 → T2 → T3 → clickops
```
`IacMapping.patch_plan` is produced here (the mapper knows where the value really lives: literal in
the resource block, `var.x` → module-call argument in the caller, `each.value.x` → `.tfvars` map key).
`references` / `downstream_dependents` are filled for blast radius. ClickOps / RDS-idle / snapshot
findings carry `runbook_sh` (`clickops_runbook.py`).

LLM client (`worker/llm/client.py`):
```python
class LLMClient:
    async def structured(self, *, system: str, user: str, schema: type[T], max_tokens: int = 1024) -> T
def get_llm_client(settings | None = None) -> LLMClient | None   # None if disabled / no key
def scrub_sensitive(text: str) -> str    # strips password/secret/token/key values, IPs, ARNs' account ids
```

### 2.6 Safety (`worker/safety/`)
```python
async def evaluate_finding(*, cloud: ICloudProvider, vcs: IVCSProvider | None, iac_ctx: IacContext,
                           resource: DiscoveredResource, finding: CandidateFinding,
                           mapping: IacMapping, policy: PolicyConfig, now: datetime,
                           cloudtrail_events: list[dict] | None = None) -> SafetyEvaluation
```
Score per SPEC §7.3. Contract clarifications:
* Intent guardrail deductions apply to utilization-driven findings (zombie/rightsize/idle/teardown).
  For `gp2_to_gp3` the intent result is reported in the graph/explanation but not deducted.
* `blocked_safety` when S < `policy.min_safety_score_manual_pr` (0.85). `auto_pr_eligible` when
  S ≥ `min_safety_score_auto_pr`, type ∈ `auto_pr_enabled_types`, and not (env=prod and
  `prod_requires_manual_approval`). Non-automatable actions (runbooks/advisory) → `manual_pr_allowed=False`.
* Protected tags (`finops-ignore=true`) → `ignored_by_policy`, score irrelevant.

### 2.7 Remediation (`worker/remediation/`)
```python
async def preview_patch(*, vcs: IVCSProvider, mapping: IacMapping, repo_full_name: str,
                        base_branch: str) -> PatchPreview                      # dry-run, cached by API
async def remediate_finding(*, vcs: IVCSProvider, resource: DiscoveredResource,
                            finding: EvaluatedFinding, repo_full_name: str, base_branch: str,
                            now: datetime, actor_email: str | None = None) -> RemediationResult
```
Branch name `finops/remediate-<resource_id>-<YYYYMMDD>`; validation chain docker → local → native;
rollback via `rollback_gen.py`; PR body via `pr_builder.py`; `shutil.rmtree` in `finally`.

### 2.8 Ledger (`worker/ledger/cost_verifier.py`)
```python
async def verify_savings(*, cloud: ICloudProvider, resource: DiscoveredResource, merged_at: datetime,
                         predicted_monthly_usd: float, window: Literal["T+7d", "T+30d"],
                         as_of: datetime, simulated: bool = False) -> LedgerVerification
```

### 2.9 Pipeline (`worker/pipeline.py`) and API services
```python
async def run_scan(*, cloud: ICloudProvider, vcs: IVCSProvider | None, config: ScanConfig,
                   progress: ProgressCallback) -> ScanResult
```
Steps → progress keys: `scanning_aws` (discovery + telemetry fetch) → `running_ml` (analysis +
detectors) → `mapping_iac` → `calculating_blast_radius` → `completed`. The API persists
`ScanResult` (upsert `cloud_resources` by `(cloud_account_id, resource_arn)`, replace open
findings, keep findings with PRs).

Demo providers are built with `DemoSandboxProvider(demo_data_dir, now=..., applied_changes=...)` where
`applied_changes` = `{resource_id: {"merged_at": dt, "projected_monthly_usd": x, "action": {...}}}`
reconstructed from merged/simulated-merged PRs, so Cost Explorer data after a simulated merge reflects
the change (used by "Simulate Merge & Verify Savings").

---

## 3. Demo world — "Acme Cloud Corp (Demo)" (43 resources, fixed IDs, plus 4 CloudWatch Logs groups served outside the roster)

AWS account `491325678104`. Regions `us-east-1` (primary) and `ap-south-1` (Mumbai). Repo
`acme-corp/infrastructure` (local sample repo `demo-data/sample-infra-repo/`). Simulated S3 state bucket
`acme-terraform-state` served from `demo-data/tfstate-bucket/` (keys `envs/prod/terraform.tfstate`,
`envs/staging/terraform.tfstate`; **no dev state** → dev resources resolve via Tier 2).
Demo scan (pinned by `apps/api/tests/test_demo_flow.py`): 47 resources (43 roster + 4 log groups), 37 findings, ≈ $57k/month spend on the dashboard, ≈ $17.9k/month identified waste. Generator targets: $58k/month account spend (Cost Explorer incl. untracked services), $18.4k/month waste.

| key | resource_id | name | region | env | spec | scenario / expected outcome | IaC location |
|---|---|---|---|---|---|---|---|
| ec2_dead_etl_1 | i-0a3f9c27e41b6d801 | staging-etl-worker-1 | us-east-1 | staging | r5.4xlarge x86_64 | DEAD — PELT drop 45 d ago, CPU ~1 %, deregistered from TG; teardown PR (S≈0.95) | `envs/staging/workers.tf` `aws_instance.etl_worker[0]` (count=2) |
| ec2_dead_etl_2 | i-0a3f9c27e41b6d802 | staging-etl-worker-2 | us-east-1 | staging | r5.4xlarge | DEAD (same) | `aws_instance.etl_worker[1]` |
| ec2_dead_reports | i-0b6c1d2e3f4a5b609 | staging-report-builder | us-east-1 | staging | m5.xlarge | DEAD — CPU ~0.7 % for the whole window, no LB, own SG; teardown PR or **scream test** (single top-level instance, the demo scream showcase) | `envs/staging/reports.tf` `aws_instance.report_builder` |
| ec2_overprov_checkout | i-0f8a92b1c3d4e5f60 | prod-checkout-api | us-east-1 | prod | m5.2xlarge, CWAgent mem | OVERPROVISIONED P99.9 CPU ≈14 %, mem ≈19 % → **m6i.large**, S=0.92 | `envs/prod/compute.tf` `aws_instance.api_worker` (literal, Tier 1) |
| ec2_overprov_search | i-0b17d4e8a9c2f3016 | prod-search-api | us-east-1 | prod | m5.2xlarge, **no** mem metric | OVERPROVISIONED → m6i.xlarge (RAM ≥50 %), S=0.82 → **blocked_safety** (override demo) | `envs/prod/compute.tf` `aws_instance.search_api` |
| ec2_overprov_analytics | i-0c5e8f1a2b3d4c705 | prod-analytics-worker | us-east-1 | prod | m5.2xlarge, mem | OVERPROVISIONED → m6i.large; value lives in `envs/prod/terraform.tfvars` `worker_nodes.analytics.instance_type` (**Tier 3**), S=0.87 | `envs/prod/workers.tf` `aws_instance.worker["analytics"]` (for_each = var.worker_nodes) |
| ec2_bursty_payroll | i-0d2a6b9c8e7f10a42 | prod-payroll-batch | ap-south-1 | prod | m5.4xlarge | BURSTY_CRON — 88 % on the 1st of every month, ~3 % otherwise → advisory only, never resized | `envs/prod/mumbai.tf` `aws_instance.payroll_batch` |
| ec2_dr_standby | i-0e9d4c3b2a1f0e5d7 | prod-dr-standby-mumbai | ap-south-1 | prod | m5.4xlarge | looks DEAD; comment + commit "Diwali/Black-Friday cold failover", Route53 SECONDARY failover record → intent HIGH, **blocked** | `envs/prod/dr.tf` `aws_instance.dr_standby` |
| ec2_healthy_ingest | i-0f1e2d3c4b5a69788 | prod-ingest-worker | us-east-1 | prod | m6i.xlarge | HEALTHY P50≈48 %, P99.9≈81 % — no finding | `aws_instance.worker["ingest"]` |
| rds_idle_loadtest | acme-staging-loadtest-pg | acme-staging-loadtest-pg | us-east-1 | staging | db.r5.4xlarge PG16, 2 TB gp2 | IDLE — 0 connections for 34 d → snapshot + stop runbook (never destroy PR) | `envs/staging/database.tf` `aws_db_instance.loadtest` |
| rds_overprov_replica_a | acme-prod-orders-replica-1 | — | us-east-1 | prod | db.r5.8xlarge replica | P99.9 CPU ≈11 %, freeable mem ≈72 % → db.r5.4xlarge | `envs/prod/database.tf` `aws_db_instance.orders_replica_a` |
| rds_overprov_replica_b | acme-prod-orders-replica-2 | — | us-east-1 | prod | db.r5.8xlarge replica | same → db.r5.4xlarge | `aws_db_instance.orders_replica_b` |
| rds_healthy_primary | acme-prod-orders-primary | — | us-east-1 | prod | db.r5.8xlarge Multi-AZ | HEALTHY (P99.9 CPU ≈68 %) | `aws_db_instance.orders_primary` |
| nat_idle_legacy_batch | nat-0c4e9a7b2d1f30a01 | legacy-batch-nat | us-east-1 | staging | NAT in abandoned `legacy-batch-vpc` | IDLE 0 bytes ≥ 60 d → remove NAT + prune `aws_route` + its EIP | `envs/staging/network.tf` `aws_nat_gateway.legacy_batch` |
| nat_idle_ml_poc | nat-0c4e9a7b2d1f30a02 | ml-poc-nat | ap-south-1 | dev | NAT in abandoned `ml-poc-vpc` | IDLE → **Tier 2** (no dev state) | `envs/dev/network.tf` `aws_nat_gateway.ml_poc` |
| nat_active_prod | nat-0c4e9a7b2d1f30a03 | prod-core-nat | us-east-1 | prod | busy NAT | active — no finding | `envs/prod/network.tf` `aws_nat_gateway.core` |
| ebs_orphan_kafka_0 | vol-0a7c3e9f1b5d20001 | kafka-broker-0-data | us-east-1 | prod | io2 4000 GiB 24000 IOPS | unattached 52 d (Kafka → MSK) → snapshot + remove block | `envs/prod/storage.tf` `aws_ebs_volume.kafka_broker_data_0` |
| ebs_orphan_kafka_1 | vol-0a7c3e9f1b5d20002 | kafka-broker-1-data | us-east-1 | prod | io2 4000 GiB 24000 IOPS | same | `aws_ebs_volume.kafka_broker_data_1` |
| ebs_orphan_kafka_2 | vol-0a7c3e9f1b5d20003 | kafka-broker-2-data | us-east-1 | prod | io2 2000 GiB 16000 IOPS | same | `aws_ebs_volume.kafka_broker_data_2` |
| ebs_orphan_pvc_1 | vol-0b8d4f0a2c6e30004 | pvc-7f3c… (k8s) | us-east-1 | prod | gp2 500 GiB | unattached 41 d after EKS node replacement → runbook (origin kubernetes) | not in Terraform |
| ebs_orphan_pvc_2 | vol-0b8d4f0a2c6e30005 | pvc-91ab… (k8s) | us-east-1 | staging | gp3 200 GiB | unattached 33 d → runbook | not in Terraform |
| ebs_recent_pvc | vol-0b8d4f0a2c6e30006 | pvc-c4d2… (k8s) | us-east-1 | prod | gp3 100 GiB | detached 3 d ago, PVC active → **excluded** by the 14-day PVC rule | not in Terraform |
| ebs_gp2_checkout_root | vol-0c1d2e3f4a5b60007 | prod-checkout-api root | us-east-1 | prod | gp2 200 GiB (attached) | gp2→gp3 | nested `root_block_device.volume_type` in `aws_instance.api_worker` |
| ebs_gp2_search_root | vol-0c1d2e3f4a5b60008 | prod-search-api root | us-east-1 | prod | gp2 200 GiB | gp2→gp3 | nested in `aws_instance.search_api` |
| ebs_gp2_analytics_root | vol-0c1d2e3f4a5b60009 | prod-analytics-worker root | us-east-1 | prod | gp2 200 GiB | gp2→gp3, Tier 3 (`worker_nodes.analytics.root_volume_type`) | tfvars |
| ebs_gp2_ingest_root | vol-0c1d2e3f4a5b60010 | prod-ingest-worker root | us-east-1 | prod | gp2 100 GiB | gp2→gp3, Tier 3 (`worker_nodes.ingest.root_volume_type`) | tfvars |
| ebs_gp2_payroll_root | vol-0c1d2e3f4a5b60011 | prod-payroll-batch root | ap-south-1 | prod | gp2 300 GiB | gp2→gp3 | nested in `aws_instance.payroll_batch` |
| ebs_gp2_dr_root | vol-0c1d2e3f4a5b60012 | prod-dr-standby root | ap-south-1 | prod | gp2 300 GiB | gp2→gp3 (intent flags shown but not deducted) | nested in `aws_instance.dr_standby` |
| ebs_gp2_orders_data | vol-0c1d2e3f4a5b60013 | orders-data | us-east-1 | prod | gp2 4000 GiB | gp2→gp3 needs `iops = 12000`, `throughput = 250` (add_attribute) | `envs/prod/storage.tf` `module.orders_data` (modules/ebs_storage, `volume_type = var.volume_type`) |
| ebs_gp2_search_index | vol-0c1d2e3f4a5b60014 | search-index-data | us-east-1 | prod | gp2 1000 GiB | gp2→gp3 + throughput 250 | `module.search_index_data` |
| ebs_gp2_media_cache | vol-0c1d2e3f4a5b60015 | media-cache-data | us-east-1 | prod | gp2 750 GiB | gp2→gp3 + throughput 250 | `module.media_cache_data` |
| ebs_gp2_ingest_spool | vol-0c1d2e3f4a5b60016 | ingest-spool | us-east-1 | prod | gp2 2000 GiB | gp2→gp3 + iops 6000 + throughput 250 | `envs/prod/storage.tf` `aws_ebs_volume.ingest_spool` (literal) |
| eip_unassoc_bastion | eipalloc-0a1b2c3d4e5f60101 | legacy-bastion-ip | us-east-1 | prod | unassociated 63 d | remove `aws_eip` PR | `envs/prod/network.tf` `aws_eip.legacy_bastion` |
| eip_unassoc_vpn | eipalloc-0a1b2c3d4e5f60102 | old-vpn-ip | us-east-1 | staging | unassociated 120 d | remove `aws_eip` PR | `envs/staging/network.tf` `aws_eip.old_vpn` |
| eip_clickops_1 | eipalloc-0a1b2c3d4e5f60103 | (untagged) | us-east-1 | unknown | unassociated 210 d, console-created | **ClickOps runbook** | not in Terraform |
| eip_clickops_2 | eipalloc-0a1b2c3d4e5f60104 | temp-demo-ip | ap-south-1 | unknown | unassociated 45 d, console-created | **ClickOps runbook** | not in Terraform |
| eip_core_nat | eipalloc-0a1b2c3d4e5f60105 | prod-core-nat-ip | us-east-1 | prod | associated to nat-…a03 | not waste | `aws_eip.core_nat` |
| eip_legacy_batch_nat | eipalloc-0a1b2c3d4e5f60106 | legacy-batch-nat-ip | us-east-1 | staging | associated to idle NAT …a01 | removed together with the NAT (not a separate finding) | `aws_eip.legacy_batch_nat` |
| eip_ml_poc_nat | eipalloc-0a1b2c3d4e5f60107 | ml-poc-nat-ip | ap-south-1 | dev | associated to idle NAT …a02 | removed together with the NAT | `envs/dev/network.tf` `aws_eip.ml_poc_nat` |
| snap_stale_1 | snap-0d4e5f6a7b8c90201 | pre-migration-oracle-backup | us-east-1 | unknown | 8000 GiB, 400 d, parent volume gone | stale → batch cleanup runbook | not in Terraform |
| snap_stale_2 | snap-0d4e5f6a7b8c90202 | legacy-es-cluster-final | us-east-1 | unknown | 6000 GiB, 290 d | stale | not in Terraform |
| snap_stale_3 | snap-0d4e5f6a7b8c90203 | mumbai-analytics-2025-02 | ap-south-1 | unknown | 2000 GiB, 220 d | stale | not in Terraform |
| snap_ami_ref | snap-0d4e5f6a7b8c90204 | golden-ami-base-2025 | us-east-1 | prod | 100 GiB, 500 d, backs AMI `ami-0b5d7e9f1a3c50001` | **excluded** (AMI reference) | not in Terraform |

Telemetry window: 90 days hourly (2,160 points) ending at the scan's `now` (floored to the hour);
deterministic RNG (`numpy.random.default_rng(seed)` per resource, seed derived from resource_id).

---

## 4. REST API contract (`/api/v1`, JSON, auth = `Authorization: Bearer <jwt>` or httpOnly cookie `snipops_session`)

Errors: `{"detail": {"code": "string", "message": "string"}}` with proper HTTP status. Money as
numbers (USD, 2 dp). Timestamps ISO-8601 UTC. Lists: `{"items": [...], "total": n}`.

```text
POST /auth/register {org_name, full_name, email, password}            -> Session
POST /auth/login    {email, password}                                    -> Session
POST /auth/demo-session {}                                               -> Session   (public; provisions/attaches demo org + runs first scan if none;
                                                                                     503 demo_capacity when full)
POST /auth/logout                                                        -> 204 (revokes every token of that user)
POST /auth/change-password {current_password, new_password}              -> Session   (ends other sessions; 403 wrong_password; not for demo orgs)
GET  /auth/me                                                            -> {user: User, org: Org}
POST /demo/reset                                                         -> {job_id}  (demo orgs only)

Session = {access_token, token_type: "bearer", expires_at, user: User, org: Org}
User    = {id, email, full_name, role: "admin"|"engineer"|"viewer"}
Org     = {id, name, slug, is_demo_mode, billing_plan, savings_share_pct}

GET  /dashboard/summary -> {
  monthly_cloud_spend_usd, tracked_monthly_spend_usd, identified_waste_monthly_usd,
  pending_pr_savings_monthly_usd, realized_verified_savings_monthly_usd,
  realized_verified_savings_annualized_usd, resources_count, findings_count,
  findings_by_status: {open, pr_created, merged, dismissed, blocked_safety, ignored_by_policy},
  by_category: [{category: "EBS"|"EC2"|"RDS"|"NAT"|"EIP"|"Snapshots", monthly_savings_usd, count}],
  by_environment: [{environment, monthly_savings_usd, count}],
  quick_wins: [FindingSummary] (top 5 open, S >= 0.85, by savings),
  last_scan: ScanStatus | null }

GET  /findings?status=&finding_type=&environment=&resource_type=&min_savings=&min_safety_score=&q=&sort=savings|safety|created&order=desc&limit=50&offset=0
     -> {items: [FindingSummary], total}
FindingSummary = {id, finding_type, workload_class, status, resource: ResourceRef,
  current_monthly_usd, projected_monthly_usd, monthly_savings_usd, annual_savings_usd,
  safety_score, auto_pr_eligible, manual_pr_allowed, iac: {mode, tier, resolver, file_path, line_start},
  recommended_action: RecommendedAction, intent_flags: [str], has_pr: bool, created_at, updated_at}
ResourceRef = {id, resource_id, resource_arn, resource_type, name, region, environment, account_id}

GET  /findings/{id} -> FindingSummary & {
  resource: ResourceRef & {tags, specs, monthly_cost_usd, metrics_summary},
  evidence, rightsizing, analysis (WorkloadAnalysis), safety_breakdown: [SafetyBreakdownItem],
  blast_radius_graph: {nodes, edges}, runtime: RuntimeDependencySummary,
  intent: IntentAssessment, intent_explanation, iac_mapping: IacMapping,
  patch_preview: PatchPreview | null, runbook_sh: str | null, rollback_preview: str | null,
  pr: PullRequestSummary | null, dismissed_reason, override_blocked_reason: str | null }
     (override_blocked_reason is set when other Terraform still references the resource: no PR, no override)
GET  /findings/{id}/telemetry?resolution=1h|6h -> {resource_id, window_days, series: [{metric, unit,
     points: [[iso, value], ...]}], stats: {metric: SeriesStats}, changepoints: ChangepointResult|null,
     reference_lines: [{metric, label, value}], markers: [{ts, label, kind: "changepoint"|"spike"}]}
POST /findings/{id}/dismiss {reason}                       -> FindingSummary
POST /findings/{id}/remediate {override_safety?: bool, override_reason?: str} -> {job_id}
     (override needed when status is blocked_safety or score < policy manual threshold, see FindingDetail
      requires_override; 409 remediation_in_progress while one is already running; 409 breaks_terraform
      when override_blocked_reason is set)
GET  /jobs/{job_id} -> Job = {id, kind: "scan"|"remediation"|"verification"|"demo_reset", status:
     "queued"|"running"|"completed"|"failed", current_step, progress_pct, steps: [{key, label,
     status: "pending"|"running"|"completed"|"failed", started_at, finished_at, detail}],
     result: {...} | null (remediation: {pr_id}), error: str | null, created_at, finished_at}

POST /scans/trigger {cloud_account_id?} -> {job_id}
GET  /scans/{job_id}/status -> Job   (steps: scanning_aws, running_ml, mapping_iac, calculating_blast_radius, completed)

GET  /prs?state=&limit=&offset= -> {items: [PullRequestSummary], total}
PullRequestSummary = {id, finding_id, title, repo_full_name, pr_number, pr_url, branch_name,
  pr_state, validation_passed, monthly_savings_usd, resource_name, resource_id, finding_type,
  merged_at, created_at, created_by_email}
GET  /prs/{id} -> PullRequestSummary & {body_markdown, hcl_diff, rollback_script, validation:
     ValidationReport, validation_logs, files_changed, commit_sha, ledger: [LedgerEntry]}
GET  /prs/{id}/rollback.sh -> text/x-shellscript (attachment rollback_<resource_id>.sh)
POST /prs/{id}/simulate-merge -> {pr: PullRequestSummary, ledger: [LedgerEntry]}  (demo orgs only)

GET  /ledger/summary -> {identified_monthly_usd, pending_pr_monthly_usd, realized_verified_monthly_usd,
     realized_verified_annualized_usd, savings_share_pct, savings_share_fee_annualized_usd,
     trend: [{date, realized_verified_monthly_usd, pending_pr_monthly_usd}]}
GET  /ledger/entries?limit=&offset= -> {items: [LedgerEntry], total}
LedgerEntry = {id, pr_id, pr_number, resource_id, resource_name, finding_type, verification_window,
  predicted_monthly_usd, verified_monthly_usd, variance_pct, method, simulated, cost_explorer_proof, verified_at}
GET  /ledger/export?format=csv|json -> file download

GET  /policies -> Policy ; PUT /policies (admin) Policy-without-slack-flag & {slack_webhook_url?: str|null} -> Policy
Policy = {min_monthly_savings_usd, min_safety_score_auto_pr, min_safety_score_manual_pr,
  auto_pr_enabled_types: [str], protected_tags: {k: v}, prod_requires_manual_approval,
  slack_webhook_configured: bool, updated_at}
GET  /audit-logs?limit=&offset=&action= -> {items: [{id, actor_type, actor_email, action, target_id, metadata, created_at}], total}

GET  /onboarding/aws-template -> {external_id, snipops_account_id, cloudformation_yaml, terraform_hcl,
     launch_stack_url}
POST /cloud-accounts {display_name, role_arn, regions: [str], tf_state_bucket?, tf_state_prefix?}
     -> CloudAccount  (performs live sts:AssumeRole verification; 422 with reason on failure)
GET  /cloud-accounts -> {items: [CloudAccount], total} ; DELETE /cloud-accounts/{id} -> 204
CloudAccount = {id, provider, display_name, account_id, role_arn, regions, tf_state_bucket,
  tf_state_prefix, status, last_error, last_scanned_at, created_at}
POST /git-connections/github/callback {installation_id, code, setup_action?} -> {installation_id, grant, repositories: [{full_name, default_branch, private}]}
     (code = GitHub OAuth code; 403 installation_not_verified unless that user can access the installation)
POST /git-connections {installation_id, grant, repo_full_name, default_branch?, root_dir?} -> GitConnection
GET  /git-connections -> {items: [GitConnection], total}

POST /webhooks/github  (X-Hub-Signature-256 HMAC verified; pull_request events)
GET  /health -> {status: "ok"|"degraded", db: "ok"|"error", redis?: "ok"|"error" (celery mode only), mode: "inline"|"celery", version}
     503 when degraded
```

---

## 5. Frontend design direction (reference: warm porcelain + iridescent glass)

The user supplied a reference: cream/porcelain canvas inside a soft beige frame, a huge iridescent
pink-peach glass ribbon swirling behind the hero, a headline mixing a high-contrast serif with a thin
geometric sans ("Your Autonomous Agent for Everything"), black pill buttons, and three glass stat cards
overlapping the hero's bottom edge — the middle one a saturated coral-rose gradient with white text.
Follow it faithfully for the marketing site and carry its materials (porcelain, glass, coral-rose)
into the app in a denser, data-first form with a dark "Obsidian" mode.

Tokens: porcelain `#FBF6F1`, frame `#EAE1D9`, ink `#1E1817`, ink-muted `#6F6461`, coral-rose
`#E07A7F`→`#D6A2A5` gradient, peach `#F6C7A8`, iridescent highlights `#F9D27A` / `#C9B8F0`,
success `#3E9D7A`, warning `#D9902F`, danger `#C8473F`. Type: display serif **Instrument Serif** (or
Fraunces) + thin/regular sans **Geist** (Geist Mono for code/IDs/diffs). Black pill CTAs `#221B1A`.
