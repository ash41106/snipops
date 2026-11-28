"""CloudWatch telemetry collection (CONTRACTS §2.1).

Builds the per-resource metric plan, fetches every metric with bounded concurrency and returns only
series that actually contain data.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from worker.domain import DiscoveredResource, MetricSeries, MetricUnit, ResourceType
from worker.providers.base import ICloudProvider

log = logging.getLogger(__name__)

DEFAULT_CONCURRENCY = 8


@dataclass(frozen=True)
class MetricSpec:
    namespace: str
    metric: str
    unit: MetricUnit
    dimension: str  # dimension name; the value is the resource id


_EC2 = [
    MetricSpec("AWS/EC2", "CPUUtilization", "percent", "InstanceId"),
    MetricSpec("AWS/EC2", "NetworkIn", "bytes_per_period", "InstanceId"),
    MetricSpec("AWS/EC2", "NetworkOut", "bytes_per_period", "InstanceId"),
    MetricSpec("CWAgent", "mem_used_percent", "percent", "InstanceId"),  # optional (agent installed)
]
_RDS = [
    MetricSpec("AWS/RDS", "CPUUtilization", "percent", "DBInstanceIdentifier"),
    MetricSpec("AWS/RDS", "DatabaseConnections", "count", "DBInstanceIdentifier"),
    MetricSpec("AWS/RDS", "FreeableMemory", "bytes", "DBInstanceIdentifier"),
    MetricSpec("AWS/RDS", "ReadIOPS", "ops", "DBInstanceIdentifier"),
    MetricSpec("AWS/RDS", "WriteIOPS", "ops", "DBInstanceIdentifier"),
]
_NAT = [
    MetricSpec("AWS/NATGateway", "BytesOutToDestination", "bytes_per_period", "NatGatewayId"),
    MetricSpec("AWS/NATGateway", "BytesInFromSource", "bytes_per_period", "NatGatewayId"),
    MetricSpec("AWS/NATGateway", "ActiveConnectionCount", "count", "NatGatewayId"),
]
_EBS = [
    MetricSpec("AWS/EBS", "VolumeReadOps", "ops", "VolumeId"),
    MetricSpec("AWS/EBS", "VolumeWriteOps", "ops", "VolumeId"),
]
METRIC_PLAN: dict[ResourceType, list[MetricSpec]] = {
    ResourceType.EC2_INSTANCE: _EC2,
    ResourceType.RDS_INSTANCE: _RDS,
    ResourceType.NAT_GATEWAY: _NAT,
    ResourceType.EBS_VOLUME: _EBS,
}


def metric_plan(resource: DiscoveredResource) -> list[MetricSpec]:
    """Metrics collected for ``resource`` (empty for EIPs and snapshots, which have no metrics)."""
    return METRIC_PLAN.get(resource.resource_type, [])


def dimensions_for(spec: MetricSpec, resource: DiscoveredResource) -> list[dict[str, str]]:
    return [{"Name": spec.dimension, "Value": resource.resource_id}]


def _utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=UTC) if ts.tzinfo is None else ts.astimezone(UTC)


async def fetch_resource_metrics(
    cloud: ICloudProvider,
    resource: DiscoveredResource,
    *,
    start: datetime,
    end: datetime,
    period_seconds: int = 3600,
    concurrency: int = DEFAULT_CONCURRENCY,
) -> dict[str, MetricSeries]:
    """Fetch the metric plan for ``resource``; metrics without data (or that error) are omitted."""
    plan = metric_plan(resource)
    if not plan:
        return {}
    sem = asyncio.Semaphore(max(1, concurrency))

    async def one(spec: MetricSpec) -> MetricSeries | None:
        async with sem:
            try:
                points = await cloud.get_metric_timeseries(
                    resource.resource_id,
                    spec.namespace,
                    spec.metric,
                    dimensions_for(spec, resource),
                    start,
                    end,
                    period_seconds,
                )
            except Exception as exc:  # noqa: BLE001 - optional/missing metrics are normal
                log.info("metric %s/%s for %s unavailable: %s", spec.namespace, spec.metric, resource.resource_id, exc)
                return None
        if not points:
            return None
        pts = sorted(((_utc(t), float(v)) for t, v in points), key=lambda p: p[0])
        return MetricSeries(
            metric=spec.metric,
            namespace=spec.namespace,
            unit=spec.unit,
            period_seconds=period_seconds,
            timestamps=[p[0] for p in pts],
            values=[p[1] for p in pts],
        )

    results = await asyncio.gather(*(one(s) for s in plan))
    return {r.metric: r for r in results if r is not None}
