"""Human-intent guardrail (SPEC §7.2).

Collects the human context around a resource — AWS tags, developer comments within 15 lines
above/inside the mapped HCL block, the last 5 commits touching the mapped file and Route53
failover records pointing at the resource — and decides whether low utilization is intentional
(cold standby, peak-season failover, compliance retention, explicit "do not delete").

Two passes:

1. A deterministic regex scan for the SPEC §7.2 keyword list plus explicit instruction phrases.
2. A bounded Claude call (structured output) that verifies whether the comments / commit messages
   imply intentional low utilization. Without an LLM (no key, disabled, or the call failed) a
   deterministic heuristic grades the regex hits instead, labelled ``analyzer="regex+heuristic"``.

The LLM can refine the regex result but never erase a strong textual signal: when a strong keyword
appears in a comment or commit message the final level is at least ``MEDIUM`` (floor rule).
Nothing in this module raises on provider or file errors; failures are reported in
:attr:`IntentOutcome.failures` and the coverage line.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal, Protocol, TypeVar

from pydantic import BaseModel, ConfigDict, Field

from worker.domain import (
    CandidateFinding,
    DiscoveredResource,
    IacMapping,
    IntentAssessment,
    IntentEvidence,
    RiskLevel,
)
from worker.llm.prompts import INTENT_GUARDRAIL
from worker.providers.base import IVCSProvider
from worker.safety.hcl_comments import (
    HclComment,
    comments_from_patch,
    comments_in_window,
    find_block_end,
    lex_hcl,
    locate_block,
)
from worker.safety.models import IntentOutcome, LlmStatus, LookupFailure, RuntimeAnalysis

logger = logging.getLogger(__name__)

COMMENT_LINES_ABOVE: Final = 15
COMMIT_LIMIT: Final = 5
LOOKUP_TIMEOUT_SECONDS: float = 30.0
MAX_PROMPT_SECTION_CHARS: Final = 6000
MAX_FILE_BYTES: Final = 2_000_000

_RISK_ORDER: Final[dict[RiskLevel, int]] = {
    RiskLevel.NONE: 0,
    RiskLevel.LOW: 1,
    RiskLevel.MEDIUM: 2,
    RiskLevel.HIGH: 3,
}

EvidenceSource = Literal["tag", "comment", "commit", "readme"]


@dataclass(frozen=True, slots=True)
class Keyword:
    flag: str  # machine-friendly flag suffix, e.g. "diwali"
    pattern: re.Pattern[str]
    strong: bool  # implies intentional low utilization on its own (standby / peak / keep)
    instruction: bool = False  # an explicit human instruction ("do not downsize")


def _kw(flag: str, pattern: str, *, strong: bool, instruction: bool = False) -> Keyword:
    return Keyword(flag, re.compile(pattern, re.IGNORECASE), strong, instruction)


# SPEC §7.2 keyword list (dr, disaster, standby, failover, compliance, audit, pci, hipaa, sox,
# black-friday, diwali, bfcm, do-not-delete, finops-ignore) plus explicit instruction phrases.
# Word boundaries keep "address", "drain" or "soxhlet" from matching.
KEYWORDS: Final[tuple[Keyword, ...]] = (
    _kw(
        "do-not-delete",
        r"\bdo[-_\s]+not[-_\s]+(?:delete|destroy|downsize|downscale|resize|stop|terminate|remove|shut\s*down)\b"
        r"|\bdon'?t[-_\s]+(?:delete|destroy|downsize|resize|stop|terminate|remove)\b"
        r"|\bnever[-_\s]+(?:delete|destroy|downsize|stop|terminate)\b",
        strong=True,
        instruction=True,
    ),
    _kw(
        "keep-warm",
        r"\bkeep(?:ing)?[-_\s]+(?:\w+[-_\s]+)?(?:warm|running|alive|online)\b",
        strong=True,
        instruction=True,
    ),
    _kw("finops-ignore", r"\bfinops[-_]ignore\b", strong=True, instruction=True),
    _kw("cold-standby", r"\b(?:cold|warm|hot)[-_\s]?standby\b", strong=True),
    _kw("standby", r"\bstandby\b", strong=True),
    _kw("failover", r"\bfail[-_\s]?over\b", strong=True),
    _kw("disaster-recovery", r"\bdisaster(?:[-_\s]?recovery)?\b", strong=True),
    _kw("dr", r"(?<![A-Za-z0-9])dr(?![A-Za-z0-9])", strong=True),
    _kw("black-friday", r"\bblack[-_\s]?friday\b", strong=True),
    _kw("diwali", r"\bdiwali\b", strong=True),
    _kw("bfcm", r"\bbfcm\b", strong=True),
    _kw("compliance", r"\bcompliance\b", strong=False),
    _kw("audit", r"\baudit(?:s|ing|or|ors)?\b", strong=False),
    _kw("pci", r"\bpci(?:[-_\s]?dss)?\b", strong=False),
    _kw("hipaa", r"\bhipaa\b", strong=False),
    _kw("sox", r"\bsox\b", strong=False),
)

# Tag keys whose values are free-form names: a keyword there is a weak hint (LOW), not intent.
NAME_TAG_KEYS: Final = frozenset({"name", "service", "application", "app", "project", "owner"})


@dataclass(frozen=True, slots=True)
class KeywordHit:
    source: EvidenceSource | Literal["route53"]
    keyword: Keyword
    text: str  # the line that matched (trimmed)
    location: str | None
    tag_key: str | None = None


@dataclass(frozen=True, slots=True)
class IntentContext:
    """The raw human context gathered for one resource (also used to build the LLM prompt)."""

    tags: dict[str, str]
    comments: tuple[tuple[str, str], ...]  # (location, text)
    commits: tuple[tuple[str, str], ...]  # (short sha, message)
    commit_comments: tuple[tuple[str, str], ...]  # (location, text) added by commits in the window
    failover_records: tuple[str, ...]  # descriptions of SECONDARY failover records
    block_location: str | None  # "envs/prod/dr.tf:39-90"
    failures: tuple[LookupFailure, ...]


class IntentLLMAnswer(BaseModel):
    """Structured output of the ``intent_guardrail`` prompt."""

    model_config = ConfigDict(extra="ignore")

    intent_risk_detected: bool
    risk_level: Literal["NONE", "LOW", "MEDIUM", "HIGH"]
    flags: list[str] = Field(default_factory=list, max_length=12)
    explanation: str = Field(default="", max_length=1200)


_T = TypeVar("_T", bound=BaseModel)


class StructuredLLM(Protocol):
    async def structured(self, *, system: str, user: str, schema: type[_T], max_tokens: int = 1024) -> _T: ...


# ======================================================================================
# Regex scan
# ======================================================================================


def scan_text(text: str) -> list[Keyword]:
    """Return the keywords present in ``text`` (each at most once, in declaration order).

    ``cold-standby`` subsumes the plain ``standby`` hit and ``do-not-delete`` subsumes nothing.
    """
    found = [keyword for keyword in KEYWORDS if keyword.pattern.search(text)]
    flags = {keyword.flag for keyword in found}
    if "cold-standby" in flags:
        found = [keyword for keyword in found if keyword.flag != "standby"]
    return found


def _scan_lines(
    text: str, *, source: EvidenceSource, location: str | None, tag_key: str | None = None
) -> list[KeywordHit]:
    hits: list[KeywordHit] = []
    seen: set[str] = set()
    for line in text.splitlines() or [text]:
        for keyword in scan_text(line):
            if keyword.flag in seen:
                continue
            seen.add(keyword.flag)
            hits.append(KeywordHit(source, keyword, line.strip()[:300], location, tag_key))
    # Phrases broken across lines ("Diwali /\n Black-Friday") are caught on the joined text.
    joined = " ".join(part.strip() for part in text.splitlines())
    for keyword in scan_text(joined):
        if keyword.flag not in seen:
            seen.add(keyword.flag)
            hits.append(KeywordHit(source, keyword, joined[:300], location, tag_key))
    return hits


def regex_hits(context: IntentContext) -> list[KeywordHit]:
    hits: list[KeywordHit] = []
    for key, value in sorted(context.tags.items()):
        hits.extend(_scan_lines(f"{key}={value}", source="tag", location=f"tag:{key}", tag_key=key))
    for location, text in context.comments:
        hits.extend(_scan_lines(text, source="comment", location=location))
    for sha, message in context.commits:
        hits.extend(_scan_lines(message, source="commit", location=sha))
    for location, text in context.commit_comments:
        hits.extend(_scan_lines(text, source="commit", location=location))
    for description in context.failover_records:
        failover = next(keyword for keyword in KEYWORDS if keyword.flag == "failover")
        hits.append(KeywordHit("route53", failover, description, "route53"))
    return hits


def _hit_level(hit: KeywordHit) -> RiskLevel:
    if hit.source in ("comment", "commit"):
        if hit.keyword.instruction:
            return RiskLevel.HIGH
        return RiskLevel.MEDIUM
    if hit.source == "route53":
        return RiskLevel.MEDIUM
    # tags
    if hit.keyword.flag == "finops-ignore":
        return RiskLevel.HIGH
    if not hit.keyword.strong:
        return RiskLevel.LOW
    if (hit.tag_key or "").lower() in NAME_TAG_KEYS:
        return RiskLevel.LOW
    return RiskLevel.MEDIUM


def heuristic_level(hits: Sequence[KeywordHit]) -> RiskLevel:
    """Deterministic grading of regex hits (used when no LLM is available).

    * explicit instruction in a comment/commit ("do not downsize", "keep warm") → HIGH
    * strong signals from two independent sources (e.g. comment + Route53 SECONDARY record,
      or a ``Role=cold-standby`` tag + commit) or ≥2 distinct strong keywords in text → HIGH
    * a single strong keyword in text, a strong non-name tag, or a SECONDARY failover record → MEDIUM
    * compliance/audit-style keywords or keywords only inside name tags → LOW (MEDIUM in text)
    """
    if not hits:
        return RiskLevel.NONE
    level = max((_hit_level(hit) for hit in hits), key=_RISK_ORDER.__getitem__)
    strong_sources = {
        "text" if hit.source in ("comment", "commit") else hit.source
        for hit in hits
        if hit.keyword.strong and _hit_level(hit) is not RiskLevel.LOW
    }
    strong_text_flags = {
        hit.keyword.flag for hit in hits if hit.keyword.strong and hit.source in ("comment", "commit")
    }
    if len(strong_sources) >= 2 or len(strong_text_flags) >= 2:
        level = RiskLevel.HIGH
    return level


def _flag_for(hit: KeywordHit) -> str:
    if hit.source == "tag":
        return f"tag:{hit.tag_key}={hit.keyword.flag}"
    if hit.source == "route53":
        return "route53:failover-secondary"
    return f"{hit.source}:{hit.keyword.flag}"


def _dedup(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _hits_explanation(hits: Sequence[KeywordHit], level: RiskLevel) -> str:
    if not hits:
        return "No tags, comments, commit messages or failover records indicate intentional low utilization."
    ranked = sorted(
        hits,
        key=lambda hit: (-_RISK_ORDER[_hit_level(hit)], 0 if hit.source in ("comment", "commit") else 1),
    )
    parts: list[str] = []
    for hit in ranked[:3]:
        where = {
            "comment": f"Comment at {hit.location}",
            "commit": f"Commit {hit.location}",
            "tag": f"Tag {hit.tag_key}",
            "route53": "Route53",
            "readme": f"README {hit.location}",
        }[hit.source]
        parts.append(f'{where}: "{_clip(hit.text, 140)}"')
    return f"{level.value} intent risk (regex+heuristic). " + "; ".join(parts) + "."


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


# ======================================================================================
# Evidence collection
# ======================================================================================


async def _bounded(awaitable: Any) -> Any:
    async with asyncio.timeout(LOOKUP_TIMEOUT_SECONDS):
        return await awaitable


def _read_text(path: Path) -> str:
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"file larger than {MAX_FILE_BYTES} bytes")
    return path.read_text(encoding="utf-8", errors="replace")


def _safe_repo_path(repo_dir: Path, file_path: str) -> Path:
    root = repo_dir.resolve()
    candidate = (root / file_path.replace("\\", "/").lstrip("/")).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("mapped file path escapes the repository")
    return candidate


def _comment_location(file_path: str, comment: HclComment) -> str:
    if comment.start_line == comment.end_line:
        return f"{file_path}:{comment.start_line}"
    return f"{file_path}:{comment.start_line}-{comment.end_line}"


async def _collect_comments(
    repo_dir: Path | None, mapping: IacMapping
) -> tuple[list[tuple[str, str]], tuple[int, int] | None, LookupFailure | None]:
    file_path = mapping.file_path
    if repo_dir is None or not file_path:
        return [], None, None
    try:
        path = _safe_repo_path(repo_dir, file_path)
        text = await asyncio.to_thread(_read_text, path)
    except (OSError, ValueError) as exc:
        logger.warning("intent guardrail could not read mapped file: %s", type(exc).__name__)
        return [], None, LookupFailure("repository_file", f"{file_path}: {type(exc).__name__}")
    lex = lex_hcl(text)
    window: tuple[int, int] | None = None
    if mapping.line_start:
        end = mapping.line_end or find_block_end(lex, mapping.line_start) or mapping.line_start
        window = (mapping.line_start, max(end, mapping.line_start))
    elif mapping.tf_address:
        window = locate_block(text, lex, mapping.tf_address)
    if window is None:
        return [], None, LookupFailure("repository_file", f"block not located in {file_path}")
    comments = comments_in_window(
        lex, line_start=window[0], line_end=window[1], lines_above=COMMENT_LINES_ABOVE
    )
    return [(_comment_location(file_path, comment), comment.text) for comment in comments], window, None


async def _collect_commits(
    vcs: IVCSProvider | None,
    repo_full_name: str | None,
    file_path: str | None,
    window: tuple[int, int] | None,
) -> tuple[list[tuple[str, str]], list[tuple[str, str]], LookupFailure | None]:
    if vcs is None or not repo_full_name or not file_path:
        return [], [], None
    try:
        raw = await _bounded(vcs.get_recent_commits(repo_full_name, file_path, limit=COMMIT_LIMIT))
    except Exception as exc:  # provider/git errors degrade, never crash the scan
        logger.warning("intent guardrail commit lookup failed: %s", type(exc).__name__)
        return [], [], LookupFailure("commit_history", f"{type(exc).__name__}")
    if not isinstance(raw, list):
        return [], [], LookupFailure("commit_history", f"unexpected payload {type(raw).__name__}")
    messages: list[tuple[str, str]] = []
    patch_comments: list[tuple[str, str]] = []
    for item in raw[:COMMIT_LIMIT]:
        if not isinstance(item, dict):
            continue
        sha = str(item.get("sha") or "")[:8] or "unknown"
        message = str(item.get("message") or "").strip()
        if message:
            messages.append((sha, message))
        patch = item.get("patch")
        if window is None or not isinstance(patch, str) or not patch:
            continue
        # Only comments the commit added inside the target block's window describe the target.
        low = max(1, window[0] - COMMENT_LINES_ABOVE)
        for comment in comments_from_patch(patch):
            lines = [line for line in comment.lines if line.line and low <= line.line <= window[1]]
            if lines:
                text = "\n".join(line.text for line in lines)
                patch_comments.append((f"{sha}:{file_path}:{lines[0].line}", text))
    return messages, patch_comments, None


def _failover_records(runtime: RuntimeAnalysis | None) -> list[str]:
    if runtime is None:
        return []
    out: list[str] = []
    for status in runtime.route53_records:
        record = status.dependency
        if (record.failover or "").strip().upper() == "SECONDARY":
            ident = f" ({record.set_identifier})" if record.set_identifier else ""
            out.append(f"SECONDARY failover record {record.name} {record.type}{ident}")
    return out


async def gather_intent_context(
    *,
    vcs: IVCSProvider | None,
    repo_dir: Path | None,
    repo_full_name: str | None,
    resource: DiscoveredResource,
    mapping: IacMapping,
    runtime: RuntimeAnalysis | None,
) -> IntentContext:
    comments, window, file_failure = await _collect_comments(repo_dir, mapping)
    commits, commit_comments, commit_failure = await _collect_commits(
        vcs, repo_full_name, mapping.file_path if mapping.mode == "terraform" else None, window
    )
    block_location = None
    if mapping.file_path and window is not None:
        block_location = f"{mapping.file_path}:{window[0]}-{window[1]}"
    return IntentContext(
        tags=dict(resource.tags),
        comments=tuple(comments),
        commits=tuple(commits),
        commit_comments=tuple(commit_comments),
        failover_records=tuple(_failover_records(runtime)),
        block_location=block_location,
        failures=tuple(item for item in (file_failure, commit_failure) if item is not None),
    )


# ======================================================================================
# LLM pass
# ======================================================================================


def _section(lines: Sequence[str]) -> str:
    text = "\n".join(lines) if lines else "(none)"
    return (
        text if len(text) <= MAX_PROMPT_SECTION_CHARS else text[:MAX_PROMPT_SECTION_CHARS] + "\n[truncated]"
    )


def build_llm_prompt(context: IntentContext, resource: DiscoveredResource, finding: CandidateFinding) -> str:
    resource_text = json.dumps(
        {
            "type": resource.resource_type.value,
            "name": resource.name,
            "environment": resource.environment.value,
            "region": resource.region,
            "workload_class": finding.workload_class.value,
            "block": context.block_location,
        },
        sort_keys=True,
    )
    action = f"{finding.recommended_action.action.value}: {finding.recommended_action.summary}"
    tags = [f"{key}={value}" for key, value in sorted(context.tags.items())]
    tags.extend(f"(route53) {item}" for item in context.failover_records)
    code = [f"[{location}]\n{text}" for location, text in context.comments]
    code.extend(f"[commit {location}]\n{text}" for location, text in context.commit_comments)
    commits = [f"[{sha}] {message}" for sha, message in context.commits]
    return INTENT_GUARDRAIL.render_user(
        resource=resource_text,
        action=action,
        tags=_section(tags),
        code=_section(code),
        commits=_section(commits),
    )


async def _llm_assess(
    llm: StructuredLLM, context: IntentContext, resource: DiscoveredResource, finding: CandidateFinding
) -> IntentLLMAnswer:
    prompt = build_llm_prompt(context, resource, finding)
    answer = await llm.structured(
        system=INTENT_GUARDRAIL.system, user=prompt, schema=IntentLLMAnswer, max_tokens=600
    )
    logger.info("intent guardrail %s answered %s", INTENT_GUARDRAIL.id, answer.risk_level)
    return answer


# ======================================================================================
# Entry point
# ======================================================================================


def _evidence(hits: Sequence[KeywordHit], context: IntentContext) -> list[IntentEvidence]:
    out: list[IntentEvidence] = []
    seen: set[tuple[str, str | None]] = set()
    for hit in hits:
        if hit.source == "route53":
            continue  # reported through flags; IntentEvidence has no Route53 source
        key = (hit.source, hit.location)
        if key in seen:
            continue
        seen.add(key)
        out.append(IntentEvidence(source=hit.source, text=_clip(hit.text, 300), location=hit.location))
    if not out and context.comments:
        location, text = context.comments[0]
        out.append(IntentEvidence(source="comment", text=_clip(text, 300), location=location))
    return out[:12]


def _coverage(context: IntentContext) -> str:
    where = f" near {context.block_location}" if context.block_location else ""
    parts = [
        f"{len(context.tags)} tags",
        f"{len(context.comments)} comments{where}",
        f"{len(context.commits)} commits",
    ]
    if context.failover_records:
        parts.append(f"{len(context.failover_records)} Route53 failover records")
    return ", ".join(parts)


async def assess_intent(
    *,
    vcs: IVCSProvider | None,
    repo_dir: Path | None,
    repo_full_name: str | None,
    resource: DiscoveredResource,
    finding: CandidateFinding,
    mapping: IacMapping,
    runtime: RuntimeAnalysis | None,
    llm: StructuredLLM | None,
) -> IntentOutcome:
    """Run the intent guardrail for one finding. Never raises on provider / LLM errors."""
    context = await gather_intent_context(
        vcs=vcs,
        repo_dir=repo_dir,
        repo_full_name=repo_full_name,
        resource=resource,
        mapping=mapping,
        runtime=runtime,
    )
    hits = regex_hits(context)
    regex_level = heuristic_level(hits)
    strong_in_text = any(hit.keyword.strong and hit.source in ("comment", "commit") for hit in hits)
    regex_flags = _dedup([_flag_for(hit) for hit in hits])
    evidence = _evidence(hits, context)
    failures = list(context.failures)

    has_text = bool(context.comments or context.commits or context.commit_comments)
    llm_status: LlmStatus
    answer: IntentLLMAnswer | None = None
    if llm is None:
        llm_status = "disabled"
    elif not has_text and not hits:
        llm_status = "no_evidence"
    else:
        try:
            answer = await _llm_assess(llm, context, resource, finding)
            llm_status = "used"
        except Exception as exc:  # LLMError, timeouts, validation: fall back to the heuristic
            logger.warning("intent guardrail LLM pass failed: %s", type(exc).__name__)
            failures.append(LookupFailure("intent_analysis", f"LLM pass failed: {type(exc).__name__}"))
            llm_status = "failed"

    if answer is not None:
        level = RiskLevel(answer.risk_level)
        if strong_in_text and _RISK_ORDER[level] < _RISK_ORDER[RiskLevel.MEDIUM]:
            level = RiskLevel.MEDIUM
        flags = _dedup([*answer.flags, *regex_flags])
        explanation = answer.explanation.strip() or _hits_explanation(hits, level)
        if level is not RiskLevel(answer.risk_level):
            explanation += " (raised to MEDIUM: a strong keyword appears in a comment or commit message)"
        assessment = IntentAssessment(
            intent_risk_detected=level is not RiskLevel.NONE
            and (answer.intent_risk_detected or strong_in_text),
            risk_level=level,
            flags=flags[:16],
            explanation=explanation,
            evidence=evidence,
            analyzer="regex+llm",
        )
    else:
        level = regex_level
        assessment = IntentAssessment(
            intent_risk_detected=_RISK_ORDER[level] >= _RISK_ORDER[RiskLevel.MEDIUM],
            risk_level=level,
            flags=regex_flags[:16],
            explanation=_hits_explanation(hits, level),
            evidence=evidence,
            analyzer="regex" if llm_status == "no_evidence" else "regex+heuristic",
        )
    return IntentOutcome(
        assessment=assessment,
        regex_level=regex_level,
        strong_signal_in_text=strong_in_text,
        coverage=_coverage(context),
        failures=tuple(failures),
        llm_status=llm_status,
    )
