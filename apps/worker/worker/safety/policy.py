"""Policy engine: score → finding status and PR eligibility (SPEC §7.3, CONTRACTS §2.6).

Rules, in order:

1. A protected tag (``policy.protected_tags``, default ``finops-ignore=true``) → ``ignored_by_policy``;
   no PR of any kind, the score is informational only.
2. ``S < policy.min_safety_score_manual_pr`` (0.85) or any blocking check → ``blocked_safety``. A human
   may still override and open a draft PR when the action is automatable (``manual_pr_allowed``).
3. Stateful databases (RDS) never receive a destroy PR → ``blocked_safety`` and no PR at all.
4. ``auto_pr_eligible`` requires: status open, ``S ≥ policy.min_safety_score_auto_pr``, the finding
   type in ``policy.auto_pr_enabled_types`` and not (env=prod and ``prod_requires_manual_approval``).
5. Non-automatable actions (runbooks, advisories) and ClickOps resources never get a PR:
   ``manual_pr_allowed=False``.
"""

from __future__ import annotations

from collections.abc import Mapping

from worker.domain import Environment, FindingStatus, PolicyConfig, ResourceType, SafetyBreakdownItem
from worker.safety.models import PolicyDecision, PolicyInputs
from worker.safety.scoring import ScoreResult, compute_safety_score


def _milli(value: float) -> int:
    return round(value * 1000)


def find_protected_tag(tags: Mapping[str, str], protected: Mapping[str, str]) -> tuple[str, str] | None:
    """Return the first ``(key, value)`` resource tag that matches a protected tag (case-insensitive)."""
    lowered = {key.strip().lower(): (key, value) for key, value in tags.items()}
    for key, expected in protected.items():
        match = lowered.get(key.strip().lower())
        if match is None:
            continue
        actual_key, actual_value = match
        if expected.strip() in ("", "*") or actual_value.strip().lower() == expected.strip().lower():
            return actual_key, actual_value
    return None


def decide(inputs: PolicyInputs, policy: PolicyConfig, score: ScoreResult | None = None) -> PolicyDecision:
    """Combine the §7.3 score with the organisation policy into a :class:`PolicyDecision`."""
    result = score or compute_safety_score(inputs)
    breakdown: list[SafetyBreakdownItem] = list(result.items)
    blocked_reasons: list[str] = []
    auto_reasons: list[str] = []

    protected = find_protected_tag(inputs.tags, policy.protected_tags)
    stateful_destroy = inputs.resource_type is ResourceType.RDS_INSTANCE and result.teardown
    manual_allowed = inputs.automatable and inputs.mapping_mode == "terraform" and not stateful_destroy

    if protected is not None:
        key, value = protected
        breakdown.insert(
            0,
            SafetyBreakdownItem(
                check="protected_tag",
                impact=0.0,
                detail=f"Tag {key}={value} matches a protected tag: resource skipped by policy.",
                passed=False,
                blocking=True,
            ),
        )
        return PolicyDecision(
            safety_score=result.safety_score,
            score_milli=result.score_milli,
            breakdown=tuple(breakdown),
            status=FindingStatus.IGNORED_BY_POLICY,
            blocked_reasons=(f"protected tag {key}={value}",),
            auto_pr_eligible=False,
            manual_pr_allowed=False,
            teardown=result.teardown,
            intent_deducted=result.intent_deducted,
            protected_tag=protected,
            auto_pr_reasons=("resource is excluded by a protected tag",),
        )

    if stateful_destroy:
        breakdown.append(
            SafetyBreakdownItem(
                check="stateful_db_destroy",
                impact=0.0,
                detail=(
                    "Stateful databases never receive an automated destroy PR (snapshot + stop runbook only)."
                ),
                passed=False,
                blocking=True,
            )
        )

    for item in breakdown:
        if item.blocking:
            blocked_reasons.append(item.detail)
    manual_threshold = _milli(policy.min_safety_score_manual_pr)
    if result.score_milli < manual_threshold:
        blocked_reasons.append(
            f"Safety score {result.safety_score:.3f} < {policy.min_safety_score_manual_pr:.2f} "
            "(manual PR threshold)."
        )
    status = FindingStatus.BLOCKED_SAFETY if blocked_reasons else FindingStatus.OPEN

    if not inputs.automatable:
        auto_reasons.append("action is a runbook/advisory, not an automatable code change")
    elif inputs.mapping_mode != "terraform":
        auto_reasons.append("resource is not managed by Terraform")
    if stateful_destroy:
        auto_reasons.append("stateful database destroy is never automated")
    if status is FindingStatus.BLOCKED_SAFETY:
        auto_reasons.append("blocked by the safety gate")
    if result.score_milli < _milli(policy.min_safety_score_auto_pr):
        auto_reasons.append(
            f"safety score {result.safety_score:.3f} < {policy.min_safety_score_auto_pr:.2f} "
            "(auto-PR threshold)"
        )
    if inputs.finding_type.value not in policy.auto_pr_enabled_types:
        auto_reasons.append(f"{inputs.finding_type.value} is not in auto_pr_enabled_types")
    if inputs.environment is Environment.PROD and policy.prod_requires_manual_approval:
        auto_reasons.append("production changes require manual approval")
    auto_eligible = manual_allowed and not auto_reasons

    return PolicyDecision(
        safety_score=result.safety_score,
        score_milli=result.score_milli,
        breakdown=tuple(breakdown),
        status=status,
        blocked_reasons=tuple(blocked_reasons),
        auto_pr_eligible=auto_eligible,
        manual_pr_allowed=manual_allowed,
        teardown=result.teardown,
        intent_deducted=result.intent_deducted,
        protected_tag=None,
        auto_pr_reasons=tuple(auto_reasons),
    )
