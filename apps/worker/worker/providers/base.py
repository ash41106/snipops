"""Core provider interfaces (SPEC §3.1).

Both the live AWS/GitHub providers and the interactive Demo Sandbox implement these
exact abstract interfaces so that every downstream engine (ML, detectors, IaC mapping,
blast radius, remediation, ledger) runs the *same* code path in production and in demo.

Shape conventions (binding for every implementation):

* ``list_*`` methods return **raw boto3-shaped dicts** (PascalCase keys exactly as the AWS
  API returns them, e.g. ``VolumeId``, ``State``, ``Tags: [{"Key", "Value"}]``), already
  fully paginated. Datetimes are timezone-aware ``datetime`` objects (UTC), like boto3.
* ``get_metric_timeseries`` returns ``[(timestamp_utc, value), ...]`` sorted ascending,
  one point per ``period_seconds`` bucket (missing buckets are omitted, never zero-filled).
* ``lookup_cloudtrail_events`` returns CloudTrail ``LookupEvents`` items
  (``EventId``, ``EventName``, ``EventTime``, ``Username``, ``Resources``,
  ``CloudTrailEvent`` JSON string), newest first, capped at the 90-day CloudTrail limit.
* ``get_network_dependencies`` returns a dict matching
  :class:`worker.domain.NetworkDependencies` (``model_dump(mode="json")`` form).
* ``get_tfstate_files`` returns ``[{"key": str, "last_modified": datetime, "content": dict}]``
  where ``content`` is the parsed Terraform state JSON (version 4).
* ``get_cost_and_usage`` returns daily rows
  ``[{"date": "YYYY-MM-DD", "amount_usd": float, "service": str, "usage_type": str,
  "resource_id": str, "estimated": bool}]``. ``resource_id="*"`` means account-level
  totals grouped by service (used for the "Monthly Cloud Spend" KPI).
* ``get_unit_pricing`` returns a USD unit price: hourly for EC2/RDS/NAT/EIP, GB-month for
  EBS storage/snapshots, IOPS-month / MBps-month for provisioned performance.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from typing import Any


class ICloudProvider(ABC):
    """Read-only cloud data plane (SPEC §3.1). Implementations MUST NOT mutate cloud state."""

    @abstractmethod
    async def list_ebs_volumes(self, region: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_ec2_instances(self, region: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_rds_instances(self, region: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_nat_gateways(self, region: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_elastic_ips(self, region: str) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def list_ebs_snapshots(self, region: str) -> list[dict[str, Any]]: ...

    async def list_log_groups(self, region: str) -> list[dict[str, Any]]:
        """CloudWatch Logs log groups (``DescribeLogGroups`` shape). Optional; default none."""
        return []

    async def list_vpc_endpoints(self, region: str) -> list[dict[str, Any]] | None:
        """VPC endpoints (``DescribeVpcEndpoints`` shape); ``None`` when the provider cannot tell."""
        return None

    @abstractmethod
    async def get_metric_timeseries(
        self,
        resource_id: str,
        namespace: str,
        metric_name: str,
        dimensions: list[dict[str, str]],
        start: datetime,
        end: datetime,
        period_seconds: int = 3600,
    ) -> list[tuple[datetime, float]]: ...

    @abstractmethod
    async def lookup_cloudtrail_events(
        self, resource_id: str, lookback_days: int = 90
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]: ...

    @abstractmethod
    async def get_tfstate_files(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]: ...

    @abstractmethod
    async def get_cost_and_usage(
        self, resource_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def get_unit_pricing(
        self, service_code: str, region: str, filters: dict[str, str]
    ) -> float: ...


class IVCSProvider(ABC):
    """Version-control plane (SPEC §3.1). Only ever writes to a *branch* + opens a PR."""

    @abstractmethod
    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None: ...

    @abstractmethod
    async def get_recent_commits(
        self, repo_full_name: str, file_path: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        """Return ``[{"sha", "author", "date" (ISO-8601), "message", "patch"}]`` newest first."""

    @abstractmethod
    async def create_pull_request(
        self,
        repo_full_name: str,
        head_branch: str,
        base_branch: str,
        title: str,
        body_markdown: str,
        local_repo_dir: str,
    ) -> dict[str, Any]:
        """Push ``head_branch`` from ``local_repo_dir`` and open a PR.

        Returns ``{"number": int, "url": str, "state": "open" | "simulated_open",
        "head_sha": str, "simulated": bool}``.
        """

    async def comment_on_pr(self, repo_full_name: str, number: int, body_markdown: str) -> bool:
        """Reply in a pull request thread. Optional; providers without it return ``False``."""
        return False


class ProviderError(RuntimeError):
    """Raised by providers for unrecoverable upstream errors (after retries)."""

    def __init__(self, message: str, *, code: str = "provider_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
