from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from worker.domain import HOURS_PER_MONTH
from worker.pricing.catalog import (
    SNAPSHOT_PATH,
    InstanceSpec,
    PricingCatalog,
    PricingNotFoundError,
    split_instance_type,
)


@pytest.fixture(scope="module")
def catalog() -> PricingCatalog:
    return PricingCatalog.load_default()


def test_snapshot_is_dated_and_documented() -> None:
    doc = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
    assert doc["as_of"]
    assert doc["source"]
    assert isinstance(doc["notes"], list) and doc["notes"]
    assert {"us-east-1", "ap-south-1"} <= set(doc["regions"])


@pytest.mark.parametrize(
    ("itype", "hourly"),
    [
        ("m5.large", 0.096),
        ("m6i.large", 0.096),
        ("m5.2xlarge", 0.384),
        ("m6i.xlarge", 0.192),
        ("r5.4xlarge", 1.008),
        ("c5.large", 0.085),
        ("t3.micro", 0.0104),
    ],
)
def test_us_east_1_anchor_prices(catalog: PricingCatalog, itype: str, hourly: float) -> None:
    spec = catalog.ec2("us-east-1", itype)
    assert spec is not None
    assert spec.hourly_usd == pytest.approx(hourly)
    assert spec.monthly_usd == pytest.approx(hourly * HOURS_PER_MONTH)


def test_instance_specs(catalog: PricingCatalog) -> None:
    m5 = catalog.ec2("us-east-1", "m5.2xlarge")
    assert m5 is not None
    assert (m5.vcpu, m5.ram_gb, m5.arch, m5.processor_vendor, m5.generation) == (8, 32.0, "x86_64", "intel", 5)
    assert m5.family == "m5" and m5.size == "2xlarge" and not m5.burstable
    assert m5.net_gbps_baseline == pytest.approx(2.5) and m5.net_gbps_peak == pytest.approx(10.0)
    g = catalog.ec2("ap-south-1", "m7g.large")
    assert g is not None and g.arch == "arm64" and g.processor_vendor == "aws"
    t = catalog.ec2("us-east-1", "t3a.medium")
    assert t is not None and t.burstable and t.processor_vendor == "amd" and t.ram_gb == 4.0


def test_required_families_and_sizes_present(catalog: PricingCatalog) -> None:
    for region in ("us-east-1", "ap-south-1"):
        for fam in ("m5", "m6i", "m6a", "m7i", "c6i", "c6a", "c7i", "r5", "r6i", "r6a", "r7i"):
            for size in ("large", "xlarge", "2xlarge", "4xlarge", "8xlarge"):
                assert catalog.ec2(region, f"{fam}.{size}") is not None, (region, fam, size)
        for fam in ("m6g", "m7g", "c6g", "c7g", "r6g", "r7g"):
            for size in ("large", "xlarge", "2xlarge", "4xlarge", "8xlarge"):
                spec = catalog.ec2(region, f"{fam}.{size}")
                assert spec is not None and spec.arch == "arm64"
        for fam in ("m5", "r5", "m6i", "r6i"):
            for size in ("12xlarge", "16xlarge"):
                assert catalog.ec2(region, f"{fam}.{size}") is not None
        for fam in ("t3", "t3a", "t4g"):
            for size in ("micro", "small", "medium", "large", "xlarge", "2xlarge"):
                assert catalog.ec2(region, f"{fam}.{size}") is not None
        for fam in ("db.t3", "db.t4g", "db.m5", "db.m6i", "db.m6g", "db.r5", "db.r6i", "db.r6g"):
            for size in ("large", "xlarge", "2xlarge"):
                assert catalog.rds(region, f"{fam}.{size}") is not None
        for fam in ("db.m5", "db.m6i", "db.m6g", "db.r5", "db.r6i", "db.r6g"):
            for size in ("4xlarge", "8xlarge"):
                assert catalog.rds(region, f"{fam}.{size}") is not None


def test_rds_prices_and_multi_az(catalog: PricingCatalog) -> None:
    spec = catalog.rds("us-east-1", "db.r5.4xlarge")
    assert spec is not None and spec.kind == "rds" and spec.engine == "postgres"
    assert spec.hourly_usd == pytest.approx(2.00)
    assert spec.ram_gb == 128.0 and spec.vcpu == 16
    single = catalog.rds_instance_monthly("us-east-1", "db.r5.8xlarge", "postgres")
    multi = catalog.rds_instance_monthly("us-east-1", "db.r5.8xlarge", "postgres", multi_az=True)
    assert single is not None and multi == pytest.approx(2 * single)
    assert catalog.rds("us-east-1", "db.r5.4xlarge", "PostgreSQL") == spec
    assert catalog.rds("us-east-1", "db.x9.large") is None


def test_ebs_math(catalog: PricingCatalog) -> None:
    assert catalog.ebs_monthly("us-east-1", "gp2", 100) == pytest.approx(10.0)
    assert catalog.ebs_monthly("us-east-1", "gp3", 100) == pytest.approx(8.0)
    # gp3 extras only above the included 3000 IOPS / 125 MB/s
    assert catalog.ebs_monthly("us-east-1", "gp3", 100, iops=3000, throughput=125) == pytest.approx(8.0)
    assert catalog.ebs_monthly("us-east-1", "gp3", 4000, iops=12000, throughput=250) == pytest.approx(
        4000 * 0.08 + 9000 * 0.005 + 125 * 0.04
    )
    assert catalog.ebs_monthly("us-east-1", "io1", 100, iops=1000) == pytest.approx(12.5 + 65.0)
    # io2 tiers: <=32k @0.065, 32k-64k @0.0455, >64k @0.032
    assert catalog.ebs_monthly("us-east-1", "io2", 4000, iops=24000) == pytest.approx(500 + 24000 * 0.065)
    assert catalog.ebs_monthly("us-east-1", "io2", 100, iops=70000) == pytest.approx(
        12.5 + 32000 * 0.065 + 32000 * 0.0455 + 6000 * 0.032
    )
    for vt, rate in (("st1", 0.045), ("sc1", 0.015), ("standard", 0.05)):
        assert catalog.ebs_monthly("us-east-1", vt, 1000) == pytest.approx(1000 * rate)
    # ap-south-1 EBS is pricier than us-east-1
    assert catalog.ebs_monthly("ap-south-1", "gp2", 100) > catalog.ebs_monthly("us-east-1", "gp2", 100)
    with pytest.raises(PricingNotFoundError):
        catalog.ebs_monthly("us-east-1", "gp9", 10)


def test_snapshot_nat_ipv4_rds_storage(catalog: PricingCatalog) -> None:
    assert catalog.snapshot_monthly("us-east-1", 1000) == pytest.approx(50.0)
    assert catalog.snapshot_archive_monthly("us-east-1", 1000) == pytest.approx(12.5)
    assert catalog.nat_monthly("us-east-1") == pytest.approx(0.045 * 730)
    assert catalog.nat_monthly("us-east-1", gb_processed=100) == pytest.approx(0.045 * 730 + 4.5)
    assert catalog.public_ipv4_monthly("us-east-1") == pytest.approx(3.65)
    assert catalog.rds_storage_monthly("us-east-1", "gp2", 2000) == pytest.approx(230.0)
    assert catalog.rds_storage_monthly("us-east-1", "gp2", 2000, multi_az=True) == pytest.approx(460.0)
    assert catalog.rds_storage_monthly("us-east-1", "io1", 100, iops=1000) == pytest.approx(12.5 + 100.0)


def test_unknown_region_falls_back_and_is_flagged(catalog: PricingCatalog) -> None:
    spec = catalog.ec2("eu-west-1", "m5.large")
    assert spec is not None and spec.price_region == "us-east-1" and spec.region == "eu-west-1"
    assert catalog.is_estimated("eu-west-1")
    assert not catalog.is_estimated("us-east-1")


def test_candidates_sorted_by_price(catalog: PricingCatalog) -> None:
    cands = catalog.ec2_candidates("us-east-1")
    assert len(cands) > 100
    assert all(isinstance(c, InstanceSpec) for c in cands)
    prices = [c.hourly_usd for c in cands]
    assert prices == sorted(prices)
    rds = catalog.rds_candidates("us-east-1")
    assert all(c.kind == "rds" for c in rds) and len(rds) >= 50


def test_cache_rows_round_trip(catalog: PricingCatalog) -> None:
    rows = catalog.to_cache_rows()
    assert rows
    keys = {(r["service_code"], r["region"], r["sku_key"]) for r in rows}
    assert len(keys) == len(rows), "rows must be unique per (service_code, region, sku_key)"
    m6i = next(r for r in rows if r["sku_key"] == "m6i.large:Linux:Shared:OnDemand" and r["region"] == "us-east-1")
    assert m6i["service_code"] == "AmazonEC2" and m6i["hourly_usd"] == pytest.approx(0.096)
    assert {"vcpu", "ram_gb", "arch", "net_gbps"} <= set(m6i["specs"])
    # mutate one price in the rows and rebuild
    changed = [dict(r) for r in rows]
    for r in changed:
        if r["sku_key"] == "ebs:gp3:storage" and r["region"] == "us-east-1":
            r["hourly_usd"] = 0.07
    rebuilt = PricingCatalog.from_cache_rows(changed)
    assert rebuilt.ebs_monthly("us-east-1", "gp3", 100) == pytest.approx(7.0)
    assert rebuilt.ebs_monthly("us-east-1", "io2", 100, iops=70000) == pytest.approx(
        catalog.ebs_monthly("us-east-1", "io2", 100, iops=70000)
    )
    assert rebuilt.rds("us-east-1", "db.r5.4xlarge") == catalog.rds("us-east-1", "db.r5.4xlarge")


class _PricingProvider:
    """Minimal stand-in exposing only ``get_unit_pricing`` (what the refresh uses)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, str]]] = []

    async def get_unit_pricing(self, service_code: str, region: str, filters: dict[str, str]) -> float:
        self.calls.append((service_code, region, dict(filters)))
        if filters.get("instanceType") == "m5.large":
            return 0.1
        if filters.get("volumeApiName") == "gp3" and filters.get("productFamily") == "Storage":
            return 0.075
        if filters.get("instanceType") == "m6i.large":
            raise RuntimeError("throttled")
        return 0.0  # "not found" → keep snapshot value


async def test_refresh_from_provider_overlays_live_prices(catalog: PricingCatalog) -> None:
    provider: Any = _PricingProvider()
    now = datetime(2026, 11, 28, tzinfo=UTC)
    refreshed = await PricingCatalog.refresh_from_provider(provider, ["us-east-1"], now=now)
    m5 = refreshed.ec2("us-east-1", "m5.large")
    m6i = refreshed.ec2("us-east-1", "m6i.large")
    assert m5 is not None and m5.hourly_usd == pytest.approx(0.1)
    assert m6i is not None and m6i.hourly_usd == pytest.approx(0.096)  # failure keeps snapshot
    assert refreshed.ebs_monthly("us-east-1", "gp3", 100) == pytest.approx(7.5)
    report = refreshed.refresh_report
    assert report is not None and report["updated"] == 2 and report["failed_count"] >= 1
    assert refreshed.refreshed_at == now
    ec2_filters = next(f for s, _, f in provider.calls if s == "AmazonEC2" and f.get("instanceType") == "m5.large")
    assert ec2_filters["operatingSystem"] == "Linux" and ec2_filters["tenancy"] == "Shared"
    # the default catalog is untouched
    base = catalog.ec2("us-east-1", "m5.large")
    assert base is not None and base.hourly_usd == pytest.approx(0.096)


async def test_refresh_seeds_unknown_region() -> None:
    provider: Any = _PricingProvider()
    refreshed = await PricingCatalog.refresh_from_provider(provider, ["eu-west-1"])
    assert refreshed.has_region("eu-west-1")
    spec = refreshed.ec2("eu-west-1", "m5.large")
    assert spec is not None and spec.hourly_usd == pytest.approx(0.1) and spec.price_region == "eu-west-1"
    assert refreshed.is_estimated("eu-west-1")  # most values still seeded from us-east-1


def test_split_instance_type() -> None:
    assert split_instance_type("m5.2xlarge") == ("m5", "2xlarge")
    assert split_instance_type("db.r5.large") == ("db.r5", "large")
    with pytest.raises(ValueError):
        split_instance_type("m5")
