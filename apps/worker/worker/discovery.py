"""Inventory discovery: raw boto3-shaped dicts -> normalized :class:`DiscoveredResource` (CONTRACTS §2.1).

Regions are scanned concurrently; one failing region/resource-type yields a warning (appended to the
optional ``warnings`` list and logged) instead of aborting the scan.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from typing import Any

from worker.domain import HOURS_PER_MONTH, DiscoveredResource, Environment, ResourceType
from worker.pricing.catalog import PricingCatalog, PricingNotFoundError, normalize_rds_engine
from worker.providers.base import ICloudProvider

log = logging.getLogger(__name__)

_ENV_TAG_KEYS = ("Environment", "environment", "Env", "env", "ENV", "Stage", "stage", "STAGE")
_ENV_VALUES: dict[str, Environment] = {
    "prod": Environment.PROD,
    "production": Environment.PROD,
    "prd": Environment.PROD,
    "live": Environment.PROD,
    "staging": Environment.STAGING,
    "stage": Environment.STAGING,
    "stg": Environment.STAGING,
    "uat": Environment.STAGING,
    "preprod": Environment.STAGING,
    "qa": Environment.STAGING,
    "dev": Environment.DEV,
    "development": Environment.DEV,
    "test": Environment.DEV,
    "sandbox": Environment.DEV,
}
_AMI_RE = re.compile(r"\b(ami-[0-9a-f]{8,17})\b")


def tags_to_dict(raw: Any) -> dict[str, str]:
    """boto3 ``[{"Key","Value"}]`` (or ``TagList``) -> plain dict."""
    if isinstance(raw, dict):
        return {str(k): str(v) for k, v in raw.items()}
    return {str(t["Key"]): str(t.get("Value", "")) for t in (raw or []) if isinstance(t, dict) and "Key" in t}


def infer_environment(tags: dict[str, str], name: str | None = None) -> Environment:
    """Tag Environment/env/Env/stage -> name prefix -> name token -> unknown."""
    for key in _ENV_TAG_KEYS:
        value = tags.get(key)
        if value and (env := _ENV_VALUES.get(value.strip().lower())):
            return env
    if name:
        lowered = name.strip().lower()
        tokens = [t for t in re.split(r"[-_/.:\s]+", lowered) if t]
        if tokens and (env := _ENV_VALUES.get(tokens[0])):
            return env
        for tok in tokens[1:]:
            if env := _ENV_VALUES.get(tok):
                return env
    return Environment.UNKNOWN


def _tag_name(tags: dict[str, str]) -> str | None:
    return tags.get("Name") or None


def _aware(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)
    return None


def _flatten(items: list[dict[str, Any]], nested_key: str) -> list[dict[str, Any]]:
    """Accept both flat resource dicts and ``describe_*`` envelopes (``Reservations``)."""
    out: list[dict[str, Any]] = []
    for it in items:
        if nested_key in it and isinstance(it[nested_key], list) and "InstanceId" not in it:
            out.extend(it[nested_key])
        else:
            out.append(it)
    return out


def _safe_cost(fn: Callable[[], float | None], what: str) -> float:
    try:
        value = fn()
    except (PricingNotFoundError, ValueError, KeyError) as exc:
        log.warning("no price for %s: %s", what, exc)
        return 0.0
    return float(value or 0.0)


# --------------------------------------------------------------------------------------
# Normalizers
# --------------------------------------------------------------------------------------


def _ec2(raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog) -> DiscoveredResource | None:
    state = (raw.get("State") or {}).get("Name", "unknown")
    if state in {"terminated", "shutting-down"}:
        return None
    iid = raw["InstanceId"]
    tags = tags_to_dict(raw.get("Tags"))
    name = _tag_name(tags)
    itype = raw.get("InstanceType", "")
    spec = catalog.ec2(region, itype)
    cpu_opts = raw.get("CpuOptions") or {}
    vcpu = spec.vcpu if spec else (int(cpu_opts.get("CoreCount", 0)) * int(cpu_opts.get("ThreadsPerCore", 1)) or None)
    arch = spec.arch if spec else raw.get("Architecture")
    cost = 0.0
    if state == "running" and spec is not None:
        cost = spec.hourly_usd * HOURS_PER_MONTH
    volumes = [
        (m.get("Ebs") or {}).get("VolumeId")
        for m in raw.get("BlockDeviceMappings", [])
        if (m.get("Ebs") or {}).get("VolumeId")
    ]
    launch = _aware(raw.get("LaunchTime"))
    specs: dict[str, Any] = {
        "instance_type": itype,
        "vcpu": vcpu,
        "ram_gb": spec.ram_gb if spec else None,
        "arch": arch,
        "state": state,
        "az": (raw.get("Placement") or {}).get("AvailabilityZone"),
        "launch_time": launch.isoformat() if launch else None,
        "platform": raw.get("PlatformDetails") or raw.get("Platform") or "Linux/UNIX",
        "private_ip": raw.get("PrivateIpAddress"),
        "public_ip": raw.get("PublicIpAddress"),
        "asg_name": tags.get("aws:autoscaling:groupName"),
        "has_memory_metric": False,
        "attached_volume_ids": volumes,
        "security_group_ids": [g.get("GroupId") for g in raw.get("SecurityGroups", []) if g.get("GroupId")],
        "subnet_id": raw.get("SubnetId"),
        "vpc_id": raw.get("VpcId"),
        "net_gbps_baseline": spec.net_gbps_baseline if spec else None,
    }
    return DiscoveredResource(
        resource_id=iid,
        resource_arn=f"arn:aws:ec2:{region}:{account}:instance/{iid}",
        resource_type=ResourceType.EC2_INSTANCE,
        region=region,
        account_id=account,
        name=name,
        environment=infer_environment(tags, name),
        tags=tags,
        specs=specs,
        monthly_cost_usd=cost,
        created_at=launch,
        raw=raw,
    )


def _ebs(raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog) -> DiscoveredResource:
    vid = raw["VolumeId"]
    tags = tags_to_dict(raw.get("Tags"))
    name = _tag_name(tags)
    vtype = str(raw.get("VolumeType", "gp2")).lower()
    size = float(raw.get("Size", 0))
    iops, tput = raw.get("Iops"), raw.get("Throughput")
    cost = _safe_cost(lambda: catalog.ebs_monthly(region, vtype, size, iops, tput), f"{vtype} volume {vid}")
    att = (raw.get("Attachments") or [None])[0] or {}
    created = _aware(raw.get("CreateTime"))
    specs: dict[str, Any] = {
        "volume_type": vtype,
        "size_gib": int(size),
        "iops": iops,
        "throughput": tput,
        "state": raw.get("State", "unknown"),
        "az": raw.get("AvailabilityZone"),
        "attached_instance_id": att.get("InstanceId"),
        "device": att.get("Device"),
        "delete_on_termination": att.get("DeleteOnTermination"),
        "encrypted": raw.get("Encrypted"),
        "snapshot_id": raw.get("SnapshotId") or None,
        "create_time": created.isoformat() if created else None,
    }
    return DiscoveredResource(
        resource_id=vid,
        resource_arn=f"arn:aws:ec2:{region}:{account}:volume/{vid}",
        resource_type=ResourceType.EBS_VOLUME,
        region=region,
        account_id=account,
        name=name,
        environment=infer_environment(tags, name),
        tags=tags,
        specs=specs,
        monthly_cost_usd=cost,
        created_at=created,
        raw=raw,
    )


def _rds(raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog) -> DiscoveredResource:
    dbid = raw["DBInstanceIdentifier"]
    tags = tags_to_dict(raw.get("TagList") or raw.get("Tags"))
    engine = str(raw.get("Engine", "postgres"))
    iclass = raw.get("DBInstanceClass", "")
    multi_az = bool(raw.get("MultiAZ", False))
    spec = catalog.rds(region, iclass, normalize_rds_engine(engine))
    storage_type = str(raw.get("StorageType", "gp2"))
    alloc = float(raw.get("AllocatedStorage", 0))
    inst_cost = spec.hourly_usd * HOURS_PER_MONTH * (2.0 if multi_az else 1.0) if spec else 0.0
    stor_cost = _safe_cost(
        lambda: catalog.rds_storage_monthly(
            region, storage_type, alloc, iops=raw.get("Iops"), throughput=raw.get("StorageThroughput"),
            multi_az=multi_az,
        ),
        f"RDS {storage_type} storage {dbid}",
    )
    status = raw.get("DBInstanceStatus", "unknown")
    replica_src = raw.get("ReadReplicaSourceDBInstanceIdentifier")
    created = _aware(raw.get("InstanceCreateTime"))
    specs: dict[str, Any] = {
        "instance_class": iclass,
        "engine": engine,
        "engine_version": raw.get("EngineVersion"),
        "vcpu": spec.vcpu if spec else None,
        "ram_gb": spec.ram_gb if spec else None,
        "multi_az": multi_az,
        "storage_type": storage_type,
        "allocated_storage_gib": int(alloc),
        "status": status,
        "is_replica": bool(replica_src),
        "replica_source": replica_src,
        "endpoint_address": (raw.get("Endpoint") or {}).get("Address"),
        "arch": spec.arch if spec else None,
        "instance_monthly_usd": inst_cost,
        "storage_monthly_usd": stor_cost,
    }
    return DiscoveredResource(
        resource_id=dbid,
        resource_arn=raw.get("DBInstanceArn") or f"arn:aws:rds:{region}:{account}:db:{dbid}",
        resource_type=ResourceType.RDS_INSTANCE,
        region=region,
        account_id=account,
        name=dbid,
        environment=infer_environment(tags, dbid),
        tags=tags,
        specs=specs,
        monthly_cost_usd=inst_cost + stor_cost,
        created_at=created,
        raw=raw,
    )


def _nat(raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog) -> DiscoveredResource | None:
    state = raw.get("State", "unknown")
    if state in {"deleted", "deleting", "failed"}:
        return None
    nid = raw["NatGatewayId"]
    tags = tags_to_dict(raw.get("Tags"))
    name = _tag_name(tags)
    addr = (raw.get("NatGatewayAddresses") or [{}])[0]
    created = _aware(raw.get("CreateTime"))
    cost = _safe_cost(lambda: catalog.nat_monthly(region), f"NAT {nid}")
    return DiscoveredResource(
        resource_id=nid,
        resource_arn=f"arn:aws:ec2:{region}:{account}:natgateway/{nid}",
        resource_type=ResourceType.NAT_GATEWAY,
        region=region,
        account_id=account,
        name=name,
        environment=infer_environment(tags, name),
        tags=tags,
        specs={
            "state": state,
            "vpc_id": raw.get("VpcId"),
            "subnet_id": raw.get("SubnetId"),
            "public_ip": addr.get("PublicIp"),
            "allocation_id": addr.get("AllocationId"),
            "connectivity_type": raw.get("ConnectivityType", "public"),
        },
        monthly_cost_usd=cost if (raw.get("ConnectivityType", "public") == "public") else 0.0,
        created_at=created,
        raw=raw,
    )


def _eip(raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog) -> DiscoveredResource:
    alloc = raw.get("AllocationId") or raw.get("PublicIp", "")
    tags = tags_to_dict(raw.get("Tags"))
    name = _tag_name(tags)
    cost = _safe_cost(lambda: catalog.public_ipv4_monthly(region), f"EIP {alloc}")
    return DiscoveredResource(
        resource_id=alloc,
        resource_arn=f"arn:aws:ec2:{region}:{account}:elastic-ip/{alloc}",
        resource_type=ResourceType.EIP,
        region=region,
        account_id=account,
        name=name,
        environment=infer_environment(tags, name),
        tags=tags,
        specs={
            "public_ip": raw.get("PublicIp"),
            "allocation_id": raw.get("AllocationId"),
            "association_id": raw.get("AssociationId"),
            "instance_id": raw.get("InstanceId"),
            "network_interface_id": raw.get("NetworkInterfaceId"),
            "domain": raw.get("Domain", "vpc"),
        },
        monthly_cost_usd=cost,
        raw=raw,
    )


def _snapshot(
    raw: dict[str, Any], region: str, account: str, catalog: PricingCatalog, volume_ids: set[str]
) -> DiscoveredResource:
    sid = raw["SnapshotId"]
    tags = tags_to_dict(raw.get("Tags"))
    name = _tag_name(tags)
    size = float(raw.get("VolumeSize", 0))
    start = _aware(raw.get("StartTime"))
    tier = str(raw.get("StorageTier", "standard")).lower()
    vol = raw.get("VolumeId") or ""
    if "SnipOpsParentVolumeExists" in raw:
        parent_exists = bool(raw["SnipOpsParentVolumeExists"])
    else:
        parent_exists = bool(vol) and vol in volume_ids
    if "SnipOpsReferencedByImages" in raw:
        amis = [str(a) for a in (raw["SnipOpsReferencedByImages"] or [])]
    else:
        amis = sorted(set(_AMI_RE.findall(raw.get("Description") or "")))
    if tier == "archive":
        cost = _safe_cost(lambda: catalog.snapshot_archive_monthly(region, size), f"snapshot {sid}")
    else:
        cost = _safe_cost(lambda: catalog.snapshot_monthly(region, size), f"snapshot {sid}")
    return DiscoveredResource(
        resource_id=sid,
        resource_arn=f"arn:aws:ec2:{region}::snapshot/{sid}",
        resource_type=ResourceType.EBS_SNAPSHOT,
        region=region,
        account_id=account,
        name=name,
        environment=infer_environment(tags, name),
        tags=tags,
        specs={
            "volume_id": vol or None,
            "volume_size_gib": int(size),
            "start_time": start.isoformat() if start else None,
            "state": raw.get("State"),
            "description": raw.get("Description"),
            "parent_volume_exists": parent_exists,
            "referenced_by_amis": amis,
            "storage_tier": tier,
        },
        monthly_cost_usd=cost,
        created_at=start,
        raw=raw,
    )


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------


# CloudWatch Logs storage, USD per GB-month (Standard class; Infrequent Access is half). Per-region
# prices live in ``worker.detectors.hidden_tax.LOG_STORAGE_USD_PER_GB_MONTH``; this is the fallback.
# It is an estimate, the scan never bills from it.
LOGS_STORAGE_USD_PER_GB = 0.03
LOGS_IA_FACTOR = 0.5


def _log_group(raw: dict[str, Any], region: str, account: str) -> DiscoveredResource | None:
    name = raw.get("logGroupName")
    if not name:
        return None
    stored = float(raw.get("storedBytes") or 0)
    klass = str(raw.get("logGroupClass") or "STANDARD")
    from worker.detectors.hidden_tax import log_storage_price

    rate = log_storage_price(region) * (LOGS_IA_FACTOR if klass == "INFREQUENT_ACCESS" else 1.0)
    raw_tags = raw.get("tags")
    tags = {str(k): str(v) for k, v in raw_tags.items()} if isinstance(raw_tags, dict) else {}
    created_ms = raw.get("creationTime")
    created = datetime.fromtimestamp(created_ms / 1000, tz=UTC) if isinstance(created_ms, int | float) else None
    arn = str(raw.get("arn") or f"arn:aws:logs:{region}:{account}:log-group:{name}").removesuffix(":*")
    return DiscoveredResource(
        resource_id=str(name),
        resource_arn=arn,
        resource_type=ResourceType.LOG_GROUP,
        region=region,
        account_id=account,
        name=str(name),
        tags=tags,
        environment=infer_environment(tags, str(name)),
        specs={
            "retention_in_days": raw.get("retentionInDays"),
            "stored_bytes": int(stored),
            "log_group_class": klass,
            "usd_per_gb_month": rate,
        },
        monthly_cost_usd=round(stored / 1e9 * rate, 4),
        created_at=created,
    )


async def _guard(
    coro: Awaitable[list[dict[str, Any]]], what: str, region: str, warnings: list[str]
) -> list[dict[str, Any]]:
    try:
        return list(await coro)
    except Exception as exc:
        msg = f"discovery: {what} failed in {region}: {type(exc).__name__}: {exc}"
        log.warning(msg)
        warnings.append(msg)
        return []


async def _discover_region(
    cloud: ICloudProvider, region: str, account_id: str, catalog: PricingCatalog, warnings: list[str]
) -> list[DiscoveredResource]:
    vols, ec2s, rdss, nats, eips, snaps = await asyncio.gather(
        _guard(cloud.list_ebs_volumes(region), "list_ebs_volumes", region, warnings),
        _guard(cloud.list_ec2_instances(region), "list_ec2_instances", region, warnings),
        _guard(cloud.list_rds_instances(region), "list_rds_instances", region, warnings),
        _guard(cloud.list_nat_gateways(region), "list_nat_gateways", region, warnings),
        _guard(cloud.list_elastic_ips(region), "list_elastic_ips", region, warnings),
        _guard(cloud.list_ebs_snapshots(region), "list_ebs_snapshots", region, warnings),
    )
    logs = await _guard(cloud.list_log_groups(region), "list_log_groups", region, warnings)
    out: list[DiscoveredResource] = []

    def add(label: str, fn: Callable[[], DiscoveredResource | None]) -> None:
        try:
            res = fn()
        except Exception as exc:
            msg = f"discovery: could not normalize {label} in {region}: {type(exc).__name__}: {exc}"
            log.warning(msg)
            warnings.append(msg)
            return
        if res is not None:
            out.append(res)

    volume_ids = {v.get("VolumeId", "") for v in vols}
    for v in vols:
        add(f"volume {v.get('VolumeId')}", partial(_ebs, v, region, account_id, catalog))
    for i in _flatten(_flatten(ec2s, "Reservations"), "Instances"):
        add(f"instance {i.get('InstanceId')}", partial(_ec2, i, region, account_id, catalog))
    for d in rdss:
        add(f"db {d.get('DBInstanceIdentifier')}", partial(_rds, d, region, account_id, catalog))
    for n in nats:
        add(f"nat {n.get('NatGatewayId')}", partial(_nat, n, region, account_id, catalog))
    for e in eips:
        add(f"eip {e.get('AllocationId')}", partial(_eip, e, region, account_id, catalog))
    for s in snaps:
        add(f"snapshot {s.get('SnapshotId')}", partial(_snapshot, s, region, account_id, catalog, volume_ids))
    for g in logs:
        add(f"log group {g.get('logGroupName')}", partial(_log_group, g, region, account_id))
    return out


async def discover_inventory(
    cloud: ICloudProvider,
    *,
    account_id: str,
    regions: list[str],
    catalog: PricingCatalog,
    now: datetime,
    warnings: list[str] | None = None,
) -> list[DiscoveredResource]:
    """Discover and normalize every supported resource in ``regions`` (concurrently).

    ``warnings`` (optional) collects human-readable messages for regions/calls that failed.
    ``now`` is accepted for contract symmetry (point-in-time of the scan); costs are always monthly.
    """
    sink: list[str] = warnings if warnings is not None else []
    results = await asyncio.gather(
        *(_discover_region(cloud, r, account_id, catalog, sink) for r in regions), return_exceptions=True
    )
    resources: list[DiscoveredResource] = []
    for region, res in zip(regions, results, strict=True):
        if isinstance(res, BaseException):
            msg = f"discovery: region {region} failed: {type(res).__name__}: {res}"
            log.warning(msg)
            sink.append(msg)
            continue
        resources.extend(res)
    return resources
