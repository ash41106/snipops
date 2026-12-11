"""Cost gate for Terraform pull requests: "Infracost + reality".

Price-list tools tell a reviewer that a PR costs "$800/mo"; nobody knows whether that is reasonable.
This gate reads ``terraform show -json <plan>`` and compares each new or resized resource with how
*this organisation's* similar resources actually behave (90-day telemetry SnipOps already holds):

* ``aws_instance`` / ``aws_db_instance``: peers = scanned resources of the same kind in the same
  environment (dev / staging / prod, from tags, names or paths). Their worst P99.9 CPU / memory,
  converted to the planned size's capacity, feeds the same rightsizing engine the scanner uses. If a
  smaller size would have carried the peers' real peaks, the gate suggests it.
* ``aws_ebs_volume`` with ``type = "gp2"``: suggest gp3 (same performance floor, ~20 % cheaper).
* ``aws_cloudwatch_log_group`` without ``retention_in_days``: suggest a retention.

Pure functions; the API endpoint and the GitHub Action feed it data.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from worker.domain import Environment
from worker.ml.pricing_optimizer import recommend_instance
from worker.pricing.catalog import PricingCatalog, PricingNotFoundError

_ENV_PATTERNS = (
    (Environment.PROD, re.compile(r"(^|[^a-z])(prod|production|prd)([^a-z]|$)")),
    (Environment.STAGING, re.compile(r"(^|[^a-z])(staging|stage|stg|qa|uat)([^a-z]|$)")),
    (Environment.DEV, re.compile(r"(^|[^a-z])(dev|develop|development|sandbox|test)([^a-z]|$)")),
)
LOG_RETENTION_DAYS = 30


@dataclass
class Peer:
    """A scanned resource the planned one can be compared with."""

    kind: str  # "ec2" | "rds"
    type: str  # instance type / class
    environment: str
    p999_cpu: float | None
    p999_mem: float | None
    name: str = ""


@dataclass
class Suggestion:
    address: str
    kind: str
    current: str
    suggested: str | None
    monthly_usd: float | None
    monthly_savings_usd: float
    reason: str
    evidence: dict[str, Any] = field(default_factory=dict)


def infer_env(*texts: str | None) -> Environment:
    blob = " ".join(t.lower() for t in texts if t)
    for env, pat in _ENV_PATTERNS:
        if pat.search(blob):
            return env
    return Environment.UNKNOWN


def _changes(plan: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for rc in plan.get("resource_changes") or []:
        actions = set((rc.get("change") or {}).get("actions") or [])
        if actions & {"create", "update"} and (rc.get("mode") in (None, "managed")):
            out.append(rc)
    return out


def _region(plan: dict[str, Any], default: str) -> str:
    try:
        aws = plan["configuration"]["provider_config"]["aws"]["expressions"]["region"]
        return str(aws.get("constant_value") or default)
    except (KeyError, TypeError):
        return default


def _instance(
    rc: dict[str, Any], kind: str, attr: str, after: dict[str, Any], region: str, catalog: PricingCatalog,
    peers: list[Peer],
) -> Suggestion | None:
    planned = after.get(attr)
    if not isinstance(planned, str):
        return None
    before = ((rc.get("change") or {}).get("before") or {}).get(attr)
    if before == planned:
        return None  # an update that does not touch the size
    tags = after.get("tags") or {}
    env = infer_env(rc.get("address"), str(tags.get("Environment") or tags.get("env") or ""), str(after.get("identifier") or ""))
    engine = str(after.get("engine") or "postgres")
    lookup = (lambda t: catalog.ec2(region, t)) if kind == "ec2" else (lambda t: catalog.rds(region, t, engine))
    spec = lookup(planned)
    monthly = spec.monthly_usd if spec else None
    base = Suggestion(address=rc["address"], kind=kind, current=planned, suggested=None, monthly_usd=monthly,
                      monthly_savings_usd=0.0, reason="", evidence={"environment": env.value})
    same = [p for p in peers if p.kind == kind and p.environment == env.value and p.p999_cpu is not None]
    if spec is None:
        base.reason = f"{planned} is not in the price catalog for {region}."
        return base
    if not same:
        base.reason = f"No scanned {kind.upper()} peers in {env.value} to compare with yet; cost shown only."
        return base
    # Convert each peer's peak to the planned size: work in vCPU (or GiB) is conserved.
    cpu_peaks, mem_peaks = [], []
    for p in same:
        ps = lookup(p.type)
        if ps is None:
            continue
        cpu_peaks.append(float(p.p999_cpu) * ps.vcpu / spec.vcpu)
        if p.p999_mem is not None:
            mem_peaks.append(float(p.p999_mem) * ps.ram_gb / spec.ram_gb)
    if not cpu_peaks:
        base.reason = "Peers use types missing from the price catalog; cost shown only."
        return base
    cpu, mem = max(cpu_peaks), (max(mem_peaks) if mem_peaks else None)
    base.evidence.update({"peers": len(cpu_peaks), "peer_cpu_p999_on_planned_pct": round(cpu, 1),
                          "peer_mem_p999_on_planned_pct": round(mem, 1) if mem is not None else None})
    rec = recommend_instance(catalog=catalog, kind=kind, region=region, current_type=planned,
                             cpu_p999_pct=min(cpu, 100.0), mem_p999_pct=min(mem, 100.0) if mem is not None else None,
                             environment=env, engine=engine)
    if rec is None:
        base.reason = (f"Sized about right: the busiest of {len(cpu_peaks)} {env.value} peer(s) would peak at "
                       f"{cpu:.0f}% CPU on {planned}.")
        return base
    base.suggested = rec.target_type
    base.monthly_savings_usd = rec.monthly_savings_usd
    base.reason = (f"The busiest of {len(cpu_peaks)} similar {env.value} {kind.upper()} resource(s) would peak at "
                   f"{cpu:.0f}% CPU" + (f" / {mem:.0f}% memory" if mem is not None else "") +
                   f" on {planned}; {rec.target_type} still meets the 70% CPU / 75% memory headroom targets.")
    return base


def review_plan(
    plan: dict[str, Any], *, peers: list[Peer], catalog: PricingCatalog, default_region: str = "us-east-1"
) -> list[Suggestion]:
    region = _region(plan, default_region)
    out: list[Suggestion] = []
    for rc in _changes(plan):
        after = (rc.get("change") or {}).get("after") or {}
        rtype = rc.get("type")
        if rtype == "aws_instance":
            s = _instance(rc, "ec2", "instance_type", after, region, catalog, peers)
        elif rtype == "aws_db_instance":
            s = _instance(rc, "rds", "instance_class", after, region, catalog, peers)
        elif rtype == "aws_ebs_volume" and after.get("type") == "gp2":
            size = float(after.get("size") or 0)
            try:
                gp2 = catalog.ebs_monthly(region, "gp2", size)
                gp3 = catalog.ebs_monthly(region, "gp3", size)
            except (PricingNotFoundError, TypeError):
                gp2 = gp3 = None
            s = Suggestion(address=rc["address"], kind="ebs", current="gp2", suggested="gp3", monthly_usd=gp2,
                           monthly_savings_usd=max(0.0, (gp2 or 0) - (gp3 or 0)),
                           reason="gp3 gives a 3,000 IOPS / 125 MB/s floor at a lower price than gp2.")
        elif rtype == "aws_cloudwatch_log_group" and after.get("retention_in_days") in (None, 0):
            s = Suggestion(address=rc["address"], kind="logs", current="never expire",
                           suggested=f"retention_in_days = {LOG_RETENTION_DAYS}", monthly_usd=None,
                           monthly_savings_usd=0.0,
                           reason="Without a retention, CloudWatch keeps (and bills) every log event forever.")
        else:
            s = None
        if s is not None:
            out.append(s)
    return out


def _usd(v: float | None) -> str:
    if v is None:
        return "n/a"
    return f"${v:,.0f}/mo" if v >= 10 else f"${v:,.2f}/mo"


def render_comment(suggestions: list[Suggestion]) -> str:
    """Markdown for the PR comment (stable marker so the Action can update one comment)."""
    head = "<!-- snipops-cost-gate -->\n## SnipOps cost gate\n\n"
    if not suggestions:
        return head + "No new compute, storage or log resources to check in this plan.\n"
    act = [s for s in suggestions if s.suggested]
    total = sum(s.monthly_savings_usd for s in act)
    lines = [head + (f"**{len(act)} suggestion(s)**, about **{_usd(total)}** less, based on how your own "
                     "similar resources actually run.\n" if act else "Nothing to change: sizes look right.\n"),
             "| Resource | Planned | Suggested | Planned cost | Saves | Why |", "|---|---|---|---|---|---|"]
    for s in suggestions:
        lines.append(f"| `{s.address}` | `{s.current}` | {f'`{s.suggested}`' if s.suggested else '—'} | "
                     f"{_usd(s.monthly_usd)} | {_usd(s.monthly_savings_usd) if s.monthly_savings_usd else '—'} | {s.reason} |")
    lines.append("\n<sub>Advisory only: SnipOps never blocks a merge.</sub>")
    return "\n".join(lines)


__all__ = ["Peer", "Suggestion", "infer_env", "render_comment", "review_plan"]
