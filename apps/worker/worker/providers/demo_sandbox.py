"""Demo Sandbox cloud provider: serves the deterministic "Acme Cloud Corp" world (CONTRACTS section 3).

All data comes from ``demo-data/seed_generator.py`` (loaded by file path so the demo data directory
can be relocated with ``SNIPOPS_DEMO_DATA_DIR``). Nothing here touches the network or AWS.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

from worker.pricing.catalog import PricingCatalog
from worker.providers.base import ICloudProvider, ProviderError

_MODULES: dict[tuple[str, str], ModuleType] = {}


def find_demo_data_dir() -> Path:
    """``$SNIPOPS_DEMO_DATA_DIR`` or the nearest ``demo-data`` directory above this file."""
    env = os.environ.get("SNIPOPS_DEMO_DATA_DIR")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        cand = parent / "demo-data"
        if cand.is_dir():
            return cand
    raise ProviderError("demo-data directory not found", code="demo_data_missing")


def load_demo_module(demo_dir: Path, filename: str, modname: str) -> ModuleType:
    """Import ``demo_dir/filename`` by path (cached per resolved path)."""
    path = (demo_dir / filename).resolve()
    key = (str(path), modname)
    if key not in _MODULES:
        spec = importlib.util.spec_from_file_location(modname, path)
        if spec is None or spec.loader is None:
            raise ProviderError(f"cannot load {path}", code="demo_data_missing")
        mod = importlib.util.module_from_spec(spec)
        sys.modules.setdefault(modname, mod)
        spec.loader.exec_module(mod)
        _MODULES[key] = mod
    return _MODULES[key]


class DemoSandboxProvider(ICloudProvider):
    ACCOUNT_ID = "491325678104"
    REGIONS = ("us-east-1", "ap-south-1")
    STATE_BUCKET = "acme-terraform-state"
    REPO_FULL_NAME = "acme-corp/infrastructure"

    def __init__(self, demo_data_dir: Path | None = None, *, now: datetime | None = None,
                 applied_changes: dict[str, dict[str, Any]] | None = None) -> None:
        self.demo_data_dir = Path(demo_data_dir) if demo_data_dir else find_demo_data_dir()
        self._gen = load_demo_module(self.demo_data_dir, "seed_generator.py", "snipops_demo_seed_generator")
        self.now = (now or datetime.now(UTC)).astimezone(UTC)
        self.applied_changes = dict(applied_changes or {})
        self._worlds: dict[datetime, Any] = {}
        self._catalog = PricingCatalog.load_default()

    @property
    def world(self) -> Any:
        key = self._gen.floor_hour(self.now)
        if key not in self._worlds:
            self._worlds[key] = self._gen.build_world(self.now)
        return self._worlds[key]

    def _region(self, region: str) -> str:
        if region not in self.REGIONS:
            raise ProviderError(f"unsupported demo region {region!r}", code="invalid_region")
        return region

    async def list_ebs_volumes(self, region: str) -> list[dict[str, Any]]:
        return list(self.world.volumes[self._region(region)])

    async def list_ec2_instances(self, region: str) -> list[dict[str, Any]]:
        items = list(self.world.instances[self._region(region)])
        stopped = {rid for rid, c in self.applied_changes.items() if c.get("scream_stop")}
        if not stopped:
            return items
        # A merged scream-test stop PR stops the demo instance, as `terraform apply` would.
        def stop(inst: dict[str, Any]) -> dict[str, Any]:
            return {**inst, "State": {"Code": 80, "Name": "stopped"}} if inst.get("InstanceId") in stopped else inst

        return [
            {**i, "Instances": [stop(x) for x in i["Instances"]]} if "Instances" in i else stop(i) for i in items
        ]

    async def list_rds_instances(self, region: str) -> list[dict[str, Any]]:
        return list(self.world.rds[self._region(region)])

    async def list_nat_gateways(self, region: str) -> list[dict[str, Any]]:
        return list(self.world.nats[self._region(region)])

    async def list_elastic_ips(self, region: str) -> list[dict[str, Any]]:
        return list(self.world.addresses[self._region(region)])

    # CloudWatch Logs groups (outside the 43-resource roster). Three live in Terraform (envs/prod/logs.tf),
    # one was created by a Lambda in the console. (name, GB stored, age in days, retention)
    LOG_GROUPS: tuple[tuple[str, float, int, int | None], ...] = (
        ("/acme/prod/api-access", 2400.0, 400, None),
        ("/acme/prod/workers", 35.0, 400, 14),
        ("/acme/prod/security-audit", 900.0, 400, None),
        ("/aws/lambda/legacy-thumbnailer", 320.0, 610, None),
    )

    async def list_log_groups(self, region: str) -> list[dict[str, Any]]:
        if self._region(region) != "us-east-1":
            return []
        base = self._gen.floor_hour(self.now)
        return [
            {
                "logGroupName": name,
                "storedBytes": int(gb * 1e9),
                "creationTime": int((base - timedelta(days=age)).timestamp() * 1000),
                "retentionInDays": retention,
                "logGroupClass": "STANDARD",
                "arn": f"arn:aws:logs:us-east-1:{self.ACCOUNT_ID}:log-group:{name}:*",
            }
            for name, gb, age, retention in self.LOG_GROUPS
        ]

    async def list_ebs_snapshots(self, region: str) -> list[dict[str, Any]]:
        return list(self.world.snapshots[self._region(region)])

    async def get_metric_timeseries(self, resource_id: str, namespace: str, metric_name: str, dimensions: list[dict[str, str]],
                                    start: datetime, end: datetime, period_seconds: int = 3600) -> list[tuple[datetime, float]]:
        return self.world.series(resource_id, namespace, metric_name, start, end, period_seconds, dimensions)

    async def lookup_cloudtrail_events(self, resource_id: str, lookback_days: int = 90) -> list[dict[str, Any]]:
        return self.world.cloudtrail(resource_id, min(int(lookback_days), 90))

    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]:
        return self.world.network(resource_id, region)

    async def get_tfstate_files(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]:
        if bucket != self.STATE_BUCKET:
            return []
        root = self.demo_data_dir / "tfstate-bucket"
        if not root.is_dir():
            return []
        out: list[dict[str, Any]] = []
        for path in sorted(root.rglob("*.tfstate")):
            key = path.relative_to(root).as_posix()
            if not key.startswith(prefix):
                continue
            content = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
            age = 6 if "/prod/" in key else 11
            out.append({"key": key, "last_modified": self._gen.floor_hour(self.now) - timedelta(days=age, hours=2), "content": content})
        return out

    async def get_cost_and_usage(self, resource_id: str, start: datetime, end: datetime) -> list[dict[str, Any]]:
        return self._gen.cost_rows(resource_id, start, end, self.applied_changes, now=self.now)

    async def get_unit_pricing(self, service_code: str, region: str, filters: dict[str, str]) -> float:
        c, svc = self._catalog, service_code.lower().replace("amazon", "").replace(" ", "")
        f = {k.lower(): v for k, v in filters.items()}
        try:
            if svc in ("ec2", "ec2instance"):
                spec = c.ec2(region, f["instancetype"])
                if spec is None:
                    raise KeyError(f["instancetype"])
                return float(spec.hourly_usd)
            if svc == "rds":
                engine = f.get("engine") or f.get("databaseengine") or "postgres"
                spec = c.rds(region, f.get("instanceclass") or f["instancetype"], engine)
                if spec is None:
                    raise KeyError(f.get("instanceclass"))
                multi = "multi" in f.get("deploymentoption", "").lower()
                return float(spec.hourly_usd) * (2.0 if multi else 1.0)
            if svc in ("ebs", "ebssnapshot", "snapshot"):
                if svc != "ebs" or f.get("volumetype", "snapshot") == "snapshot":
                    return float(c.snapshot_monthly(region, 1.0))
                prices = c.ebs_unit_prices(region, f["volumetype"])
                comp = f.get("component", "storage").lower()
                if comp == "iops":
                    return float(prices.iops_month or 0.0)
                if comp == "throughput":
                    return float(prices.mbps_month or 0.0)
                return float(prices.gb_month)
            if svc in ("nat", "natgateway", "vpc"):
                return float(c.nat_hourly(region))
            if svc in ("eip", "publicipv4", "elasticip"):
                return float(c.public_ipv4_hourly(region))
        except KeyError as exc:
            raise ProviderError(f"missing/unknown pricing filter {exc} for {service_code}", code="pricing_not_found") from exc
        except Exception as exc:  # PricingNotFoundError and friends
            raise ProviderError(str(exc), code="pricing_not_found") from exc
        raise ProviderError(f"unsupported service code {service_code!r}", code="pricing_not_found")
