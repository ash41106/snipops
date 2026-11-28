"""Unit tests for the §7.3 scoring engine, the policy engine and the intent guardrail."""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_safety_support import (
    REPO,
    SAMPLE_REPO,
    FakeLLM,
    FixtureVCS,
    ec2,
    finding,
    tf_mapping,
)
from worker.domain import (
    ActionKind,
    Environment,
    FindingStatus,
    FindingType,
    IntentAssessment,
    PolicyConfig,
    ResourceType,
    RiskLevel,
    WorkloadClass,
)
from worker.llm.client import LLMError
from worker.safety.intent_guardrail import (
    IntentContext,
    assess_intent,
    heuristic_level,
    regex_hits,
    scan_text,
)
from worker.safety.models import DependentRef, IntentOutcome, PolicyInputs, StaticAnalysis
from worker.safety.policy import decide, find_protected_tag
from worker.safety.scoring import compute_safety_score


def _intent(level: RiskLevel) -> IntentOutcome:
    return IntentOutcome(
        assessment=IntentAssessment(
            intent_risk_detected=level is not RiskLevel.NONE,
            risk_level=level,
            flags=["comment:x"],
            explanation="test",
            analyzer="regex+heuristic",
        ),
        regex_level=level,
        strong_signal_in_text=False,
        coverage="test",
    )


BASE = PolicyInputs(
    resource_id="i-1",
    resource_type=ResourceType.EC2_INSTANCE,
    environment=Environment.STAGING,
    environment_source="tag",
    tags={},
    finding_type=FindingType.RIGHTSIZE_EC2,
    action=ActionKind.RESIZE,
    action_summary="resize",
    destructive=False,
    automatable=True,
    memory_metric_available=True,
    observation_window_days=90.0,
    mapping_mode="terraform",
    mapping_tier=1,
    mapping_resolver="tfstate",
    mapping_address="aws_instance.x",
    mapping_file="envs/staging/x.tf",
    mapping_line=1,
    mapping_confidence=1.0,
    patch_op_count=1,
    static=StaticAnalysis(managed=True, target_address="aws_instance.x"),
    runtime=None,
    intent=_intent(RiskLevel.NONE),
)


def _score(**changes: object) -> float:
    return compute_safety_score(replace(BASE, **changes)).safety_score


def test_clean_resize_scores_one() -> None:
    assert _score() == 1.0


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"environment": Environment.PROD}, 0.92),
        ({"memory_metric_available": False}, 0.90),
        ({"observation_window_days": 21.0}, 0.80),
        ({"mapping_tier": 3, "mapping_resolver": "llm"}, 0.95),
        ({"intent": _intent(RiskLevel.MEDIUM)}, 0.80),
        ({"intent": _intent(RiskLevel.HIGH)}, 0.40),
        ({"intent": _intent(RiskLevel.LOW)}, 1.0),
        ({"action": ActionKind.TEARDOWN, "finding_type": FindingType.ZOMBIE_EC2}, 0.95),
        ({"environment": Environment.PROD, "memory_metric_available": False}, 0.82),
        ({"environment": Environment.PROD, "mapping_tier": 3}, 0.87),
    ],
)
def test_individual_deductions(changes: dict[str, object], expected: float) -> None:
    assert _score(**changes) == pytest.approx(expected)


def test_memory_deduction_only_for_rightsizing() -> None:
    assert _score(finding_type=FindingType.ZOMBIE_EC2, memory_metric_available=False) == 1.0


def test_downstream_refs_only_deduct_for_teardown() -> None:
    ref = DependentRef(
        key="output.ip",
        address="output.ip",
        file_path="o.tf",
        line=3,
        expression="aws_instance.x.private_ip",
        accessed_attribute="private_ip",
        container_attribute="value",
        sources=("hcl_reference",),
        removed_by_patch=False,
    )
    static = StaticAnalysis(managed=True, target_address="aws_instance.x", dependents=(ref,))
    assert _score(static=static) == 1.0
    result = compute_safety_score(
        replace(BASE, static=static, action=ActionKind.TEARDOWN, finding_type=FindingType.ZOMBIE_EC2)
    )
    assert result.safety_score == pytest.approx(0.55)
    assert [item.check for item in result.blocking_items] == ["downstream_tf_refs"]


def test_gp2_intent_reported_not_deducted() -> None:
    result = compute_safety_score(
        replace(
            BASE,
            finding_type=FindingType.GP2_TO_GP3,
            action=ActionKind.MODIFY_VOLUME_TYPE,
            intent=_intent(RiskLevel.HIGH),
        )
    )
    assert result.safety_score == 1.0
    assert result.intent_deducted is False


def test_score_is_clipped_at_zero() -> None:
    assert _score(
        action=ActionKind.TEARDOWN,
        environment=Environment.PROD,
        observation_window_days=5.0,
        intent=_intent(RiskLevel.HIGH),
        finding_type=FindingType.ZOMBIE_EC2,
    ) == pytest.approx(0.07)
    static = StaticAnalysis(
        managed=True,
        target_address="aws_instance.x",
        dependents=(DependentRef("k", "output.k", None, None, None, None, None, ("tfstate",), False),),
    )
    assert (
        _score(
            action=ActionKind.TEARDOWN,
            environment=Environment.PROD,
            intent=_intent(RiskLevel.HIGH),
            static=static,
            finding_type=FindingType.ZOMBIE_EC2,
        )
        == 0.0
    )


def test_every_check_appears_in_breakdown() -> None:
    checks = {item.check for item in compute_safety_score(BASE).items}
    assert {
        "teardown_baseline",
        "env_prod",
        "missing_memory_metric",
        "short_observation_window",
        "tier3_llm_mapping",
        "intent_guardrail",
    } <= checks


# ---------------------------------------------------------------- policy


def test_policy_thresholds_are_exact() -> None:
    policy = PolicyConfig(auto_pr_enabled_types=["rightsize_ec2"], prod_requires_manual_approval=False)
    at_auto = decide(replace(BASE, environment=Environment.PROD), policy)
    assert at_auto.safety_score == pytest.approx(0.92)
    assert at_auto.auto_pr_eligible is True
    at_manual = decide(replace(BASE, environment=Environment.PROD, mapping_tier=3), policy)
    assert at_manual.status is FindingStatus.OPEN and at_manual.auto_pr_eligible is False
    below = decide(replace(BASE, environment=Environment.PROD, memory_metric_available=False), policy)
    assert below.status is FindingStatus.BLOCKED_SAFETY and below.manual_pr_allowed is True


def test_prod_requires_manual_approval() -> None:
    policy = PolicyConfig(auto_pr_enabled_types=["rightsize_ec2"], min_safety_score_auto_pr=0.9)
    decision = decide(replace(BASE, environment=Environment.PROD), policy)
    assert decision.auto_pr_eligible is False
    assert "production changes require manual approval" in decision.auto_pr_reasons


def test_type_must_be_enabled_for_auto_pr() -> None:
    assert decide(BASE, PolicyConfig()).auto_pr_eligible is False
    assert decide(BASE, PolicyConfig(auto_pr_enabled_types=["rightsize_ec2"])).auto_pr_eligible is True


def test_non_automatable_never_gets_pr() -> None:
    decision = decide(replace(BASE, automatable=False), PolicyConfig(auto_pr_enabled_types=["rightsize_ec2"]))
    assert decision.manual_pr_allowed is False and decision.auto_pr_eligible is False
    clickops = decide(replace(BASE, mapping_mode="clickops", mapping_tier=None), PolicyConfig())
    assert clickops.manual_pr_allowed is False


def test_blocking_check_blocks_even_with_custom_threshold() -> None:
    decision = decide(
        replace(BASE, intent=_intent(RiskLevel.HIGH)), PolicyConfig(min_safety_score_manual_pr=0.2)
    )
    assert decision.status is FindingStatus.BLOCKED_SAFETY


def test_protected_tag_matching() -> None:
    protected = {"finops-ignore": "true"}
    assert find_protected_tag({"FinOps-Ignore": " True "}, protected) == ("FinOps-Ignore", " True ")
    assert find_protected_tag({"finops-ignore": "false"}, protected) is None
    assert find_protected_tag({"keep": "anything"}, {"keep": "*"}) == ("keep", "anything")
    decision = decide(
        replace(BASE, tags={"finops-ignore": "true"}, runtime=None, intent=None), PolicyConfig()
    )
    assert decision.status is FindingStatus.IGNORED_BY_POLICY
    assert decision.protected_tag == ("finops-ignore", "true")


# ---------------------------------------------------------------- intent regex / heuristic


@pytest.mark.parametrize(
    ("text", "flags"),
    [
        (
            "Diwali/Black-Friday cold failover - keep warm, do not downsize.",
            {"diwali", "black-friday", "failover", "keep-warm", "do-not-delete"},
        ),
        ("prod-dr-standby-mumbai", {"dr", "standby"}),
        ("Role=cold-standby", {"cold-standby"}),
        ("PCI-DSS audit log retention (SOX)", {"pci", "audit", "sox"}),
        ("address drain draft hardware", set()),
        ("terraform apply for the redrive queue", set()),
    ],
)
def test_keyword_scan(text: str, flags: set[str]) -> None:
    assert {keyword.flag for keyword in scan_text(text)} == flags


def _context(**kwargs: object) -> IntentContext:
    base: dict[str, object] = {
        "tags": {},
        "comments": (),
        "commits": (),
        "commit_comments": (),
        "failover_records": (),
        "block_location": None,
        "failures": (),
    }
    base.update(kwargs)
    return IntentContext(**base)  # type: ignore[arg-type]


def test_heuristic_levels() -> None:
    assert heuristic_level(regex_hits(_context())) is RiskLevel.NONE
    assert heuristic_level(regex_hits(_context(tags={"Name": "prod-dr-node"}))) is RiskLevel.LOW
    assert heuristic_level(regex_hits(_context(tags={"Role": "cold-standby"}))) is RiskLevel.MEDIUM
    assert heuristic_level(regex_hits(_context(comments=(("a.tf:3", "failover node"),)))) is RiskLevel.MEDIUM
    assert heuristic_level(regex_hits(_context(comments=(("a.tf:3", "do not delete"),)))) is RiskLevel.HIGH
    assert (
        heuristic_level(regex_hits(_context(comments=(("a.tf:3", "compliance archive"),))))
        is RiskLevel.MEDIUM
    )
    both = _context(
        comments=(("a.tf:3", "standby node"),), failover_records=("SECONDARY failover record x A",)
    )
    assert heuristic_level(regex_hits(both)) is RiskLevel.HIGH


# ---------------------------------------------------------------- intent LLM pass

DR = ec2("i-0e9d4c3b2a1f0e5d7", "prod-dr-standby-mumbai", Environment.PROD, region="ap-south-1")
DR_FINDING = finding(DR, FindingType.ZOMBIE_EC2, ActionKind.TEARDOWN, wclass=WorkloadClass.DEAD)
DR_MAPPING = tf_mapping("envs/prod/dr.tf", "aws_instance.dr_standby")


async def test_llm_answer_is_used_and_prompt_is_scrubbed_input() -> None:
    llm = FakeLLM(
        {
            "intent_risk_detected": True,
            "risk_level": "HIGH",
            "flags": ["comment:cold-standby-for-peak-sale"],
            "explanation": "Line 29 says keep warm for Diwali.",
        }
    )
    outcome = await assess_intent(
        vcs=FixtureVCS(),
        repo_dir=SAMPLE_REPO,
        repo_full_name=REPO,
        resource=DR,
        finding=DR_FINDING,
        mapping=DR_MAPPING,
        runtime=None,
        llm=llm,
    )
    assert outcome.llm_status == "used"
    assert outcome.assessment.analyzer == "regex+llm"
    assert outcome.assessment.risk_level is RiskLevel.HIGH
    assert outcome.assessment.flags[0] == "comment:cold-standby-for-peak-sale"
    assert "Diwali/Black-Friday cold failover" in llm.prompts[0]
    assert "envs/prod/dr.tf:" in llm.prompts[0]


async def test_llm_cannot_erase_strong_text_signal() -> None:
    llm = FakeLLM(
        {"intent_risk_detected": False, "risk_level": "NONE", "flags": [], "explanation": "nothing"}
    )
    outcome = await assess_intent(
        vcs=None,
        repo_dir=SAMPLE_REPO,
        repo_full_name=REPO,
        resource=DR,
        finding=DR_FINDING,
        mapping=DR_MAPPING,
        runtime=None,
        llm=llm,
    )
    assert outcome.assessment.risk_level is RiskLevel.MEDIUM
    assert outcome.strong_signal_in_text is True


async def test_llm_failure_falls_back_to_heuristic() -> None:
    outcome = await assess_intent(
        vcs=FixtureVCS(),
        repo_dir=SAMPLE_REPO,
        repo_full_name=REPO,
        resource=DR,
        finding=DR_FINDING,
        mapping=DR_MAPPING,
        runtime=None,
        llm=FakeLLM(error=LLMError("boom")),
    )
    assert outcome.llm_status == "failed"
    assert outcome.assessment.analyzer == "regex+heuristic"
    assert outcome.assessment.risk_level is RiskLevel.HIGH
    assert any(f.source == "intent_analysis" for f in outcome.failures)


async def test_missing_file_is_reported_not_raised() -> None:
    outcome = await assess_intent(
        vcs=None,
        repo_dir=SAMPLE_REPO,
        repo_full_name=REPO,
        resource=DR,
        finding=DR_FINDING,
        mapping=tf_mapping("envs/prod/missing.tf", "aws_instance.dr_standby"),
        runtime=None,
        llm=None,
    )
    assert any(f.source == "repository_file" for f in outcome.failures)
    escape = await assess_intent(
        vcs=None,
        repo_dir=SAMPLE_REPO,
        repo_full_name=REPO,
        resource=DR,
        finding=DR_FINDING,
        mapping=tf_mapping("../../etc/passwd", "aws_instance.dr_standby"),
        runtime=None,
        llm=None,
    )
    assert any(f.source == "repository_file" for f in escape.failures)


@pytest.mark.parametrize("finding_type", [FindingType.GP2_TO_GP3, FindingType.STALE_SNAPSHOT])
def test_configuration_findings_ignore_observation_window(finding_type: FindingType) -> None:
    result = compute_safety_score(replace(BASE, finding_type=finding_type, observation_window_days=0.0))
    window = next(i for i in result.items if i.check == "short_observation_window")
    assert window.impact == 0
