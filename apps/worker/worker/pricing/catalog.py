"""Regional AWS On-Demand pricing catalog (SPEC §5.3, CONTRACTS §2.2).

The catalog answers every "how much does this cost per hour / per month" question the
discovery layer, the detectors and the rightsizing optimizer ask. It is backed by:

* a bundled, dated snapshot (``data/aws_pricing_snapshot.json``) — used offline, in Demo Mode
  and whenever the AWS Price List API is unreachable;
* a live refresh through :meth:`ICloudProvider.get_unit_pricing` (``pricing:GetProducts``) that
  overlays every price it can fetch onto the snapshot (:meth:`PricingCatalog.refresh_from_provider`);
* the Postgres ``aws_pricing_cache`` table (:meth:`PricingCatalog.to_cache_rows` /
  :meth:`PricingCatalog.from_cache_rows`), synced daily by the scheduler.

All math is deterministic. Monthly figures use the AWS billing convention of 730 hours/month.
Storage prices are per GB-month (AWS bills EBS per GiB-month and labels it "GB-month").
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from worker.domain import HOURS_PER_MONTH
from worker.providers.base import ICloudProvider

logger = logging.getLogger(__name__)

SNAPSHOT_PATH = Path(__file__).resolve().parent / "data" / "aws_pricing_snapshot.json"
DEFAULT_FALLBACK_REGION = "us-east-1"

Arch = Literal["x86_64", "arm64"]
ProcessorVendor = Literal["intel", "amd", "aws"]
Category = Literal["general_purpose", "compute_optimized", "memory_optimized", "burstable"]

# Canonical size ladder (smallest → largest). Used for ordering and display only; the optimizer
# measures "size steps" by resource ratios so that it also works across families.
SIZE_ORDER: tuple[str, ...] = (
    "nano",
    "micro",
    "small",
    "medium",
    "large",
    "xlarge",
    "2xlarge",
    "3xlarge",
    "4xlarge",
    "6xlarge",
    "8xlarge",
    "9xlarge",
    "10xlarge",
    "12xlarge",
    "16xlarge",
    "18xlarge",
    "24xlarge",
    "32xlarge",
    "48xlarge",
    "metal",
)

# Price List API usage-type prefixes (usage types in us-east-1 carry no prefix).
USAGE_TYPE_PREFIX: dict[str, str] = {
    "us-east-1": "",
    "us-east-2": "USE2-",
    "us-west-1": "USW1-",
    "us-west-2": "USW2-",
    "ca-central-1": "CAN1-",
    "eu-west-1": "EU-",
    "eu-west-2": "EUW2-",
    "eu-west-3": "EUW3-",
    "eu-central-1": "EUC1-",
    "eu-north-1": "EUN1-",
    "eu-south-1": "EUS1-",
    "ap-south-1": "APS3-",
    "ap-southeast-1": "APS1-",
    "ap-southeast-2": "APS2-",
    "ap-northeast-1": "APN1-",
    "ap-northeast-2": "APN2-",
    "ap-northeast-3": "APN3-",
    "sa-east-1": "SAE1-",
    "me-south-1": "MES1-",
    "af-south-1": "AFS1-",
}

REGION_LOCATIONS: dict[str, str] = {
    "us-east-1": "US East (N. Virginia)",
    "us-east-2": "US East (Ohio)",
    "us-west-1": "US West (N. California)",
    "us-west-2": "US West (Oregon)",
    "ca-central-1": "Canada (Central)",
    "eu-west-1": "EU (Ireland)",
    "eu-west-2": "EU (London)",
    "eu-west-3": "EU (Paris)",
    "eu-central-1": "EU (Frankfurt)",
    "eu-north-1": "EU (Stockholm)",
    "eu-south-1": "EU (Milan)",
    "ap-south-1": "Asia Pacific (Mumbai)",
    "ap-southeast-1": "Asia Pacific (Singapore)",
    "ap-southeast-2": "Asia Pacific (Sydney)",
    "ap-northeast-1": "Asia Pacific (Tokyo)",
    "ap-northeast-2": "Asia Pacific (Seoul)",
    "ap-northeast-3": "Asia Pacific (Osaka)",
    "sa-east-1": "South America (Sao Paulo)",
    "me-south-1": "Middle East (Bahrain)",
    "af-south-1": "Africa (Cape Town)",
}

# Price List API attribute values per normalized RDS engine.
_RDS_ENGINE_PRICE_LIST_NAME: dict[str, str] = {
    "postgres": "PostgreSQL",
    "mysql": "MySQL",
    "mariadb": "MariaDB",
}
_RDS_STORAGE_PRICE_LIST_NAME: dict[str, str] = {
    "gp2": "General Purpose",
    "gp3": "General Purpose-GP3",
    "io1": "Provisioned IOPS",
    "io2": "Provisioned IOPS-IO2",
    "standard": "Magnetic",
}

EBS_VOLUME_TYPES: tuple[str, ...] = ("gp2", "gp3", "io1", "io2", "st1", "sc1", "standard")


class PricingNotFoundError(LookupError):
    """Raised when a price is required but neither the region nor the fallback region has it."""


def normalize_rds_engine(engine: str | None) -> str:
    """Map boto3 ``Engine`` values onto the catalog's engine keys."""
    value = (engine or "postgres").strip().lower()
    if value in {"postgres", "postgresql"}:
        return "postgres"
    if value in {"mysql", "mariadb"}:
        return value
    return value


def size_rank(size: str) -> int:
    """Position of ``size`` on the canonical ladder (unknown sizes sort last)."""
    try:
        return SIZE_ORDER.index(size)
    except ValueError:
        return len(SIZE_ORDER)


def split_instance_type(instance_type: str) -> tuple[str, str]:
    """``"m5.2xlarge"`` → ``("m5", "2xlarge")``; ``"db.r5.large"`` → ``("db.r5", "large")``."""
    family, _, size = instance_type.rpartition(".")
    if not family or not size:
        raise ValueError(f"not an instance type: {instance_type!r}")
    return family, size


# --------------------------------------------------------------------------------------
# Snapshot document schema
# --------------------------------------------------------------------------------------


class _Doc(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TypeSpecEntry(_Doc):
    family: str
    size: str
    category: Category
    generation: int
    current_generation: bool = True
    vcpu: int = Field(gt=0)
    ram_gb: float = Field(gt=0)
    arch: Arch
    processor_vendor: ProcessorVendor
    burstable: bool
    net_gbps_baseline: float = Field(ge=0)
    net_gbps_peak: float = Field(ge=0)


class IopsTier(_Doc):
    up_to: int | None  # inclusive upper bound of the tier; None = unbounded
    iops_month: float = Field(ge=0)


class EbsTypePrice(_Doc):
    gb_month: float = Field(ge=0)
    iops_month: float | None = None  # io1 (all provisioned IOPS) / gp3 (IOPS above included)
    mbps_month: float | None = None  # gp3 throughput above included
    included_iops: int | None = None
    included_mbps: int | None = None
    iops_tiers: list[IopsTier] | None = None  # io2 tiered IOPS pricing


class SnapshotPrice(_Doc):
    standard_gb_month: float = Field(ge=0)
    archive_gb_month: float = Field(ge=0)
    archive_retrieval_per_gb: float = Field(default=0.03, ge=0)


class NatPrice(_Doc):
    hourly: float = Field(ge=0)
    per_gb_processed: float = Field(ge=0)


class Ipv4Price(_Doc):
    hourly: float = Field(ge=0)


class RdsStoragePrice(_Doc):
    gb_month: float = Field(ge=0)
    iops_month: float | None = None
    mbps_month: float | None = None
    included_iops_small: int | None = None
    included_mbps_small: int | None = None
    included_iops_large: int | None = None
    included_mbps_large: int | None = None
    large_threshold_gib: int | None = None


class RegionPricing(_Doc):
    location: str
    seeded_from: str | None = None  # set when a region was cloned from another before refresh
    ec2_linux_ondemand_hourly: dict[str, float]
    rds_ondemand_hourly: dict[str, dict[str, float]]  # engine -> class -> hourly (single-AZ)
    ebs: dict[str, EbsTypePrice]
    snapshot: SnapshotPrice
    nat_gateway: NatPrice
    public_ipv4: Ipv4Price
    rds_storage: dict[str, RdsStoragePrice]


class PricingSnapshot(_Doc):
    schema_version: int = 1
    as_of: str
    currency: Literal["USD"] = "USD"
    hours_per_month: float = HOURS_PER_MONTH
    source: str
    notes: list[str] = Field(default_factory=list)
    ec2_instance_types: dict[str, TypeSpecEntry]
    rds_instance_classes: dict[str, TypeSpecEntry]
    regions: dict[str, RegionPricing]
    refreshed_at: datetime | None = None
    refresh_report: dict[str, Any] | None = None


# --------------------------------------------------------------------------------------
# Public value objects
# --------------------------------------------------------------------------------------


class InstanceSpec(BaseModel):
    """A priced EC2 instance type or RDS instance class in one region."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    type: str  # "m6i.large" / "db.r5.4xlarge"
    family: str  # "m6i" / "db.r5"
    size: str  # "large"
    generation: int
    vcpu: int
    ram_gb: float
    arch: Arch
    processor_vendor: ProcessorVendor
    burstable: bool
    net_gbps_baseline: float
    net_gbps_peak: float
    hourly_usd: float
    # Additive fields (CONTRACTS §2.2 lists the required ones above).
    kind: Literal["ec2", "rds"] = "ec2"
    category: Category = "general_purpose"
    current_generation: bool = True
    region: str | None = None
    engine: str | None = None  # RDS only (normalized, e.g. "postgres")
    price_region: str | None = None  # region whose price was used (differs when falling back)

    @property
    def monthly_usd(self) -> float:
        return self.hourly_usd * HOURS_PER_MONTH

    @property
    def family_line(self) -> str:
        """Instance class letter(s) without generation/suffix: ``m6i`` → ``m``, ``db.r5`` → ``r``."""
        base = self.family.removeprefix("db.")
        letters = ""
        for ch in base:
            if ch.isdigit():
                break
            letters += ch
        return letters or base


@dataclass(frozen=True)
class _PriceQuery:
    path: tuple[str, ...]  # location inside the snapshot document to overwrite
    service_code: str
    region: str
    filters: dict[str, str]


# --------------------------------------------------------------------------------------
# Catalog
# --------------------------------------------------------------------------------------


@lru_cache(maxsize=4)
def _load_snapshot_file(path_str: str) -> PricingSnapshot:
    raw = json.loads(Path(path_str).read_text(encoding="utf-8"))
    return PricingSnapshot.model_validate(raw)


class PricingCatalog:
    """Deterministic regional price lookups (EC2, RDS, EBS, snapshots, NAT, public IPv4)."""

    def __init__(
        self,
        snapshot: PricingSnapshot,
        *,
        fallback_region: str | None = DEFAULT_FALLBACK_REGION,
    ) -> None:
        if fallback_region is not None and fallback_region not in snapshot.regions:
            fallback_region = next(iter(snapshot.regions), None)
        self._snap = snapshot
        self._fallback_region = fallback_region
        self._warned_regions: set[str] = set()
        self._ec2_cache: dict[tuple[str, str], InstanceSpec | None] = {}
        self._rds_cache: dict[tuple[str, str, str], InstanceSpec | None] = {}

    # ------------------------------------------------------------------ constructors

    @classmethod
    def load_default(cls) -> PricingCatalog:
        """Catalog backed by the bundled, dated snapshot."""
        return cls(_load_snapshot_file(str(SNAPSHOT_PATH)))

    @classmethod
    def from_file(cls, path: str | Path) -> PricingCatalog:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls(PricingSnapshot.model_validate(raw))

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PricingCatalog:
        return cls(PricingSnapshot.model_validate(dict(data)))

    # ------------------------------------------------------------------ metadata

    @property
    def as_of(self) -> str:
        return self._snap.as_of

    @property
    def source(self) -> str:
        return self._snap.source

    @property
    def notes(self) -> list[str]:
        return list(self._snap.notes)

    @property
    def refreshed_at(self) -> datetime | None:
        return self._snap.refreshed_at

    @property
    def refresh_report(self) -> dict[str, Any] | None:
        return copy.deepcopy(self._snap.refresh_report) if self._snap.refresh_report else None

    @property
    def regions(self) -> list[str]:
        return sorted(self._snap.regions)

    @property
    def fallback_region(self) -> str | None:
        return self._fallback_region

    def has_region(self, region: str) -> bool:
        return region in self._snap.regions

    def is_estimated(self, region: str) -> bool:
        """True when prices for ``region`` come from another region (fallback or seeded clone)."""
        block = self._snap.regions.get(region)
        return block is None or block.seeded_from is not None

    def _region_block(self, region: str) -> tuple[str, RegionPricing]:
        block = self._snap.regions.get(region)
        if block is not None:
            return region, block
        if self._fallback_region is None:
            raise PricingNotFoundError(f"no pricing data for region {region!r}")
        if region not in self._warned_regions:
            self._warned_regions.add(region)
            logger.warning(
                "pricing: region %s not in catalog (as_of %s); using %s prices as an estimate",
                region,
                self._snap.as_of,
                self._fallback_region,
            )
        return self._fallback_region, self._snap.regions[self._fallback_region]

    # ------------------------------------------------------------------ EC2 / RDS instances

    def _build_spec(
        self,
        name: str,
        entry: TypeSpecEntry,
        hourly: float,
        *,
        kind: Literal["ec2", "rds"],
        region: str,
        price_region: str,
        engine: str | None,
    ) -> InstanceSpec:
        return InstanceSpec(
            type=name,
            family=entry.family,
            size=entry.size,
            generation=entry.generation,
            vcpu=entry.vcpu,
            ram_gb=entry.ram_gb,
            arch=entry.arch,
            processor_vendor=entry.processor_vendor,
            burstable=entry.burstable,
            net_gbps_baseline=entry.net_gbps_baseline,
            net_gbps_peak=entry.net_gbps_peak,
            hourly_usd=hourly,
            kind=kind,
            category=entry.category,
            current_generation=entry.current_generation,
            region=region,
            engine=engine,
            price_region=price_region,
        )

    def ec2(self, region: str, instance_type: str) -> InstanceSpec | None:
        """Priced EC2 spec (Linux, shared tenancy, On-Demand) or ``None`` if unknown."""
        key = (region, instance_type)
        if key in self._ec2_cache:
            return self._ec2_cache[key]
        entry = self._snap.ec2_instance_types.get(instance_type)
        spec: InstanceSpec | None = None
        if entry is not None:
            price_region, block = self._region_block(region)
            hourly = block.ec2_linux_ondemand_hourly.get(instance_type)
            if hourly is not None:
                spec = self._build_spec(
                    instance_type,
                    entry,
                    hourly,
                    kind="ec2",
                    region=region,
                    price_region=price_region,
                    engine=None,
                )
        self._ec2_cache[key] = spec
        return spec

    def ec2_candidates(self, region: str) -> list[InstanceSpec]:
        """Every priced EC2 type in ``region`` sorted by (hourly price, type)."""
        specs = [self.ec2(region, name) for name in self._snap.ec2_instance_types]
        return sorted((s for s in specs if s is not None), key=lambda s: (s.hourly_usd, s.type))

    def rds(self, region: str, instance_class: str, engine: str = "postgres") -> InstanceSpec | None:
        """Priced RDS class (single-AZ instance-hour) or ``None`` if unknown."""
        eng = normalize_rds_engine(engine)
        key = (region, instance_class, eng)
        if key in self._rds_cache:
            return self._rds_cache[key]
        entry = self._snap.rds_instance_classes.get(instance_class)
        spec: InstanceSpec | None = None
        if entry is not None:
            price_region, block = self._region_block(region)
            hourly = block.rds_ondemand_hourly.get(eng, {}).get(instance_class)
            if hourly is not None:
                spec = self._build_spec(
                    instance_class,
                    entry,
                    hourly,
                    kind="rds",
                    region=region,
                    price_region=price_region,
                    engine=eng,
                )
        self._rds_cache[key] = spec
        return spec

    def rds_candidates(self, region: str, engine: str = "postgres") -> list[InstanceSpec]:
        specs = [self.rds(region, name, engine) for name in self._snap.rds_instance_classes]
        return sorted((s for s in specs if s is not None), key=lambda s: (s.hourly_usd, s.type))

    def rds_instance_monthly(
        self, region: str, instance_class: str, engine: str = "postgres", *, multi_az: bool = False
    ) -> float | None:
        """Monthly instance cost (Multi-AZ = 2x single-AZ), ``None`` when the class is unknown."""
        spec = self.rds(region, instance_class, engine)
        if spec is None:
            return None
        return spec.hourly_usd * HOURS_PER_MONTH * (2.0 if multi_az else 1.0)

    # ------------------------------------------------------------------ EBS & snapshots

    def ebs_unit_prices(self, region: str, volume_type: str) -> EbsTypePrice:
        vt = volume_type.strip().lower()
        _, block = self._region_block(region)
        prices = block.ebs.get(vt)
        if prices is None:
            raise PricingNotFoundError(f"no EBS price for volume type {vt!r} in {region}")
        return prices

    def ebs_monthly(
        self,
        region: str,
        volume_type: str,
        size_gib: float,
        iops: int | None = None,
        throughput: int | None = None,
    ) -> float:
        """Monthly cost of one EBS volume (storage + provisioned performance).

        * gp2 / st1 / sc1 / standard: size × GB-month.
        * gp3: size × GB-month + IOPS above the included 3,000 + MB/s above the included 125.
        * io1: size × GB-month + every provisioned IOPS.
        * io2: size × GB-month + tiered IOPS (≤32k, 32k–64k, >64k).
        """
        if size_gib < 0:
            raise ValueError("size_gib must be >= 0")
        prices = self.ebs_unit_prices(region, volume_type)
        total = float(size_gib) * prices.gb_month
        if prices.iops_tiers:
            total += _tiered_iops_cost(int(iops or 0), prices.iops_tiers)
        elif prices.iops_month is not None and iops is not None:
            included = prices.included_iops or 0
            total += max(0, int(iops) - included) * prices.iops_month
        if prices.mbps_month is not None and throughput is not None:
            included_mbps = prices.included_mbps or 0
            total += max(0, int(throughput) - included_mbps) * prices.mbps_month
        return total

    def snapshot_monthly(self, region: str, size_gib: float) -> float:
        """Standard-tier snapshot storage per month for ``size_gib`` of stored data."""
        _, block = self._region_block(region)
        return float(size_gib) * block.snapshot.standard_gb_month

    def snapshot_archive_monthly(self, region: str, size_gib: float) -> float:
        """Archive-tier snapshot storage per month (archive keeps a full copy; 90-day minimum)."""
        _, block = self._region_block(region)
        return float(size_gib) * block.snapshot.archive_gb_month

    def snapshot_archive_retrieval(self, region: str, size_gib: float) -> float:
        """One-off cost of restoring ``size_gib`` from the archive tier."""
        _, block = self._region_block(region)
        return float(size_gib) * block.snapshot.archive_retrieval_per_gb

    # ------------------------------------------------------------------ network

    def nat_hourly(self, region: str) -> float:
        _, block = self._region_block(region)
        return block.nat_gateway.hourly

    def nat_monthly(self, region: str, gb_processed: float = 0.0) -> float:
        _, block = self._region_block(region)
        return (
            block.nat_gateway.hourly * HOURS_PER_MONTH
            + max(0.0, float(gb_processed)) * block.nat_gateway.per_gb_processed
        )

    def nat_per_gb(self, region: str) -> float:
        _, block = self._region_block(region)
        return block.nat_gateway.per_gb_processed

    def public_ipv4_hourly(self, region: str) -> float:
        _, block = self._region_block(region)
        return block.public_ipv4.hourly

    def public_ipv4_monthly(self, region: str) -> float:
        return self.public_ipv4_hourly(region) * HOURS_PER_MONTH

    # ------------------------------------------------------------------ RDS storage

    def rds_storage_monthly(
        self,
        region: str,
        storage_type: str,
        size_gib: float,
        *,
        iops: int | None = None,
        throughput: int | None = None,
        multi_az: bool = False,
    ) -> float:
        """Monthly RDS storage cost (Multi-AZ doubles storage and provisioned performance)."""
        st = (storage_type or "gp2").strip().lower()
        _, block = self._region_block(region)
        prices = block.rds_storage.get(st)
        if prices is None:
            raise PricingNotFoundError(f"no RDS storage price for {st!r} in {region}")
        size = float(size_gib)
        total = size * prices.gb_month
        if st == "gp3":
            threshold = prices.large_threshold_gib or 400
            large = size >= threshold
            inc_iops = (prices.included_iops_large if large else prices.included_iops_small) or 0
            inc_mbps = (prices.included_mbps_large if large else prices.included_mbps_small) or 0
            if iops is not None and prices.iops_month is not None:
                total += max(0, int(iops) - inc_iops) * prices.iops_month
            if throughput is not None and prices.mbps_month is not None:
                total += max(0, int(throughput) - inc_mbps) * prices.mbps_month
        elif iops is not None and prices.iops_month is not None:
            total += max(0, int(iops)) * prices.iops_month
        return total * (2.0 if multi_az else 1.0)

    # ------------------------------------------------------------------ serialization

    def to_snapshot_dict(self) -> dict[str, Any]:
        """Deep, JSON-compatible copy of the underlying snapshot document."""
        return self._snap.model_dump(mode="json")

    def to_cache_rows(self) -> list[dict[str, Any]]:
        """Rows for the ``aws_pricing_cache`` table (SPEC §10 table 10).

        ``hourly_usd`` holds the unit price; for non-hourly units (``GB-Mo``, ``IOPS-Mo``,
        ``MBps-Mo``, ``GB``) ``specs.unit`` names the unit so the row round-trips exactly.
        """
        rows: list[dict[str, Any]] = []
        meta = {"as_of": self._snap.as_of}
        for region in sorted(self._snap.regions):
            block = self._snap.regions[region]
            for itype in sorted(block.ec2_linux_ondemand_hourly):
                entry = self._snap.ec2_instance_types.get(itype)
                if entry is None:
                    continue
                rows.append(
                    {
                        "service_code": "AmazonEC2",
                        "region": region,
                        "sku_key": f"{itype}:Linux:Shared:OnDemand",
                        "specs": {
                            **entry.model_dump(mode="json"),
                            "net_gbps": entry.net_gbps_peak,
                            "unit": "Hrs",
                            "kind": "ec2",
                            **meta,
                        },
                        "hourly_usd": block.ec2_linux_ondemand_hourly[itype],
                    }
                )
            for engine in sorted(block.rds_ondemand_hourly):
                for cls_name, hourly in sorted(block.rds_ondemand_hourly[engine].items()):
                    entry = self._snap.rds_instance_classes.get(cls_name)
                    if entry is None:
                        continue
                    rows.append(
                        {
                            "service_code": "AmazonRDS",
                            "region": region,
                            "sku_key": f"{cls_name}:{engine}:Single-AZ:OnDemand",
                            "specs": {
                                **entry.model_dump(mode="json"),
                                "net_gbps": entry.net_gbps_peak,
                                "unit": "Hrs",
                                "kind": "rds",
                                "engine": engine,
                                **meta,
                            },
                            "hourly_usd": hourly,
                        }
                    )
            for vt in sorted(block.ebs):
                prices = block.ebs[vt]
                rows.append(
                    _row("AmazonEBS", region, f"ebs:{vt}:storage", prices.gb_month, "GB-Mo", meta)
                )
                if prices.iops_month is not None:
                    rows.append(
                        _row(
                            "AmazonEBS",
                            region,
                            f"ebs:{vt}:iops",
                            prices.iops_month,
                            "IOPS-Mo",
                            {**meta, "included": prices.included_iops or 0},
                        )
                    )
                if prices.mbps_month is not None:
                    rows.append(
                        _row(
                            "AmazonEBS",
                            region,
                            f"ebs:{vt}:throughput",
                            prices.mbps_month,
                            "MBps-Mo",
                            {**meta, "included": prices.included_mbps or 0},
                        )
                    )
                for idx, tier in enumerate(prices.iops_tiers or [], start=1):
                    rows.append(
                        _row(
                            "AmazonEBS",
                            region,
                            f"ebs:{vt}:iops:tier{idx}",
                            tier.iops_month,
                            "IOPS-Mo",
                            {**meta, "up_to": tier.up_to},
                        )
                    )
            snap = block.snapshot
            rows.append(
                _row("AmazonEBS", region, "ebs:snapshot:standard", snap.standard_gb_month, "GB-Mo", meta)
            )
            rows.append(
                _row("AmazonEBS", region, "ebs:snapshot:archive", snap.archive_gb_month, "GB-Mo", meta)
            )
            rows.append(
                _row(
                    "AmazonEBS",
                    region,
                    "ebs:snapshot:archive_retrieval",
                    snap.archive_retrieval_per_gb,
                    "GB",
                    meta,
                )
            )
            rows.append(
                _row("AmazonEC2", region, "nat_gateway:hours", block.nat_gateway.hourly, "Hrs", meta)
            )
            rows.append(
                _row(
                    "AmazonEC2",
                    region,
                    "nat_gateway:bytes",
                    block.nat_gateway.per_gb_processed,
                    "GB",
                    meta,
                )
            )
            rows.append(
                _row("AmazonVPC", region, "public_ipv4:address", block.public_ipv4.hourly, "Hrs", meta)
            )
            for st in sorted(block.rds_storage):
                sp = block.rds_storage[st]
                rows.append(
                    _row(
                        "AmazonRDS",
                        region,
                        f"rds_storage:{st}:storage",
                        sp.gb_month,
                        "GB-Mo",
                        {**meta, **_rds_storage_extras(sp)},
                    )
                )
                if sp.iops_month is not None:
                    rows.append(
                        _row("AmazonRDS", region, f"rds_storage:{st}:iops", sp.iops_month, "IOPS-Mo", meta)
                    )
                if sp.mbps_month is not None:
                    rows.append(
                        _row(
                            "AmazonRDS",
                            region,
                            f"rds_storage:{st}:throughput",
                            sp.mbps_month,
                            "MBps-Mo",
                            meta,
                        )
                    )
        return rows

    @classmethod
    def from_cache_rows(
        cls, rows: Iterable[Mapping[str, Any]], *, base: PricingCatalog | None = None
    ) -> PricingCatalog:
        """Rebuild a catalog from ``aws_pricing_cache`` rows, overlaid on ``base`` (bundled default).

        Rows for regions/types that the base does not know are added (instance specs are taken
        from the row's ``specs``); unknown ``sku_key`` shapes are ignored with a debug log.
        """
        base_catalog = base or cls.load_default()
        doc = base_catalog.to_snapshot_dict()
        applied = 0
        for row in rows:
            try:
                if _apply_cache_row(doc, row):
                    applied += 1
            except (KeyError, TypeError, ValueError) as exc:
                logger.debug("pricing: ignoring cache row %s: %s", row.get("sku_key"), exc)
        doc["refresh_report"] = {
            **(doc.get("refresh_report") or {}),
            "cache_rows_applied": applied,
        }
        return cls.from_dict(doc)

    # ------------------------------------------------------------------ live refresh

    @classmethod
    async def refresh_from_provider(
        cls,
        cloud: ICloudProvider,
        regions: list[str],
        *,
        base: PricingCatalog | None = None,
        engines: Iterable[str] = ("postgres",),
        concurrency: int = 8,
        now: datetime | None = None,
    ) -> PricingCatalog:
        """Fetch live list prices via ``cloud.get_unit_pricing`` and overlay them on ``base``.

        Every query is independent: a failing or non-positive answer keeps the snapshot value
        and is recorded in ``refresh_report.failed``. Regions missing from the snapshot are
        seeded from the fallback region first (``seeded_from``) and refreshed in place.
        """
        base_catalog = base or cls.load_default()
        doc = base_catalog.to_snapshot_dict()
        fallback = base_catalog.fallback_region
        seeded: list[str] = []
        for region in regions:
            if region in doc["regions"]:
                continue
            if fallback is None:
                raise PricingNotFoundError(f"cannot seed pricing for {region!r}: empty catalog")
            clone = copy.deepcopy(doc["regions"][fallback])
            clone["location"] = REGION_LOCATIONS.get(region, region)
            clone["seeded_from"] = fallback
            doc["regions"][region] = clone
            seeded.append(region)

        queries = list(_build_price_queries(doc, regions, [normalize_rds_engine(e) for e in engines]))
        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def run(query: _PriceQuery) -> tuple[_PriceQuery, float | None, str | None]:
            async with semaphore:
                try:
                    price = await cloud.get_unit_pricing(query.service_code, query.region, query.filters)
                except Exception as exc:  # one failed SKU must not abort the whole sync
                    return query, None, f"{type(exc).__name__}: {exc}"
            if price is None or not math.isfinite(float(price)) or float(price) <= 0:
                return query, None, f"non-positive price {price!r}"
            return query, float(price), None

        results = await asyncio.gather(*(run(q) for q in queries))
        updated = 0
        changed = 0
        failed: list[dict[str, str]] = []
        for query, price, error in results:
            if price is None:
                failed.append({"path": "/".join(query.path), "error": error or "unknown"})
                continue
            previous = _get_path(doc, query.path)
            _set_path(doc, query.path, price)
            updated += 1
            if previous is None or abs(float(previous) - price) > 1e-12:
                changed += 1
        refreshed_regions = {q.region for q, p, _ in results if p is not None}
        for region in seeded:
            if region in refreshed_regions:
                # values that could not be fetched still come from the seed region
                doc["regions"][region]["seeded_from"] = (
                    fallback if any(f["path"].startswith(f"regions/{region}/") for f in failed) else None
                )
        stamp = (now or datetime.now(UTC)).astimezone(UTC)
        doc["refreshed_at"] = stamp.isoformat()
        doc["refresh_report"] = {
            "regions": list(regions),
            "seeded_regions": seeded,
            "queried": len(queries),
            "updated": updated,
            "changed": changed,
            "failed_count": len(failed),
            "failed": failed[:100],
            "snapshot_as_of": base_catalog.as_of,
        }
        if updated:
            doc["source"] = (
                f"AWS Price List API (pricing:GetProducts) refreshed {stamp.date().isoformat()}; "
                f"bundled snapshot as_of {base_catalog.as_of} for values that could not be fetched"
            )
        logger.info(
            "pricing refresh: %d/%d prices updated (%d changed, %d failed) for %s",
            updated,
            len(queries),
            changed,
            len(failed),
            ",".join(regions),
        )
        return cls.from_dict(doc)


# --------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------


def _tiered_iops_cost(iops: int, tiers: list[IopsTier]) -> float:
    cost = 0.0
    lower = 0
    for tier in tiers:
        upper = tier.up_to if tier.up_to is not None else math.inf
        if iops <= lower:
            break
        billable = min(iops, upper) - lower
        if billable > 0:
            cost += billable * tier.iops_month
        if upper == math.inf:
            break
        lower = int(upper)
    return cost


def _row(
    service_code: str, region: str, sku_key: str, price: float, unit: str, extra: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "service_code": service_code,
        "region": region,
        "sku_key": sku_key,
        "specs": {"unit": unit, **extra},
        "hourly_usd": price,
    }


def _rds_storage_extras(sp: RdsStoragePrice) -> dict[str, Any]:
    extras: dict[str, Any] = {}
    for name in (
        "included_iops_small",
        "included_mbps_small",
        "included_iops_large",
        "included_mbps_large",
        "large_threshold_gib",
    ):
        value = getattr(sp, name)
        if value is not None:
            extras[name] = value
    return extras


def _get_path(doc: dict[str, Any], path: tuple[str, ...]) -> Any:
    node: Any = doc
    for part in path:
        if isinstance(node, list):
            node = node[int(part)]
        elif isinstance(node, dict):
            if part not in node:
                return None
            node = node[part]
        else:
            return None
    return node


def _set_path(doc: dict[str, Any], path: tuple[str, ...], value: float) -> None:
    node: Any = doc
    for part in path[:-1]:
        if isinstance(node, list):
            node = node[int(part)]
        else:
            node = node.setdefault(part, {})
    last = path[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value


def _build_price_queries(
    doc: dict[str, Any], regions: list[str], engines: list[str]
) -> Iterable[_PriceQuery]:
    for region in regions:
        block = doc["regions"][region]
        prefix = USAGE_TYPE_PREFIX.get(region, "")
        for itype in sorted(doc["ec2_instance_types"]):
            yield _PriceQuery(
                path=("regions", region, "ec2_linux_ondemand_hourly", itype),
                service_code="AmazonEC2",
                region=region,
                filters={
                    "instanceType": itype,
                    "operatingSystem": "Linux",
                    "tenancy": "Shared",
                    "preInstalledSw": "NA",
                    "capacitystatus": "Used",
                    "licenseModel": "No License required",
                    "marketoption": "OnDemand",
                },
            )
        for engine in engines:
            pl_engine = _RDS_ENGINE_PRICE_LIST_NAME.get(engine)
            if pl_engine is None:
                continue
            block["rds_ondemand_hourly"].setdefault(engine, {})
            for cls_name in sorted(doc["rds_instance_classes"]):
                yield _PriceQuery(
                    path=("regions", region, "rds_ondemand_hourly", engine, cls_name),
                    service_code="AmazonRDS",
                    region=region,
                    filters={
                        "instanceType": cls_name,
                        "databaseEngine": pl_engine,
                        "deploymentOption": "Single-AZ",
                    },
                )
        for vt in sorted(block["ebs"]):
            yield _PriceQuery(
                path=("regions", region, "ebs", vt, "gb_month"),
                service_code="AmazonEC2",
                region=region,
                filters={"productFamily": "Storage", "volumeApiName": vt},
            )
            prices = block["ebs"][vt]
            if prices.get("iops_month") is not None:
                yield _PriceQuery(
                    path=("regions", region, "ebs", vt, "iops_month"),
                    service_code="AmazonEC2",
                    region=region,
                    filters={"productFamily": "System Operation", "volumeApiName": vt, "group": "EBS IOPS"},
                )
            if prices.get("mbps_month") is not None:
                yield _PriceQuery(
                    path=("regions", region, "ebs", vt, "mbps_month"),
                    service_code="AmazonEC2",
                    region=region,
                    filters={"productFamily": "Provisioned Throughput", "volumeApiName": vt},
                )
            for idx, _tier in enumerate(prices.get("iops_tiers") or []):
                group = "EBS IOPS" if idx == 0 else f"EBS IOPS Tier {idx + 1}"
                yield _PriceQuery(
                    path=("regions", region, "ebs", vt, "iops_tiers", str(idx), "iops_month"),
                    service_code="AmazonEC2",
                    region=region,
                    filters={"productFamily": "System Operation", "volumeApiName": vt, "group": group},
                )
        yield _PriceQuery(
            path=("regions", region, "snapshot", "standard_gb_month"),
            service_code="AmazonEC2",
            region=region,
            filters={"productFamily": "Storage Snapshot", "usagetype": f"{prefix}EBS:SnapshotUsage"},
        )
        yield _PriceQuery(
            path=("regions", region, "snapshot", "archive_gb_month"),
            service_code="AmazonEC2",
            region=region,
            filters={
                "productFamily": "Storage Snapshot",
                "usagetype": f"{prefix}EBS:SnapshotArchiveStorage",
            },
        )
        yield _PriceQuery(
            path=("regions", region, "nat_gateway", "hourly"),
            service_code="AmazonEC2",
            region=region,
            filters={"productFamily": "NAT Gateway", "usagetype": f"{prefix}NatGateway-Hours"},
        )
        yield _PriceQuery(
            path=("regions", region, "nat_gateway", "per_gb_processed"),
            service_code="AmazonEC2",
            region=region,
            filters={"productFamily": "NAT Gateway", "usagetype": f"{prefix}NatGateway-Bytes"},
        )
        yield _PriceQuery(
            path=("regions", region, "public_ipv4", "hourly"),
            service_code="AmazonVPC",
            region=region,
            filters={"usagetype": f"{prefix}PublicIPv4:IdleAddress"},
        )
        for st in sorted(block["rds_storage"]):
            pl_volume = _RDS_STORAGE_PRICE_LIST_NAME.get(st)
            if pl_volume is None:
                continue
            yield _PriceQuery(
                path=("regions", region, "rds_storage", st, "gb_month"),
                service_code="AmazonRDS",
                region=region,
                filters={
                    "productFamily": "Database Storage",
                    "volumeType": pl_volume,
                    "deploymentOption": "Single-AZ",
                    "databaseEngine": "PostgreSQL",
                },
            )


def _apply_cache_row(doc: dict[str, Any], row: Mapping[str, Any]) -> bool:
    service = str(row["service_code"])
    region = str(row["region"])
    sku = str(row["sku_key"])
    price = float(row["hourly_usd"])
    specs: Mapping[str, Any] = row.get("specs") or {}
    if not math.isfinite(price) or price < 0:
        return False
    regions = doc["regions"]
    if region not in regions:
        template_region = next(iter(regions))
        clone = copy.deepcopy(regions[template_region])
        clone["location"] = REGION_LOCATIONS.get(region, region)
        clone["seeded_from"] = template_region
        regions[region] = clone
    block = regions[region]
    parts = sku.split(":")

    if service == "AmazonEC2" and len(parts) == 4 and parts[1] == "Linux":
        itype = parts[0]
        if itype not in doc["ec2_instance_types"]:
            doc["ec2_instance_types"][itype] = _spec_entry_from_row(itype, specs)
        block["ec2_linux_ondemand_hourly"][itype] = price
        return True
    if service == "AmazonRDS" and len(parts) == 4 and parts[0].startswith("db."):
        cls_name, engine = parts[0], normalize_rds_engine(parts[1])
        if cls_name not in doc["rds_instance_classes"]:
            doc["rds_instance_classes"][cls_name] = _spec_entry_from_row(cls_name, specs)
        block["rds_ondemand_hourly"].setdefault(engine, {})[cls_name] = price
        return True
    if parts[0] == "ebs" and len(parts) >= 3:
        if parts[1] == "snapshot":
            field = {
                "standard": "standard_gb_month",
                "archive": "archive_gb_month",
                "archive_retrieval": "archive_retrieval_per_gb",
            }.get(parts[2])
            if field is None:
                return False
            block["snapshot"][field] = price
            return True
        vt = parts[1]
        entry = block["ebs"].setdefault(vt, {"gb_month": 0.0})
        if parts[2] == "storage":
            entry["gb_month"] = price
        elif parts[2] == "iops" and len(parts) == 3:
            entry["iops_month"] = price
            if specs.get("included") is not None:
                entry["included_iops"] = int(specs["included"])
        elif parts[2] == "throughput":
            entry["mbps_month"] = price
            if specs.get("included") is not None:
                entry["included_mbps"] = int(specs["included"])
        elif parts[2] == "iops" and len(parts) == 4 and parts[3].startswith("tier"):
            idx = int(parts[3].removeprefix("tier")) - 1
            tiers = entry.setdefault("iops_tiers", [])
            while len(tiers) <= idx:
                tiers.append({"up_to": None, "iops_month": 0.0})
            tiers[idx] = {"up_to": specs.get("up_to"), "iops_month": price}
        else:
            return False
        return True
    if parts[0] == "nat_gateway" and len(parts) == 2:
        field = {"hours": "hourly", "bytes": "per_gb_processed"}.get(parts[1])
        if field is None:
            return False
        block["nat_gateway"][field] = price
        return True
    if parts[0] == "public_ipv4":
        block["public_ipv4"]["hourly"] = price
        return True
    if parts[0] == "rds_storage" and len(parts) == 3:
        st = parts[1]
        entry = block["rds_storage"].setdefault(st, {"gb_month": 0.0})
        field = {"storage": "gb_month", "iops": "iops_month", "throughput": "mbps_month"}.get(parts[2])
        if field is None:
            return False
        entry[field] = price
        if parts[2] == "storage":
            for name in (
                "included_iops_small",
                "included_mbps_small",
                "included_iops_large",
                "included_mbps_large",
                "large_threshold_gib",
            ):
                if specs.get(name) is not None:
                    entry[name] = int(specs[name])
        return True
    return False


def _spec_entry_from_row(name: str, specs: Mapping[str, Any]) -> dict[str, Any]:
    family, size = split_instance_type(name)
    entry = {
        "family": str(specs.get("family") or family),
        "size": str(specs.get("size") or size),
        "category": specs.get("category") or "general_purpose",
        "generation": int(specs.get("generation") or 0),
        "current_generation": bool(specs.get("current_generation", True)),
        "vcpu": int(specs["vcpu"]),
        "ram_gb": float(specs["ram_gb"]),
        "arch": specs.get("arch") or "x86_64",
        "processor_vendor": specs.get("processor_vendor") or "intel",
        "burstable": bool(specs.get("burstable", False)),
        "net_gbps_baseline": float(specs.get("net_gbps_baseline") or specs.get("net_gbps") or 0.0),
        "net_gbps_peak": float(specs.get("net_gbps_peak") or specs.get("net_gbps") or 0.0),
    }
    TypeSpecEntry.model_validate(entry)
    return entry


__all__ = [
    "EBS_VOLUME_TYPES",
    "REGION_LOCATIONS",
    "SIZE_ORDER",
    "SNAPSHOT_PATH",
    "USAGE_TYPE_PREFIX",
    "EbsTypePrice",
    "InstanceSpec",
    "PricingCatalog",
    "PricingNotFoundError",
    "PricingSnapshot",
    "normalize_rds_engine",
    "size_rank",
    "split_instance_type",
]
