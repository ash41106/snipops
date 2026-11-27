# Autonomous Cloud Waste & Stale-Infra Killer — Production Engineering Specification (`SPEC.md`)

## 0. Executive Summary & Product Vision

**Product Category:** DevOps & Autonomous FinOps Execution Platform  
**Core Problem:** Mid-sized tech companies (Series A–C and enterprise cloud teams) waste 20%–35% of their AWS/GCP bills on orphaned EBS volumes, legacy volume types, over-provisioned EC2/RDS instances, idle NAT Gateways, and dead microservices. Existing FinOps tools only provide passive dashboards and noisy alerts that engineers ignore because they lack time to trace resources back to Infrastructure-as-Code (IaC) and validate outage risk.  
**The Product:** An **autonomous execution agent** (not just a dashboard) that continuously profiles live cloud telemetry, proves waste mathematically, maps unused resources back to exact GitHub repositories and Terraform files, computes static + runtime blast radius, and opens verified Pull Requests to downsize or tear down infrastructure—complete with automated rollback scripts and post-merge verified savings accounting.  
**Monetization Alignment:** Outcome-based pricing (15%–25% of verified annual cloud savings) or tiered monthly SaaS ($2,000–$10,000/month based on cloud spend), backed by an immutable Verified Savings Ledger.  
**The Defensible Moat:** Safe execution logic, comment-preserving HCL code patching, and static + runtime dependency graphs that guarantee the agent never breaks production.

---

## 1. Strict Engineering & AI Rules (Mandatory for Claude / Claude Code)

Read and obey these five architectural laws across every file generated:

1. **Zero Stubbed Business Logic in Production Paths:** Every AWS detector, statistical ML model, Terraform state/AST parser, Go `hclwrite` patcher, blast-radius graph builder, and GitHub PR workflow must be real, production-grade code with full error handling, exponential backoff retries, pagination, and strict typing.
2. **Deterministic Math & Safety First (Strict Separation of Concerns):**
   * **Telemetry & Pricing Math (0% LLM):** All utilization metrics, seasonality analysis, changepoint detection, and instance rightsizing calculations MUST be performed deterministically in Python (`statsmodels`, `ruptures`, AWS Pricing API).
   * **Dependency & Blast-Radius Analysis (0% LLM):** All dependency graphs and outage safety scores MUST be computed deterministically from CloudTrail, VPC Flow Logs, ALB Target Groups, Route53, and Terraform state/AST graphs.
   * **Bounded LLM Scope:** Claude API calls are strictly restricted to (a) reading unstructured human context (Git commits, comments, tags, READMEs) to detect hidden intent such as cold standby or disaster recovery, (b) resolving complex dynamic Terraform modules (`for_each`/`count`), and (c) drafting human-readable PR summaries—always validated against strict Pydantic JSON schemas.
3. **Zero Direct Cloud Mutation:** The platform MUST ONLY request Read-Only AWS IAM permissions. Infrastructure changes occur exclusively when a human engineer approves and merges a generated GitHub Pull Request through their own CI/CD or Terraform pipeline.
4. **First-Class Interactive Demo Sandbox (Zero Hardcoded UI Fakes):** Implement clean `ICloudProvider` and `IVCSProvider` interfaces. The 1-click Demo Mode MUST execute the exact same ML rightsizing, blast-radius, Go HCL patching, validation, and PR-preview pipelines against a realistic, seeded 90-day telemetry dataset and a real local sample Terraform repository.
5. **Incremental Phased Delivery:** Build strictly phase-by-phase per Section 14. Do not skip phases or leave TODOs in completed phases. Every phase must ship with passing automated tests and local verification commands.

---

## 2. System Architecture & Monorepo Layout

### 2.1 High-Level Data Flow

```text
[Live AWS Account (Read-Only STS)]  OR  [Demo Sandbox Provider (90-Day Seed)]
                 │
                 ▼
    [1. Telemetry & Asset Scanner (Celery Worker)]
    (EC2, EBS, RDS, NAT, EIP, CloudWatch 30-90d, CloudTrail, Cost Explorer)
                 │
                 ▼
    [2. Deterministic ML & Pricing Engine (Python)]
    (STL Seasonality + PELT Changepoints + AWS Price Optimizer)
                 │
                 ▼
    [3. 3-Tier Cloud-to-Code IaC Mapper]
    (Tier 1: S3 .tfstate -> Tier 2: HCL AST/Tags -> Tier 3: Claude + ClickOps Fallback)
                 │
                 ▼
    [4. Static + Runtime Blast-Radius & Safety Gate]
    (Dependency Graph + Intent Guardrail + Hard Circuit Breaker: safety_score >= 0.85)
                 │
                 ▼
    [5. Ephemeral Patch & Validation Sandbox]
    (Git Clone -> Go hcl-patcher -> Docker terraform fmt/validate/tflint -> Rollback Script)
                 │
                 ▼
    [6. GitHub PR Creation & Webhook Tracker]  --->  [7. T+7d / T+30d Verified Savings Ledger]
```

### 2.2 Production Tech Stack

* **Frontend (`apps/web`):** Next.js 15 (App Router, TypeScript), Tailwind CSS, shadcn/ui, TanStack Query, Recharts (90-day utilization & savings charts), React Flow (`@xyflow/react` for interactive Blast-Radius Dependency Graphs), Diff viewer (`react-diff-viewer-continued` or Monaco Diff Editor).
* **Backend API (`apps/api`):** Python 3.12, FastAPI, SQLAlchemy 2.0 (async with `asyncpg`), Pydantic v2, Alembic migrations, Auth (Clerk or production JWT + RBAC).
* **Async Workers & Scheduler (`apps/worker`):** Celery 5 + Redis (with Celery Beat for daily scans and `$T+7$` / `$T+30$` savings verification jobs), Boto3, `statsmodels`, `scipy`, `ruptures`, `numpy`, `pandas`, `python-hcl2`, `tree-sitter-hcl`, Anthropic Python SDK (`claude-sonnet-4-5` or latest Sonnet).
* **IaC Patching Engine (`packages/hcl-patcher`):** Go 1.23+ CLI binary using HashiCorp's official `github.com/hashicorp/hcl/v2/hclwrite` package. *(Architectural rationale: Python HCL parsers strip comments and break formatting on write-back; HashiCorp's official Go `hclwrite` performs surgical AST mutations while preserving exact comments, blank lines, and indentation so engineers actually trust and merge generated PRs.)*
* **Database & Cache:** PostgreSQL 16 (with Row-Level Security enabled for tenant isolation) + Redis 7.
* **Containerization & Validation Sandbox:** Docker + Docker Compose (including a hardened, network-isolated Terraform validation runner container with `terraform` and `tflint` pre-installed).

### 2.3 Monorepo Directory Structure

```text
finops-agent/
├── SPEC.md                               # This specification
├── docker-compose.yml                    # Full local stack (Postgres, Redis, API, Worker, Beat, Web)
├── Makefile                              # Standard dev, test, migrate, and build commands
├── apps/
│   ├── web/                              # Next.js 15 App Router frontend
│   │   ├── src/app/                      # Routes: dashboard, findings, prs, ledger, onboarding, settings
│   │   ├── src/components/               # BlastRadiusGraph, TelemetryChart, HclDiffViewer, DemoBanner
│   │   └── src/lib/                      # Typed API client, auth helpers
│   ├── api/                              # FastAPI REST API + GitHub/Stripe Webhooks
│   │   ├── app/main.py
│   │   ├── app/core/                     # Config, security, encryption, tenant context
│   │   ├── app/db/                       # SQLAlchemy models, session, Alembic migrations
│   │   ├── app/routers/                  # auth, accounts, scans, findings, prs, ledger, policies, webhooks
│   │   └── app/schemas/                  # Pydantic v2 request/response DTOs
│   └── worker/                           # Celery workers & FinOps intelligence engines
│       ├── worker/celery_app.py
│       ├── worker/providers/             # base.py (ICloudProvider, IVCSProvider), aws_live.py, demo_sandbox.py, github_live.py
│       ├── worker/detectors/             # ebs.py, ec2.py, rds.py, nat.py, eip_snapshots.py
│       ├── worker/ml/                    # stl_analyzer.py, changepoint.py, pricing_optimizer.py
│       ├── worker/iac/                   # state_mapper.py, ast_indexer.py, llm_resolver.py, clickops_runbook.py
│       ├── worker/safety/                # blast_radius.py, intent_guardrail.py, policy_engine.py
│       ├── worker/remediation/           # patch_runner.py, tf_validator.py, rollback_gen.py, pr_builder.py
│       └── worker/ledger/                # cost_verifier.py
├── packages/
│   └── hcl-patcher/                      # Go CLI tool for comment-preserving HCL edits
│       ├── go.mod
│       ├── main.go
│       ├── patcher/                      # update_attr.go, remove_block.go, diff.go
│       └── patcher_test.go
├── infra/
│   ├── customer-iam-template.yaml        # Read-only AWS CloudFormation onboarding template
│   ├── customer-iam-module.tf            # Equivalent Terraform onboarding snippet
│   └── tf-validator.Dockerfile           # Air-gapped container with terraform + tflint
└── demo-data/
    ├── seed_generator.py                 # Generates deterministic 90-day telemetry for 42 resources
    └── sample-infra-repo/                # Real multi-env Terraform repo (prod, staging, dev) + mock .tfstate
```

---

## 3. Dual-Mode Provider Architecture (Production & Interactive Demo Sandbox)

### 3.1 Core Provider Interfaces (`apps/worker/worker/providers/base.py`)

Both live customer accounts and Demo Mode MUST implement these exact abstract interfaces:

```python
from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any

class ICloudProvider(ABC):
    @abstractmethod
    async def list_ebs_volumes(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def list_ec2_instances(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def list_rds_instances(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def list_nat_gateways(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def list_elastic_ips(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def list_ebs_snapshots(self, region: str) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def get_metric_timeseries(
        self, resource_id: str, namespace: str, metric_name: str,
        dimensions: list[dict[str, str]], start: datetime, end: datetime, period_seconds: int = 3600
    ) -> list[tuple[datetime, float]]: ...
    @abstractmethod
    async def lookup_cloudtrail_events(self, resource_id: str, lookback_days: int = 90) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]: ...
    @abstractmethod
    async def get_tfstate_files(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]: ...
    @abstractmethod
    async def get_cost_and_usage(self, resource_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def get_unit_pricing(self, service_code: str, region: str, filters: dict[str, str]) -> float: ...

class IVCSProvider(ABC):
    @abstractmethod
    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None: ...
    @abstractmethod
    async def get_recent_commits(self, repo_full_name: str, file_path: str, limit: int = 5) -> list[dict[str, Any]]: ...
    @abstractmethod
    async def create_pull_request(
        self, repo_full_name: str, head_branch: str, base_branch: str,
        title: str, body_markdown: str, local_repo_dir: str
    ) -> dict[str, Any]: ...
```

### 3.2 Production Mode: AWS & GitHub Onboarding

1. **AWS Zero-Key Authentication (`sts:AssumeRole`):**
   * Generate a unique cryptographic `external_id` (32-byte URL-safe random token) per organization.
   * Provide a 1-click **Launch CloudFormation Stack** button (`infra/customer-iam-template.yaml`) and copy-paste Terraform module (`infra/customer-iam-module.tf`).
   * Allowed IAM Actions (strictly read-only):
     * `ec2:DescribeVolumes`, `ec2:DescribeInstances`, `ec2:DescribeNatGateways`, `ec2:DescribeAddresses`, `ec2:DescribeSnapshots`, `ec2:DescribeImages`, `ec2:DescribeSecurityGroups`, `ec2:DescribeRouteTables`, `ec2:DescribeNetworkInterfaces`, `ec2:DescribeSubnets`, `ec2:DescribeVpcs`
     * `autoscaling:DescribeAutoScalingGroups`, `elasticloadbalancing:DescribeTargetGroups`, `elasticloadbalancing:DescribeTargetHealth`, `route53:ListHostedZones`, `route53:ListResourceRecordSets`
     * `rds:DescribeDBInstances`, `rds:DescribeDBClusters`
     * `cloudwatch:GetMetricData`, `cloudwatch:DescribeAlarms`
     * `cloudtrail:LookupEvents`
     * `ce:GetCostAndUsage`, `pricing:GetProducts`
     * Optional conditional read-only statement: `s3:GetObject`, `s3:ListBucket` scoped strictly to `arn:aws:s3:::${TfStateBucket}` and `arn:aws:s3:::${TfStateBucket}/*.tfstate`.
   * Explicit `Deny` statement on all mutating actions (`ec2:Terminate*`, `ec2:Delete*`, `rds:Delete*`, `s3:Put*`, `s3:Delete*`).
   * Credentials obtained via `sts.assume_role` live only in memory for 15–60 minutes per worker task.
2. **GitHub App Integration:**
   * Official GitHub App installed on customer organization with repository-level selection.
   * Permissions: `Contents: Read & Write`, `Pull Requests: Read & Write`, `Metadata: Read-only`.
   * Webhooks subscribed: `pull_request` (opened, closed, merged, reopened).

### 3.3 Interactive Demo / Sandbox Mode (Built-in Sales Engine)

* Accessible via 1-click **"Launch Live Demo Workspace"** button on login/landing page (auto-authenticates into an isolated demo organization `Acme Cloud Corp (Demo)`).
* **Seeded Dataset (`demo-data/seed_generator.py`):**
  * 42 realistic AWS resources spread across `us-east-1` and `ap-south-1` (`prod`, `staging`, `dev`) totaling ~$58,000/month cloud spend and ~$18,400/month detectable waste.
  * Generates realistic hourly time-series arrays (2,160 data points = 90 days) with genuine patterns:
    * 6 Unattached EBS volumes (orphan volumes left after K8s node replacement).
    * 10 legacy `gp2` EBS volumes eligible for zero-downtime `gp3` upgrade.
    * 8 EC2 instances including: 2 completely `DEAD` staging workers (with realistic PELT changepoint drop 45 days ago), 3 `OVERPROVISIONED` prod API servers (`m5.2xlarge` peaking at 14% CPU), 1 `BURSTY_CRON` payroll batch server (spiking to 88% on the 1st of every month—proving the STL detector catches monthly seasonality and does NOT blindly downsize it!), 1 cold-standby DR node tagged/commented `"Diwali/Black-Friday cold failover"` (proving the LLM Intent Guardrail catches it and blocks Auto-PR!), and 1 `HEALTHY` node.
    * 4 RDS instances (1 idle staging DB with 0 connections for 34 days, 2 over-provisioned prod replicas, 1 healthy primary).
    * 3 NAT Gateways (2 completely idle in abandoned VPCs).
    * 11 Elastic IPs & stale snapshots (including 2 ClickOps-created resources absent from Terraform to demonstrate the Verified Ops Runbook fallback).
* **Sample Terraform Repository (`demo-data/sample-infra-repo/`):**
  * Real, syntactically valid `.tf` files (`envs/prod/compute.tf`, `envs/prod/database.tf`, `envs/staging/workers.tf`, `modules/ebs_storage/main.tf`, plus a realistic `terraform.tfstate`) with realistic inline developer comments.
  * Clicking **"Open Remediation PR"** in Demo Mode actually runs the Go `hcl-patcher`, runs `terraform fmt` & `terraform validate`, generates the exact unified diff + rollback script, and displays a realistic simulated GitHub PR view (with a "Simulate Merge & Verify Savings" button to demo the Savings Ledger).

---

## 4. Multi-Resource Waste Detectors (V1 Production Scope)

Implement six deterministic detectors in `apps/worker/worker/detectors/`. Every detector outputs standardized `CandidateFinding` records.

| # | Detector | Deterministic Detection Rules (30–90 Day Window) | Automated Action |
| :--- | :--- | :--- | :--- |
| 1 | **Unattached EBS Volumes** (`ebs.py`) | `state == "available"` for `$\ge 14$` consecutive days AND 0 `AttachVolume` events in CloudTrail over the last 30 days. Exclude volumes with tag `kubernetes.io/created-for/pvc/name` active in last 14 days. | Generate pre-deletion EBS Snapshot command (or S3/Glacier archive note) + PR removing `aws_ebs_volume` resource block. |
| 2 | **Legacy `gp2` to `gp3` EBS** (`ebs.py`) | `volume_type == "gp2"` (attached or detached). Guaranteed ~20% unit cost drop with zero downtime on AWS. Compute required `gp3` IOPS `$\max(3000, \min(16000, 3 \times \text{SizeGiB}))$` and throughput `$\max(125, \text{baseline\_gp2\_mbps})$`. | PR updating `type = "gp3"` (and setting explicit `iops`/`throughput` only if original `gp2` exceeded `gp3` baseline `3000 IOPS / 125 MB/s`). |
| 3 | **Zombie & Over-Provisioned EC2 / ASGs** (`ec2.py`) | **Zombie (`DEAD`):** `$P_{99.9}(\text{CPU}) < 5\%$`, `$P_{99.9}(\text{NetworkIn+Out}) < 5\text{ MB/day}$`, 0 healthy/active ALB Target Group hits for `$\ge 30$` days.<br>**Over-Provisioned:** STL + Optimizer proves smaller instance satisfies peak headroom for `$\ge 30$` days with `$\ge 20\%$` monthly cost reduction. | **Zombie:** PR to remove instance or scale ASG `desired_capacity = 0`.<br>**Over-Provisioned:** PR updating `instance_type` (e.g., `m5.2xlarge` to `m6i.large`). |
| 4 | **Idle & Over-Provisioned RDS / Aurora** (`rds.py`) | **Idle:** `DatabaseConnections == 0` for `$\ge 21$` consecutive days.<br>**Over-Provisioned:** `$P_{99.9}(\text{CPU}) < 15\%$` AND `$P_{99.9}(\text{FreeableMemory}) > 65\%$` over 30–90 days. | **HARD SAFETY RULE:** Never auto-generate a `destroy` PR for a database. Recommend downsizing `instance_class` or taking a final manual snapshot + stop runbook. |
| 5 | **Idle NAT Gateways** (`nat.py`) | `BytesOutToDestination == 0`, `BytesInFromSource == 0`, and `ActiveConnectionCount == 0` for `$\ge 14$` consecutive days (~$32.85/month fixed hourly waste + EIP cost). | PR removing `aws_nat_gateway` and pruning dependent route entries in `aws_route` / `aws_route_table`. |
| 6 | **Unassociated EIPs & Stale Snapshots** (`eip_snapshots.py`) | **EIPs:** `AssociationId is None` for `$\ge 7$` days (~$3.60/month each).<br>**Snapshots:** Age `$> 180$` days AND parent `VolumeId` no longer exists AND not referenced by any active AMI (`ec2:DescribeImages`). | PR removing `aws_eip` or generating verified batch CLI cleanup + rollback runbook for snapshots. |

---

## 5. ML & Statistical Rightsizing Engine (`apps/worker/worker/ml/`)

Naive 7-day averages cause production outages on weekly/monthly jobs. Implement a 3-stage deterministic statistical pipeline:

### 5.1 Seasonality & Periodicity Detection (`stl_analyzer.py`)
* Fetch hourly CloudWatch time series over a **minimum 30-day (preferred 90-day) window** (`CPUUtilization`, `mem_used_percent` when CloudWatch Agent exists, `NetworkIn`, `NetworkOut`, `DiskReadOps`, `DiskWriteOps`, `DatabaseConnections`).
* Apply **STL Decomposition** (`statsmodels.tsa.seasonal.STL`) with daily (`period=24`) and weekly (`period=168`) components, plus **Fast Fourier Transform (FFT)** power spectral density checks to detect monthly cycles (`period ~ 720` hours, e.g., end-of-month billing or payroll).
* Compute empirical percentiles: `$P_{50}$`, `$P_{95}$`, `$P_{99}$`, `$P_{99.9}$`, and `$\max$`.
* Flag `has_periodic_spikes = True` if `$\frac{P_{99.9}}{P_{50}} > 4.0$` and `$P_{99.9} > 50\%$`.

### 5.2 Changepoint Detection & Workload Classification (`changepoint.py`)
* Run **PELT (Pruned Exact Linear Time)** changepoint detection via `ruptures.Pelt(model="rbf").fit(series)` to detect structural drop-offs (e.g., traffic migrated away after a release and the old service became a zombie).
* Classify every compute/DB resource into one of four deterministic states:
  1. `DEAD`: Flatlined near zero for `$\ge 30$` days (or post-changepoint plateau near zero for `$\ge 21$` days).
  2. `BURSTY_CRON`: Low median (`$P_{50} < 10\%$`) but high periodic spikes (`$P_{99.9} > 55\%$`). **Action:** Do NOT blindly downsize EC2; emit advisory insight recommending AWS Lambda / Fargate Spot / Scheduled Auto-Scaling.
  3. `OVERPROVISIONED`: Steady low ceiling (`$P_{99.9} < 45\%$` CPU and memory headroom available) with cost-effective smaller instance available.
  4. `HEALTHY`: Properly utilized; no action emitted.

### 5.3 Constrained Instance Rightsizing Optimizer (`pricing_optimizer.py`)
* Sync and cache regional On-Demand pricing daily in Postgres (`aws_pricing_cache`) from the AWS Price List API.
* Given candidate instance family catalog `$\mathcal{I}$` in the same AWS region, solve:

$$\min_{i \in \mathcal{I}} \text{HourlyCost}(i)$$

subject to:

$$\text{vCPU}(i) \ge \frac{P_{99.9}^{\text{cpu}} \cdot \text{vCPU}_{\text{curr}}}{0.70}$$

$$\text{RAM}(i) \ge \frac{P_{99.9}^{\text{mem}} \cdot \text{RAM}_{\text{curr}}}{0.75} \quad (\text{if memory metric available; else } \text{RAM}(i) \ge 0.5 \cdot \text{RAM}_{\text{curr}})$$

$$\text{NetGbps}(i) \ge 1.25 \cdot P_{99.9}^{\text{net}}$$

$$\text{Arch}(i) = \text{Arch}_{\text{curr}} \quad (\text{strict x86\_64 vs arm64 match})$$

* **Safety Constraints:**
  * Never switch CPU architecture (`x86_64` to `arm64`/Graviton) inside an automated downsizing PR—emit Graviton migration as a separate opt-in recommendation card.
  * Never downsize by more than 2 size steps in a single PR (e.g., `4xlarge` to `xlarge` max per cycle) to enforce gradual validation.
  * If memory metrics are missing (no CloudWatch Agent installed), explicitly note `"Memory metric unavailable — constrained conservatively to <= 50% RAM reduction"` and apply a `-0.10` penalty to `safety_score`.

---

## 6. 3-Tier Cloud-to-Code (IaC) Mapping Engine & Go `hcl-patcher`

### 6.1 Waterfall IaC Resolution (`apps/worker/worker/iac/`)

1. **Tier 1 — Terraform State Graph (`state_mapper.py`, 100% Deterministic Accuracy):**
   * If the customer configured a read-only S3 Terraform state bucket (`tf_state_bucket`), parse `.tfstate` JSON files (version 4).
   * Index `resources[].instances[].attributes.id` and `attributes.arn` directly to the exact Terraform resource address (e.g., `module.checkout_api.aws_instance.worker[0]`) and extract `dependencies[]`.
   * Match that address to the exact file and line range in the cloned GitHub repo.
2. **Tier 2 — Static AST & Tag Indexing (`ast_indexer.py`):**
   * Ephemerally clone connected GitHub repos into isolated `/tmp/finops-sandbox/<job_id>/`.
   * Parse all `.tf` and `.tfvars` files via `tree-sitter-hcl` / `python-hcl2`.
   * Resolve local/variable interpolations and match AWS tags (`Name`, `Service`, `Environment`, `yor_trace`, `ManagedBy`) plus resource attributes (`ami`, `availability_zone`, `subnet_id`, `db_name`) to HCL resource blocks.
3. **Tier 3 — Bounded Claude Contextual Resolution & ClickOps Fallback (`llm_resolver.py`, `clickops_runbook.py`):**
   * **Dynamic HCL Modules:** When a resource originates inside `for_each`, `count`, or nested variable maps, pass ONLY the candidate `.tf`/`.tfvars` snippets (never secrets) and resource metadata to Claude with strict Pydantic structured output:
     ```json
     {
       "matched": true,
       "confidence": 0.94,
       "file_path": "envs/prod/terraform.tfvars",
       "hcl_block_type": "attribute",
       "target_address": "worker_nodes.analytics.instance_type",
       "patch_operation": "update_attribute",
       "new_value": "m6i.large",
       "reasoning": "Matched via Name tag 'prod-analytics-worker' to map key 'analytics' in local.worker_nodes."
     }
     ```
   * **ClickOps Fallback:** If Tiers 1–3 confirm the resource was created manually in AWS Console (not managed by Terraform), set `iac_mapping.mode = "clickops"` and generate a **Verified Ops Runbook** containing:
     1. Pre-flight verification AWS CLI commands.
     2. Mandatory backup/snapshot CLI command.
     3. Exact modification/teardown AWS CLI command.
     4. Exact 1-click rollback CLI script referencing the snapshot/previous config.

### 6.2 Comment-Preserving Go `hcl-patcher` CLI (`packages/hcl-patcher/`)

Compile as a standalone binary invoked by the Python worker via `subprocess.run` (no shell injection; JSON stdin/stdout contract).

* **Supported Operations:**
  1. `update_attribute`: Modifies an attribute value inside a specific `resource "<type>" "<name>"` block or `.tfvars` map key using `hclwrite.Body.SetAttributeValue` / `SetAttributeRaw`. Preserves all comments and formatting.
  2. `add_attribute`: Adds missing attributes (e.g., `iops` or `throughput` during `gp2` to `gp3` migration).
  3. `remove_block`: Cleanly removes a targeted `resource` block (e.g., unattached `aws_ebs_volume`, idle `aws_nat_gateway`) and outputs any orphaned references detected in sibling `.tf` files.
* **CLI Contract:**
  ```bash
  ./hcl-patcher --file /tmp/repo/envs/prod/compute.tf \
                --op update_attribute \
                --resource-type aws_instance \
                --resource-name api_worker \
                --attr instance_type \
                --value '"m6i.large"' \
                --dry-run=false
  ```
* **Output (JSON to stdout):**
  ```json
  {
    "success": true,
    "file_path": "envs/prod/compute.tf",
    "unified_diff": "--- a/envs/prod/compute.tf\n+++ b/envs/prod/compute.tf\n...",
    "lines_changed": 1
  }
  ```

---

## 7. Static + Runtime Blast-Radius & Safety Gate (`apps/worker/worker/safety/`)

Every finding MUST pass through the Safety Gate before PR creation is permitted.

### 7.1 Deterministic Dependency Checks (`blast_radius.py`)
1. **Runtime Graph Checks:**
   * CloudTrail (90 days): Count mutating or invoking API events touching this resource ARN.
   * ALB/NLB Target Groups: Check if instance is registered in any target group with `HealthCheck` active or non-zero request counts.
   * Route53: Check if any DNS A/CNAME/ALIAS record points to the resource's IP or endpoint.
   * Security Groups & ENIs: Map attached ENIs and inbound SG references.
   * CloudWatch Alarms & ASGs: Detect attached alarms or autoscaling lifecycle hooks.
2. **Static IaC Graph Checks:**
   * Traverse `.tfstate` `dependencies[]` and HCL AST references (`aws_instance.foo.id`, `.private_ip`, `.arn`, `output` blocks) to count `downstream_iac_dependents`.

### 7.2 LLM Human-Intent Guardrail (`intent_guardrail.py`)
* Fetch the resource's AWS tags, the last 5 Git commits (`git log -n 5 -p`) touching the mapped `.tf` file, and inline comments within 15 lines above/inside the HCL block.
* First run a deterministic regex scan for sensitive keywords: `dr`, `disaster`, `standby`, `failover`, `compliance`, `audit`, `pci`, `hipaa`, `sox`, `black-friday`, `diwali`, `bfcm`, `do-not-delete`, `finops-ignore`.
* Then invoke Claude (structured JSON output) to verify whether developer comments or commit messages imply intentional low utilization (e.g., *"keeping warm for Q4 peak sale"*).
* Output schema:
  ```json
  {
    "intent_risk_detected": true,
    "risk_level": "HIGH",
    "flags": ["comment:cold-standby-for-peak-sale"],
    "explanation": "Line 38 comment states this node is reserved for Diwali peak traffic."
  }
  ```

### 7.3 Deterministic Safety Score Formula & Circuit Breaker

Compute `safety_score` `$S \in [0.000, 1.000]$` starting from `$1.000$` with deterministic deductions:

$$S = \text{clip}\left(1.0 - \sum w_k \cdot d_k,\; 0.0,\; 1.0\right)$$

* `downstream_iac_dependents > 0` (for teardown actions): `$-0.40$` (immediate block)
* Active ALB target or Route53 record pointing to resource (for teardown): `$-0.50$` (immediate block)
* `env == prod` (tag or path): `$-0.08$` (forces human review, never blind auto-merge)
* Missing memory telemetry on EC2/RDS rightsizing: `$-0.10$`
* Telemetry observation window `$< 30$` days: `$-0.20$`
* Tier-3 LLM IaC mapping (instead of Tier-1 `.tfstate`): `$-0.05$`
* LLM Intent Guardrail `risk_level == "MEDIUM"`: `$-0.20$`; `risk_level == "HIGH"`: `$-0.60$` (hard block)
* Action is reversible in-place (`gp2` to `gp3` or resize) vs. destructive teardown: teardown starts with `$-0.05$` baseline caution.

**Hard Circuit Breakers:**
* If tag `finops-ignore=true` exists: skip resource entirely (`status = "ignored_by_policy"`).
* If `$S < 0.85$`: Auto-PR is **hard-blocked** (`status = "blocked_safety"`). A human engineer must inspect the Blast-Radius Graph and explicitly click **"Override & Generate Draft PR"** (logged in `audit_logs`).
* Stateful DBs (RDS/Aurora) can NEVER receive an automated `destroy` PR regardless of score.

### 7.4 React Flow Blast-Radius Payload Schema (`waste_findings.blast_radius_graph`)

```json
{
  "nodes": [
    { "id": "res-target", "type": "targetResource", "data": { "label": "i-0f8a92b1 (m5.2xlarge)", "resourceType": "ec2_instance", "env": "prod", "status": "overprovisioned" } },
    { "id": "alb-1", "type": "dependency", "data": { "label": "prod-api-alb", "resourceType": "alb", "trafficActive": true } },
    { "id": "sg-1", "type": "dependency", "data": { "label": "sg-08ab23f (api-sg)", "resourceType": "security_group" } },
    { "id": "tf-1", "type": "iacFile", "data": { "label": "envs/prod/compute.tf:42", "tier": 1 } }
  ],
  "edges": [
    { "id": "e1", "source": "alb-1", "target": "res-target", "label": "forwards HTTP (0 req/30d)", "risk": "safe" },
    { "id": "e2", "source": "tf-1", "target": "res-target", "label": "manages via TF state", "risk": "info" }
  ]
}
```

---

## 8. Autonomous PR, Sandboxed Validation & Rollback Engine (`apps/worker/worker/remediation/`)

When a user triggers **"Open Remediation PR"** (or an org policy allows Auto-PR for `gp2` to `gp3` with `$S \ge 0.92$`):

1. **Ephemeral Workspace:** Clone the target repository into `/tmp/finops-sandbox/<uuid>` (mounted on `tmpfs` in production).
2. **Branch Creation:** `git checkout -b finops/remediate-<resource_id>-<YYYYMMDD>`.
3. **Surgical HCL Patch:** Invoke Go `hcl-patcher` binary on the mapped `.tf` / `.tfvars` file.
4. **Air-Gapped Sandboxed Validation (`tf_validator.py`):**
   * Mount ONLY the cloned repo directory read-only/ephemerally into the `tf-validator` Docker container (`--network none`, zero AWS credentials, CPU/memory limits).
   * Run:
     1. `terraform fmt -check -diff`
     2. `terraform init -backend=false` (with cached provider schemas or offline validation mode)
     3. `terraform validate`
     4. `tflint`
   * If validation fails, abort PR creation, capture stderr, and surface structured diagnostics in the UI.
5. **Automated Rollback Script Generator (`rollback_gen.py`):**
   * Generates a deterministic, executable `rollback_<resource_id>.sh` script tailored to the exact action:
     * **For EC2/RDS Resize:** `git revert <commit_sha>` + immediate AWS CLI emergency resize command back to `original_instance_type` if Terraform CI is slow.
     * **For EBS Deletion:** Exact `aws ec2 create-volume --snapshot-id <snap_id> --availability-zone <az> --volume-type <orig_type>` + `git revert` instructions.
     * **For `gp2` to `gp3`:** `aws ec2 modify-volume --volume-id <vol_id> --volume-type gp2` + `git revert`.
6. **Rich GitHub PR Body Template (`pr_builder.py`):**
   Every PR MUST include:
   * Executive Savings Summary (Current Monthly USD, Projected Monthly USD, Net Monthly & Annual Savings USD).
   * 30/90-Day Telemetry Proof Table (Avg, `$P_{95}$`, `$P_{99}$`, `$P_{99.9}$`, Max CPU/Mem/Net/Connections, Workload Classification).
   * Safety & Blast-Radius Verification Checklist (`safety_score`, 0 breaking downstream TF refs, CloudTrail lookback status, Intent Guardrail pass).
   * Validation Status (`terraform fmt`, `terraform validate`, `tflint` badges).
   * Collapsible `<details>` section containing the full executable Rollback Script.
7. **Zero-Retention Cleanup:** Immediately execute `shutil.rmtree(workspace_dir)` inside a `finally:` block right after pushing the branch.

---

## 9. Verified Savings Ledger & Cost Reconciliation (`apps/worker/worker/ledger/`)

To power outcome-based pricing and prove ROI to CFOs/CTOs:
1. GitHub Webhook receives `pull_request` event (`action == "closed"` and `merged == true`) -> updates `remediation_prs.pr_state = "merged"` and `merged_at = NOW()`.
2. Celery Beat schedules two automated verification jobs per merged PR:
   * **T+7 Days Check:** Queries AWS Cost Explorer (`ce:GetCostAndUsage`) for the 7 days prior to merge vs. 7 days post-merge for that resource ID / usage type / tag.
   * **T+30 Days Final Verification:** Computes realized 30-day delta vs. predicted savings.
3. Writes immutable audit records to `savings_ledger` (storing the raw Cost Explorer proof JSON).
4. Dashboard displays three distinct, auditable metrics:
   * **Identified Monthly Waste** (all open findings)
   * **Pending PR Savings** (open remediation PRs awaiting engineer merge)
   * **Realized Verified Savings** (merged PRs confirmed by AWS Cost Explorer billing data)

---

## 10. Complete PostgreSQL Schema (`apps/api/app/db/`)

Use SQLAlchemy 2.0 + Alembic. Enable PostgreSQL Row-Level Security (RLS) scoped on `org_id` on all tenant tables.

```sql
-- 1. Organizations (Multi-Tenant Core)
CREATE TABLE organizations (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL,
    slug TEXT UNIQUE NOT NULL,
    is_demo_mode BOOLEAN DEFAULT FALSE,
    billing_plan TEXT NOT NULL DEFAULT 'starter', -- starter | growth | savings_share
    savings_share_pct NUMERIC(5, 2) DEFAULT 20.00,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Users & RBAC
CREATE TABLE users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT, -- nullable if OAuth/Clerk
    full_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'engineer', -- admin | engineer | viewer
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 3. Encrypted AWS STS AssumeRole Connections (Zero Static Keys)
CREATE TABLE cloud_accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'aws', -- aws | demo_aws
    display_name TEXT NOT NULL,
    account_id TEXT NOT NULL,
    role_arn TEXT NOT NULL,
    external_id TEXT NOT NULL, -- cryptographically random per org
    regions TEXT[] NOT NULL DEFAULT ARRAY['us-east-1'],
    tf_state_bucket TEXT,      -- optional read-only S3 bucket for Tier-1 mapping
    tf_state_prefix TEXT DEFAULT '',
    last_scanned_at TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'connected', -- connected | error | scanning
    last_error TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 4. GitHub App Connections
CREATE TABLE git_connections (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    provider TEXT NOT NULL DEFAULT 'github', -- github | demo_git
    installation_id BIGINT NOT NULL,
    repo_full_name TEXT NOT NULL, -- e.g. acme-corp/infrastructure
    default_branch TEXT NOT NULL DEFAULT 'main',
    iac_tool TEXT NOT NULL DEFAULT 'terraform',
    root_dir TEXT DEFAULT '.',
    created_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(org_id, repo_full_name)
);

-- 5. Organization Guardrails & Policy Rules
CREATE TABLE org_policies (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID UNIQUE NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    min_monthly_savings_usd NUMERIC(10, 2) DEFAULT 25.00,
    min_safety_score_auto_pr NUMERIC(4, 3) DEFAULT 0.920,
    min_safety_score_manual_pr NUMERIC(4, 3) DEFAULT 0.850,
    auto_pr_enabled_types TEXT[] DEFAULT ARRAY['gp2_to_gp3'],
    protected_tags JSONB DEFAULT '{"finops-ignore": "true"}'::jsonb,
    prod_requires_manual_approval BOOLEAN DEFAULT TRUE,
    slack_webhook_url_encrypted TEXT,
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 6. Discovered Cloud Resources & Telemetry Summaries
CREATE TABLE cloud_resources (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    cloud_account_id UUID NOT NULL REFERENCES cloud_accounts(id) ON DELETE CASCADE,
    resource_arn TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    resource_type TEXT NOT NULL, -- ebs_volume | ec2_instance | rds_instance | nat_gateway | eip | ebs_snapshot
    region TEXT NOT NULL,
    environment TEXT DEFAULT 'unknown', -- prod | staging | dev | unknown
    tags JSONB DEFAULT '{}'::jsonb,
    specs JSONB NOT NULL,               -- instance_type, vcpu, ram_gb, arch, volume_size, volume_type, state
    monthly_cost_usd NUMERIC(12, 2) NOT NULL DEFAULT 0.00,
    metrics_summary JSONB,              -- {window_days, p50_cpu, p95_cpu, p99_cpu, p999_cpu, max_net_mb, days_idle, timeseries_preview}
    last_seen_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(cloud_account_id, resource_arn)
);

-- 7. Waste Findings, ML Recommendations & Blast-Radius Analysis
CREATE TABLE waste_findings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    resource_id UUID NOT NULL REFERENCES cloud_resources(id) ON DELETE CASCADE,
    finding_type TEXT NOT NULL,          -- unattached_ebs | gp2_to_gp3 | zombie_ec2 | rightsize_ec2 | idle_rds | rightsize_rds | idle_nat | unassociated_eip | stale_snapshot
    workload_class TEXT NOT NULL,        -- DEAD | OVERPROVISIONED | BURSTY_CRON | STATIC_WASTE
    current_monthly_usd NUMERIC(12, 2) NOT NULL,
    projected_monthly_usd NUMERIC(12, 2) NOT NULL,
    monthly_savings_usd NUMERIC(12, 2) NOT NULL,
    recommended_action JSONB NOT NULL,   -- {action: "resize", current: "m5.2xlarge", target: "m6i.large", rationale: "..."}
    safety_score NUMERIC(4, 3) NOT NULL, -- 0.000 to 1.000
    safety_breakdown JSONB NOT NULL,     -- [{check: "downstream_tf_refs", impact: 0.0, detail: "0 refs"}]
    blast_radius_graph JSONB NOT NULL,   -- {nodes: [...], edges: [...]} for React Flow
    intent_flags TEXT[] DEFAULT '{}',
    intent_explanation TEXT,
    iac_mapping JSONB,                   -- {mode: "terraform"|"clickops", tier: 1|2|3, repo, file_path, line_start, tf_address, runbook_sh}
    status TEXT NOT NULL DEFAULT 'open', -- open | pr_created | merged | dismissed | blocked_safety | ignored_by_policy
    dismissed_reason TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW()
);

-- 8. Remediation Pull Requests & Validation Artifacts
CREATE TABLE remediation_prs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    finding_id UUID NOT NULL REFERENCES waste_findings(id) ON DELETE CASCADE,
    repo_full_name TEXT NOT NULL,
    pr_number INT,
    pr_url TEXT,
    branch_name TEXT NOT NULL,
    hcl_diff TEXT NOT NULL,
    rollback_script TEXT NOT NULL,
    validation_passed BOOLEAN DEFAULT FALSE,
    validation_logs TEXT,
    pr_state TEXT NOT NULL DEFAULT 'open', -- open | merged | closed | simulated_open | simulated_merged
    merged_at TIMESTAMPTZ,
    created_by UUID REFERENCES users(id),
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 9. Immutable Verified Savings Ledger
CREATE TABLE savings_ledger (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    pr_id UUID NOT NULL REFERENCES remediation_prs(id) ON DELETE CASCADE,
    verification_window TEXT NOT NULL, -- T+7d | T+30d | T+90d
    predicted_monthly_usd NUMERIC(12, 2) NOT NULL,
    verified_monthly_usd NUMERIC(12, 2) NOT NULL,
    variance_pct NUMERIC(6, 2),
    cost_explorer_proof JSONB NOT NULL,
    verified_at TIMESTAMPTZ DEFAULT NOW()
);

-- 10. AWS Pricing Cache (Synced Daily)
CREATE TABLE aws_pricing_cache (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    service_code TEXT NOT NULL, -- AmazonEC2 | AmazonRDS | AmazonEBS
    region TEXT NOT NULL,
    sku_key TEXT NOT NULL,      -- e.g. m6i.large:Linux:Shared:OnDemand
    specs JSONB NOT NULL,       -- {vcpu: 2, ram_gb: 8, arch: "x86_64", net_gbps: 12.5}
    hourly_usd NUMERIC(12, 6) NOT NULL,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    UNIQUE(service_code, region, sku_key)
);

-- 11. Immutable Enterprise Audit Logs
CREATE TABLE audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id UUID NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    actor_user_id UUID REFERENCES users(id),
    actor_type TEXT NOT NULL, -- user | system_worker | webhook
    action TEXT NOT NULL,     -- aws_sts_assume | scan_started | pr_created | safety_override | policy_updated
    target_id TEXT,
    metadata JSONB DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- Performance Indexes
CREATE INDEX idx_resources_org_type ON cloud_resources(org_id, resource_type);
CREATE INDEX idx_findings_org_status_savings ON waste_findings(org_id, status, monthly_savings_usd DESC);
CREATE INDEX idx_prs_org_state ON remediation_prs(org_id, pr_state);
CREATE INDEX idx_ledger_org_verified ON savings_ledger(org_id, verified_at DESC);
CREATE INDEX idx_audit_org_time ON audit_logs(org_id, created_at DESC);
```

---

## 11. REST API & Webhook Contracts (`apps/api`)

Prefix all routes with `/api/v1`. Require authenticated JWT + `org_id` tenant scoping (except public demo-launch and verified webhooks).

* **Auth & Demo Mode:**
  * `POST /auth/register`, `POST /auth/login`, `GET /auth/me`
  * `POST /auth/demo-session` — Instantly provisions or attaches a clean session to the seeded Interactive Demo Workspace (with optional `POST /demo/reset` to restore pristine state).
* **Onboarding & Connections:**
  * `GET /onboarding/aws-template` — Returns personalized CloudFormation YAML & Terraform HCL pre-filled with the org's cryptographic `external_id`.
  * `POST /cloud-accounts` — Verifies `sts:AssumeRole` live and saves connection.
  * `GET /cloud-accounts`, `DELETE /cloud-accounts/{id}`
  * `POST /git-connections/github/callback` — Completes GitHub App installation and lists selectable repos.
* **Scans & Discovery:**
  * `POST /scans/trigger` — Enqueues full async discovery -> ML -> IaC mapping -> Blast-Radius pipeline; returns `job_id`.
  * `GET /scans/{job_id}/status` — Live step-by-step progress (`scanning_aws` -> `running_ml` -> `mapping_iac` -> `calculating_blast_radius` -> `completed`).
* **Findings & Analysis:**
  * `GET /findings` — Filter by `status`, `finding_type`, `environment`, `min_savings`, `min_safety_score`; sorted by `monthly_savings_usd DESC`.
  * `GET /findings/{id}` — Full finding detail including 90-day hourly telemetry series, STL/PELT insights, `blast_radius_graph`, `safety_breakdown`, `iac_mapping`, and live preview of the HCL diff (computed on demand via Go `hcl-patcher --dry-run`).
  * `POST /findings/{id}/dismiss` — Marks dismissed with reason (feeds future suppression).
* **Remediation PRs & Rollbacks:**
  * `POST /findings/{id}/remediate` — Triggers ephemeral clone -> Go patch -> Docker `terraform validate` -> Rollback script -> GitHub PR creation. Accepts `override_safety: bool` (requires `admin` role if `$S < 0.85$`, logged in `audit_logs`).
  * `GET /prs`, `GET /prs/{id}` — Lists PRs, diffs, validation logs, and downloadable rollback `.sh` scripts.
  * `POST /prs/{id}/simulate-merge` *(Demo Mode only)* — Simulates merging the PR and immediately runs a mock `$T+30$` Cost Explorer verification into `savings_ledger`.
* **Verified Savings Ledger & Guardrails:**
  * `GET /ledger/summary` — Returns Identified, Pending PR, and Realized Verified Savings (monthly + annualized) plus time-series trend.
  * `GET /ledger/entries` — Paginated auditable ledger entries with Cost Explorer proof payloads.
  * `GET /policies`, `PUT /policies` — Read/update safety thresholds, protected tags, auto-PR types, and Slack webhooks.
* **Webhooks:**
  * `POST /webhooks/github` — HMAC-SHA256 signature verification; processes `pull_request` merge/close events and triggers savings verification scheduling.

---

## 12. Frontend UX & Screen Specifications (`apps/web`)

Design Aesthetic: Clean, high-density developer-first dark/light dashboard (Linear / Datadog / Vercel inspired)—fast, data-dense, zero fluff, keyboard-friendly.

1. **Persistent Demo Mode Banner (when `org.is_demo_mode == true`):**
   * Top bar clearly states: *"Interactive Sandbox Mode — Running live ML, Go HCL Patching & Blast-Radius Engine on Acme Cloud Corp (90-day dataset)"* with two buttons: **"Connect Your Real AWS Account"** and **"Reset Demo Data"**.
2. **Executive Overview (`/dashboard`):**
   * Top KPI Strip: **Monthly Cloud Spend**, **Identified Waste/mo**, **Pending PR Savings/mo**, **Verified Realized Savings (Annualized)**.
   * Savings Breakdown Bar Chart by Category (`EBS`, `EC2`, `RDS`, `NAT`, `EIP`) and Environment (`prod`, `staging`, `dev`).
   * "Highest-Confidence Quick Wins" action table with 1-click **"Inspect & Open PR"**.
3. **Waste Findings Explorer (`/findings`):**
   * Filterable, sortable table showing Resource ID/Name, Type, Env Badge, Workload Class (`DEAD`, `OVERPROVISIONED`, `BURSTY_CRON`), Monthly Savings ($), Safety Score pill (Green `$\ge 0.85$`, Amber `0.60–0.84`, Red `$< 0.60$`), IaC Mapping Badge (`TF State Tier 1`, `AST Tier 2`, `ClickOps Runbook`), and Status.
4. **Finding Deep-Dive Workbench (`/findings/[id]` — The Flagship Screen):**
   * **Tab 1 — Telemetry & ML Proof:** Recharts 90-day chart plotting CPU/Memory/Network with horizontal lines for `$P_{99.9}$`, new target capacity ceiling, and highlighted PELT changepoint drop or STL periodic spike markers.
   * **Tab 2 — Interactive Blast-Radius Graph:** React Flow canvas rendering the target resource, upstream ALBs/Route53/SGs, downstream Terraform references, and safety deduction breakdown panel + LLM Intent Guardrail explanation.
   * **Tab 3 — IaC Patch & Validation Preview:** Side-by-side GitHub-style HCL Diff Viewer (output directly from Go `hcl-patcher`), target repo/file/line link, `terraform fmt/validate` status, and downloadable `rollback_<id>.sh` tab (or ClickOps Verified Runbook if unmanaged).
   * Primary CTA: **"Open Verified GitHub PR"** (disabled with explicit explanation if `$S < 0.85$`, with RBAC-gated Override modal).
5. **Remediation PRs (`/prs`):** Live status tracker (`Open`, `Merged`, `Closed`), links to GitHub PRs, validation badges, and 1-click rollback script download.
6. **Verified Savings Ledger (`/ledger`):** CFO-ready ROI report comparing predicted vs. verified AWS Cost Explorer spend drop, with CSV/JSON export.
7. **Onboarding Wizard (`/onboarding`):** 3-step guided flow: (1) Launch Read-Only AWS CloudFormation Stack & verify `RoleARN`, (2) Install GitHub App & pick Terraform repos, (3) Optional S3 `.tfstate` bucket + trigger first live scan.
8. **Guardrails & Settings (`/settings`):** Configure `min_monthly_savings_usd`, `protected_tags`, `auto_pr_enabled_types`, safety thresholds, Slack notifications, and view immutable `audit_logs`.

---

## 13. Enterprise Security, Privacy & Compliance Checklist

1. **Zero Static AWS Credentials:** Only `sts:AssumeRole` with org-specific `ExternalId` and short-lived session tokens.
2. **Encrypted Sensitive Fields:** Encrypt `slack_webhook_url_encrypted` and GitHub private keys using envelope encryption (AES-256-GCM / AWS KMS).
3. **Zero Source Code Retention:** Customer Terraform repos are cloned into ephemeral per-job tmpfs directories and deleted immediately upon completion (`finally` block). Source code is never stored in Postgres or S3 (only minimal changed unified diffs attached to PRs).
4. **Air-Gapped Terraform Execution:** `terraform validate` and `tflint` run inside an unprivileged Docker container with `--network none`, read-only root filesystem, dropped Linux capabilities (`--cap-drop=ALL`), and strict CPU/RAM/timeout limits (30 seconds).
5. **LLM Data Minimization:** Never send AWS credentials, IP addresses, database rows, or `.tfstate` secret values to Claude. Scrub sensitive attributes (`password`, `secret`, `token`, `key`) before passing HCL blocks or commit logs to the LLM intent/resolver layer.

---

## 14. 6-Phase Incremental Implementation Plan & Verification Tests

Build strictly one phase at a time. Each phase MUST pass all listed verification tests before starting the next.

### Phase 1: Foundation, Monorepo, DB Schema, Auth & Dual-Mode Demo Sandbox
* **Deliverables:** Monorepo scaffolding, `docker-compose.yml`, PostgreSQL 16 + Alembic migrations (all 11 tables), FastAPI skeleton + JWT Auth + RBAC + 1-click Demo Session endpoint, `ICloudProvider`/`IVCSProvider` interfaces, deterministic `demo-data/seed_generator.py` (42 resources + 90-day hourly metrics), real `demo-data/sample-infra-repo/` Terraform codebase + `.tfstate`, and Next.js 15 app shell with Demo Banner and `/dashboard` + `/findings` shells.
* **Verification:** `docker compose up` starts cleanly; `pytest` passes DB migration, tenant isolation, and Demo Provider tests; clicking "Launch Live Demo" renders live seeded data from Postgres via FastAPI.

### Phase 2: Live AWS Scanner & Statistical ML Rightsizing Engine
* **Deliverables:** Real Boto3 `aws_live.py` provider (`sts:AssumeRole`, paginated EBS/EC2/RDS/NAT/EIP/Snapshot discovery, CloudWatch 30–90d metric fetcher, AWS Price List API sync); all 6 deterministic waste detectors (`detectors/`); `stl_analyzer.py` (STL + FFT), `changepoint.py` (PELT via `ruptures`), and `pricing_optimizer.py` (constrained optimizer).
* **Verification:** `pytest` suite using `moto` (AWS mock) + Demo 90-day dataset proves: (a) zombie EC2 detected as `DEAD`, (b) monthly payroll server detected as `BURSTY_CRON` and NOT blindly downsized, (c) `gp2` to `gp3` math matches exact AWS pricing, (d) RDS never emits a `destroy` action.

### Phase 3: 3-Tier Cloud-to-Code (IaC) Mapper & Go `hcl-patcher`
* **Deliverables:** Go CLI `packages/hcl-patcher` built with `hashicorp/hcl/v2/hclwrite` supporting `update_attribute`, `add_attribute`, and `remove_block` with full comment/whitespace preservation; Tier-1 `.tfstate` mapper; Tier-2 `tree-sitter-hcl` / `python-hcl2` AST + tag indexer; Tier-3 Claude structured-output resolver + ClickOps Verified Runbook generator.
* **Verification:** `go test ./...` passes comment-preservation & diff tests across nested blocks and `.tfvars`; Python integration tests map Demo resources across Tiers 1, 2, and 3 and verify ClickOps fallback for console-created resources.

### Phase 4: Blast-Radius Dependency Graph & Safety Gate
* **Deliverables:** `blast_radius.py` (CloudTrail, ALB, Route53, SG, and Terraform dependency traversal); `intent_guardrail.py` (regex + bounded Claude commit/comment analyzer); deterministic `safety_score` engine + hard circuit breaker (`$S < 0.85$`); `org_policies` enforcement; interactive React Flow Blast-Radius Graph & Recharts 90-day Telemetry views in `/findings/[id]`.
* **Verification:** Automated tests prove: (a) cold-standby DR node with Diwali comment is flagged `HIGH` risk and blocked (`$S < 0.85$`), (b) resource with active downstream TF reference is blocked from teardown, (c) `finops-ignore=true` tag skips resource globally, (d) React Flow graph renders cleanly in browser.

### Phase 5: End-to-End GitHub PR, Sandboxed Validation & Rollback Pipeline
* **Deliverables:** `github_live.py` (GitHub App JWT + installation token auth, ephemeral clone, branch push, PR creation); `infra/tf-validator.Dockerfile` (`terraform` + `tflint`); `tf_validator.py` (network-isolated Docker validation runner); `rollback_gen.py`; `pr_builder.py` (rich Markdown PR body); `POST /webhooks/github` (HMAC-verified merge tracking); Demo Mode simulated PR & diff preview UI.
* **Verification:** End-to-end test runs ephemeral clone -> Go `hcl-patcher` -> Docker `terraform fmt` & `terraform validate` -> rollback script generation -> zero-retention cleanup (`assert not os.path.exists(workspace_dir)`) -> PR record creation.

### Phase 6: Verified Savings Ledger, Onboarding Wizard & Production Polish
* **Deliverables:** `infra/customer-iam-template.yaml` and `customer-iam-module.tf`; 3-step `/onboarding` wizard with live `sts:AssumeRole` tester; `cost_verifier.py` (`$T+7$` and `$T+30$` AWS Cost Explorer reconciliation jobs + Demo "Simulate Merge & Verify"); `/ledger` CFO report with CSV export; `/settings` policy editor + Slack notifications + immutable `audit_logs` viewer.
* **Verification:** Full end-to-end walkthrough in Demo Mode (Scan -> Inspect ML & Blast-Radius -> Preview Go HCL Diff -> Open Simulated PR -> Simulate Merge -> Verify Savings Ledger delta) passes with zero console errors; full `pytest`, `go test`, and Next.js production `npm run build` pass.
