"""Shared builders for remediation / ledger / github tests."""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from worker.domain import (
    ActionKind,
    CandidateFinding,
    ChangepointResult,
    DiscoveredResource,
    Environment,
    EvaluatedFinding,
    FindingType,
    IacMapping,
    PatchOp,
    RecommendedAction,
    ResourceType,
    SafetyBreakdownItem,
    SafetyEvaluation,
    SeriesStats,
    WorkloadAnalysis,
    WorkloadClass,
)
from worker.providers.base import IVCSProvider

NOW = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)

MAIN_TF = """terraform {
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "6.74.0"
    }
  }
}

resource "aws_instance" "api_worker" {
  ami           = "ami-0abcdef1234567890"
  instance_type = "m5.2xlarge"
}
"""


def git(args: list[str], cwd: Path) -> str:
    out = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t.dev", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    )
    return out.stdout.strip()


def make_bare_repo(root: Path, files: dict[str, str] | None = None) -> Path:
    """Create a bare repo with branch ``main`` containing ``files`` (default: one aws_instance)."""
    work = root / "seed"
    work.mkdir(parents=True)
    git(["init", "-b", "main"], work)
    for rel, content in (files or {"envs/prod/main.tf": MAIN_TF}).items():
        p = work / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8", newline="\n")
    git(["add", "-A"], work)
    git(["commit", "-m", "seed"], work)
    bare = root / "origin.git"
    git(["clone", "--bare", str(work), str(bare)], root)
    return bare


class LocalBareVCS(IVCSProvider):
    """Fake VCS backed by a local bare repo (no network)."""

    def __init__(self, bare: Path) -> None:
        self.bare = bare
        self.created: list[dict[str, Any]] = []
        self.clone_targets: list[str] = []

    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None:
        self.clone_targets.append(target_dir)
        subprocess.run(["git", "clone", "--branch", branch, str(self.bare), target_dir],
                       check=True, capture_output=True)

    async def get_recent_commits(self, repo_full_name: str, file_path: str, limit: int = 5) -> list[dict[str, Any]]:
        return []

    async def create_pull_request(self, repo_full_name: str, head_branch: str, base_branch: str,
                                  title: str, body_markdown: str, local_repo_dir: str) -> dict[str, Any]:
        subprocess.run(["git", "push", str(self.bare), f"{head_branch}:{head_branch}"],
                       cwd=local_repo_dir, check=True, capture_output=True)
        pr = {"number": 7, "url": "https://example.test/pr/7", "state": "open", "head_sha": "x", "simulated": False}
        self.created.append({"head": head_branch, "base": base_branch, "title": title, "body": body_markdown})
        return pr


def stats(metric: str, mean: float, p95: float, p99: float, p999: float, mx: float) -> SeriesStats:
    return SeriesStats(metric=metric, window_days=30, n_points=720, mean=mean, p50=mean, p95=p95, p99=p99,
                       p999=p999, max=mx, daily_seasonal_strength=0.31)


def make_resource(rtype: ResourceType = ResourceType.EC2_INSTANCE, rid: str = "i-0abc123", **specs: Any) -> DiscoveredResource:
    base: dict[str, Any] = {"instance_type": "m5.2xlarge", "az": "us-east-1a"}
    base.update(specs)
    return DiscoveredResource(
        resource_id=rid, resource_arn=f"arn:aws:ec2:us-east-1:111122223333:instance/{rid}",
        resource_type=rtype, region="us-east-1", account_id="111122223333", name="prod-checkout-api",
        environment=Environment.PROD, specs=base, monthly_cost_usd=280.0,
    )


def make_finding(
    *,
    action: ActionKind = ActionKind.RESIZE,
    rtype: ResourceType = ResourceType.EC2_INSTANCE,
    rid: str = "i-0abc123",
    current: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
    plan: list[PatchOp] | None = None,
    automatable: bool = True,
    mode: str = "terraform",
    pre_actions: list[str] | None = None,
) -> EvaluatedFinding:
    analysis = WorkloadAnalysis(
        resource_id=rid, workload_class=WorkloadClass.OVERPROVISIONED, reasons=["CPU P99.9 below 15%"],
        stats={
            "CPUUtilization": stats("CPUUtilization", 6.1, 12.0, 18.5, 22.0, 31.0),
            "mem_used_percent": stats("mem_used_percent", 30.0, 41.0, 44.0, 47.0, 52.0),
            "NetworkIn": stats("NetworkIn", 1.0, 2.0, 3.0, 4.0, 5.0),
        },
        changepoints=ChangepointResult(penalty=3.0), window_days=30,
    )
    cand = CandidateFinding(
        resource_id=rid, resource_type=rtype, finding_type=FindingType.RIGHTSIZE_EC2,
        workload_class=WorkloadClass.OVERPROVISIONED, detector="ec2.rightsize",
        current_monthly_usd=280.0, projected_monthly_usd=70.0, monthly_savings_usd=210.0,
        recommended_action=RecommendedAction(
            action=action, summary="Resize m5.2xlarge to m6i.large", rationale="CPU never exceeds 22%.",
            current=current if current is not None else {"instance_type": "m5.2xlarge"},
            target=target if target is not None else {"instance_type": "m6i.large"},
            automatable=automatable, pre_actions=pre_actions or [],
        ),
        analysis=analysis,
    )
    plan = plan if plan is not None else [PatchOp(
        op="update_attribute", file="envs/prod/main.tf", block_labels=["aws_instance", "api_worker"],
        attr="instance_type", value='"m6i.large"')]
    mapping = IacMapping(mode="terraform" if mode == "terraform" else "clickops",  # type: ignore[arg-type]
                         tier=1, confidence=0.99, patch_plan=plan if mode == "terraform" else [])
    safety = SafetyEvaluation(
        safety_score=0.92,
        breakdown=[
            SafetyBreakdownItem(check="downstream_tf_refs", impact=0.0, detail="0 breaking references"),
            SafetyBreakdownItem(check="env_prod", impact=-0.08, detail="production environment", passed=False),
        ],
    )
    return EvaluatedFinding(candidate=cand, iac_mapping=mapping, safety=safety)
