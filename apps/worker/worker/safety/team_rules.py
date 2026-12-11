"""Negotiator: learn the team's "no" and never repeat the same bad suggestion.

Two rule sources, same shape:

* **Learned rules**: an engineer replies on a SnipOps pull request with a command such as

      /snipops keep needed for the Diwali sale until 2027-01-15
      /snipops ignore owned by the data team

  The API stores the rule (audit log, action ``intent_rule_added``), dismisses the finding and
  answers in the thread with a counter-proposal (e.g. scheduled scaling instead of a resize).
* **Repo rules**: ``.snipops/intent.yaml`` in the Terraform repo, versioned with the code::

      rules:
        - match: {tf_address: aws_instance.dr_standby}
          verb: keep
          reason: warm DR standby for the Mumbai region
          until: 2027-03-31        # optional

A matching rule sets the finding to ``ignored_by_policy`` with a ``team_rule`` breakdown item
that quotes the reason, so the UI and PRs show *why* SnipOps stood down. The safety score itself
is not changed (it stays a pure function of the evidence).
"""

from __future__ import annotations

import fnmatch
import logging
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from worker.domain import (
    ActionKind,
    DiscoveredResource,
    EvaluatedFinding,
    FindingStatus,
    SafetyBreakdownItem,
)

log = logging.getLogger(__name__)

RULES_FILE = ".snipops/intent.yaml"
VERBS = ("keep", "ignore")
_COMMAND = re.compile(r"^\s*/snipops\s+(keep|ignore)\b[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)
_UNTIL = re.compile(r"\buntil\s+(\d{4}-\d{2}-\d{2})\b", re.IGNORECASE)
_SEASONAL = re.compile(
    r"diwali|black\s*friday|sale|season|peak|holiday|festive|quarter|month[- ]end|year[- ]end|launch|campaign",
    re.IGNORECASE,
)
_STANDBY = re.compile(r"\bdr\b|disaster|standby|failover|backup|warm|recovery", re.IGNORECASE)


_FENCE = re.compile(r"^[ \t]*(```|~~~).*?^[ \t]*\1[^\n]*$", re.MULTILINE | re.DOTALL)
_INLINE = re.compile(r"`[^`\n]*`")
_QUOTE = re.compile(r"^[ \t]*>.*$", re.MULTILINE)


def _strip_quoted(text: str) -> str:
    """Drop fenced code, inline code and ``>`` quoted lines: a quoted or documented command is not a command."""
    text = _FENCE.sub("", text)
    text = _QUOTE.sub("", text)
    return _INLINE.sub("", text)


def parse_command(text: str | None, today: date | None = None) -> dict[str, Any] | None:
    """``{"verb", "reason", "until"}`` from the first ``/snipops keep|ignore`` line, else ``None``.

    A bad ``until`` (not a real date, or already past) gives ``{"verb", "error"}`` so the caller can
    answer instead of storing a rule that never expires."""
    m = _COMMAND.search(_strip_quoted(text or ""))
    if m is None:
        return None
    verb = m.group(1).lower()
    rest = m.group(2).strip()
    until: str | None = None
    if (u := _UNTIL.search(rest)) is not None:
        try:
            until_d = date.fromisoformat(u.group(1))
        except ValueError:
            return {"verb": verb, "error": f"`until {u.group(1)}` is not a real date (use YYYY-MM-DD)."}
        if until_d < (today or datetime.now(UTC).date()):
            return {"verb": verb, "error": f"`until {u.group(1)}` is already in the past."}
        until = until_d.isoformat()
        rest = (rest[: u.start()] + rest[u.end():]).strip()
    return {"verb": verb, "reason": rest or "no reason given", "until": until}


def rule_for_finding(
    command: dict[str, Any], *, resource_id: str, tf_address: str | None, name: str | None,
    author: str | None, source: str,
) -> dict[str, Any]:
    """The stored rule for a command made on one finding's pull request."""
    match: dict[str, Any] = {"resource_id": resource_id}
    if tf_address:
        match["tf_address"] = tf_address
    return {
        "match": match,
        "verb": command["verb"],
        "reason": command["reason"],
        "until": command.get("until"),
        "author": author,
        "source": source,
        "label": name or resource_id,
    }


def load_repo_rules(repo_dir: Path | None, root_dir: str = ".") -> list[dict[str, Any]]:
    if repo_dir is None:
        return []
    for base in {repo_dir / root_dir, repo_dir}:
        path = base / RULES_FILE
        if not path.is_file():
            continue
        try:
            import yaml

            doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:  # a broken rules file must not break the scan
            log.warning("ignoring %s: %s", path, exc)
            return []
        rules = doc.get("rules") if isinstance(doc, dict) else None
        out = []
        for r in rules or []:
            if isinstance(r, dict) and isinstance(r.get("match"), dict) and r.get("verb", "keep") in VERBS:
                out.append({**r, "verb": r.get("verb", "keep"), "source": r.get("source") or RULES_FILE,
                            "until": str(r["until"]) if r.get("until") else None})
        return out
    return []


def _expired(rule: dict[str, Any], now: datetime) -> bool:
    until = rule.get("until")
    if not until:
        return False
    try:
        return date.fromisoformat(str(until)) < now.astimezone(UTC).date()
    except ValueError:
        return False


def _matches(rule: dict[str, Any], finding: EvaluatedFinding, resource: DiscoveredResource) -> bool:
    return rule_matches(
        rule, resource_id=resource.resource_id, tf_address=finding.iac_mapping.tf_address,
        name=resource.name, finding_type=finding.candidate.finding_type.value, tags=resource.tags,
    )


def matching_rule(
    rules: list[dict[str, Any]], now: datetime, *, resource_id: str, tf_address: str | None, name: str | None,
    finding_type: str, tags: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """The first unexpired rule covering these raw fields (used outside a scan, e.g. before a delete PR)."""
    for r in rules:
        if not _expired(r, now) and rule_matches(r, resource_id=resource_id, tf_address=tf_address, name=name,
                                                 finding_type=finding_type, tags=tags):
            return r
    return None


def rule_matches(
    rule: dict[str, Any], *, resource_id: str, tf_address: str | None, name: str | None, finding_type: str,
    tags: dict[str, Any] | None,
) -> bool:
    m = rule.get("match") or {}
    if not m:
        return False
    tags = tags or {}
    checks: list[bool] = []
    if "resource_id" in m:
        checks.append(str(m["resource_id"]) == resource_id)
    if "tf_address" in m:
        checks.append(str(m["tf_address"]) == (tf_address or ""))
    if "name" in m:
        checks.append(fnmatch.fnmatch(name or "", str(m["name"])))
    if "finding_type" in m:
        checks.append(str(m["finding_type"]) == finding_type)
    if "tag" in m and isinstance(m["tag"], dict):
        checks.append(all(tags.get(k) == str(v) for k, v in m["tag"].items()))
    # A learned rule names both the resource id and its address: either one identifies it
    # (the address survives a re-create, the id survives a refactor).
    if "resource_id" in m and "tf_address" in m and set(m) <= {"resource_id", "tf_address"}:
        return any(checks)
    return bool(checks) and all(checks)


def apply_team_rules(
    findings: list[EvaluatedFinding],
    resources: dict[str, DiscoveredResource],
    rules: list[dict[str, Any]],
    now: datetime,
) -> int:
    """Stand down on findings a team rule covers (in place). Returns how many matched."""
    active = [r for r in rules if not _expired(r, now)]
    hits = 0
    for f in findings:
        res = resources.get(f.candidate.resource_id)
        if res is None:
            continue
        rule = next((r for r in active if _matches(r, f, res)), None)
        if rule is None:
            continue
        hits += 1
        who = f" by {rule['author']}" if rule.get("author") else ""
        until = f" until {rule['until']}" if rule.get("until") else ""
        detail = f"Team rule ({rule['verb']}{until}): {rule.get('reason')} [{rule.get('source', 'rule')}{who}]"
        f.safety.breakdown.append(SafetyBreakdownItem(check="team_rule", impact=0.0, detail=detail, passed=False))
        f.safety.status = FindingStatus.IGNORED_BY_POLICY
        f.safety.blocked_reasons.append(detail)
        f.safety.auto_pr_eligible = False
        f.safety.manual_pr_allowed = False
    return hits


def counter_proposal(finding: dict[str, Any], reason: str) -> str:
    """A better offer than the one the team refused (deterministic, plain text)."""
    action = str((finding.get("recommended_action") or {}).get("action") or "")
    rtype = str(finding.get("resource_type") or "")
    savings = float(finding.get("monthly_savings_usd") or 0)
    lines = ["Understood, SnipOps will not propose this change again" + (" until the date you gave." if _UNTIL.search(reason) else ".")]
    if _SEASONAL.search(reason) and action in {ActionKind.RESIZE.value, ActionKind.TEARDOWN.value} and rtype in {
        "ec2_instance", "rds_instance"
    }:
        lines.append(
            "Counter-offer: keep full capacity only around the busy period with scheduled scaling "
            "(aws_autoscaling_schedule, or an EventBridge start/stop schedule) and run the smaller size the rest "
            f"of the year. If the peak lasts one month, that keeps about {savings * 11 / 12:,.2f} USD/mo of the "
            f"{savings:,.2f} USD/mo on average."
        )
    elif _STANDBY.search(reason) and rtype in {"ec2_instance", "rds_instance"}:
        lines.append(
            "Counter-offer: a pilot-light standby (stopped instance or the smallest size, scaled up by the failover "
            "runbook) keeps recovery possible at a fraction of the cost. Reply `/snipops keep` again to dismiss this too."
        )
    else:
        lines.append("Edit `.snipops/intent.yaml` in the repo to change or remove this rule later.")
    return "\n\n".join(lines)


__all__ = [
    "RULES_FILE",
    "apply_team_rules",
    "counter_proposal",
    "load_repo_rules",
    "parse_command",
    "rule_for_finding",
]
