"""Deterministic static + runtime blast-radius analysis and React Flow graph (SPEC §7.1, §7.4).

0 % LLM. Everything in this module is computed from provider data and the IaC mapping:

* **Runtime** — ``ICloudProvider.get_network_dependencies`` (target groups, Route53 records,
  security groups, ENIs, CloudWatch alarms, ASGs, route tables) validated into
  :class:`~worker.domain.NetworkDependencies`, plus 90 days of CloudTrail events classified into
  mutating/invoking vs read-only calls.
* **Static** — ``IacMapping.references`` (HCL references elsewhere in the repo) and
  ``IacMapping.downstream_dependents`` (tfstate edges), minus anything the same patch plan removes,
  plus the target's own tfstate ``dependencies``.
* **Graph** — the SPEC §7.4 React Flow payload with stable node ids and deterministic layout.

Activity rules
--------------
* Active ALB/NLB target: ``target_health`` in {healthy, initial, draining} with health checks
  enabled, **or** ``request_count_30d > 0``.
* Active Route53 record: any record whose values include one of the resource's IPs / endpoint /
  DNS names; failover (PRIMARY/SECONDARY) records always count as active; when no endpoint of the
  resource is known every returned record is treated as active (cannot be disproven).

Graph conventions (consumed verbatim by the web app)
----------------------------------------------------
* Node types: ``targetResource``, ``dependency``, ``iacFile``, ``intent``, ``policy``. Every node has
  ``data.label`` and ``data.column`` (``upstream`` | ``target`` | ``static`` | ``guardrail``) and a
  ``position`` (layout grid: upstream column x=-420, target x=0, static column x=420, guardrail
  row below both columns), so the UI needs no auto-layout library.
* ``dependency`` nodes carry ``data.resourceType`` from: ``alb_target_group``, ``nlb_target_group``,
  ``gwlb_target_group``, ``target_group``, ``route53_record``, ``security_group``, ``eni``,
  ``cloudwatch_alarm``, ``autoscaling_group``, ``route_table``, ``ec2_instance``, ``ebs_volume``,
  ``eip``, ``rds_endpoint``, ``rds_instance``, ``more``.
* Edges point from the acting/depending node to the node it acts on (the label reads with the
  edge source as its subject, e.g. ALB target group → resource "forwards HTTP (0 req/30d)",
  ``output.x`` → resource "references .public_ip in output"); the target's own tfstate upstream
  dependencies point from the resource outwards ("depends on (TF state)").
* Edge ``risk``: ``blocking`` (breaks or blocks the action), ``warning`` (needs human attention),
  ``info`` (context), ``safe`` (verified harmless, e.g. 0 requests in 30 d).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from worker.domain import (
    ActionKind,
    AlarmDependency,
    AutoScalingDependency,
    BlastRadiusGraph,
    CandidateFinding,
    DiscoveredResource,
    FindingStatus,
    GraphEdge,
    GraphNode,
    IacMapping,
    IacReference,
    NetworkDependencies,
    NetworkInterfaceDependency,
    ResourceType,
    RiskLevel,
    Route53RecordDependency,
    RouteTableDependency,
    RuntimeDependencySummary,
    SecurityGroupDependency,
    TargetGroupDependency,
)
from worker.providers.base import ICloudProvider, ProviderError
from worker.safety.hcl_comments import split_address
from worker.safety.models import (
    CloudTrailActivity,
    DependentRef,
    DependentSource,
    IntentOutcome,
    LookupFailure,
    PolicyDecision,
    Route53Status,
    RuntimeAnalysis,
    StaticAnalysis,
    TargetGroupStatus,
)

logger = logging.getLogger(__name__)

CLOUDTRAIL_LOOKBACK_DAYS: Final = 90
RECENT_ACTIVITY_DAYS: Final = 30
# Upper bound for a single provider lookup; providers retry internally, this only protects the
# scan pipeline against a hung upstream call. Module-level so operators/tests can tune it.
LOOKUP_TIMEOUT_SECONDS: float = 60.0

MUTATING_EVENT_PREFIXES: Final[tuple[str, ...]] = (
    "Create", "Delete", "Modify", "Attach", "Detach", "Associate", "Disassociate", "Start",
    "Stop", "Reboot", "Run", "Terminate", "Update", "Put", "Register", "Deregister", "Invoke",
    "Allocate", "Release", "Replace", "Reset", "Restore", "Promote", "Failover", "Authorize",
    "Revoke", "Enable", "Disable", "Apply", "Add", "Remove", "Set", "Import", "Copy", "Change",
    "Reject", "Accept", "Cancel", "Send", "Publish", "Execute", "Purchase", "Assign",
    "Unassign", "Rotate", "Upgrade",
)  # fmt: skip
ACTIVE_TARGET_HEALTH: Final = frozenset({"healthy", "initial", "draining"})
TRAFFIC_CAPABLE_TYPES: Final = frozenset(
    {ResourceType.EC2_INSTANCE, ResourceType.RDS_INSTANCE, ResourceType.NAT_GATEWAY, ResourceType.EIP}
)
TEARDOWN_ACTIONS: Final = frozenset(
    {ActionKind.TEARDOWN, ActionKind.SCALE_TO_ZERO, ActionKind.BATCH_CLEANUP_RUNBOOK}
)

UPSTREAM_X: Final = -420.0
TARGET_X: Final = 0.0
STATIC_X: Final = 420.0
ROW_GAP: Final = 110.0
GUARDRAIL_GAP: Final = 170.0
GUARDRAIL_SPREAD: Final = 420.0
MAX_COLUMN_NODES: Final = 12

EdgeRisk = Literal["safe", "info", "warning", "blocking"]
NodeType = Literal["targetResource", "dependency", "iacFile", "intent", "policy"]
Column = Literal["upstream", "target", "static", "guardrail"]

_RISK_RANK: Final[dict[str, int]] = {"blocking": 3, "warning": 2, "info": 1, "safe": 0}
_INDEX_SUFFIX_RE = re.compile(r"(\[[^\]]*\])+$")
_ADDRESS_HEADER_RE = re.compile(r'^\s*([A-Za-z_][\w-]*)\s+"([^"]+)"(?:\s+"([^"]+)")?\s*$')
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_ATTRIBUTE_RE = re.compile(r"^\.([A-Za-z_][A-Za-z0-9_-]*)")
_SPLAT_RE = re.compile(r"^(?:\[[^\]]*\]|\.\*)+")

_T = TypeVar("_T")
_M = TypeVar("_M", bound=BaseModel)


def ensure_utc(value: datetime) -> datetime:
    """Return ``value`` as an aware UTC datetime (naive values are assumed to be UTC)."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def is_teardown_action(action: ActionKind, destructive: bool = False) -> bool:
    """Teardown-class actions remove capacity/data (teardown, scale-to-zero, snapshot cleanup)."""
    return destructive or action in TEARDOWN_ACTIONS


# ======================================================================================
# CloudTrail
# ======================================================================================


def _parse_event_time(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), tz=UTC)
    if isinstance(value, str) and value.strip():
        try:
            return ensure_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def _read_only_flag(event: Mapping[str, Any]) -> bool | None:
    flag = event.get("ReadOnly", event.get("readOnly"))
    if isinstance(flag, bool):
        return flag
    if isinstance(flag, str) and flag.strip().lower() in ("true", "false"):
        return flag.strip().lower() == "true"
    raw = event.get("CloudTrailEvent")
    if isinstance(raw, str) and raw:
        try:
            payload = json.loads(raw)
        except ValueError:
            return None
        if isinstance(payload, dict):
            inner = payload.get("readOnly")
            if isinstance(inner, bool):
                return inner
            if isinstance(inner, str) and inner.lower() in ("true", "false"):
                return inner.lower() == "true"
    return None


def is_mutating_event(event: Mapping[str, Any]) -> bool:
    """True for mutating/invoking CloudTrail calls (explicit ReadOnly flag wins over the name)."""
    read_only = _read_only_flag(event)
    if read_only is not None:
        return not read_only
    name = str(event.get("EventName") or "")
    return name.startswith(MUTATING_EVENT_PREFIXES)


def summarize_cloudtrail(
    events: Iterable[Mapping[str, Any]],
    *,
    now: datetime,
    lookback_days: int = CLOUDTRAIL_LOOKBACK_DAYS,
    recent_days: int = RECENT_ACTIVITY_DAYS,
) -> CloudTrailActivity:
    """Count CloudTrail events in the lookback window and classify mutating/invoking calls."""
    now = ensure_utc(now)
    window_start = now - timedelta(days=lookback_days)
    recent_start = now - timedelta(days=recent_days)
    total = mutating = recent_mutating = 0
    last_activity: datetime | None = None
    last_mutating: datetime | None = None
    last_mutating_name: str | None = None
    counts: Counter[str] = Counter()
    for event in events:
        if not isinstance(event, Mapping):
            continue
        timestamp = _parse_event_time(event.get("EventTime"))
        if timestamp is not None and timestamp < window_start:
            continue
        total += 1
        name = str(event.get("EventName") or "Unknown")
        counts[name] += 1
        if timestamp is not None and (last_activity is None or timestamp > last_activity):
            last_activity = timestamp
        if is_mutating_event(event):
            mutating += 1
            if timestamp is not None:
                if last_mutating is None or timestamp > last_mutating:
                    last_mutating, last_mutating_name = timestamp, name
                if timestamp >= recent_start:
                    recent_mutating += 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:8]
    return CloudTrailActivity(
        total_events=total,
        mutating_events=mutating,
        recent_mutating_events=recent_mutating,
        recent_window_days=recent_days,
        last_activity_at=last_activity,
        last_mutating_at=last_mutating,
        last_mutating_event=last_mutating_name,
        event_counts=tuple(ordered),
    )


# ======================================================================================
# Network dependencies (lenient validation)
# ======================================================================================

_LIST_FIELDS: Final[dict[str, type[BaseModel]]] = {
    "target_groups": TargetGroupDependency,
    "route53_records": Route53RecordDependency,
    "security_groups": SecurityGroupDependency,
    "network_interfaces": NetworkInterfaceDependency,
    "cloudwatch_alarms": AlarmDependency,
    "autoscaling_groups": AutoScalingDependency,
    "route_tables": RouteTableDependency,
}


def _lenient_item(model: type[_M], item: Any) -> _M | None:
    if isinstance(item, model):
        return item
    if not isinstance(item, Mapping):
        return None
    known = {key: value for key, value in item.items() if key in model.model_fields}
    try:
        return model.model_validate(known)
    except ValidationError:
        return None


def parse_network_dependencies(
    raw: Any, *, resource_id: str, region: str
) -> tuple[NetworkDependencies, list[str]]:
    """Validate a provider payload into :class:`NetworkDependencies`.

    Strict validation first; on failure the payload is parsed leniently (unknown keys ignored,
    malformed list items dropped) and every repair is reported in the returned notes.
    """
    if isinstance(raw, NetworkDependencies):
        return raw, []
    if not isinstance(raw, Mapping):
        raise TypeError(f"expected a mapping, got {type(raw).__name__}")
    data = dict(raw)
    data["resource_id"] = str(data.get("resource_id") or resource_id)
    data["region"] = str(data.get("region") or region)
    try:
        return NetworkDependencies.model_validate(data), []
    except ValidationError:
        pass
    notes: list[str] = []
    clean: dict[str, Any] = {"resource_id": data["resource_id"], "region": data["region"]}
    for field_name, model in _LIST_FIELDS.items():
        items = data.get(field_name) or []
        if not isinstance(items, list):
            notes.append(f"ignored malformed {field_name} (not a list)")
            continue
        parsed: list[BaseModel] = []
        for index, item in enumerate(items):
            value = _lenient_item(model, item)
            if value is None:
                notes.append(f"dropped malformed {field_name}[{index}]")
            else:
                parsed.append(value)
        clean[field_name] = parsed
    flow = data.get("vpc_flow_bytes_30d")
    if isinstance(flow, (int, float)) and not isinstance(flow, bool):
        clean["vpc_flow_bytes_30d"] = int(flow)
    unknown = sorted(set(data) - set(NetworkDependencies.model_fields))
    if unknown:
        notes.append("ignored unknown fields: " + ", ".join(unknown))
    return NetworkDependencies.model_validate(clean), notes


def _normalize_endpoint(value: Any) -> str:
    text = str(value).strip().lower().rstrip(".")
    if text.startswith("dualstack."):
        text = text[len("dualstack.") :]
    return text


def resource_endpoints(
    resource: DiscoveredResource, network: NetworkDependencies | None = None
) -> tuple[str, ...]:
    """Normalized IPs / DNS names / endpoints by which DNS records could point at the resource."""
    specs = resource.specs
    candidates: list[Any] = []
    for key in (
        "private_ip", "public_ip", "endpoint_address", "endpoint", "public_dns_name",
        "private_dns_name", "dns_name", "ipv6_address",
    ):  # fmt: skip
        value = specs.get(key)
        if isinstance(value, Mapping):
            value = value.get("Address") or value.get("address")
        candidates.append(value)
    for key in ("private_ips", "public_ips", "ipv6_addresses"):
        value = specs.get(key)
        if isinstance(value, list):
            candidates.extend(value)
    if network is not None:
        for eni in network.network_interfaces:
            candidates.extend([eni.private_ip, eni.public_ip])
    seen: dict[str, None] = {}
    for value in candidates:
        if value is None or isinstance(value, bool):
            continue
        normalized = _normalize_endpoint(value)
        if normalized:
            seen.setdefault(normalized, None)
    return tuple(seen)


def evaluate_target_groups(groups: Iterable[TargetGroupDependency]) -> tuple[TargetGroupStatus, ...]:
    statuses: list[TargetGroupStatus] = []
    for group in groups:
        health = (group.target_health or "").strip().lower()
        if group.request_count_30d > 0:
            statuses.append(
                TargetGroupStatus(group, True, f"{format_count(group.request_count_30d)} requests in 30 d")
            )
        elif health in ACTIVE_TARGET_HEALTH and group.health_check_enabled:
            statuses.append(TargetGroupStatus(group, True, f"{health} target with health checks enabled"))
        else:
            suffix = "" if group.health_check_enabled else ", health checks disabled"
            statuses.append(
                TargetGroupStatus(group, False, f"{health or 'unknown'} target, 0 requests in 30 d{suffix}")
            )
    return tuple(statuses)


def evaluate_route53_records(
    records: Iterable[Route53RecordDependency], endpoints: Sequence[str]
) -> tuple[Route53Status, ...]:
    known = set(endpoints)
    statuses: list[Route53Status] = []
    for record in records:
        values = [_normalize_endpoint(value) for value in record.values]
        matched = tuple(value for value in values if value in known)
        failover = (record.failover or "").strip().upper()
        if matched:
            statuses.append(Route53Status(record, True, matched, "points to this resource"))
        elif failover in ("PRIMARY", "SECONDARY"):
            statuses.append(Route53Status(record, True, (), f"failover {failover} record"))
        elif not known:
            statuses.append(
                Route53Status(record, True, (), "resource endpoints unknown — treated as active")
            )
        else:
            statuses.append(Route53Status(record, False, (), "values do not point to this resource"))
    return tuple(statuses)


def _describe_error(exc: BaseException) -> str:
    if isinstance(exc, TimeoutError):
        return f"timed out after {LOOKUP_TIMEOUT_SECONDS:g} s"
    message = str(exc).strip() or type(exc).__name__
    if isinstance(exc, ProviderError):
        message = f"{exc.code}: {message}"
    else:
        message = f"{type(exc).__name__}: {message}"
    return message if len(message) <= 200 else message[:197] + "..."


async def _bounded(awaitable: Awaitable[_T]) -> _T:
    async with asyncio.timeout(LOOKUP_TIMEOUT_SECONDS):
        return await awaitable


async def analyze_runtime_dependencies(
    *,
    cloud: ICloudProvider,
    resource: DiscoveredResource,
    now: datetime,
    cloudtrail_events: Sequence[Mapping[str, Any]] | None = None,
    lookback_days: int = CLOUDTRAIL_LOOKBACK_DAYS,
) -> RuntimeAnalysis:
    """Fetch and classify the resource's runtime dependencies. Never raises on provider errors.

    ``cloudtrail_events`` (prefetched by the detectors) is used when given; otherwise the events
    are fetched via ``cloud.lookup_cloudtrail_events``. Failed lookups are reported in
    ``RuntimeAnalysis.failures`` so the scoring engine can degrade conservatively.
    """
    now = ensure_utc(now)
    network_checked = resource.resource_type is not ResourceType.EBS_SNAPSHOT

    async def fetch_network() -> tuple[NetworkDependencies | None, list[str], LookupFailure | None]:
        if not network_checked:
            return None, [], None
        try:
            raw = await _bounded(cloud.get_network_dependencies(resource.resource_id, resource.region))
            parsed, notes = parse_network_dependencies(
                raw, resource_id=resource.resource_id, region=resource.region
            )
        except Exception as exc:  # provider/network/validation errors degrade, never crash
            logger.warning(
                "network dependency lookup failed for %s: %s", resource.resource_id, type(exc).__name__
            )
            return None, [], LookupFailure("network_dependencies", _describe_error(exc))
        return parsed, notes, None

    async def fetch_cloudtrail() -> tuple[CloudTrailActivity | None, LookupFailure | None]:
        try:
            if cloudtrail_events is not None:
                events: Sequence[Mapping[str, Any]] = cloudtrail_events
            else:
                events = await _bounded(
                    cloud.lookup_cloudtrail_events(resource.resource_id, lookback_days=lookback_days)
                )
            if not isinstance(events, Sequence):
                raise TypeError(f"expected a list of events, got {type(events).__name__}")
            return summarize_cloudtrail(events, now=now, lookback_days=lookback_days), None
        except Exception as exc:
            logger.warning("CloudTrail lookup failed for %s: %s", resource.resource_id, type(exc).__name__)
            return None, LookupFailure("cloudtrail", _describe_error(exc))

    (network, notes, network_failure), (cloudtrail, trail_failure) = await asyncio.gather(
        fetch_network(), fetch_cloudtrail()
    )
    failures = tuple(item for item in (network_failure, trail_failure) if item is not None)
    endpoints = resource_endpoints(resource, network)
    target_groups = evaluate_target_groups(network.target_groups) if network else ()
    records = evaluate_route53_records(network.route53_records, endpoints) if network else ()
    summary = RuntimeDependencySummary(
        cloudtrail_events_90d=cloudtrail.total_events if cloudtrail else 0,
        cloudtrail_mutating_events_90d=cloudtrail.mutating_events if cloudtrail else 0,
        last_activity_at=cloudtrail.last_activity_at if cloudtrail else None,
        active_target_groups=sum(1 for tg in target_groups if tg.active),
        target_group_requests_30d=sum(tg.dependency.request_count_30d for tg in target_groups),
        route53_records=sum(1 for record in records if record.active),
        security_group_refs=len(network.security_groups) if network else 0,
        network_interfaces=len(network.network_interfaces) if network else 0,
        cloudwatch_alarms=len(network.cloudwatch_alarms) if network else 0,
        autoscaling_groups=len(network.autoscaling_groups) if network else 0,
        route_tables=len(network.route_tables) if network else 0,
    )
    return RuntimeAnalysis(
        resource_id=resource.resource_id,
        network=network,
        network_checked=network_checked,
        target_groups=target_groups,
        route53_records=records,
        cloudtrail=cloudtrail,
        endpoints=endpoints,
        failures=failures,
        notes=tuple(notes),
        summary=summary,
    )


# ======================================================================================
# Static (Terraform) dependencies
# ======================================================================================


def normalize_block_address(address: str | None) -> str | None:
    """``output "x"`` / ``resource "a" "b"`` header forms → dotted addresses; trims whitespace."""
    if address is None:
        return None
    text = address.strip()
    if not text:
        return None
    header = _ADDRESS_HEADER_RE.match(text)
    if header is not None:
        kind, first, second = header.group(1), header.group(2), header.group(3)
        if kind == "resource" and second:
            return f"{first}.{second}"
        if kind == "data" and second:
            return f"data.{first}.{second}"
        if kind in ("module", "output", "variable") and not second:
            return f"{kind}.{first}"
    return text


def module_prefix(address: str) -> str:
    """``module.a["x"].module.b.aws_s3_bucket.c`` → ``module.a["x"].module.b.``."""
    parts = split_address(address)
    prefix: list[str] = []
    index = 0
    while index + 2 < len(parts) and parts[index] == "module":
        prefix.extend(parts[index : index + 2])
        index += 2
    return ".".join(prefix) + "." if prefix else ""


def resource_base(address: str) -> str:
    """Address without its module prefix and without the trailing instance key."""
    prefix = module_prefix(address)
    rest = address.strip()[len(prefix) :] if prefix and address.strip().startswith(prefix) else address
    return _INDEX_SUFFIX_RE.sub("", rest.strip())


def _same_block(address: str, other: str) -> bool:
    return module_prefix(address) == module_prefix(other) and resource_base(address) == resource_base(other)


def patch_removed_addresses(mapping: IacMapping) -> list[tuple[str, str]]:
    """``(file, address)`` for every ``remove_block`` op in the patch plan."""
    removed: list[tuple[str, str]] = []
    for op in mapping.patch_plan:
        if op.op != "remove_block":
            continue
        labels = op.block_labels
        if op.block_type == "resource" and len(labels) >= 2:
            removed.append((op.file, f"{labels[0]}.{labels[1]}"))
        elif op.block_type == "data" and len(labels) >= 2:
            removed.append((op.file, f"data.{labels[0]}.{labels[1]}"))
        elif op.block_type in ("module", "output") and labels:
            removed.append((op.file, f"{op.block_type}.{labels[0]}"))
    return removed


def _removed_by_plan(address: str, removed: Sequence[tuple[str, str]], target_prefix: str) -> bool:
    candidate_prefix = module_prefix(address)
    base = resource_base(address)
    stripped = _INDEX_SUFFIX_RE.sub("", address.strip())
    for _file, removed_address in removed:
        if removed_address.startswith("module."):
            full = target_prefix + removed_address
            if stripped == full or stripped.startswith(full + ".") or stripped.startswith(full + "["):
                return True
        elif candidate_prefix == target_prefix and base == removed_address:
            return True
    return False


def accessed_attribute(expression: str | None, target_address: str | None) -> str | None:
    """Attribute of the target read by ``expression`` (``aws_eip.x.public_ip`` → ``public_ip``)."""
    if not expression or not target_address:
        return None
    expr = expression.strip()
    base = resource_base(target_address)
    candidates = [base]
    prefix = module_prefix(target_address)
    if prefix:
        candidates.append(".".join(split_address(prefix)[:2]))  # module output: module.<name>.<out>
    for needle in candidates:
        if not needle:
            continue
        index = expr.find(needle)
        while index >= 0:
            before = expr[index - 1] if index > 0 else " "
            if not (before.isalnum() or before in "_."):
                rest = _SPLAT_RE.sub("", expr[index + len(needle) :])
                match = _ATTRIBUTE_RE.match(rest)
                return match.group(1) if match else None
            index = expr.find(needle, index + 1)
    return None


def analyze_static_dependencies(mapping: IacMapping) -> StaticAnalysis:
    """Downstream Terraform dependents of the target (deduplicated), minus patch removals."""
    managed = mapping.mode == "terraform"
    target = normalize_block_address(mapping.tf_address)
    target_prefix = module_prefix(target) if target else ""
    removed_plan = patch_removed_addresses(mapping)
    entries: dict[str, _DependentEntry] = {}

    for reference in mapping.references:
        block = normalize_block_address(reference.block_address)
        if block and target and _same_block(block, target):
            continue  # reference inside the target block itself
        flagged = bool(getattr(reference, "removed_by_patch", False))
        removed = flagged or _reference_removed(reference, block, removed_plan)
        key = _INDEX_SUFFIX_RE.sub("", block) if block else f"{reference.file_path}:{reference.line}"
        entry = entries.setdefault(key, _DependentEntry(address=block))
        entry.absorb_reference(
            file_path=reference.file_path,
            line=reference.line,
            expression=reference.expression,
            accessed=accessed_attribute(reference.expression, target),
            container=reference.attribute,
            removed=removed,
        )
    for dependent in mapping.downstream_dependents:
        address = normalize_block_address(dependent)
        if not address or (target and _same_block(address, target)):
            continue
        entry = entries.setdefault(_INDEX_SUFFIX_RE.sub("", address), _DependentEntry(address=address))
        entry.absorb_state_edge(removed=_removed_by_plan(address, removed_plan, target_prefix))

    dependents: list[DependentRef] = []
    removed_refs: list[DependentRef] = []
    for key, entry in entries.items():
        ref = entry.to_ref(key)
        (removed_refs if ref.removed_by_patch else dependents).append(ref)
    upstream: list[str] = []
    for item in mapping.dependencies:
        address = normalize_block_address(item)
        if address and address not in upstream and not (target and _same_block(address, target)):
            upstream.append(address)
    upstream_removed = frozenset(
        address for address in upstream if _removed_by_plan(address, removed_plan, target_prefix)
    )
    return StaticAnalysis(
        managed=managed,
        target_address=target,
        dependents=tuple(sorted(dependents, key=_dependent_sort_key)),
        removed_with_patch=tuple(sorted(removed_refs, key=_dependent_sort_key)),
        upstream=tuple(upstream),
        upstream_removed_with_patch=upstream_removed,
        patch_removed_addresses=tuple(address for _file, address in removed_plan),
    )


@dataclass
class _DependentEntry:
    """Accumulates every reference/tfstate edge of one dependent block.

    Removal semantics: when the block has HCL references, it stops depending on the target only
    if *all* of its references are removed by the patch (the tfstate edge exists because of those
    references); a tfstate-only dependent is removed only when the patch removes the block.
    """

    address: str | None
    file_path: str | None = None
    line: int | None = None
    expression: str | None = None
    accessed: str | None = None
    container: str | None = None
    sources: list[DependentSource] = field(default_factory=list)
    references_removed: bool | None = None  # AND over HCL references (None: no reference)
    state_removed: bool | None = None

    def absorb_reference(
        self,
        *,
        file_path: str,
        line: int,
        expression: str,
        accessed: str | None,
        container: str | None,
        removed: bool,
    ) -> None:
        if self.file_path is None:
            self.file_path, self.line = file_path, line
            self.expression, self.accessed, self.container = expression, accessed, container
        self.references_removed = removed if self.references_removed is None else (
            self.references_removed and removed
        )
        if "hcl_reference" not in self.sources:
            self.sources.append("hcl_reference")

    def absorb_state_edge(self, *, removed: bool) -> None:
        self.state_removed = removed if self.state_removed is None else self.state_removed and removed
        if "tfstate" not in self.sources:
            self.sources.append("tfstate")

    def to_ref(self, key: str) -> DependentRef:
        if self.references_removed is not None:
            removed = self.references_removed
        else:
            removed = bool(self.state_removed)
        return DependentRef(
            key=key,
            address=self.address,
            file_path=self.file_path,
            line=self.line,
            expression=self.expression,
            accessed_attribute=self.accessed,
            container_attribute=self.container,
            sources=tuple(self.sources),
            removed_by_patch=removed,
        )


def _reference_removed(
    reference: IacReference, block: str | None, removed_plan: Sequence[tuple[str, str]]
) -> bool:
    if not block:
        return False
    base = resource_base(block)
    return any(
        file == reference.file_path and base == removed_address for file, removed_address in removed_plan
    )


def _dependent_sort_key(ref: DependentRef) -> tuple[str, int, str]:
    return (ref.file_path or "~", ref.line or 0, ref.key)


# ======================================================================================
# Formatting helpers (shared with the policy engine)
# ======================================================================================


def format_count(value: int) -> str:
    """Compact human count: 950 → "950", 12400 → "12.4k", 3_200_000 → "3.2M"."""
    if value < 1000:
        return str(value)
    if value < 1_000_000:
        return f"{value / 1000:.1f}".rstrip("0").rstrip(".") + "k"
    return f"{value / 1_000_000:.1f}".rstrip("0").rstrip(".") + "M"


def format_age(moment: datetime, now: datetime) -> str:
    delta = ensure_utc(now) - ensure_utc(moment)
    if delta.total_seconds() < 3600:
        return "within the last hour"
    if delta < timedelta(days=1):
        return f"{int(delta.total_seconds() // 3600)} h ago"
    return f"{delta.days} d ago"


def target_group_kind(group: TargetGroupDependency) -> str:
    protocol = (group.protocol or "").upper()
    if protocol in ("HTTP", "HTTPS", "GRPC"):
        return "alb_target_group"
    if protocol in ("TCP", "TLS", "UDP", "TCP_UDP"):
        return "nlb_target_group"
    if protocol == "GENEVE":
        return "gwlb_target_group"
    return "target_group"


def target_group_label(group: TargetGroupDependency) -> str:
    balancers = group.load_balancer_names
    if not balancers:
        return group.name
    more = f" +{len(balancers) - 1}" if len(balancers) > 1 else ""
    return f"{balancers[0]}{more} ({group.name})"


def describe_target_group(status: TargetGroupStatus) -> str:
    group = status.dependency
    return f"{target_group_label(group)}: {status.reason}"


def describe_route53(status: Route53Status) -> str:
    record = status.dependency
    name = record.name.rstrip(".")
    failover = (record.failover or "").upper()
    if failover:
        return f"Route53 failover {failover} {record.type} {name}"
    return f"Route53 {record.type} {name}"


def route53_edge_label(record: Route53RecordDependency) -> str:
    name = record.name.rstrip(".")
    failover = (record.failover or "").strip().upper()
    if failover:
        return f"failover {failover} → {name}"
    if record.set_identifier:
        return f"resolves {name} ({record.type}, {record.set_identifier})"
    return f"resolves {name} ({record.type})"


def reference_edge_label(ref: DependentRef) -> str:
    if ref.removed_by_patch:
        return "removed by the same patch"
    if "hcl_reference" not in ref.sources:
        return "depends on it (TF state)"
    attribute = f".{ref.accessed_attribute}" if ref.accessed_attribute else "it"
    container = _container_phrase(ref.address)
    return f"references {attribute} {container}".strip()


def _container_phrase(address: str | None) -> str:
    if not address:
        return ""
    parts = split_address(address)
    if not parts:
        return ""
    head = parts[0]
    if head == "output":
        return "in output"
    if head == "locals" or head == "local":
        return "in locals"
    if head == "module" and len(parts) >= 2:
        return f"in module {_INDEX_SUFFIX_RE.sub('', parts[1])}"
    if head == "data" and len(parts) >= 3:
        return f"in data.{parts[1]}.{_INDEX_SUFFIX_RE.sub('', parts[2])}"
    return f"in {resource_base(address)}"


# ======================================================================================
# React Flow graph
# ======================================================================================


def _slug(value: str, max_len: int = 40) -> str:
    slug = _SLUG_RE.sub("-", value.lower()).strip("-") or "x"
    if len(slug) > max_len:
        digest = hashlib.sha1(value.encode("utf-8"), usedforsecurity=False).hexdigest()[:6]
        slug = slug[: max_len - 7].rstrip("-") + "-" + digest
    return slug


def _json_safe(value: Any) -> Any:
    if isinstance(value, str):
        return str(value)  # also turns StrEnum members into plain strings
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float("inf"), float("-inf")) else None
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=str) if isinstance(value, (set, frozenset)) else value
        return [_json_safe(item) for item in items]
    if hasattr(value, "value") and isinstance(value.value, str):  # enums
        return value.value
    return str(value)


@dataclass
class _PendingNode:
    base_id: str
    type: NodeType
    data: dict[str, Any]
    column: Column
    edge_label: str
    edge_risk: EdgeRisk
    edge_outbound: bool = False  # True: edge goes target → node (target depends on node)
    order: int = 0
    pinned: bool = False  # always kept (and listed first) when a column overflows


@dataclass
class _GraphBuilder:
    target_id: str = "res-target"
    nodes: list[GraphNode] = field(default_factory=list)
    edges: list[GraphEdge] = field(default_factory=list)
    used_ids: set[str] = field(default_factory=set)
    used_edge_ids: set[str] = field(default_factory=set)

    def unique(self, base: str, used: set[str]) -> str:
        candidate, suffix = base, 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        used.add(candidate)
        return candidate

    def add_node(
        self, base_id: str, node_type: NodeType, data: dict[str, Any], column: Column, x: float, y: float
    ) -> str:
        node_id = self.unique(base_id, self.used_ids)
        payload = _json_safe({**data, "column": column})
        self.nodes.append(
            GraphNode(id=node_id, type=node_type, data=payload, position={"x": round(x, 1), "y": round(y, 1)})
        )
        return node_id

    def add_edge(self, source: str, target: str, label: str, risk: EdgeRisk) -> None:
        if source not in self.used_ids or target not in self.used_ids:
            raise ValueError(f"edge {source} → {target} references an unknown node")
        edge_id = self.unique(f"e-{source}--{target}", self.used_edge_ids)
        self.edges.append(GraphEdge(id=edge_id, source=source, target=target, label=label, risk=risk))


def _column_offsets(count: int) -> list[float]:
    return [(index - (count - 1) / 2.0) * ROW_GAP for index in range(count)]


def _cap_column(pending: list[_PendingNode], column: Column) -> list[_PendingNode]:
    """Order a column (riskiest first upstream, declaration order for IaC) and cap its size."""
    pinned = [item for item in pending if item.pinned]
    ordered = pinned + sorted(
        (item for item in pending if not item.pinned),
        key=lambda item: (-_RISK_RANK[item.edge_risk], item.order),
    )
    if len(ordered) <= MAX_COLUMN_NODES:
        return sorted(ordered, key=lambda item: item.order) if column == "static" else ordered
    kept = ordered[: MAX_COLUMN_NODES - 1]
    hidden = ordered[MAX_COLUMN_NODES - 1 :]
    worst = max(hidden, key=lambda item: _RISK_RANK[item.edge_risk]).edge_risk
    overflow = _PendingNode(
        base_id=f"more-{column}",
        type="dependency" if column == "upstream" else "iacFile",
        data={
            "label": f"+{len(hidden)} more",
            "resourceType": "more",
            "hiddenCount": len(hidden),
            "hidden": [item.data.get("label") for item in hidden],
        },
        column=column,
        edge_label=f"{len(hidden)} more dependencies",
        edge_risk=worst,
        order=10_000,
    )
    if column == "static":
        kept = sorted(kept, key=lambda item: item.order)
    return [*kept, overflow]


def _short(text: str, limit: int = 90) -> str:
    collapsed = " ".join(text.split())
    return collapsed if len(collapsed) <= limit else collapsed[: limit - 1].rstrip() + "…"


def _target_label(resource: DiscoveredResource) -> str:
    specs = resource.specs
    detail: str | None = None
    if resource.resource_type is ResourceType.EC2_INSTANCE:
        detail = _opt_str(specs.get("instance_type"))
    elif resource.resource_type is ResourceType.RDS_INSTANCE:
        detail = _opt_str(specs.get("instance_class"))
    elif resource.resource_type is ResourceType.EBS_VOLUME:
        volume_type, size = specs.get("volume_type"), specs.get("size_gib")
        if volume_type and size is not None:
            detail = f"{volume_type} {_fmt_number(size)} GiB"
        else:
            detail = _opt_str(volume_type)
    elif resource.resource_type is ResourceType.NAT_GATEWAY:
        detail = "NAT gateway"
    elif resource.resource_type is ResourceType.EIP:
        detail = _opt_str(specs.get("public_ip")) or "Elastic IP"
    elif resource.resource_type is ResourceType.EBS_SNAPSHOT:
        size = specs.get("volume_size_gib")
        detail = f"{_fmt_number(size)} GiB snapshot" if size is not None else "snapshot"
    return f"{resource.resource_id} ({detail})" if detail else resource.resource_id


def _opt_str(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def _fmt_number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _runtime_risk(*, teardown: bool, resize: bool, active: bool) -> EdgeRisk:
    if not active:
        return "safe"
    if teardown:
        return "blocking"
    return "warning" if resize else "info"


def _upstream_nodes(
    resource: DiscoveredResource,
    finding: CandidateFinding,
    runtime: RuntimeAnalysis | None,
    *,
    teardown: bool,
    resize: bool,
) -> list[_PendingNode]:
    pending: list[_PendingNode] = []

    def add(base_id: str, data: dict[str, Any], label: str, risk: EdgeRisk, outbound: bool = False) -> None:
        pending.append(
            _PendingNode(base_id, "dependency", data, "upstream", label, risk, outbound, len(pending))
        )

    network = runtime.network if runtime else None
    if runtime is not None:
        for tg_status in runtime.target_groups:
            group = tg_status.dependency
            protocol = group.protocol.upper() if group.protocol else "traffic"
            label = (
                f"forwards {protocol} ({format_count(group.request_count_30d)} req/30d, "
                f"{(group.target_health or 'unknown').lower()})"
            )
            add(
                f"tg-{_slug(group.name or group.arn)}",
                {
                    "label": target_group_label(group),
                    "resourceType": target_group_kind(group),
                    "trafficActive": tg_status.active,
                    "targetHealth": group.target_health,
                    "healthCheckEnabled": group.health_check_enabled,
                    "requestCount30d": group.request_count_30d,
                    "loadBalancers": list(group.load_balancer_names),
                    "protocol": group.protocol,
                    "port": group.port,
                    "arn": group.arn,
                    "reason": tg_status.reason,
                },
                label,
                _runtime_risk(teardown=teardown, resize=resize, active=tg_status.active),
            )
        for record_status in runtime.route53_records:
            record = record_status.dependency
            identity = "-".join(
                part for part in (record.name.rstrip("."), record.type, record.set_identifier) if part
            )
            add(
                f"r53-{_slug(identity)}",
                {
                    "label": f"{record.name.rstrip('.')} ({record.type})",
                    "resourceType": "route53_record",
                    "trafficActive": record_status.active,
                    "zone": record.zone_name,
                    "zoneId": record.zone_id,
                    "recordType": record.type,
                    "failover": record.failover,
                    "setIdentifier": record.set_identifier,
                    "values": list(record.values),
                    "reason": record_status.reason,
                },
                route53_edge_label(record),
                _runtime_risk(teardown=teardown, resize=resize, active=record_status.active),
            )
    if network is not None:
        for asg in network.autoscaling_groups:
            hooks = f", hooks: {', '.join(asg.lifecycle_hooks)}" if asg.lifecycle_hooks else ""
            add(
                f"asg-{_slug(asg.name)}",
                {
                    "label": asg.name,
                    "resourceType": "autoscaling_group",
                    "desiredCapacity": asg.desired_capacity,
                    "minSize": asg.min_size,
                    "maxSize": asg.max_size,
                    "lifecycleHooks": list(asg.lifecycle_hooks),
                },
                f"member of ASG (desired {asg.desired_capacity}, min {asg.min_size}){hooks}",
                "warning" if teardown else "info",
            )
        for table in network.route_tables:
            destinations = _route_destinations(table.routes)
            subnets = len(table.associated_subnets)
            add(
                _slug(table.route_table_id),
                {
                    "label": table.route_table_id,
                    "resourceType": "route_table",
                    "vpcId": table.vpc_id,
                    "routes": table.routes,
                    "associatedSubnets": list(table.associated_subnets),
                },
                f"routes {destinations or 'traffic'} via this resource ({subnets} subnet{'s' if subnets != 1 else ''})",
                "warning" if teardown and subnets else "info",
            )
        for alarm in network.cloudwatch_alarms:
            actions = " · actions enabled" if alarm.actions_enabled else ""
            add(
                f"alarm-{_slug(alarm.alarm_name)}",
                {
                    "label": alarm.alarm_name,
                    "resourceType": "cloudwatch_alarm",
                    "metricName": alarm.metric_name,
                    "state": alarm.state,
                    "actionsEnabled": alarm.actions_enabled,
                },
                f"watches {alarm.metric_name} ({alarm.state}){actions}",
                "warning" if teardown and alarm.actions_enabled else "info",
            )
        for group in network.security_groups:
            extras: list[str] = []
            if group.referenced_by_groups:
                extras.append(f"referenced by {len(group.referenced_by_groups)} SG")
            if group.inbound_from_groups:
                extras.append(f"inbound from {len(group.inbound_from_groups)} SG")
            add(
                _slug(group.group_id),
                {
                    "label": f"{group.group_id} ({group.group_name})" if group.group_name else group.group_id,
                    "resourceType": "security_group",
                    "inboundFromGroups": list(group.inbound_from_groups),
                    "referencedByGroups": list(group.referenced_by_groups),
                },
                "attached security group" + (f" ({', '.join(extras)})" if extras else ""),
                "info",
            )
        for eni in network.network_interfaces:
            add(
                _slug(eni.eni_id),
                {
                    "label": eni.eni_id,
                    "resourceType": "eni",
                    "privateIp": eni.private_ip,
                    "publicIp": eni.public_ip,
                    "status": eni.status,
                    "attachmentInstanceId": eni.attachment_instance_id,
                },
                f"attached ENI ({eni.status})",
                "info",
            )
    for node in _spec_attachments(resource, finding, teardown=teardown):
        node.order = len(pending)
        pending.append(node)
    return pending


def _route_destinations(routes: Sequence[Mapping[str, Any]]) -> str:
    keys = ("DestinationCidrBlock", "destination_cidr_block", "destination", "cidr_block",
            "DestinationIpv6CidrBlock", "DestinationPrefixListId")  # fmt: skip
    found: list[str] = []
    for route in routes:
        for key in keys:
            value = route.get(key)
            if value:
                text = str(value)
                if text not in found:
                    found.append(text)
                break
    if len(found) > 3:
        return ", ".join(found[:3]) + f" +{len(found) - 3}"
    return ", ".join(found)


def _spec_attachments(
    resource: DiscoveredResource, finding: CandidateFinding, *, teardown: bool
) -> list[_PendingNode]:
    """Dependencies known from the discovered specs themselves (no extra API calls)."""
    specs = resource.specs
    nodes: list[_PendingNode] = []

    def add(base_id: str, data: dict[str, Any], label: str, risk: EdgeRisk, outbound: bool) -> None:
        nodes.append(_PendingNode(base_id, "dependency", data, "upstream", label, risk, outbound))

    kind = resource.resource_type
    if kind is ResourceType.EBS_VOLUME:
        instance_id = _opt_str(specs.get("attached_instance_id"))
        if instance_id:
            device = _opt_str(specs.get("device"))
            add(
                f"att-{_slug(instance_id)}",
                {"label": f"{instance_id} ({device})" if device else instance_id, "resourceType": "ec2_instance"},
                f"mounts it as {device}" if device else "mounts it",
                "warning" if teardown else "info",
                False,
            )
    elif kind is ResourceType.EC2_INSTANCE:
        volumes = specs.get("attached_volume_ids")
        if isinstance(volumes, list):
            for volume_id in [str(item) for item in volumes][:4]:
                add(
                    f"att-{_slug(volume_id)}",
                    {"label": volume_id, "resourceType": "ebs_volume"},
                    "attached EBS volume",
                    "info",
                    True,
                )
    elif kind is ResourceType.EIP:
        holder = _opt_str(specs.get("instance_id")) or _opt_str(specs.get("network_interface_id"))
        if holder:
            add(
                f"att-{_slug(holder)}",
                {"label": holder, "resourceType": "ec2_instance" if holder.startswith("i-") else "eni"},
                "uses this Elastic IP",
                "warning" if teardown else "info",
                False,
            )
    elif kind is ResourceType.NAT_GATEWAY:
        allocation = _opt_str(specs.get("allocation_id"))
        if allocation:
            public_ip = _opt_str(specs.get("public_ip"))
            add(
                f"att-{_slug(allocation)}",
                {"label": f"{allocation} ({public_ip})" if public_ip else allocation, "resourceType": "eip"},
                "provides the NAT public IP",
                "info",
                False,
            )
    elif kind is ResourceType.RDS_INSTANCE:
        endpoint = _opt_str(specs.get("endpoint_address"))
        if endpoint:
            connections = _max_stat(finding, "DatabaseConnections")
            suffix = f" (max {connections} connections)" if connections is not None else ""
            add(
                f"rds-endpoint-{_slug(endpoint)}",
                {"label": endpoint, "resourceType": "rds_endpoint", "maxConnections": connections},
                f"client endpoint{suffix}",
                "info",
                False,
            )
        source = _opt_str(specs.get("replica_source"))
        if source:
            add(
                f"rds-source-{_slug(source)}",
                {"label": source, "resourceType": "rds_instance"},
                "replication source",
                "info",
                False,
            )
    return nodes


def _max_stat(finding: CandidateFinding, metric: str) -> int | None:
    analysis = finding.analysis
    if analysis is None:
        return None
    stats = analysis.stats.get(metric)
    if stats is None:
        return None
    return int(round(stats.max))


def _static_nodes(
    mapping: IacMapping, static: StaticAnalysis, *, teardown: bool
) -> list[_PendingNode]:
    pending: list[_PendingNode] = []

    def add(
        base_id: str,
        data: dict[str, Any],
        label: str,
        risk: EdgeRisk,
        outbound: bool = False,
        pinned: bool = False,
    ) -> None:
        pending.append(
            _PendingNode(base_id, "iacFile", data, "static", label, risk, outbound, len(pending), pinned)
        )

    tier = mapping.tier
    if mapping.mode == "clickops":
        add(
            "iac-clickops",
            {
                "label": "ClickOps — no Terraform owner",
                "tier": None,
                "mode": "clickops",
                "originHint": mapping.origin_hint,
                "hasRunbook": bool(mapping.runbook_sh),
            },
            "unmanaged — Verified Ops Runbook",
            "info",
            pinned=True,
        )
    else:
        if mapping.file_path:
            label = f"{mapping.file_path}:{mapping.line_start}" if mapping.line_start else mapping.file_path
        else:
            label = mapping.tf_address or "Terraform state"
        edge_label = {
            1: "manages via TF state",
            2: "matched via HCL AST/tags",
            3: "resolved by LLM (dynamic module)" if mapping.resolver == "llm" else "resolved heuristically (dynamic module)",
        }.get(tier or 0, "manages via Terraform")
        add(
            "tf-target",
            {
                "label": label,
                "tier": tier,
                "mode": mapping.mode,
                "resolver": mapping.resolver,
                "address": mapping.tf_address,
                "confidence": round(mapping.confidence, 3),
                "repo": mapping.repo,
                "filePath": mapping.file_path,
                "lineStart": mapping.line_start,
                "lineEnd": mapping.line_end,
                "stateKey": mapping.state_key,
                "patchOps": [_describe_op(op.op, op.attr, op.block_labels, op.value) for op in mapping.patch_plan],
            },
            edge_label,
            "warning" if tier == 3 or tier is None else "info",
            pinned=True,
        )
        seen_files = {mapping.file_path}
        for op in mapping.patch_plan:
            if op.file in seen_files:
                continue
            seen_files.add(op.file)
            ops = [item for item in mapping.patch_plan if item.file == op.file]
            first = ops[0]
            verb = {"update_attribute": "sets", "add_attribute": "adds", "remove_block": "removes"}[first.op]
            subject = first.attr or ".".join(first.block_labels) or first.block_type
            add(
                f"tf-patch-{_slug(op.file)}",
                {
                    "label": op.file,
                    "tier": tier,
                    "kind": "patch",
                    "patchOps": [_describe_op(item.op, item.attr, item.block_labels, item.value) for item in ops],
                },
                f"patch {verb} {subject}" + (f" (+{len(ops) - 1} ops)" if len(ops) > 1 else ""),
                "info",
            )
    for ref in (*static.dependents, *static.removed_with_patch):
        risk: EdgeRisk
        if ref.removed_by_patch:
            risk = "safe"
        elif teardown:
            risk = "blocking"
        else:
            risk = "info"
        add(
            f"tf-ref-{_slug(ref.key)}",
            {
                "label": ref.location or ref.address or ref.key,
                "tier": tier,
                "address": ref.address,
                "expression": ref.expression,
                "filePath": ref.file_path,
                "line": ref.line,
                "sources": list(ref.sources),
                "removedByPatch": ref.removed_by_patch,
            },
            reference_edge_label(ref),
            risk,
        )
    for address in static.upstream:
        removed = address in static.upstream_removed_with_patch
        add(
            f"tf-up-{_slug(address)}",
            {"label": address, "tier": tier, "address": address, "relation": "upstream", "removedByPatch": removed},
            "removed by the same patch" if removed else "depends on (TF state)",
            "info" if removed else "safe",
            outbound=True,
        )
    return pending


def _describe_op(op: str, attr: str | None, labels: Sequence[str], value: str | None) -> str:
    if op == "remove_block":
        return f"remove_block {'.'.join(labels)}"
    target = attr or "?"
    return f"{op} {target} = {value}" if value is not None else f"{op} {target}"


def _intent_edge(intent: IntentOutcome, deducted: bool) -> tuple[str, EdgeRisk]:
    assessment = intent.assessment
    label = assessment.flags[0] if assessment.flags else _short(assessment.explanation, 60)
    level = assessment.risk_level
    if level is RiskLevel.HIGH:
        return label, "blocking" if deducted else "warning"
    if level is RiskLevel.MEDIUM:
        return label, "warning"
    return label, "info"


def build_blast_radius_graph(
    *,
    resource: DiscoveredResource,
    finding: CandidateFinding,
    mapping: IacMapping,
    static: StaticAnalysis,
    runtime: RuntimeAnalysis | None,
    intent: IntentOutcome | None,
    decision: PolicyDecision,
) -> BlastRadiusGraph:
    """Assemble the SPEC §7.4 React Flow payload with a deterministic layout."""
    action = finding.recommended_action.action
    teardown = decision.teardown
    resize = action is ActionKind.RESIZE
    builder = _GraphBuilder()

    upstream = _cap_column(
        _upstream_nodes(resource, finding, runtime, teardown=teardown, resize=resize), "upstream"
    )
    static_column = _cap_column(_static_nodes(mapping, static, teardown=teardown), "static")

    guardrail: list[_PendingNode] = []
    if intent is not None and (
        intent.assessment.risk_level is not RiskLevel.NONE or intent.assessment.flags
    ):
        edge_label, edge_risk = _intent_edge(intent, decision.intent_deducted)
        assessment = intent.assessment
        guardrail.append(
            _PendingNode(
                "intent",
                "intent",
                {
                    "label": f"Intent guardrail: {assessment.risk_level.value}",
                    "riskLevel": assessment.risk_level.value,
                    "flags": list(assessment.flags),
                    "explanation": assessment.explanation,
                    "analyzer": assessment.analyzer,
                    "deducted": decision.intent_deducted,
                    "evidence": [
                        {"source": item.source, "location": item.location} for item in assessment.evidence
                    ],
                },
                "guardrail",
                edge_label,
                edge_risk,
            )
        )
    policy_node = _policy_node(decision)
    if policy_node is not None:
        guardrail.append(policy_node)

    # Target node at the centre.
    builder.add_node(
        "res-target",
        "targetResource",
        {
            "label": _target_label(resource),
            "resourceId": resource.resource_id,
            "name": resource.name,
            "resourceType": resource.resource_type.value,
            "env": resource.environment.value,
            "region": resource.region,
            "status": finding.workload_class.value.lower(),
            "findingType": finding.finding_type.value,
            "action": action.value,
            "actionSummary": finding.recommended_action.summary,
            "safetyScore": decision.safety_score,
            "findingStatus": decision.status.value,
            "monthlySavingsUsd": round(finding.monthly_savings_usd, 2),
        },
        "target",
        TARGET_X,
        0.0,
    )
    extents = [0.0]
    for x, items in ((UPSTREAM_X, upstream), (STATIC_X, static_column)):
        offsets = _column_offsets(len(items))
        for item, y in zip(items, offsets, strict=True):
            node_id = builder.add_node(item.base_id, item.type, item.data, item.column, x, y)
            if item.edge_outbound:
                builder.add_edge(builder.target_id, node_id, item.edge_label, item.edge_risk)
            else:
                builder.add_edge(node_id, builder.target_id, item.edge_label, item.edge_risk)
        if offsets:
            extents.append(max(abs(offsets[0]), abs(offsets[-1])))
    guardrail_y = max(extents) + GUARDRAIL_GAP
    count = len(guardrail)
    for index, item in enumerate(guardrail):
        x = (index - (count - 1) / 2.0) * GUARDRAIL_SPREAD
        node_id = builder.add_node(item.base_id, item.type, item.data, "guardrail", x, guardrail_y)
        builder.add_edge(node_id, builder.target_id, item.edge_label, item.edge_risk)
    return BlastRadiusGraph(nodes=builder.nodes, edges=builder.edges)


def _policy_node(decision: PolicyDecision) -> _PendingNode | None:
    data: dict[str, Any] = {
        "status": decision.status.value,
        "safetyScore": decision.safety_score,
        "reasons": list(decision.blocked_reasons),
    }
    if decision.status is FindingStatus.IGNORED_BY_POLICY and decision.protected_tag is not None:
        key, value = decision.protected_tag
        data["label"] = f"Policy: {key}={value}"
        return _PendingNode("policy", "policy", data, "guardrail", "skipped by policy", "blocking")
    if decision.status is FindingStatus.BLOCKED_SAFETY:
        data["label"] = f"Policy: blocked (S {decision.safety_score:.3f})"
        first = decision.blocked_reasons[0] if decision.blocked_reasons else "safety gate"
        return _PendingNode("policy", "policy", data, "guardrail", f"hard-blocked: {_short(first, 70)}", "blocking")
    return None
