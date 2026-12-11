"""Live, strictly read-only AWS provider (SPEC Â§3.1 / Â§3.2).

* Zero static keys: the worker's own credentials (instance/task role or env chain) are used only
  to call ``sts:AssumeRole`` on the customer's ``SnipOpsReadOnly`` role with the org-specific
  ``ExternalId``. The resulting session credentials live in memory only and are refreshed
  ``CREDENTIAL_REFRESH_MARGIN_S`` before expiry.
* boto3 is synchronous; every call runs in ``asyncio.to_thread`` and is wrapped in a ``tenacity``
  exponential backoff for throttling / transient transport errors (on top of botocore's own
  ``standard`` retry mode).
* Every paginated API is consumed through its paginator (or a manual ``NextToken`` loop where
  botocore ships no paginator, e.g. Cost Explorer), so results are always complete.
* No method mutates cloud state; only ``Describe*``/``List*``/``Get*``/``Lookup*`` calls are made.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Any

import boto3
from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    ConnectionClosedError,
    ConnectTimeoutError,
    EndpointConnectionError,
    ReadTimeoutError,
)
from tenacity import (
    AsyncRetrying,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from worker.domain import (
    AlarmDependency,
    AutoScalingDependency,
    NetworkDependencies,
    NetworkInterfaceDependency,
    Route53RecordDependency,
    RouteTableDependency,
    SecurityGroupDependency,
    TargetGroupDependency,
)
from worker.providers.base import ICloudProvider, ProviderError

logger = logging.getLogger(__name__)

DEFAULT_SESSION_SECONDS = 3600
CREDENTIAL_REFRESH_MARGIN_S = 300
CLOUDTRAIL_MAX_DAYS = 90
CE_RESOURCE_LEVEL_MAX_DAYS = 14
MAX_TFSTATE_BYTES = 64 * 1024 * 1024
GLOBAL_REGION = "us-east-1"  # Route53, Cost Explorer and the Price List API endpoints
PRICING_REGION = "us-east-1"

_THROTTLE_CODES = frozenset(
    {
        "Throttling",
        "ThrottlingException",
        "ThrottledException",
        "RequestThrottled",
        "RequestThrottledException",
        "TooManyRequestsException",
        "RequestLimitExceeded",
        "ProvisionedThroughputExceededException",
        "SlowDown",
        "PriorRequestNotComplete",
        "LimitExceededException",
        "ServiceUnavailable",
        "ServiceUnavailableException",
        "InternalError",
        "InternalFailure",
        "InternalServerError",
        "RequestTimeout",
        "RequestTimeoutException",
        "EC2ThrottledException",
    }
)
_TRANSPORT_ERRORS = (EndpointConnectionError, ConnectTimeoutError, ReadTimeoutError, ConnectionClosedError)

# Cost Explorer SERVICE dimension values by resource-id prefix (resource-level fallback filter).
_CE_SERVICE_BY_PREFIX: tuple[tuple[str, str], ...] = (
    ("i-", "Amazon Elastic Compute Cloud - Compute"),
    ("vol-", "EC2 - Other"),
    ("snap-", "EC2 - Other"),
    ("nat-", "EC2 - Other"),
    ("eipalloc-", "Amazon Virtual Private Cloud"),
)
_RDS_SERVICE = "Amazon Relational Database Service"


def is_retryable(exc: BaseException) -> bool:
    """Throttling, 5xx and transport failures are retried; auth/validation errors are not."""
    if isinstance(exc, _TRANSPORT_ERRORS):
        return True
    if isinstance(exc, ClientError):
        err = exc.response.get("Error", {})
        status = int(exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode") or 0)
        return err.get("Code") in _THROTTLE_CODES or status >= 500
    return False


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, ClientError):
        return str(exc.response.get("Error", {}).get("Code") or "ClientError")
    return type(exc).__name__


def _to_provider_error(exc: BaseException, what: str) -> ProviderError:
    code = _error_code(exc)
    mapped = {
        "AccessDenied": "access_denied",
        "AccessDeniedException": "access_denied",
        "UnauthorizedOperation": "access_denied",
        "AuthFailure": "access_denied",
        "ExpiredToken": "credentials_expired",
        "ExpiredTokenException": "credentials_expired",
    }.get(code, "aws_error")
    return ProviderError(f"{what} failed: {code}", code=mapped, retryable=is_retryable(exc))


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _lb_name_from_arn(arn: str) -> str:
    # arn:aws:elasticloadbalancing:<region>:<acct>:loadbalancer/app/<name>/<id>
    parts = arn.split(":", 5)[-1].split("/")
    return parts[2] if len(parts) >= 4 else parts[-1]


def _lb_dimension_from_arn(arn: str) -> str:
    return arn.split(":loadbalancer/", 1)[-1]


def _tg_dimension_from_arn(arn: str) -> str:
    return arn.split(":", 5)[-1]  # targetgroup/<name>/<id>


def parse_price_list_item(item: str | dict[str, Any]) -> float | None:
    """Return the first positive USD OnDemand unit price of a ``pricing:GetProducts`` item."""
    doc = json.loads(item) if isinstance(item, str) else item
    on_demand = (doc.get("terms") or {}).get("OnDemand") or {}
    prices: list[tuple[float, float]] = []
    for term in on_demand.values():
        for dim in (term.get("priceDimensions") or {}).values():
            try:
                usd = float((dim.get("pricePerUnit") or {}).get("USD", "0"))
                begin = float(dim.get("beginRange", "0") or 0)
            except (TypeError, ValueError):
                continue
            if usd > 0:
                prices.append((begin, usd))
    if not prices:
        return None
    return sorted(prices)[0][1]


class AwsLiveProvider(ICloudProvider):
    """Read-only AWS data plane for one customer account."""

    def __init__(
        self,
        *,
        role_arn: str,
        external_id: str,
        regions: list[str] | None = None,
        account_id: str | None = None,
        settings: Any = None,
        base_session: boto3.session.Session | None = None,
        client_factory: Callable[[str, str], BaseClient] | None = None,
        session_seconds: int | None = None,
        max_attempts: int = 5,
        retry_wait_base_s: float = 0.5,
        retry_wait_max_s: float = 20.0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not role_arn:
            raise ProviderError("role_arn is required for the live AWS provider", code="invalid_config")
        if not external_id:
            raise ProviderError("external_id is required for the live AWS provider", code="invalid_config")
        self.role_arn = role_arn
        self.external_id = external_id
        self.regions = list(regions or []) or [GLOBAL_REGION]
        self.account_id = account_id
        configured = getattr(settings, "aws_session_seconds", None) or os.environ.get(
            "SNIPOPS_AWS_SESSION_SECONDS"
        )
        self._session_seconds = min(
            max(int(session_seconds or configured or DEFAULT_SESSION_SECONDS), 900), 3600
        )
        self._base_session = base_session
        self._client_factory = client_factory
        self._max_attempts = max(1, max_attempts)
        self._wait_base = retry_wait_base_s
        self._wait_max = retry_wait_max_s
        self._clock = clock or (lambda: datetime.now(UTC))
        self._config = Config(
            retries={"mode": "standard", "max_attempts": 3},
            connect_timeout=10,
            read_timeout=60,
            user_agent_extra="snipops-readonly",
        )
        self._lock = threading.Lock()
        self._session: boto3.session.Session | None = None
        self._session_expiry: float = 0.0
        self._clients: dict[tuple[str, str], BaseClient] = {}
        self._resource_regions: dict[str, str] = {}
        self._zone_records: list[tuple[dict[str, Any], list[dict[str, Any]]]] | None = None

    # ------------------------------------------------------------------ credentials / clients
    def _assume_role(self) -> boto3.session.Session:
        base = self._base_session or boto3.session.Session()
        sts = (
            self._client_factory("sts", GLOBAL_REGION)
            if self._client_factory
            else base.client("sts", region_name=GLOBAL_REGION, config=self._config)
        )
        try:
            resp = sts.assume_role(
                RoleArn=self.role_arn,
                RoleSessionName=f"snipops-{int(time.time())}",
                ExternalId=self.external_id,
                DurationSeconds=self._session_seconds,
            )
        except (ClientError, BotoCoreError) as exc:
            raise _to_provider_error(exc, "sts:AssumeRole") from exc
        creds = resp["Credentials"]
        expiry = creds["Expiration"]
        self._session_expiry = _utc(expiry).timestamp() if isinstance(expiry, datetime) else time.time() + 900
        assumed_user = resp.get("AssumedRoleUser", {}).get("Arn", "")
        if not self.account_id and assumed_user.count(":") >= 4:
            self.account_id = assumed_user.split(":")[4]
        logger.info("assumed customer role (session valid for %ss)", self._session_seconds)
        return boto3.session.Session(
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
        )

    def _client(self, service: str, region: str) -> BaseClient:
        with self._lock:
            if self._client_factory is not None:
                key = (service, region)
                if key not in self._clients:
                    self._clients[key] = self._client_factory(service, region)
                return self._clients[key]
            if self._session is None or time.time() >= self._session_expiry - CREDENTIAL_REFRESH_MARGIN_S:
                self._session = self._assume_role()
                self._clients.clear()
            key = (service, region)
            if key not in self._clients:
                self._clients[key] = self._session.client(service, region_name=region, config=self._config)
            return self._clients[key]

    async def verify(self) -> dict[str, str]:
        """Live ``sts:AssumeRole`` + ``sts:GetCallerIdentity`` check used by onboarding."""
        if self._client_factory is not None:
            ident = await self._call("sts", GLOBAL_REGION, "get_caller_identity")
        else:
            session = await asyncio.to_thread(self._assume_role)
            with self._lock:
                self._session = session
                self._clients.clear()
            ident = await self._call("sts", GLOBAL_REGION, "get_caller_identity")
        self.account_id = str(ident.get("Account") or self.account_id or "")
        return {"account_id": self.account_id, "arn": str(ident.get("Arn", ""))}

    # ------------------------------------------------------------------ call helpers
    async def _retrying(self, fn: Callable[[], Any], what: str) -> Any:
        retrying = AsyncRetrying(
            stop=stop_after_attempt(self._max_attempts),
            wait=wait_exponential(multiplier=self._wait_base, max=self._wait_max),
            retry=retry_if_exception(is_retryable),
            reraise=True,
        )
        try:
            async for attempt in retrying:
                with attempt:
                    return await asyncio.to_thread(fn)
        except (ClientError, BotoCoreError) as exc:
            raise _to_provider_error(exc, what) from exc
        raise ProviderError(f"{what} failed without a result", code="aws_error")  # pragma: no cover

    async def _call(self, service: str, region: str, op: str, **kwargs: Any) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            return getattr(self._client(service, region), op)(**kwargs)

        return await self._retrying(run, f"{service}:{op}")

    async def _paginate(
        self, service: str, region: str, op: str, result_key: str, **kwargs: Any
    ) -> list[Any]:
        def run() -> list[Any]:
            out: list[Any] = []
            paginator = self._client(service, region).get_paginator(op)
            for page in paginator.paginate(**kwargs):
                out.extend(page.get(result_key) or [])
            return out

        return await self._retrying(run, f"{service}:{op}")

    def _remember(self, region: str, ids: Iterable[str | None]) -> None:
        for rid in ids:
            if rid:
                self._resource_regions[rid] = region

    def _region_of(self, resource_id: str) -> str:
        return self._resource_regions.get(resource_id, self.regions[0])

    # ------------------------------------------------------------------ inventory
    async def list_ebs_volumes(self, region: str) -> list[dict[str, Any]]:
        vols = await self._paginate("ec2", region, "describe_volumes", "Volumes")
        self._remember(region, (v.get("VolumeId") for v in vols))
        return vols

    async def list_ec2_instances(self, region: str) -> list[dict[str, Any]]:
        reservations = await self._paginate("ec2", region, "describe_instances", "Reservations")
        instances = [
            i
            for r in reservations
            for i in (r.get("Instances") or [])
            if (i.get("State") or {}).get("Name") != "terminated"
        ]
        self._remember(region, (i.get("InstanceId") for i in instances))
        return instances

    async def list_rds_instances(self, region: str) -> list[dict[str, Any]]:
        dbs = await self._paginate("rds", region, "describe_db_instances", "DBInstances")
        self._remember(region, (d.get("DBInstanceIdentifier") for d in dbs))
        return dbs

    async def list_nat_gateways(self, region: str) -> list[dict[str, Any]]:
        nats = await self._paginate("ec2", region, "describe_nat_gateways", "NatGateways")
        nats = [n for n in nats if n.get("State") not in ("deleted", "deleting", "failed")]
        self._remember(region, (n.get("NatGatewayId") for n in nats))
        return nats

    async def list_log_groups(self, region: str) -> list[dict[str, Any]]:
        groups = await self._paginate("logs", region, "describe_log_groups", "logGroups")
        self._remember(region, (g.get("logGroupName") for g in groups))
        return groups

    async def list_vpc_endpoints(self, region: str) -> list[dict[str, Any]] | None:
        return await self._paginate("ec2", region, "describe_vpc_endpoints", "VpcEndpoints")

    async def list_elastic_ips(self, region: str) -> list[dict[str, Any]]:
        # DescribeAddresses is not paginated: it always returns every address in the region.
        resp = await self._call("ec2", region, "describe_addresses")
        addrs = list(resp.get("Addresses") or [])
        self._remember(region, (a.get("AllocationId") for a in addrs))
        return addrs

    async def list_ebs_snapshots(self, region: str) -> list[dict[str, Any]]:
        snaps = await self._paginate("ec2", region, "describe_snapshots", "Snapshots", OwnerIds=["self"])
        images = await self._paginate("ec2", region, "describe_images", "Images", Owners=["self"])
        vols = await self._paginate("ec2", region, "describe_volumes", "Volumes")
        refs: dict[str, set[str]] = {}
        for img in images:
            for bdm in img.get("BlockDeviceMappings") or []:
                sid = (bdm.get("Ebs") or {}).get("SnapshotId")
                if sid:
                    refs.setdefault(sid, set()).add(str(img.get("ImageId")))
        volume_ids = {v.get("VolumeId") for v in vols}
        out: list[dict[str, Any]] = []
        for s in snaps:
            enriched = dict(s)
            enriched["SnipOpsReferencedByImages"] = sorted(refs.get(str(s.get("SnapshotId")), set()))
            enriched["SnipOpsParentVolumeExists"] = (
                bool(s.get("VolumeId")) and s.get("VolumeId") in volume_ids
            )
            out.append(enriched)
        self._remember(region, (s.get("SnapshotId") for s in out))
        return out

    # ------------------------------------------------------------------ telemetry
    async def get_metric_timeseries(
        self,
        resource_id: str,
        namespace: str,
        metric_name: str,
        dimensions: list[dict[str, str]],
        start: datetime,
        end: datetime,
        period_seconds: int = 3600,
    ) -> list[tuple[datetime, float]]:
        stat = "Sum" if metric_name.startswith(("Bytes", "Packets", "RequestCount")) else "Average"
        query = {
            "Id": "m0",
            "MetricStat": {
                "Metric": {
                    "Namespace": namespace,
                    "MetricName": metric_name,
                    "Dimensions": [{"Name": d["Name"], "Value": d["Value"]} for d in dimensions],
                },
                "Period": int(period_seconds),
                "Stat": stat,
            },
            "ReturnData": True,
        }
        results = await self._paginate(
            "cloudwatch",
            self._region_of(resource_id),
            "get_metric_data",
            "MetricDataResults",
            MetricDataQueries=[query],
            StartTime=_utc(start),
            EndTime=_utc(end),
            ScanBy="TimestampAscending",
        )
        points: dict[datetime, float] = {}
        for res in results:
            for ts, val in zip(res.get("Timestamps") or [], res.get("Values") or [], strict=False):
                points[_utc(ts)] = float(val)
        return sorted(points.items())

    async def lookup_cloudtrail_events(
        self, resource_id: str, lookback_days: int = 90
    ) -> list[dict[str, Any]]:
        days = max(1, min(int(lookback_days), CLOUDTRAIL_MAX_DAYS))
        end = self._clock()
        events = await self._paginate(
            "cloudtrail",
            self._region_of(resource_id),
            "lookup_events",
            "Events",
            LookupAttributes=[{"AttributeKey": "ResourceName", "AttributeValue": resource_id}],
            StartTime=end - timedelta(days=days),
            EndTime=end,
        )
        return sorted(events, key=lambda e: _utc(e["EventTime"]), reverse=True)

    # ------------------------------------------------------------------ blast radius
    async def _route53_index(self) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
        if self._zone_records is None:
            zones = await self._paginate("route53", GLOBAL_REGION, "list_hosted_zones", "HostedZones")
            records = [
                await self._paginate(
                    "route53",
                    GLOBAL_REGION,
                    "list_resource_record_sets",
                    "ResourceRecordSets",
                    HostedZoneId=z["Id"],
                )
                for z in zones
            ]
            self._zone_records = list(zip(zones, records, strict=True))
        return self._zone_records

    async def _target_groups(
        self, region: str, resource_id: str, ips: set[str]
    ) -> tuple[list[TargetGroupDependency], list[str]]:
        tgs = await self._paginate("elbv2", region, "describe_target_groups", "TargetGroups")
        healths = [
            await self._call("elbv2", region, "describe_target_health", TargetGroupArn=tg["TargetGroupArn"])
            for tg in tgs
        ]
        deps: list[TargetGroupDependency] = []
        lb_arns: list[str] = []
        end = self._clock()
        for tg, health in zip(tgs, healths, strict=True):
            match = next(
                (
                    d
                    for d in health.get("TargetHealthDescriptions") or []
                    if (d.get("Target") or {}).get("Id") in ({resource_id} | ips)
                ),
                None,
            )
            if match is None:
                continue
            arns = list(tg.get("LoadBalancerArns") or [])
            lb_arns.extend(arns)
            requests = 0
            app_lbs = [a for a in arns if ":loadbalancer/app/" in a]
            if app_lbs:
                series = await self.get_metric_timeseries(
                    resource_id,
                    "AWS/ApplicationELB",
                    "RequestCount",
                    [
                        {"Name": "TargetGroup", "Value": _tg_dimension_from_arn(tg["TargetGroupArn"])},
                        {"Name": "LoadBalancer", "Value": _lb_dimension_from_arn(app_lbs[0])},
                    ],
                    end - timedelta(days=30),
                    end,
                    86400,
                )
                requests = int(sum(v for _, v in series))
            deps.append(
                TargetGroupDependency(
                    arn=tg["TargetGroupArn"],
                    name=tg.get("TargetGroupName", ""),
                    load_balancer_names=[_lb_name_from_arn(a) for a in arns],
                    health_check_enabled=bool(tg.get("HealthCheckEnabled", True)),
                    target_health=str((match.get("TargetHealth") or {}).get("State", "unused")),
                    request_count_30d=requests,
                    protocol=tg.get("Protocol"),
                    port=tg.get("Port"),
                )
            )
        return deps, lb_arns

    async def _security_groups(self, region: str, group_ids: list[str]) -> list[SecurityGroupDependency]:
        if not group_ids:
            return []
        groups = await self._paginate(
            "ec2", region, "describe_security_groups", "SecurityGroups", GroupIds=group_ids
        )
        out: list[SecurityGroupDependency] = []
        for g in groups:
            inbound = sorted(
                {
                    p["GroupId"]
                    for perm in g.get("IpPermissions") or []
                    for p in perm.get("UserIdGroupPairs") or []
                    if p.get("GroupId") and p["GroupId"] != g["GroupId"]
                }
            )
            referencing = await self._paginate(
                "ec2",
                region,
                "describe_security_groups",
                "SecurityGroups",
                Filters=[{"Name": "ip-permission.group-id", "Values": [g["GroupId"]]}],
            )
            out.append(
                SecurityGroupDependency(
                    group_id=g["GroupId"],
                    group_name=g.get("GroupName", ""),
                    inbound_from_groups=inbound,
                    referenced_by_groups=sorted(
                        {r["GroupId"] for r in referencing if r["GroupId"] != g["GroupId"]}
                    ),
                )
            )
        return out

    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]:
        self._resource_regions.setdefault(resource_id, region)
        group_ids: list[str] = []
        match_values: set[str] = {resource_id}
        enis: list[dict[str, Any]] = []
        route_filter: dict[str, Any] | None = None
        asg_instance = False

        if resource_id.startswith("i-"):
            asg_instance = True
            enis = await self._paginate(
                "ec2",
                region,
                "describe_network_interfaces",
                "NetworkInterfaces",
                Filters=[{"Name": "attachment.instance-id", "Values": [resource_id]}],
            )
            route_filter = {"Name": "route.instance-id", "Values": [resource_id]}
        elif resource_id.startswith("nat-"):
            resp = await self._call("ec2", region, "describe_nat_gateways", NatGatewayIds=[resource_id])
            eni_ids = [
                a["NetworkInterfaceId"]
                for n in resp.get("NatGateways") or []
                for a in n.get("NatGatewayAddresses") or []
                if a.get("NetworkInterfaceId")
            ]
            if eni_ids:
                enis = await self._paginate(
                    "ec2",
                    region,
                    "describe_network_interfaces",
                    "NetworkInterfaces",
                    NetworkInterfaceIds=eni_ids,
                )
            route_filter = {"Name": "route.nat-gateway-id", "Values": [resource_id]}
        elif resource_id.startswith("eipalloc-"):
            resp = await self._call("ec2", region, "describe_addresses", AllocationIds=[resource_id])
            for a in resp.get("Addresses") or []:
                match_values.update(v for v in (a.get("PublicIp"), a.get("PrivateIpAddress")) if v)
                if a.get("NetworkInterfaceId"):
                    enis = await self._paginate(
                        "ec2",
                        region,
                        "describe_network_interfaces",
                        "NetworkInterfaces",
                        NetworkInterfaceIds=[a["NetworkInterfaceId"]],
                    )
        elif not resource_id.startswith(("vol-", "snap-")):
            dbs = await self._paginate(
                "rds", region, "describe_db_instances", "DBInstances", DBInstanceIdentifier=resource_id
            )
            for db in dbs:
                endpoint = (db.get("Endpoint") or {}).get("Address")
                if endpoint:
                    match_values.add(endpoint)
                group_ids.extend(g["VpcSecurityGroupId"] for g in db.get("VpcSecurityGroups") or [])

        ips: set[str] = set()
        eni_deps: list[NetworkInterfaceDependency] = []
        for e in enis:
            private_ip = e.get("PrivateIpAddress")
            public_ip = (e.get("Association") or {}).get("PublicIp")
            public_dns = (e.get("Association") or {}).get("PublicDnsName")
            ips.update(v for v in (private_ip, public_ip) if v)
            match_values.update(v for v in (private_ip, public_ip, public_dns, e.get("PrivateDnsName")) if v)
            group_ids.extend(g["GroupId"] for g in e.get("Groups") or [])
            eni_deps.append(
                NetworkInterfaceDependency(
                    eni_id=e["NetworkInterfaceId"],
                    private_ip=private_ip,
                    public_ip=public_ip,
                    attachment_instance_id=(e.get("Attachment") or {}).get("InstanceId"),
                    status=e.get("Status", "in-use"),
                )
            )

        target_groups: list[TargetGroupDependency] = []
        lb_dns: set[str] = set()
        if resource_id.startswith("i-") or ips:
            target_groups, lb_arns = await self._target_groups(region, resource_id, ips)
            if lb_arns:
                lbs = await self._paginate(
                    "elbv2",
                    region,
                    "describe_load_balancers",
                    "LoadBalancers",
                    LoadBalancerArns=sorted(set(lb_arns)),
                )
                lb_dns = {str(lb["DNSName"]).lower().rstrip(".") for lb in lbs if lb.get("DNSName")}

        records: list[Route53RecordDependency] = []
        if not resource_id.startswith(("vol-", "snap-")):
            lowered = {v.lower().rstrip(".") for v in match_values}
            for zone, rrsets in await self._route53_index():
                for rr in rrsets:
                    values = [str(r.get("Value", "")) for r in rr.get("ResourceRecords") or []]
                    alias = str((rr.get("AliasTarget") or {}).get("DNSName", "")).lower().rstrip(".")
                    alias = alias.removeprefix("dualstack.")
                    hit = any(v.lower().rstrip(".") in lowered for v in values) or (
                        alias and alias in lb_dns | lowered
                    )
                    if not hit:
                        continue
                    records.append(
                        Route53RecordDependency(
                            zone_id=str(zone["Id"]).split("/")[-1],
                            zone_name=str(zone.get("Name", "")).rstrip("."),
                            name=str(rr.get("Name", "")).rstrip("."),
                            type="ALIAS" if rr.get("AliasTarget") else str(rr.get("Type", "")),
                            values=values or [alias],
                            set_identifier=rr.get("SetIdentifier"),
                            failover=rr.get("Failover"),
                        )
                    )

        alarms_raw = await self._paginate("cloudwatch", region, "describe_alarms", "MetricAlarms")
        alarms = [
            AlarmDependency(
                alarm_name=a["AlarmName"],
                metric_name=a.get("MetricName", ""),
                state=a.get("StateValue", "INSUFFICIENT_DATA"),
                actions_enabled=bool(a.get("ActionsEnabled", True)),
            )
            for a in alarms_raw
            if any(d.get("Value") == resource_id for d in a.get("Dimensions") or [])
        ]

        asgs: list[AutoScalingDependency] = []
        if asg_instance:
            groups = await self._paginate(
                "autoscaling", region, "describe_auto_scaling_groups", "AutoScalingGroups"
            )
            asgs = [
                AutoScalingDependency(
                    name=g["AutoScalingGroupName"],
                    desired_capacity=int(g.get("DesiredCapacity", 0)),
                    min_size=int(g.get("MinSize", 0)),
                    max_size=int(g.get("MaxSize", 0)),
                )
                for g in groups
                if any(i.get("InstanceId") == resource_id for i in g.get("Instances") or [])
            ]

        route_tables: list[RouteTableDependency] = []
        if route_filter is not None:
            tables = await self._paginate(
                "ec2", region, "describe_route_tables", "RouteTables", Filters=[route_filter]
            )
            route_tables = [
                RouteTableDependency(
                    route_table_id=t["RouteTableId"],
                    vpc_id=t.get("VpcId"),
                    routes=[r for r in t.get("Routes") or [] if resource_id in r.values()],
                    associated_subnets=sorted(
                        a["SubnetId"] for a in t.get("Associations") or [] if a.get("SubnetId")
                    ),
                )
                for t in tables
            ]

        deps = NetworkDependencies(
            resource_id=resource_id,
            region=region,
            target_groups=target_groups,
            route53_records=records,
            security_groups=await self._security_groups(region, sorted(set(group_ids))),
            network_interfaces=eni_deps,
            cloudwatch_alarms=alarms,
            autoscaling_groups=asgs,
            route_tables=route_tables,
        )
        return deps.model_dump(mode="json")

    # ------------------------------------------------------------------ IaC state
    async def get_tfstate_files(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]:
        region = self.regions[0]
        objects = await self._paginate(
            "s3", region, "list_objects_v2", "Contents", Bucket=bucket, Prefix=prefix
        )
        out: list[dict[str, Any]] = []
        for obj in objects:
            key = str(obj.get("Key", ""))
            if not key.endswith(".tfstate"):
                continue
            if int(obj.get("Size") or 0) > MAX_TFSTATE_BYTES:
                logger.warning("skipping oversized state object (%s bytes)", obj.get("Size"))
                continue

            def fetch(k: str = key) -> bytes:
                body = self._client("s3", region).get_object(Bucket=bucket, Key=k)["Body"]
                try:
                    return body.read(MAX_TFSTATE_BYTES + 1)
                finally:
                    body.close()

            raw = await self._retrying(fetch, "s3:GetObject")
            try:
                content = json.loads(raw)
            except ValueError:
                logger.warning("state object %s is not valid JSON; skipped", key)
                continue
            if not isinstance(content, dict):
                continue
            out.append({"key": key, "last_modified": _utc(obj["LastModified"]), "content": content})
        return out

    # ------------------------------------------------------------------ billing
    async def _ce_pages(self, op: str, **kwargs: Any) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        token: str | None = None
        while True:
            args = dict(kwargs)
            if token:
                args["NextPageToken"] = token
            resp = await self._call("ce", GLOBAL_REGION, op, **args)
            results.extend(resp.get("ResultsByTime") or [])
            token = resp.get("NextPageToken")
            if not token:
                return results

    @staticmethod
    def _ce_rows(results: list[dict[str, Any]], resource_id: str, *, by: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for period in results:
            day = str(period["TimePeriod"]["Start"])[:10]
            estimated = bool(period.get("Estimated", False))
            for group in period.get("Groups") or []:
                keys = list(group.get("Keys") or [])
                amount = float(((group.get("Metrics") or {}).get("UnblendedCost") or {}).get("Amount", 0.0))
                if by == "service":
                    service, usage = keys[0] if keys else "Unknown", "Total"
                else:
                    service, usage = keys[0] if keys else "Unknown", keys[1] if len(keys) > 1 else "Total"
                rows.append(
                    {
                        "date": day,
                        "amount_usd": round(amount, 6),
                        "service": service,
                        "usage_type": usage,
                        "resource_id": resource_id,
                        "estimated": estimated,
                    }
                )
        return rows

    async def get_cost_and_usage(
        self, resource_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        start_d, end_d = _utc(start).date(), _utc(end).date()
        if end_d <= start_d:
            return []
        if resource_id == "*":
            results = await self._ce_pages(
                "get_cost_and_usage",
                TimePeriod={"Start": start_d.isoformat(), "End": end_d.isoformat()},
                Granularity="DAILY",
                Metrics=["UnblendedCost"],
                GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
            )
            return self._ce_rows(results, "*", by="service")
        # Resource-level data is only available for the trailing 14 days (opt-in in the payer account).
        earliest: date = self._clock().date() - timedelta(days=CE_RESOURCE_LEVEL_MAX_DAYS - 1)
        start_d = max(start_d, earliest)
        if end_d <= start_d:
            return []
        service = next((s for p, s in _CE_SERVICE_BY_PREFIX if resource_id.startswith(p)), _RDS_SERVICE)
        try:
            results = await self._ce_pages(
                "get_cost_and_usage_with_resources",
                TimePeriod={"Start": start_d.isoformat(), "End": end_d.isoformat()},
                Granularity="DAILY",
                Metrics=["UnblendedCost"],
                Filter={
                    "And": [
                        {"Dimensions": {"Key": "SERVICE", "Values": [service]}},
                        {"Dimensions": {"Key": "RESOURCE_ID", "Values": [resource_id]}},
                    ]
                },
                GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}, {"Type": "DIMENSION", "Key": "USAGE_TYPE"}],
            )
        except ProviderError as exc:
            # Not opted in / no permission / data unavailable: report no rows so the ledger falls
            # back to its clearly-labelled config-pricing method instead of faking proof.
            logger.info("resource-level Cost Explorer unavailable (%s)", exc.code)
            return []
        return self._ce_rows(results, resource_id, by="usage_type")

    async def get_unit_pricing(self, service_code: str, region: str, filters: dict[str, str]) -> float:
        terms = [{"Type": "TERM_MATCH", "Field": "regionCode", "Value": region}]
        terms += [{"Type": "TERM_MATCH", "Field": k, "Value": str(v)} for k, v in filters.items()]
        items = await self._paginate(
            "pricing",
            PRICING_REGION,
            "get_products",
            "PriceList",
            ServiceCode=service_code,
            Filters=terms,
            FormatVersion="aws_v1",
        )
        candidates: list[tuple[str, float]] = []
        for item in items:
            doc = json.loads(item) if isinstance(item, str) else item
            price = parse_price_list_item(doc)
            if price is not None:
                candidates.append((str((doc.get("product") or {}).get("sku", "")), price))
        if not candidates:
            raise ProviderError(
                f"no OnDemand USD price for {service_code} in {region}", code="pricing_not_found"
            )
        return sorted(candidates)[0][1]
