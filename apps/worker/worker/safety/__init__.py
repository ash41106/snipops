"""Safety gate (SPEC §7): blast radius, intent guardrail, §7.3 score and policy decisions.

Public entry point: :func:`evaluate_finding` (CONTRACTS §2.6).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from worker.domain import (
    CandidateFinding,
    DiscoveredResource,
    Environment,
    FindingType,
    IacMapping,
    PolicyConfig,
    ResourceType,
    SafetyEvaluation,
)
from worker.iac.context import IacContext
from worker.llm.client import get_llm_client
from worker.providers.base import ICloudProvider, IVCSProvider
from worker.safety.blast_radius import (
    analyze_runtime_dependencies,
    analyze_static_dependencies,
    build_blast_radius_graph,
    ensure_utc,
)
from worker.safety.intent_guardrail import StructuredLLM, assess_intent
from worker.safety.models import PolicyDecision, PolicyInputs
from worker.safety.policy import decide, find_protected_tag
from worker.safety.scoring import compute_safety_score

__all__ = ["evaluate_finding", "resolve_environment"]

logger = logging.getLogger(__name__)

_ENV_TAG_KEYS = ("environment", "env", "stage")
_ENV_WORDS: dict[str, Environment] = {
    "prod": Environment.PROD,
    "production": Environment.PROD,
    "prd": Environment.PROD,
    "staging": Environment.STAGING,
    "stage": Environment.STAGING,
    "stg": Environment.STAGING,
    "dev": Environment.DEV,
    "development": Environment.DEV,
}


def _env_from_tags(tags: Mapping[str, str]) -> Environment | None:
    for key, value in tags.items():
        if key.strip().lower() in _ENV_TAG_KEYS:
            env = _ENV_WORDS.get(value.strip().lower())
            if env is not None:
                return env
    return None


def _env_from_path(file_path: str | None) -> Environment | None:
    if not file_path:
        return None
    for segment in file_path.replace("\\", "/").lower().split("/")[:-1]:
        env = _ENV_WORDS.get(segment)
        if env is not None:
            return env
    return None


def resolve_environment(resource: DiscoveredResource, mapping: IacMapping) -> tuple[Environment, str]:
    """Environment for scoring plus where it came from ("tag", "path", "tag+path", "name", "unknown").

    Production wins: a resource whose tag *or* IaC path says prod is scored as prod (§7.3 "tag or path").
    """
    tag_env = _env_from_tags(resource.tags)
    path_env = _env_from_path(mapping.file_path if mapping.mode == "terraform" else None)
    if Environment.PROD in (tag_env, path_env):
        sources = [name for name, env in (("tag", tag_env), ("path", path_env)) if env is Environment.PROD]
        return Environment.PROD, "+".join(sources)
    if tag_env is not None:
        return tag_env, "tag"
    if path_env is not None:
        return path_env, "path"
    if resource.environment is not Environment.UNKNOWN:
        return resource.environment, "name"
    return Environment.UNKNOWN, "unknown"


def _memory_available(resource: DiscoveredResource, finding: CandidateFinding) -> bool | None:
    if finding.memory_metric_available is not None:
        return finding.memory_metric_available
    if finding.rightsizing is not None:
        return finding.rightsizing.memory_metric_available
    if finding.analysis is not None:
        return finding.analysis.has_memory_metric
    if resource.resource_type is ResourceType.RDS_INSTANCE:
        return True  # FreeableMemory is a native RDS metric
    flag = resource.specs.get("has_memory_metric")
    return bool(flag) if isinstance(flag, bool) else None


def _resolve_llm(iac_ctx: IacContext) -> StructuredLLM | None:
    if iac_ctx.llm is not None:
        return iac_ctx.llm
    try:
        return get_llm_client()
    except Exception as exc:  # misconfigured client must never break the safety gate
        logger.warning("LLM client unavailable for the intent guardrail: %s", type(exc).__name__)
        return None


def _to_evaluation(decision: PolicyDecision, **extra: Any) -> SafetyEvaluation:
    return SafetyEvaluation(
        safety_score=decision.safety_score,
        breakdown=list(decision.breakdown),
        status=decision.status,
        blocked_reasons=list(decision.blocked_reasons),
        auto_pr_eligible=decision.auto_pr_eligible,
        manual_pr_allowed=decision.manual_pr_allowed,
        **extra,
    )


async def evaluate_finding(
    *,
    cloud: ICloudProvider,
    vcs: IVCSProvider | None,
    iac_ctx: IacContext,
    resource: DiscoveredResource,
    finding: CandidateFinding,
    mapping: IacMapping,
    policy: PolicyConfig,
    now: datetime,
    cloudtrail_events: list[dict[str, Any]] | None = None,
) -> SafetyEvaluation:
    """Run the full safety gate for one finding (CONTRACTS §2.6, SPEC §7)."""
    now = ensure_utc(now)
    environment, env_source = resolve_environment(resource, mapping)
    static = analyze_static_dependencies(mapping)
    protected = find_protected_tag(resource.tags, policy.protected_tags)

    runtime = None
    intent = None
    if protected is None:
        runtime = await analyze_runtime_dependencies(
            cloud=cloud, resource=resource, now=now, cloudtrail_events=cloudtrail_events
        )
        intent = await assess_intent(
            vcs=vcs,
            repo_dir=iac_ctx.repo_dir,
            repo_full_name=iac_ctx.repo_full_name or mapping.repo,
            resource=resource,
            finding=finding,
            mapping=mapping,
            runtime=runtime,
            llm=_resolve_llm(iac_ctx),
        )

    action = finding.recommended_action
    inputs = PolicyInputs(
        resource_id=resource.resource_id,
        resource_type=resource.resource_type,
        environment=environment,
        environment_source=env_source,
        tags=dict(resource.tags),
        finding_type=finding.finding_type,
        action=action.action,
        action_summary=action.summary,
        destructive=action.destructive,
        automatable=action.automatable and finding.finding_type is not FindingType.BURSTY_EC2_ADVISORY,
        memory_metric_available=_memory_available(resource, finding),
        observation_window_days=finding.observation_window_days,
        mapping_mode=mapping.mode,
        mapping_tier=mapping.tier,
        mapping_resolver=mapping.resolver,
        mapping_address=mapping.tf_address,
        mapping_file=mapping.file_path,
        mapping_line=mapping.line_start,
        mapping_confidence=mapping.confidence,
        patch_op_count=len(mapping.patch_plan),
        static=static,
        runtime=runtime,
        intent=intent,
    )
    score = compute_safety_score(inputs)
    decision = decide(inputs, policy, score)
    graph = build_blast_radius_graph(
        resource=resource,
        finding=finding,
        mapping=mapping,
        static=static,
        runtime=runtime,
        intent=intent,
        decision=decision,
    )
    extra: dict[str, Any] = {"graph": graph}
    if intent is not None:
        extra["intent"] = intent.assessment
    if runtime is not None:
        extra["runtime"] = runtime.summary
    logger.info(
        "safety gate %s %s: S=%.3f status=%s auto=%s",
        resource.resource_id,
        finding.finding_type.value,
        decision.safety_score,
        decision.status.value,
        decision.auto_pr_eligible,
    )
    return _to_evaluation(decision, **extra)
