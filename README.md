<p align="center">
  <img src="docs/media/banner.svg" alt="SnipOps: snip cloud waste, ship the PR" width="100%">
</p>

<p align="center">
  <b>An autonomous agent that proves cloud waste, finds the exact Terraform line, and opens a pull request you can merge.</b>
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Next.js 15" src="https://img.shields.io/badge/Web-Next.js%2015-000000?logo=nextdotjs&logoColor=white">
  <img alt="Go" src="https://img.shields.io/badge/HCL%20patcher-Go-00ADD8?logo=go&logoColor=white">
  <img alt="Terraform" src="https://img.shields.io/badge/IaC-Terraform-7B42BC?logo=terraform&logoColor=white">
  <img alt="Read-only IAM" src="https://img.shields.io/badge/AWS%20access-read--only-E07A7F">
</p>

<p align="center">
  <img src="docs/media/demo.gif" alt="Walkthrough: scan, findings, evidence, pull request, verified savings" width="900">
</p>

---

## Why SnipOps

Most cost tools stop at a dashboard of suggestions. Someone still has to prove a resource is safe to
change, find it in Terraform, write the patch and check the bill afterwards. SnipOps does that loop and
leaves the last step, the merge, to you.

| Step | What happens |
|---|---|
| **1. Scan** | Reads inventory, 90 days of telemetry and billing through a read-only AWS role. |
| **2. Prove** | Seasonality and changepoint analysis separates dead, bursty, over-provisioned and healthy. |
| **3. Locate** | Maps each resource to code: Terraform state, then code index, then Claude, else a runbook. |
| **4. Gate** | Blast-radius graph, intent guardrail and a deterministic safety score. |
| **5. Ship** | Patches HCL with comments preserved, validates it, opens a PR with a rollback script. |
| **6. Verify** | Reconciles predicted savings against Cost Explorer after the merge. |

## Try it in two minutes

No AWS account, Docker or database needed. The demo is a simulated company, **Acme Cloud Corp**.

```bat
git clone https://github.com/ash41106/snipops.git
cd snipops
run.bat
```

Needs Python 3.12 and Node.js 20+; Go is needed to build the HCL patcher. Open
http://localhost:3000 and choose **Launch Live Demo Workspace**. On Linux or macOS use
`scripts/dev.sh`. `run.bat test` runs the test suites.

**What the demo finds:** 46 resources, about $57k/month of spend, about $17.8k/month of recoverable
waste across 36 findings. These are figures from the seeded demo dataset, not customer results.

## Tour

<table>
  <tr>
    <td width="50%"><img src="docs/media/screens/dashboard.png" alt="Dashboard"><br><sub><b>Executive overview</b></sub></td>
    <td width="50%"><img src="docs/media/screens/findings.png" alt="Findings"><br><sub><b>Findings explorer</b>, keyboard-first</sub></td>
  </tr>
  <tr>
    <td><img src="docs/media/screens/finding-telemetry.png" alt="Telemetry"><br><sub><b>Evidence</b>: 90 days of telemetry</sub></td>
    <td><img src="docs/media/screens/finding-patch.png" alt="Patch preview"><br><sub><b>Exact patch</b> in your Terraform</sub></td>
  </tr>
  <tr>
    <td><img src="docs/media/screens/pr-detail.png" alt="Pull request"><br><sub><b>Pull request</b> with proof and rollback</sub></td>
    <td><img src="docs/media/screens/pr-merged.png" alt="Verified savings"><br><sub><b>Savings verified</b> after merge</sub></td>
  </tr>
</table>

<details>
<summary><b>The one it refuses to touch</b></summary>
<br>

A standby server in Mumbai looks completely dead. SnipOps blocks the teardown: a DNS failover record
still points at it, other Terraform depends on it, and a code comment says to keep it warm for the
Diwali and Black Friday sales.

<img src="docs/media/screens/blocked-dr-standby.png" alt="Blocked disaster-recovery standby">
</details>

<details>
<summary><b>Dark mode, onboarding, ledger, landing page</b></summary>
<br>

| Obsidian dark mode | Connect your cloud |
|---|---|
| <img src="docs/media/screens/dashboard-dark.png" alt="Dark mode"> | <img src="docs/media/screens/onboarding.png" alt="Onboarding"> |

| Savings ledger | Landing page |
|---|---|
| <img src="docs/media/screens/ledger.png" alt="Savings ledger"> | <img src="docs/media/screens/landing-desktop.png" alt="Landing page"> |
</details>

## Architecture

```mermaid
flowchart LR
  AWS[(Customer AWS<br/>read-only role)] --> D[Discovery + telemetry]
  D --> ML[ML analysis + detectors]
  ML --> MAP[IaC mapping]
  GH[(Terraform repo)] --> MAP
  MAP --> SAFE{Safety gate}
  SAFE -- blocked --> HUMAN[Human review]
  SAFE -- passes --> PATCH[Go hcl-patcher<br/>+ validation]
  PATCH --> PR[Pull request + rollback]
  PR --> LEDGER[Savings ledger]
  WEB[Next.js app] <--> API[FastAPI]
  API --> D
```

| Path | What lives there |
|---|---|
| `apps/web` | Next.js 15 app and marketing site |
| `apps/api` | FastAPI, SQLAlchemy, Alembic, auth and roles |
| `apps/worker` | Discovery, ML, detectors, IaC mapping, safety, remediation, ledger |
| `packages/hcl-patcher` | Go CLI that edits HCL and keeps your comments |
| `infra` | Customer IAM role (CloudFormation and Terraform), validator image |
| `demo-data` | The simulated company: telemetry, Terraform repo, state files |

## Safety model

* AWS access is **read-only**, with an external ID and explicit deny rules.
* Every change is a **pull request**. SnipOps never applies infrastructure itself.
* Databases never get an automated destroy.
* Resources tagged `finops-ignore=true` are skipped.
* A score below the threshold blocks the PR; overriding it is explicit and audit-logged.
* Without an Anthropic API key, deterministic heuristics are used and labelled as such.

## Connecting real accounts

Set the variables in [.env.example](.env.example): a GitHub App, the AWS principal that assumes
customer roles, and optionally `ANTHROPIC_API_KEY`. `docker-compose.yml` runs the production stack
(Postgres with row-level security, Redis, Celery).

## Project status

Tested end to end in local demo mode and on the Docker Compose stack (Postgres, Redis, Celery). Not yet
exercised against a real AWS account or a real GitHub App. See [docs/PROGRESS.md](docs/PROGRESS.md) for what is verified and what is left, and
[docs/SPEC.md](docs/SPEC.md) for the product specification.

## License

No license has been chosen yet, so all rights are reserved.
