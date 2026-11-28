"""Shared fixtures for the IaC mapping tests (demo world, no network, no LLM)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from worker.discovery import discover_inventory
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    RecommendedAction,
    WorkloadClass,
)
from worker.iac.ast_indexer import AstIndex
from worker.iac.context import IacContext
from worker.iac.state_mapper import StateIndex
from worker.pricing.catalog import PricingCatalog
from worker.providers.demo_sandbox import DemoSandboxProvider, find_demo_data_dir

NOW = datetime(2026, 11, 28, tzinfo=UTC)
DEMO_DIR: Path = find_demo_data_dir()
REPO_DIR: Path = DEMO_DIR / "sample-infra-repo"
REPO = "acme-corp/infrastructure"
TFVARS_PATH = "envs/prod/terraform.tfvars"

_ACTIONS: dict[FindingType, tuple[ActionKind, WorkloadClass, bool, bool]] = {
    FindingType.UNATTACHED_EBS: (ActionKind.TEARDOWN, WorkloadClass.STATIC_WASTE, True, True),
    FindingType.GP2_TO_GP3: (ActionKind.MODIFY_VOLUME_TYPE, WorkloadClass.STATIC_WASTE, False, True),
    FindingType.ZOMBIE_EC2: (ActionKind.TEARDOWN, WorkloadClass.DEAD, True, True),
    FindingType.RIGHTSIZE_EC2: (ActionKind.RESIZE, WorkloadClass.OVERPROVISIONED, False, True),
    FindingType.BURSTY_EC2_ADVISORY: (ActionKind.ADVISORY, WorkloadClass.BURSTY_CRON, False, False),
    FindingType.IDLE_RDS: (ActionKind.SNAPSHOT_AND_STOP_RUNBOOK, WorkloadClass.DEAD, False, False),
    FindingType.RIGHTSIZE_RDS: (ActionKind.RESIZE, WorkloadClass.OVERPROVISIONED, False, True),
    FindingType.IDLE_NAT: (ActionKind.TEARDOWN, WorkloadClass.STATIC_WASTE, True, True),
    FindingType.UNASSOCIATED_EIP: (ActionKind.TEARDOWN, WorkloadClass.STATIC_WASTE, True, True),
    FindingType.STALE_SNAPSHOT: (ActionKind.BATCH_CLEANUP_RUNBOOK, WorkloadClass.STATIC_WASTE, True, False),
}


def make_finding(
    resource: DiscoveredResource,
    finding_type: FindingType,
    *,
    current: dict[str, Any] | None = None,
    target: dict[str, Any] | None = None,
    savings: float = 100.0,
) -> CandidateFinding:
    kind, wclass, destructive, automatable = _ACTIONS[finding_type]
    return CandidateFinding(
        resource_id=resource.resource_id,
        resource_type=resource.resource_type,
        finding_type=finding_type,
        workload_class=wclass,
        detector=f"test.{finding_type.value}",
        current_monthly_usd=resource.monthly_cost_usd or savings,
        projected_monthly_usd=max((resource.monthly_cost_usd or savings) - savings, 0.0),
        monthly_savings_usd=savings,
        recommended_action=RecommendedAction(
            action=kind,
            summary=f"{finding_type.value} for {resource.resource_id}",
            rationale="test",
            current=current or {},
            target=target or {},
            destructive=destructive,
            automatable=automatable,
        ),
    )


async def demo_resources() -> dict[str, DiscoveredResource]:
    cloud = DemoSandboxProvider(DEMO_DIR, now=NOW)
    resources = await discover_inventory(
        cloud,
        account_id=cloud.ACCOUNT_ID,
        regions=list(cloud.REGIONS),
        catalog=PricingCatalog.load_default(),
        now=NOW,
    )
    return {r.resource_id: r for r in resources}


async def demo_context(*, dead: set[str] | None = None) -> IacContext:
    cloud = DemoSandboxProvider(DEMO_DIR, now=NOW)
    state = StateIndex.from_state_files(await cloud.get_tfstate_files(cloud.STATE_BUCKET))
    return IacContext(
        repo_full_name=REPO,
        repo_dir=REPO_DIR,
        state_index=state,
        ast_index=AstIndex.build(REPO_DIR),
        llm=None,
        dead_resource_ids=set(dead or ()),
    )
