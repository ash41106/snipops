"""Safety gate against the Acme demo world (CONTRACTS §3 roster expectations).

Findings and mappings are built from the domain models directly; comments come from the real
sample repo on disk and commit messages from the demo repo's commit script (no git, no network).
"""

from __future__ import annotations

import pytest
from test_safety_support import (
    NOW,
    REPO,
    SAMPLE_REPO,
    FakeCloud,
    FixtureVCS,
    clickops_mapping,
    ec2,
    finding,
    resource,
    tf_mapping,
    trail_event,
)
from worker.domain import (
    ActionKind,
    Environment,
    FindingStatus,
    FindingType,
    IacReference,
    NetworkDependencies,
    PolicyConfig,
    ResourceType,
    RiskLevel,
    Route53RecordDependency,
    SafetyEvaluation,
    TargetGroupDependency,
    WorkloadClass,
)
from worker.iac.context import IacContext
from worker.safety import evaluate_finding

POLICY = PolicyConfig()


@pytest.fixture(autouse=True)
def _no_llm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SNIPOPS_LLM_ENABLED", "false")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SNIPOPS_ANTHROPIC_API_KEY", raising=False)


def _ctx() -> IacContext:
    return IacContext(repo_full_name=REPO, repo_dir=SAMPLE_REPO)


def _alb(name: str, requests: int, health: str = "healthy") -> TargetGroupDependency:
    return TargetGroupDependency(
        arn=f"arn:aws:elasticloadbalancing:us-east-1:491325678104:targetgroup/{name}/abc",
        name=name,
        load_balancer_names=["prod-public-alb"],
        target_health=health,
        request_count_30d=requests,
        protocol="HTTP",
        port=8080,
    )


CHECKOUT = ec2("i-0f8a92b1c3d4e5f60", "prod-checkout-api", Environment.PROD, private_ip="10.20.1.15")
SEARCH = ec2("i-0b17d4e8a9c2f3016", "prod-search-api", Environment.PROD, private_ip="10.20.1.16")
ANALYTICS = ec2("i-0c5e8f1a2b3d4c705", "prod-analytics-worker", Environment.PROD)
DR = ec2(
    "i-0e9d4c3b2a1f0e5d7",
    "prod-dr-standby-mumbai",
    Environment.PROD,
    region="ap-south-1",
    instance_type="m5.4xlarge",
    public_ip="13.200.43.7",
    tags={"Service": "checkout", "Role": "cold-standby", "FailoverFor": "prod-checkout-api"},
)
ETL = ec2("i-0a3f9c27e41b6d801", "staging-etl-worker-1", Environment.STAGING, instance_type="r5.4xlarge")

NETWORK = {
    CHECKOUT.resource_id: NetworkDependencies(
        resource_id=CHECKOUT.resource_id,
        region="us-east-1",
        target_groups=[_alb("prod-checkout-tg", 18_400_000)],
    ),
    SEARCH.resource_id: NetworkDependencies(
        resource_id=SEARCH.resource_id, region="us-east-1", target_groups=[_alb("prod-search-tg", 6_100_000)]
    ),
    DR.resource_id: NetworkDependencies(
        resource_id=DR.resource_id,
        region="ap-south-1",
        route53_records=[
            Route53RecordDependency(
                zone_id="Z0ACMEINPUBLIC01",
                zone_name="acme.in",
                name="checkout.acme.in",
                type="A",
                values=["13.200.43.7"],
                set_identifier="mumbai-secondary",
                failover="SECONDARY",
            )
        ],
    ),
    ETL.resource_id: NetworkDependencies(
        resource_id=ETL.resource_id,
        region="us-east-1",
        target_groups=[_alb("staging-etl-tg", 0, health="unused")],
    ),
}
TRAIL = {ETL.resource_id: [trail_event("DeregisterTargets", 45), trail_event("DescribeInstances", 3)]}


async def _evaluate(res, fnd, mapping, *, cloud=None, vcs=None, policy=POLICY) -> SafetyEvaluation:  # type: ignore[no-untyped-def]
    return await evaluate_finding(
        cloud=cloud or FakeCloud(NETWORK, TRAIL),
        vcs=vcs if vcs is not None else FixtureVCS(),
        iac_ctx=_ctx(),
        resource=res,
        finding=fnd,
        mapping=mapping,
        policy=policy,
        now=NOW,
    )


def _deductions(evaluation: SafetyEvaluation) -> dict[str, float]:
    return {item.check: item.impact for item in evaluation.breakdown if item.impact}


async def test_checkout_rightsize_scores_092_and_stays_manual() -> None:
    fnd = finding(
        CHECKOUT,
        FindingType.RIGHTSIZE_EC2,
        ActionKind.RESIZE,
        wclass=WorkloadClass.OVERPROVISIONED,
        memory=True,
    )
    ev = await _evaluate(CHECKOUT, fnd, tf_mapping("envs/prod/compute.tf", "aws_instance.api_worker"))
    assert ev.safety_score == pytest.approx(0.92)
    assert _deductions(ev) == {"env_prod": pytest.approx(-0.08)}
    assert ev.status is FindingStatus.OPEN
    assert ev.manual_pr_allowed is True
    assert ev.auto_pr_eligible is False  # prod + rightsize not in auto_pr_enabled_types
    assert ev.intent.risk_level is RiskLevel.NONE
    assert ev.intent.analyzer == "regex+heuristic"
    assert ev.runtime.active_target_groups == 1


async def test_search_without_memory_metric_is_blocked_at_082() -> None:
    fnd = finding(
        SEARCH,
        FindingType.RIGHTSIZE_EC2,
        ActionKind.RESIZE,
        wclass=WorkloadClass.OVERPROVISIONED,
        memory=False,
    )
    ev = await _evaluate(SEARCH, fnd, tf_mapping("envs/prod/compute.tf", "aws_instance.search_api"))
    assert ev.safety_score == pytest.approx(0.82)
    assert _deductions(ev) == {
        "env_prod": pytest.approx(-0.08),
        "missing_memory_metric": pytest.approx(-0.10),
    }
    assert ev.status is FindingStatus.BLOCKED_SAFETY
    assert ev.manual_pr_allowed is True  # human override → draft PR
    assert ev.auto_pr_eligible is False
    assert any("0.820 < 0.85" in reason for reason in ev.blocked_reasons)
    assert any(node.type == "policy" for node in ev.graph.nodes)


async def test_analytics_tier3_mapping_scores_087() -> None:
    fnd = finding(
        ANALYTICS,
        FindingType.RIGHTSIZE_EC2,
        ActionKind.RESIZE,
        wclass=WorkloadClass.OVERPROVISIONED,
        memory=True,
    )
    mapping = tf_mapping(
        "envs/prod/terraform.tfvars", 'aws_instance.worker["analytics"]', tier=3, resolver="llm"
    )
    ev = await _evaluate(ANALYTICS, fnd, mapping)
    assert ev.safety_score == pytest.approx(0.87)
    assert _deductions(ev) == {"env_prod": pytest.approx(-0.08), "tier3_llm_mapping": pytest.approx(-0.05)}
    assert ev.status is FindingStatus.OPEN


async def test_dr_standby_flagged_high_and_blocked() -> None:
    fnd = finding(DR, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    vcs = FixtureVCS()
    ev = await _evaluate(DR, fnd, tf_mapping("envs/prod/dr.tf", "aws_instance.dr_standby"), vcs=vcs)
    assert ev.intent.risk_level is RiskLevel.HIGH
    assert ev.intent.intent_risk_detected is True
    assert ev.intent.analyzer == "regex+heuristic"
    flags = set(ev.intent.flags)
    assert {"comment:diwali", "comment:do-not-delete", "commit:diwali", "route53:failover-secondary"} <= flags
    assert "tag:Role=cold-standby" in flags
    sources = {item.source for item in ev.intent.evidence}
    assert {"comment", "commit", "tag"} <= sources
    assert any(item.location and item.location.startswith("envs/prod/dr.tf:") for item in ev.intent.evidence)
    assert vcs.calls == ["envs/prod/dr.tf"]
    deductions = _deductions(ev)
    assert deductions["intent_guardrail"] == pytest.approx(-0.60)
    assert deductions["active_traffic"] == pytest.approx(-0.50)
    assert ev.safety_score < 0.85
    assert ev.status is FindingStatus.BLOCKED_SAFETY
    assert ev.auto_pr_eligible is False
    intent_node = next(node for node in ev.graph.nodes if node.type == "intent")
    assert intent_node.data["riskLevel"] == "HIGH" and intent_node.data["deducted"] is True


async def test_dr_root_gp2_reports_intent_without_deduction() -> None:
    vol = resource(
        "vol-0c1d2e3f4a5b60012",
        ResourceType.EBS_VOLUME,
        "prod-dr-standby-mumbai-root",
        Environment.PROD,
        region="ap-south-1",
        specs={"volume_type": "gp2", "size_gib": 300, "attached_instance_id": DR.resource_id},
    )
    fnd = finding(
        vol,
        FindingType.GP2_TO_GP3,
        ActionKind.MODIFY_VOLUME_TYPE,
        wclass=WorkloadClass.STATIC_WASTE,
        savings=6.0,
    )
    ev = await _evaluate(vol, fnd, tf_mapping("envs/prod/dr.tf", "aws_instance.dr_standby"))
    assert ev.intent.risk_level is RiskLevel.HIGH
    assert ev.safety_score == pytest.approx(0.92)
    assert _deductions(ev) == {"env_prod": pytest.approx(-0.08)}
    item = next(i for i in ev.breakdown if i.check == "intent_guardrail")
    assert item.impact == 0 and "not deducted" in item.detail
    assert ev.status is FindingStatus.OPEN
    assert ev.auto_pr_eligible is False  # gp2_to_gp3 is enabled, but prod requires manual approval
    intent_node = next(node for node in ev.graph.nodes if node.type == "intent")
    assert intent_node.data["deducted"] is False


async def test_dead_etl_teardown_scores_095() -> None:
    fnd = finding(ETL, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    ev = await _evaluate(ETL, fnd, tf_mapping("envs/staging/workers.tf", "aws_instance.etl_worker[0]"))
    assert ev.safety_score == pytest.approx(0.95)
    assert _deductions(ev) == {"teardown_baseline": pytest.approx(-0.05)}
    assert ev.status is FindingStatus.OPEN
    assert ev.manual_pr_allowed is True
    assert ev.auto_pr_eligible is False  # zombie_ec2 not in auto_pr_enabled_types
    assert ev.runtime.cloudtrail_events_90d == 2
    assert ev.runtime.active_target_groups == 0


async def test_dead_etl_teardown_auto_pr_when_policy_allows() -> None:
    fnd = finding(ETL, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    policy = PolicyConfig(auto_pr_enabled_types=["gp2_to_gp3", "zombie_ec2"])
    ev = await _evaluate(
        ETL, fnd, tf_mapping("envs/staging/workers.tf", "aws_instance.etl_worker[0]"), policy=policy
    )
    assert ev.auto_pr_eligible is True


async def test_teardown_with_surviving_tf_reference_is_blocked() -> None:
    eip = resource(
        "eipalloc-0a1b2c3d4e5f60101",
        ResourceType.EIP,
        "legacy-bastion-ip",
        Environment.PROD,
        specs={"public_ip": "44.210.10.1", "allocation_id": "eipalloc-0a1b2c3d4e5f60101"},
    )
    fnd = finding(
        eip,
        FindingType.UNASSOCIATED_EIP,
        ActionKind.TEARDOWN,
        wclass=WorkloadClass.STATIC_WASTE,
        savings=3.65,
    )
    ref = IacReference(
        file_path="envs/prod/outputs.tf",
        line=17,
        block_address="output.legacy_bastion_ip",
        attribute="value",
        expression="aws_eip.legacy_bastion.public_ip",
    )
    ev = await _evaluate(
        eip, fnd, tf_mapping("envs/prod/network.tf", "aws_eip.legacy_bastion", references=[ref])
    )
    deductions = _deductions(ev)
    assert deductions["downstream_tf_refs"] == pytest.approx(-0.40)
    assert ev.safety_score == pytest.approx(0.47)
    assert ev.status is FindingStatus.BLOCKED_SAFETY
    assert any("output.legacy_bastion_ip" in reason for reason in ev.blocked_reasons)


async def test_finops_ignore_tag_skips_resource() -> None:
    res = ec2("i-0ffffffffffffff01", "staging-ignored", Environment.STAGING, tags={"finops-ignore": "TRUE"})
    fnd = finding(res, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    vcs = FixtureVCS()
    ev = await _evaluate(
        res, fnd, tf_mapping("envs/staging/workers.tf", "aws_instance.etl_worker[1]"), vcs=vcs
    )
    assert ev.status is FindingStatus.IGNORED_BY_POLICY
    assert ev.auto_pr_eligible is False and ev.manual_pr_allowed is False
    assert ev.breakdown[0].check == "protected_tag"
    assert vcs.calls == []  # no intent lookups for skipped resources
    assert any(node.type == "policy" for node in ev.graph.nodes)


async def test_idle_rds_runbook_never_gets_a_pr() -> None:
    db = resource(
        "acme-staging-loadtest-pg",
        ResourceType.RDS_INSTANCE,
        "acme-staging-loadtest-pg",
        Environment.STAGING,
        specs={"instance_class": "db.r5.4xlarge", "engine": "postgres", "status": "available"},
    )
    fnd = finding(
        db,
        FindingType.IDLE_RDS,
        ActionKind.SNAPSHOT_AND_STOP_RUNBOOK,
        wclass=WorkloadClass.DEAD,
        automatable=False,
        destructive=False,
    )
    ev = await _evaluate(db, fnd, tf_mapping("envs/staging/database.tf", "aws_db_instance.loadtest"))
    assert ev.manual_pr_allowed is False and ev.auto_pr_eligible is False
    assert ev.safety_score == pytest.approx(1.0)


async def test_rds_destroy_is_always_blocked() -> None:
    db = resource(
        "acme-staging-loadtest-pg", ResourceType.RDS_INSTANCE, "acme-staging-loadtest-pg", Environment.STAGING
    )
    fnd = finding(db, FindingType.IDLE_RDS, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    ev = await _evaluate(db, fnd, tf_mapping("envs/staging/database.tf", "aws_db_instance.loadtest"))
    assert ev.status is FindingStatus.BLOCKED_SAFETY
    assert ev.manual_pr_allowed is False
    assert any(item.check == "stateful_db_destroy" for item in ev.breakdown)


async def test_clickops_eip_runbook_has_no_pr() -> None:
    eip = resource(
        "eipalloc-0a1b2c3d4e5f60103",
        ResourceType.EIP,
        "untagged",
        Environment.UNKNOWN,
        specs={"public_ip": "3.90.1.2", "allocation_id": "eipalloc-0a1b2c3d4e5f60103"},
    )
    fnd = finding(
        eip,
        FindingType.UNASSOCIATED_EIP,
        ActionKind.TEARDOWN,
        wclass=WorkloadClass.STATIC_WASTE,
        automatable=False,
    )
    ev = await _evaluate(eip, fnd, clickops_mapping())
    assert ev.manual_pr_allowed is False and ev.auto_pr_eligible is False
    assert ev.safety_score == pytest.approx(0.95)
    assert ev.intent.risk_level is RiskLevel.NONE


async def test_nonprod_gp2_volume_is_auto_pr_eligible() -> None:
    vol = resource(
        "vol-0aaaaaaaaaaaa0001",
        ResourceType.EBS_VOLUME,
        "staging-spool",
        Environment.STAGING,
        specs={"volume_type": "gp2", "size_gib": 500},
    )
    fnd = finding(
        vol,
        FindingType.GP2_TO_GP3,
        ActionKind.MODIFY_VOLUME_TYPE,
        wclass=WorkloadClass.STATIC_WASTE,
        savings=10.0,
    )
    ev = await _evaluate(vol, fnd, tf_mapping("envs/staging/workers.tf", "aws_instance.etl_worker[0]"))
    assert ev.safety_score == pytest.approx(1.0)
    assert ev.auto_pr_eligible is True
    assert ev.status is FindingStatus.OPEN


async def test_network_lookup_failure_degrades_teardown_conservatively() -> None:
    fnd = finding(ETL, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
    ev = await _evaluate(
        ETL,
        fnd,
        tf_mapping("envs/staging/workers.tf", "aws_instance.etl_worker[0]"),
        cloud=FakeCloud(network_error=True),
    )
    assert _deductions(ev)["runtime_lookup_failed"] == pytest.approx(-0.15)
    assert ev.safety_score == pytest.approx(0.80)
    assert ev.status is FindingStatus.BLOCKED_SAFETY
