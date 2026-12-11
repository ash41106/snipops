"""Pull-request title/body rendering (SPEC §8.6).

Fully deterministic. An optional LLM-written summary paragraph can be generated separately with
:func:`generate_summary` (validated, must not introduce numbers) and passed to :func:`build_pr`.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from worker.domain import (
    DiscoveredResource,
    EvaluatedFinding,
    SeriesStats,
    ValidationReport,
)

logger = logging.getLogger(__name__)

_ARROW = "→"
_MINUS = "−"


def _money(v: float) -> str:
    return f"${v:,.2f}"


def _find_stats(finding: EvaluatedFinding, *needles: str) -> SeriesStats | None:
    analysis = finding.candidate.analysis
    if analysis is None:
        return None
    for key, stats in analysis.stats.items():
        low = key.lower()
        if any(n in low for n in needles):
            return stats
    return None


def _human_bytes(value: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if abs(value) < 1000:
            return f"{value:.1f} {unit}"
        value /= 1000
    return f"{value:.1f} TB"


def _stat_cells(s: SeriesStats | None, fmt: Callable[[float], str] = "{:.2f}".format) -> list[str]:
    if s is None:
        return ["n/a"] * 6
    return [fmt(x) for x in (s.mean, s.p95, s.p99, s.p999, s.max)] + [f"{s.window_days:.0f}d"]


def _per_month(v: float) -> str:
    """Whole dollars from $10 up; cents below, so $0.40 never reads as $0."""
    return f"${v:,.0f}/mo" if v >= 10 else f"${v:,.2f}/mo"


def _title(finding: EvaluatedFinding, resource: DiscoveredResource, shared: int = 0, savings: float | None = None) -> str:
    c = finding.candidate
    name = resource.name or resource.resource_id
    if shared:
        name += f" +{shared} more"
    a = c.recommended_action
    # Compare like with like: the first attribute the action changes, read on both sides.
    key = next((k for k in a.target if k in a.current), None)
    cur = a.current.get(key) if key else None
    tgt = a.target.get(key) if key else None
    delta = f"({_MINUS}{_per_month(c.monthly_savings_usd if savings is None else savings)})"
    if cur is not None and tgt is not None:
        return f"finops: {a.action.value.replace('_', ' ')} {name} {cur} {_ARROW} {tgt} {delta}"
    return f"finops: {a.summary} on {name} {delta}"


def _shared_section(resource: DiscoveredResource, shared: list[dict[str, Any]], total: float) -> str:
    rows = [f"| `{resource.resource_id}` | {resource.name or ''} |"]
    rows += [f"| `{x['resource_id']}` | {x.get('name') or ''} |" for x in shared]
    return (
        f"This line is shared by {len(shared) + 1} resources (a `count` / `for_each` loop or a module called "
        f"in a loop), so this change applies to all of them. Combined savings: {_money(total)}/mo.\n\n"
        "| Resource | Name |\n|---|---|\n" + "\n".join(rows) + "\n"
    )


def _badge(label: str, status: str) -> str:
    color = {"passed": "brightgreen", "failed": "red", "skipped": "lightgrey"}[status]
    text = quote(label.replace("-", "--").replace(" ", "_"), safe="_")
    return f"![{label}: {status}](https://img.shields.io/badge/{text}-{status}-{color})"


def _validation_section(v: ValidationReport) -> str:
    rows = [f"**Overall:** {'passed' if v.passed else 'failed'} (primary runner: `{v.runner}`)", ""]
    seen: dict[str, str] = {}
    for step in v.steps:
        label = step.name.replace("_", " ")
        # A failed step wins over passed/skipped for the same name; skipped never shows as passed.
        prev = seen.get(label)
        if prev is None or step.status == "failed" or (prev == "skipped" and step.status == "passed"):
            seen[label] = step.status
    rows.append(" ".join(_badge(k, s) for k, s in seen.items()))
    rows += ["", "| Step | Runner | Status | Duration |", "|---|---|---|---|"]
    for step in v.steps:
        rows.append(f"| {step.name} | {step.runner} | {step.status} | {step.duration_ms} ms |")
    return "\n".join(rows)


def _telemetry_section(finding: EvaluatedFinding) -> str:
    c = finding.candidate
    rows = [
        "| Metric | Avg | P95 | P99 | P99.9 | Max | Window |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, needles in (
        ("CPU (%)", ("cpu",)),
        ("Memory (%)", ("mem_used",)),
        ("Network", ("network", "bytes")),
        ("Connections", ("connection",)),
    ):
        stats = _find_stats(finding, *needles)
        cells = _stat_cells(stats, _human_bytes) if label == "Network" else _stat_cells(stats)
        rows.append(f"| {label} | " + " | ".join(cells) + " |")
    # RDS publishes free memory in bytes, not a used percentage: it gets its own row and unit.
    freeable = _find_stats(finding, "freeablememory")
    if freeable is not None:
        rows.append("| Freeable memory | " + " | ".join(_stat_cells(freeable, _human_bytes)) + " |")
    notes: list[str] = []
    a = c.analysis
    if a is not None:
        notes.append(f"- Workload classification: **{a.workload_class.value}**")
        notes += [f"- {r}" for r in a.reasons]
        cp = a.changepoints.latest_drop if a.changepoints else None
        if cp is not None:
            notes.append(
                f"- Changepoint: level shifted {cp.mean_before:.2f} {_ARROW} {cp.mean_after:.2f} "
                f"({cp.relative_change * 100:+.0f}%) at {cp.timestamp.date().isoformat()}"
            )
        elif a.changepoints is not None:
            notes.append("- Changepoint: none detected in the window")
        cpu = _find_stats(finding, "cpu")
        if cpu is not None:
            if cpu.daily_seasonal_strength is not None:
                notes.append(f"- Daily seasonality strength: {cpu.daily_seasonal_strength:.2f}")
            if cpu.weekly_seasonal_strength is not None:
                notes.append(f"- Weekly seasonality strength: {cpu.weekly_seasonal_strength:.2f}")
            notes.append(f"- Periodic spikes: {'yes' if cpu.has_periodic_spikes else 'no'}; "
                         f"monthly cycle: {'yes' if cpu.monthly_cycle_detected else 'no'}")
    else:
        notes.append(f"- Workload classification: **{c.workload_class.value}**")
    notes.append(f"- Observation window: {c.observation_window_days:.0f} days")
    return "\n".join([*rows, "", *notes])


def _safety_section(finding: EvaluatedFinding) -> str:
    s = finding.safety
    lines = [f"**Safety score: {s.safety_score:.3f}**", ""]
    for item in s.breakdown:
        box = "x" if item.passed else " "
        lines.append(f"- [{box}] `{item.check}` ({item.impact:+.2f}): {item.detail}")
    rt = s.runtime
    refs = len(finding.iac_mapping.downstream_dependents)
    lines += [
        "",
        f"- Breaking downstream Terraform references: **{refs}**",
        f"- CloudTrail lookback: {rt.cloudtrail_events_90d} events / "
        f"{rt.cloudtrail_mutating_events_90d} mutating in 90 days",
        f"- Intent guardrail: {'FLAGGED - ' + s.intent.explanation if s.intent.intent_risk_detected else 'passed'}",
    ]
    return "\n".join(lines)


def _optional_sections(finding: EvaluatedFinding) -> list[str]:
    """Extra proof sections that only appear when the finding carries the evidence."""
    ev = finding.candidate.evidence or {}
    out: list[str] = []
    if isinstance(ev.get("replay"), dict):
        from worker.ml.replay import replay_markdown

        out.append(f"## Load Replay\n\n{replay_markdown(ev['replay'])}\n")
    if isinstance(ev.get("owner"), dict) and ev["owner"].get("suggested"):
        from worker.iac.owner import owner_markdown

        out.append(f"## Suggested Owner\n\n{owner_markdown(ev['owner'])}\n")
    return out


def build_pr(
    finding: EvaluatedFinding,
    resource: DiscoveredResource,
    *,
    unified_diff: str,
    validation: ValidationReport,
    rollback_script: str,
    branch: str,
    summary: str | None = None,
    shared_with: list[dict[str, Any]] | None = None,
    extra_sections: list[str] | None = None,
) -> tuple[str, str]:
    """Return ``(title, body_markdown)``."""
    c = finding.candidate
    a = c.recommended_action
    shared = shared_with or []
    total = c.monthly_savings_usd + sum(float(x.get("monthly_savings_usd") or 0) for x in shared)
    title = _title(finding, resource, len(shared), total if shared else None)
    summary_text = summary or (
        f"{a.summary}. {a.rationale}".strip()
    )
    annual = c.monthly_savings_usd * 12
    parts = [
        f"## Executive Savings Summary\n\n{summary_text}\n",
        *(extra_sections or []),
        "| Current monthly | Projected monthly | Net monthly savings | Net annual savings |\n"
        "|---|---|---|---|\n"
        f"| {_money(c.current_monthly_usd)} | {_money(c.projected_monthly_usd)} | "
        f"{_money(c.monthly_savings_usd)} | {_money(annual)} |\n",
        f"**Resource:** `{resource.resource_id}` ({resource.resource_type.value}, {resource.region}, "
        f"env: {resource.environment.value}) &middot; **Branch:** `{branch}`\n",
        *([f"## Shared Change\n\n{_shared_section(resource, shared, total)}"] if shared else []),
        f"## Telemetry Proof\n\n{_telemetry_section(finding)}\n",
        *_optional_sections(finding),
        f"## Safety & Blast-Radius Verification\n\n{_safety_section(finding)}\n",
        f"## Validation Status\n\n{_validation_section(validation)}\n",
        f"## Proposed Change\n\n```diff\n{unified_diff.rstrip()}\n```\n",
        "<details>\n<summary>Rollback script</summary>\n\n"
        f"```bash\n{rollback_script.rstrip()}\n```\n\n</details>\n",
        f"---\nOpened by SnipOps · Safety score {finding.safety.safety_score:.3f} · Finding {c.key}",
    ]
    return title, "\n".join(parts)


# ----------------------------------------------------------------------------- LLM summary


class _SummaryOut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    summary: str = Field(min_length=20, max_length=700)


_NUM = re.compile(r"\d+(?:[.,]\d+)*")


def _facts(finding: EvaluatedFinding, resource: DiscoveredResource) -> str:
    c = finding.candidate
    a = c.recommended_action
    return (
        f"{a.summary}. {a.rationale} Resource {resource.name or resource.resource_id} "
        f"({resource.resource_id}) in {resource.region}, environment {resource.environment.value}. "
        f"Workload class {c.workload_class.value}. Current {c.current_monthly_usd:.2f}, projected "
        f"{c.projected_monthly_usd:.2f}, savings {c.monthly_savings_usd:.2f} per month. "
        f"Current {a.current} target {a.target}."
    )


def numbers_subset(text: str, facts: str) -> bool:
    """True when every number in ``text`` also appears in ``facts`` (no invented figures)."""
    def values(t: str) -> set[float]:
        return {float(n.replace(",", "")) for n in _NUM.findall(t) if n.replace(",", "").replace(".", "", 1).isdigit()}

    return values(text) <= values(facts)


async def generate_summary(finding: EvaluatedFinding, resource: DiscoveredResource) -> str | None:
    """Ask the LLM for a short plain-language summary. Returns ``None`` (deterministic fallback)
    on any failure, missing client, schema violation or if it introduces a number."""
    facts = _facts(finding, resource)
    try:
        from worker.llm.client import get_llm_client  # lazy: optional dependency

        client = get_llm_client()
        if client is None:
            return None
        raw = await client.structured(
            system=(
                "Write one short paragraph for a pull request description explaining this cloud cost "
                "change to an engineer. Use only the facts given. Do not state any numbers."
            ),
            user=facts,
            schema=_SummaryOut,
        )
        out = raw if isinstance(raw, _SummaryOut) else _SummaryOut.model_validate(raw)
    except (ImportError, ValidationError, TypeError, ValueError, RuntimeError, OSError) as exc:
        logger.info("LLM summary unavailable, using deterministic text: %s", type(exc).__name__)
        return None
    except Exception as exc:
        logger.info("LLM summary failed, using deterministic text: %s", type(exc).__name__)
        return None
    if _NUM.search(out.summary) and not numbers_subset(out.summary, facts):
        return None
    return out.summary.strip()
