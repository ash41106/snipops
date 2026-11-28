"""Deterministic generator for the SnipOps demo world ("Acme Cloud Corp (Demo)").

Contract: ``docs/CONTRACTS.md`` section 3 (42 resources, fixed IDs).  Everything is derived from
``ROSTER`` plus a stable per-resource RNG seed (sha256 of the resource id), so two calls with the
same ``now`` return byte-identical data.

CLI::

    python seed_generator.py --summary
    python seed_generator.py --export out_dir
    python seed_generator.py --write-tfstate
"""

from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

import numpy as np

ACCOUNT_ID = "491325678104"
REGIONS = ("us-east-1", "ap-south-1")
STATE_BUCKET = "acme-terraform-state"
REPO_FULL_NAME = "acme-corp/infrastructure"
POINTS = 2160  # 90 days hourly
DAYS_PER_MONTH = 30.4375
TARGET_MONTHLY_SPEND = 58_000.0
TARGET_WASTE = 18_400.0
HERE = Path(__file__).resolve().parent

EC2_NS, RDS_NS, NAT_NS, EBS_NS, CWAGENT_NS = "AWS/EC2", "AWS/RDS", "AWS/NATGateway", "AWS/EBS", "CWAgent"
_SUM_METRICS = {"NetworkIn", "NetworkOut", "BytesOutToDestination", "BytesInFromSource", "VolumeReadOps", "VolumeWriteOps"}

# --------------------------------------------------------------------------------------------
# Static network ids
# --------------------------------------------------------------------------------------------
VPC = {"prod": "vpc-0a1b2c3d4e5f60001", "staging": "vpc-0a1b2c3d4e5f60002", "mumbai": "vpc-0a1b2c3d4e5f60003",
       "legacy": "vpc-0a1b2c3d4e5f60004", "mlpoc": "vpc-0a1b2c3d4e5f60005"}
SUBNET = {"us-east-1a": "subnet-0a1b2c3d4e5f60011", "us-east-1b": "subnet-0a1b2c3d4e5f60012",
          "us-east-1c": "subnet-0a1b2c3d4e5f60013", "ap-south-1a": "subnet-0a1b2c3d4e5f60021",
          "ap-south-1b": "subnet-0a1b2c3d4e5f60022", "stg-a": "subnet-0a1b2c3d4e5f60031",
          "stg-b": "subnet-0a1b2c3d4e5f60032", "legacy-pub": "subnet-0a1b2c3d4e5f60041",
          "legacy-priv": "subnet-0a1b2c3d4e5f60042", "mlpoc-pub": "subnet-0a1b2c3d4e5f60051"}
SG = {"alb": ("sg-0a1b2c3d4e5f60100", "prod-public-alb-sg"), "app": ("sg-0a1b2c3d4e5f60101", "prod-app-sg"),
      "orders_db": ("sg-0a1b2c3d4e5f60102", "prod-orders-db-sg"), "mumbai_app": ("sg-0a1b2c3d4e5f60103", "prod-mumbai-app-sg"),
      "mumbai_batch": ("sg-0a1b2c3d4e5f60104", "prod-mumbai-batch-sg"), "stg_etl": ("sg-0a1b2c3d4e5f60105", "staging-etl-sg"),
      "stg_db": ("sg-0a1b2c3d4e5f60106", "staging-db-sg")}
GOLDEN_AMI = "ami-0b5d7e9f1a3c50001"
MUMBAI_AMI = "ami-06f1c9a8d2b4e3071"
TG_ARN = "arn:aws:elasticloadbalancing:us-east-1:%s:targetgroup/%s/%s"


def _tf(env: str, file: str, typ: str, name: str, index: Any = None, module: str | None = None,
        provider: str = "aws", in_state: bool = True, nested: str | None = None) -> dict[str, Any]:
    addr = f"{typ}.{name}" if module is None else f"module.{module}.{typ}.{name}"
    if index is not None:
        addr += f"[{index}]" if isinstance(index, int) else f'["{index}"]'
    return {"env": env, "file": f"envs/{env}/{file}", "type": typ, "name": name, "index": index, "module": module,
            "provider": provider, "in_state": in_state, "nested": nested, "address": addr}


def _k8s(pvc: str, ns: str) -> dict[str, str]:
    return {"kubernetes.io/created-for/pvc/name": pvc, "kubernetes.io/created-for/pvc/namespace": ns,
            "kubernetes.io/cluster/acme-prod-eks": "owned", "CSIVolumeName": pvc}


def _ec2(key, rid, name, region, env, itype, az, service, tf, tags=None, age=300, mem=False, **kw):
    return {"key": key, "resource_id": rid, "name": name, "region": region, "env": env, "kind": "ec2", "itype": itype,
            "az": az, "service": service, "tf": tf, "extra_tags": tags or {}, "age_days": age, "cwagent_mem": mem, **kw}


def _rds(key, rid, name, env, cls, multi, stype, size, tf, role, age=700, **kw):
    return {"key": key, "resource_id": rid, "name": name, "region": "us-east-1", "env": env, "kind": "rds", "cls": cls,
            "multi_az": multi, "storage_type": stype, "size": size, "tf": tf, "role": role, "age_days": age,
            "service": "orders", **kw}


def _ebs(key, rid, name, region, env, vtype, size, tf, *, iops=None, thr=None, attached=None, device="/dev/sdf",
         detached_days=None, tags=None, age=400, service="", **kw):
    return {"key": key, "resource_id": rid, "name": name, "region": region, "env": env, "kind": "ebs", "vtype": vtype,
            "size": size, "iops": iops, "throughput": thr, "tf": tf, "attached": attached, "device": device,
            "detached_days": detached_days, "extra_tags": tags, "age_days": age, "service": service, **kw}


def _eip(key, rid, name, region, env, tf, *, unassoc_days=None, nat=None, tags=None, age=300):
    return {"key": key, "resource_id": rid, "name": name, "region": region, "env": env, "kind": "eip", "tf": tf,
            "unassoc_days": unassoc_days, "nat": nat, "extra_tags": tags, "age_days": age, "service": ""}


def _nat(key, rid, name, region, env, tf, subnet, vpc, role, age=500):
    return {"key": key, "resource_id": rid, "name": name, "region": region, "env": env, "kind": "nat", "tf": tf,
            "subnet": subnet, "vpc": vpc, "role": role, "age_days": age, "service": ""}


def _snap(key, rid, name, region, env, size, age, tf=None, ami=None, vol=None):
    return {"key": key, "resource_id": rid, "name": name, "region": region, "env": env, "kind": "snap", "size": size,
            "age_days": age, "tf": tf, "ami": ami, "parent": vol, "service": ""}


_ROOT_TAG = "ManagedBy"
ROSTER: list[dict[str, Any]] = [
    _ec2("ec2_dead_etl_1", "i-0a3f9c27e41b6d801", "staging-etl-worker-1", "us-east-1", "staging", "r5.4xlarge", "us-east-1a", "etl",
         _tf("staging", "workers.tf", "aws_instance", "etl_worker", 0), age=240, role="etl", subnet=SUBNET["stg-a"], vpc=VPC["staging"], sg="stg_etl"),
    _ec2("ec2_dead_etl_2", "i-0a3f9c27e41b6d802", "staging-etl-worker-2", "us-east-1", "staging", "r5.4xlarge", "us-east-1b", "etl",
         _tf("staging", "workers.tf", "aws_instance", "etl_worker", 1), age=240, role="etl", subnet=SUBNET["stg-b"], vpc=VPC["staging"], sg="stg_etl"),
    _ec2("ec2_overprov_checkout", "i-0f8a92b1c3d4e5f60", "prod-checkout-api", "us-east-1", "prod", "m5.2xlarge", "us-east-1a", "checkout",
         _tf("prod", "compute.tf", "aws_instance", "api_worker"), mem=True, age=420, role="checkout", subnet=SUBNET["us-east-1a"], vpc=VPC["prod"], sg="app"),
    _ec2("ec2_overprov_search", "i-0b17d4e8a9c2f3016", "prod-search-api", "us-east-1", "prod", "m5.2xlarge", "us-east-1b", "search",
         _tf("prod", "compute.tf", "aws_instance", "search_api"), age=380, role="search", subnet=SUBNET["us-east-1b"], vpc=VPC["prod"], sg="app"),
    _ec2("ec2_overprov_analytics", "i-0c5e8f1a2b3d4c705", "prod-analytics-worker", "us-east-1", "prod", "m5.2xlarge", "us-east-1c", "analytics",
         _tf("prod", "workers.tf", "aws_instance", "worker", "analytics"), mem=True, age=360, role="analytics", subnet=SUBNET["us-east-1c"], vpc=VPC["prod"], sg="app"),
    _ec2("ec2_bursty_payroll", "i-0d2a6b9c8e7f10a42", "prod-payroll-batch", "ap-south-1", "prod", "m5.4xlarge", "ap-south-1a", "payroll",
         _tf("prod", "mumbai.tf", "aws_instance", "payroll_batch", provider="mumbai"), mem=True, age=330, role="payroll", subnet=SUBNET["ap-south-1a"], vpc=VPC["mumbai"], sg="mumbai_batch"),
    _ec2("ec2_dr_standby", "i-0e9d4c3b2a1f0e5d7", "prod-dr-standby-mumbai", "ap-south-1", "prod", "m5.4xlarge", "ap-south-1b", "checkout",
         _tf("prod", "dr.tf", "aws_instance", "dr_standby", provider="mumbai"), tags={"Purpose": "cold-failover", "Role": "cold-standby", "FailoverFor": "prod-checkout-api"},
         mem=True, age=310, role="dr", subnet=SUBNET["ap-south-1b"], vpc=VPC["mumbai"], sg="mumbai_app"),
    _ec2("ec2_healthy_ingest", "i-0f1e2d3c4b5a69788", "prod-ingest-worker", "us-east-1", "prod", "m6i.xlarge", "us-east-1a", "ingest",
         _tf("prod", "workers.tf", "aws_instance", "worker", "ingest"), mem=True, age=200, role="ingest", subnet=SUBNET["us-east-1a"], vpc=VPC["prod"], sg="app"),
    _rds("rds_idle_loadtest", "acme-staging-loadtest-pg", "acme-staging-loadtest-pg", "staging", "db.r5.4xlarge", True, "gp2", 2000,
         _tf("staging", "database.tf", "aws_db_instance", "loadtest"), "loadtest", age=118),
    _rds("rds_overprov_replica_a", "acme-prod-orders-replica-1", "acme-prod-orders-replica-1", "prod", "db.r5.8xlarge", True, "gp3", 3000,
         _tf("prod", "database.tf", "aws_db_instance", "orders_replica_a"), "replica", source="acme-prod-orders-primary"),
    _rds("rds_overprov_replica_b", "acme-prod-orders-replica-2", "acme-prod-orders-replica-2", "prod", "db.r5.8xlarge", True, "gp3", 3000,
         _tf("prod", "database.tf", "aws_db_instance", "orders_replica_b"), "replica", source="acme-prod-orders-primary"),
    _rds("rds_healthy_primary", "acme-prod-orders-primary", "acme-prod-orders-primary", "prod", "db.r5.8xlarge", True, "gp3", 3000,
         _tf("prod", "database.tf", "aws_db_instance", "orders_primary"), "primary", age=900),
    _nat("nat_idle_legacy_batch", "nat-0c4e9a7b2d1f30a01", "legacy-batch-nat", "us-east-1", "staging",
         _tf("staging", "network.tf", "aws_nat_gateway", "legacy_batch"), SUBNET["legacy-pub"], VPC["legacy"], "idle75", age=600),
    _nat("nat_idle_ml_poc", "nat-0c4e9a7b2d1f30a02", "ml-poc-nat", "ap-south-1", "dev",
         _tf("dev", "network.tf", "aws_nat_gateway", "ml_poc", in_state=False), SUBNET["mlpoc-pub"], VPC["mlpoc"], "idle90", age=350),
    _nat("nat_active_prod", "nat-0c4e9a7b2d1f30a03", "prod-core-nat", "us-east-1", "prod",
         _tf("prod", "network.tf", "aws_nat_gateway", "core"), SUBNET["us-east-1a"], VPC["prod"], "active", age=900),
    _ebs("ebs_orphan_kafka_0", "vol-0a7c3e9f1b5d20001", "kafka-broker-0-data", "us-east-1", "prod", "io2", 4000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "kafka_broker_data_0"), iops=24000, detached_days=52, service="kafka", az="us-east-1a", last_instance="i-0aa1b2c3d4e5f6a01"),
    _ebs("ebs_orphan_kafka_1", "vol-0a7c3e9f1b5d20002", "kafka-broker-1-data", "us-east-1", "prod", "io2", 4000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "kafka_broker_data_1"), iops=24000, detached_days=52, service="kafka", az="us-east-1b", last_instance="i-0aa1b2c3d4e5f6a02"),
    _ebs("ebs_orphan_kafka_2", "vol-0a7c3e9f1b5d20003", "kafka-broker-2-data", "us-east-1", "prod", "io2", 2000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "kafka_broker_data_2"), iops=16000, detached_days=52, service="kafka", az="us-east-1c", last_instance="i-0aa1b2c3d4e5f6a03"),
    _ebs("ebs_orphan_pvc_1", "vol-0b8d4f0a2c6e30004", "pvc-7f3c1d2e-5a64-4b8e-9c01-3d7e2f6a8b14", "us-east-1", "prod", "gp2", 500, None,
         detached_days=41, tags=_k8s("pvc-7f3c1d2e-5a64-4b8e-9c01-3d7e2f6a8b14", "payments"), az="us-east-1a", last_instance="i-0bb1b2c3d4e5f6b01", age=140),
    _ebs("ebs_orphan_pvc_2", "vol-0b8d4f0a2c6e30005", "pvc-91ab4c7d-2e10-47f3-8a55-6b9d0c1e3f72", "us-east-1", "staging", "gp3", 200, None,
         detached_days=33, tags=_k8s("pvc-91ab4c7d-2e10-47f3-8a55-6b9d0c1e3f72", "staging-jobs"), az="us-east-1b", last_instance="i-0bb1b2c3d4e5f6b02", age=100),
    _ebs("ebs_recent_pvc", "vol-0b8d4f0a2c6e30006", "pvc-c4d2e8f1-7b36-4a09-b2d4-1e5f8a9c0d63", "us-east-1", "prod", "gp3", 100, None,
         detached_days=3, tags=_k8s("pvc-c4d2e8f1-7b36-4a09-b2d4-1e5f8a9c0d63", "reports"), az="us-east-1a", last_instance="i-0bb1b2c3d4e5f6b03", attach_days=20, age=60),
    _ebs("ebs_gp2_checkout_root", "vol-0c1d2e3f4a5b60007", "prod-checkout-api-root", "us-east-1", "prod", "gp2", 200,
         _tf("prod", "compute.tf", "aws_instance", "api_worker", nested="root_block_device"), attached="ec2_overprov_checkout", device="/dev/xvda", service="checkout", root=True),
    _ebs("ebs_gp2_search_root", "vol-0c1d2e3f4a5b60008", "prod-search-api-root", "us-east-1", "prod", "gp2", 200,
         _tf("prod", "compute.tf", "aws_instance", "search_api", nested="root_block_device"), attached="ec2_overprov_search", device="/dev/xvda", service="search", root=True),
    _ebs("ebs_gp2_analytics_root", "vol-0c1d2e3f4a5b60009", "prod-analytics-worker-root", "us-east-1", "prod", "gp2", 200,
         _tf("prod", "workers.tf", "aws_instance", "worker", "analytics", nested="root_block_device"), attached="ec2_overprov_analytics", device="/dev/xvda", service="analytics", root=True),
    _ebs("ebs_gp2_ingest_root", "vol-0c1d2e3f4a5b60010", "prod-ingest-worker-root", "us-east-1", "prod", "gp2", 100,
         _tf("prod", "workers.tf", "aws_instance", "worker", "ingest", nested="root_block_device"), attached="ec2_healthy_ingest", device="/dev/xvda", service="ingest", root=True),
    _ebs("ebs_gp2_payroll_root", "vol-0c1d2e3f4a5b60011", "prod-payroll-batch-root", "ap-south-1", "prod", "gp2", 300,
         _tf("prod", "mumbai.tf", "aws_instance", "payroll_batch", provider="mumbai", nested="root_block_device"), attached="ec2_bursty_payroll", device="/dev/xvda", service="payroll", root=True),
    _ebs("ebs_gp2_dr_root", "vol-0c1d2e3f4a5b60012", "prod-dr-standby-mumbai-root", "ap-south-1", "prod", "gp2", 300,
         _tf("prod", "dr.tf", "aws_instance", "dr_standby", provider="mumbai", nested="root_block_device"), attached="ec2_dr_standby", device="/dev/xvda", service="checkout", root=True),
    _ebs("ebs_gp2_orders_data", "vol-0c1d2e3f4a5b60013", "orders-data", "us-east-1", "prod", "gp2", 4000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "this", module="orders_data"), attached="ec2_overprov_checkout", device="/dev/sdf", service="orders"),
    _ebs("ebs_gp2_search_index", "vol-0c1d2e3f4a5b60014", "search-index-data", "us-east-1", "prod", "gp2", 1000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "this", module="search_index_data"), attached="ec2_overprov_search", device="/dev/sdf", service="search"),
    _ebs("ebs_gp2_media_cache", "vol-0c1d2e3f4a5b60015", "media-cache-data", "us-east-1", "prod", "gp2", 750,
         _tf("prod", "storage.tf", "aws_ebs_volume", "this", module="media_cache_data"), attached="ec2_overprov_checkout", device="/dev/sdg", service="media"),
    _ebs("ebs_gp2_ingest_spool", "vol-0c1d2e3f4a5b60016", "ingest-spool", "us-east-1", "prod", "gp2", 2000,
         _tf("prod", "storage.tf", "aws_ebs_volume", "ingest_spool"), attached="ec2_healthy_ingest", device="/dev/sdf", service="ingest"),
    _eip("eip_unassoc_bastion", "eipalloc-0a1b2c3d4e5f60101", "legacy-bastion-ip", "us-east-1", "prod",
         _tf("prod", "network.tf", "aws_eip", "legacy_bastion"), unassoc_days=63, age=500),
    _eip("eip_unassoc_vpn", "eipalloc-0a1b2c3d4e5f60102", "old-vpn-ip", "us-east-1", "staging",
         _tf("staging", "network.tf", "aws_eip", "old_vpn"), unassoc_days=120, age=400),
    _eip("eip_clickops_1", "eipalloc-0a1b2c3d4e5f60103", "", "us-east-1", "unknown", None, unassoc_days=210, tags=[], age=210),
    _eip("eip_clickops_2", "eipalloc-0a1b2c3d4e5f60104", "temp-demo-ip", "ap-south-1", "unknown", None, unassoc_days=45, tags=[{"Key": "Name", "Value": "temp-demo-ip"}], age=45),
    _eip("eip_core_nat", "eipalloc-0a1b2c3d4e5f60105", "prod-core-nat-ip", "us-east-1", "prod",
         _tf("prod", "network.tf", "aws_eip", "core_nat"), nat="nat_active_prod", age=900),
    _eip("eip_legacy_batch_nat", "eipalloc-0a1b2c3d4e5f60106", "legacy-batch-nat-ip", "us-east-1", "staging",
         _tf("staging", "network.tf", "aws_eip", "legacy_batch_nat"), nat="nat_idle_legacy_batch", age=600),
    _eip("eip_ml_poc_nat", "eipalloc-0a1b2c3d4e5f60107", "ml-poc-nat-ip", "ap-south-1", "dev",
         _tf("dev", "network.tf", "aws_eip", "ml_poc_nat", in_state=False), nat="nat_idle_ml_poc", age=350),
    _snap("snap_stale_1", "snap-0d4e5f6a7b8c90201", "pre-migration-oracle-backup", "us-east-1", "unknown", 8000, 400, vol="vol-0f00000000000dead1"),
    _snap("snap_stale_2", "snap-0d4e5f6a7b8c90202", "legacy-es-cluster-final", "us-east-1", "unknown", 6000, 290, vol="vol-0f00000000000dead2"),
    _snap("snap_stale_3", "snap-0d4e5f6a7b8c90203", "mumbai-analytics-2025-02", "ap-south-1", "unknown", 2000, 220, vol="vol-0f00000000000dead3"),
    _snap("snap_ami_ref", "snap-0d4e5f6a7b8c90204", "golden-ami-base-2025", "us-east-1", "prod", 100, 500, ami=GOLDEN_AMI, vol="vol-0f00000000000dead4"),
]
BY_ID = {r["resource_id"]: r for r in ROSTER}
BY_KEY = {r["key"]: r for r in ROSTER}
assert len(ROSTER) == 42 and len(BY_ID) == 42

RAM_GIB = {"db.r5.8xlarge": 256, "db.r5.4xlarge": 128}


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------
def _digest(*parts: str) -> bytes:
    return hashlib.sha256("|".join(parts).encode()).digest()


def _seed(rid: str, metric: str = "") -> int:
    return int.from_bytes(_digest(rid, metric)[:8], "big")


def _unit(*parts: str) -> float:
    """Deterministic number in [-1, 1]."""
    return int.from_bytes(_digest(*parts)[:6], "big") / float(1 << 47) - 1.0


def _fake_ip(rid: str, prefix: str = "52") -> str:
    d = _digest("ip", rid)
    return f"{prefix}.{d[0] % 200 + 10}.{d[1] % 250 + 2}.{d[2] % 250 + 2}"


def _private_ip(rid: str, subnet_octet: int) -> str:
    d = _digest("pip", rid)
    return f"10.{subnet_octet}.{d[0] % 30}.{d[1] % 240 + 10}"


def floor_hour(now: datetime) -> datetime:
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)


def _tags(d: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": k, "Value": v} for k, v in d.items()]


_catalog_cache: Any = None


def catalog() -> Any:
    global _catalog_cache
    if _catalog_cache is None:
        from worker.pricing.catalog import PricingCatalog  # local import: keeps numpy/stdlib-only top level

        _catalog_cache = PricingCatalog.load_default()
    return _catalog_cache


def _gp2_iops(size: int) -> int:
    return int(min(16000, max(100, 3 * size)))


def monthly_cost(entry: dict[str, Any]) -> float:
    """Current monthly cost (USD) of one roster resource, from the bundled price snapshot."""
    c, region, kind = catalog(), entry["region"], entry["kind"]
    if kind == "ec2":
        return float(c.ec2(region, entry["itype"]).hourly_usd * 730.0)
    if kind == "rds":
        inst = c.rds_instance_monthly(region, entry["cls"], "postgres", multi_az=entry["multi_az"])
        return float(inst + c.rds_storage_monthly(region, entry["storage_type"], entry["size"], multi_az=entry["multi_az"]))
    if kind == "ebs":
        return float(c.ebs_monthly(region, entry["vtype"], entry["size"], entry["iops"], entry["throughput"]))
    if kind == "nat":
        return float(c.nat_monthly(region, 0.0 if entry["role"] != "active" else 14_000.0))
    if kind == "eip":
        return float(c.public_ipv4_monthly(region))
    return float(c.snapshot_monthly(region, entry["size"]))


def service_of(entry: dict[str, Any]) -> str:
    return {"ec2": "EC2-Instances", "rds": "RDS", "ebs": "EC2-Other", "snap": "EC2-Other", "nat": "VPC", "eip": "VPC"}[entry["kind"]]


def usage_type(entry: dict[str, Any]) -> str:
    k = entry["kind"]
    if k == "ec2":
        return f"BoxUsage:{entry['itype']}"
    if k == "rds":
        return f"InstanceUsage:{entry['cls']}" + (" (Multi-AZ)" if entry["multi_az"] else "")
    if k == "ebs":
        return f"EBS:VolumeUsage.{entry['vtype']}"
    if k == "nat":
        return "NatGateway-Hours"
    if k == "eip":
        return "PublicIPv4:IdleAddress" if entry.get("nat") is None else "PublicIPv4:InUseAddress"
    return "EBS:SnapshotUsage"


# gp2 -> gp3 target performance requirements (CONTRACTS section 3)
GP3_EXTRAS = {"vol-0c1d2e3f4a5b60013": (12000, 250), "vol-0c1d2e3f4a5b60014": (None, 250),
              "vol-0c1d2e3f4a5b60015": (None, 250), "vol-0c1d2e3f4a5b60016": (6000, 250)}


def detectable_waste() -> dict[str, float]:
    """Monthly USD saving per roster key that the detectors are expected to surface."""
    c, out = catalog(), {}
    for e in ROSTER:
        k, cur = e["key"], monthly_cost(e)
        if k.startswith("ec2_dead"):
            out[k] = cur
        elif k in ("ec2_overprov_checkout", "ec2_overprov_analytics"):
            out[k] = cur - c.ec2(e["region"], "m6i.large").hourly_usd * 730
        elif k == "ec2_overprov_search":
            out[k] = cur - c.ec2(e["region"], "m6i.xlarge").hourly_usd * 730
        elif k == "rds_idle_loadtest":
            out[k] = c.rds_instance_monthly(e["region"], e["cls"], multi_az=e["multi_az"])
        elif k.startswith("rds_overprov"):
            out[k] = cur - (c.rds_instance_monthly(e["region"], "db.r5.4xlarge", multi_az=True) + c.rds_storage_monthly(e["region"], e["storage_type"], e["size"], multi_az=True))
        elif k in ("nat_idle_legacy_batch", "nat_idle_ml_poc"):
            out[k] = cur + c.public_ipv4_monthly(e["region"])
        elif k.startswith("ebs_orphan") or k in ("eip_unassoc_bastion", "eip_unassoc_vpn", "eip_clickops_1", "eip_clickops_2"):
            out[k] = cur
        elif k.startswith("snap_stale"):
            out[k] = cur
        elif e["kind"] == "ebs" and e["vtype"] == "gp2":
            iops, thr = GP3_EXTRAS.get(e["resource_id"], (None, None))
            out[k] = cur - c.ebs_monthly(e["region"], "gp3", e["size"], iops, thr)
    return out


# --------------------------------------------------------------------------------------------
# Metric generation
# --------------------------------------------------------------------------------------------
def _fit(x: np.ndarray, p_lo: float, v_lo: float, p_hi: float, v_hi: float) -> np.ndarray:
    q_lo, q_hi = np.percentile(x, [p_lo, p_hi])
    a = (v_hi - v_lo) / max(q_hi - q_lo, 1e-9)
    return v_lo + a * (x - q_lo)


@dataclass
class _Clock:
    times: list[datetime]
    hod: np.ndarray
    dow: np.ndarray
    dom: np.ndarray

    @staticmethod
    def make(end: datetime) -> "_Clock":
        times = [end - timedelta(hours=POINTS - 1 - i) for i in range(POINTS)]
        return _Clock(times, np.array([t.hour for t in times]), np.array([t.weekday() for t in times]), np.array([t.day for t in times]))


def _shape(ck: _Clock, rng: np.random.Generator, noise: float = 0.12, weekend: float = 0.75, amp: float = 0.8) -> np.ndarray:
    diurnal = 0.5 + 0.5 * np.sin(2 * np.pi * (ck.hod - 8) / 24.0)
    weekly = np.where(ck.dow >= 5, weekend, 1.0)
    return (1.0 + amp * (diurnal - 0.5) * 2) * weekly * np.exp(rng.normal(0, noise, POINTS))


class MetricFactory:
    """Builds every hourly series of a resource on demand (cached by the owning world)."""

    def __init__(self, ck: _Clock) -> None:
        self.ck = ck

    def build(self, e: dict[str, Any]) -> dict[tuple[str, str], np.ndarray]:
        return {"ec2": self._ec2, "rds": self._rds, "nat": self._nat, "ebs": self._ebs}.get(e["kind"], lambda _e: {})(e)

    # ---- EC2
    def _ec2(self, e: dict[str, Any]) -> dict[tuple[str, str], np.ndarray]:
        ck, role, rid = self.ck, e["role"], e["resource_id"]
        rng = np.random.default_rng(_seed(rid, "cpu"))
        shape = _shape(ck, rng)
        mem: np.ndarray | None = None
        if role == "etl":
            cpu = np.where(np.arange(POINTS) < POINTS - 45 * 24, _fit(shape, 50, 45.0, 99.9, 62.0), rng.uniform(0.6, 1.4, POINTS))
        elif role == "checkout":
            cpu = _fit(shape, 50, 7.0, 99.9, 13.8)
            mem = _fit(_shape(ck, np.random.default_rng(_seed(rid, "mem")), 0.05, 0.9, 0.3), 50, 16.5, 99.9, 19.0)
        elif role == "search":
            cpu = _fit(shape, 50, 6.5, 99.9, 13.4)
        elif role == "analytics":
            cpu = _fit(shape, 50, 6.0, 99.9, 13.1)
            mem = _fit(_shape(ck, np.random.default_rng(_seed(rid, "mem")), 0.05, 0.9, 0.3), 50, 15.8, 99.9, 18.4)
        elif role == "ingest":
            cpu = _fit(shape, 50, 48.0, 99.9, 81.0)
            mem = _fit(_shape(ck, np.random.default_rng(_seed(rid, "mem")), 0.04, 0.9, 0.3), 50, 62.0, 99.9, 70.0)
        elif role == "payroll":
            spike = (ck.dom == 1) & (ck.hod >= 2) & (ck.hod < 11)
            cpu = np.where(spike, rng.uniform(84, 92, POINTS), rng.uniform(2.0, 4.0, POINTS))
            mem = np.where(spike, rng.uniform(66, 74, POINTS), rng.uniform(27, 31, POINTS))
        else:  # dr
            cpu = rng.uniform(0.5, 1.5, POINTS)
            mem = rng.uniform(8.0, 10.0, POINTS)
        cpu = np.clip(cpu, 0.1, 100.0)
        scale = {"etl": 4.0e9, "checkout": 2.5e9, "search": 2.0e9, "analytics": 6.0e8, "ingest": 5.0e9, "payroll": 3.0e8, "dr": 4.0e6}[role]
        nrng = np.random.default_rng(_seed(rid, "net"))
        net_in = cpu / 100.0 * scale * nrng.uniform(0.8, 1.2, POINTS)
        net_out = cpu / 100.0 * scale * 1.6 * nrng.uniform(0.8, 1.2, POINTS)
        out = {(EC2_NS, "CPUUtilization"): cpu, (EC2_NS, "NetworkIn"): net_in, (EC2_NS, "NetworkOut"): net_out}
        if mem is not None and e["cwagent_mem"]:
            out[(CWAGENT_NS, "mem_used_percent")] = np.clip(mem, 1.0, 100.0)
        return out

    # ---- RDS
    def _rds(self, e: dict[str, Any]) -> dict[tuple[str, str], np.ndarray]:
        ck, role, rid = self.ck, e["role"], e["resource_id"]
        rng = np.random.default_rng(_seed(rid, "rds"))
        shape = _shape(ck, rng, 0.1, 0.8, 0.7)
        ram = RAM_GIB[e["cls"]] * 1024.0**3
        n = np.arange(POINTS)
        if role == "primary":
            cpu, conns = _fit(shape, 50, 42.0, 99.9, 68.0), 300 + 500 * shape / shape.max()
            free = ram * rng.uniform(0.33, 0.37, POINTS)
            rd, wr = 3000 + 6000 * shape / shape.max(), 1500 + 2500 * shape / shape.max()
        elif role == "replica":
            cpu, conns = _fit(shape, 50, 5.5, 99.9, 11.0), 80 + 170 * shape / shape.max()
            free = ram * rng.uniform(0.705, 0.735, POINTS)
            rd, wr = 800 + 1700 * shape / shape.max(), 40 + 160 * rng.random(POINTS)
        else:  # loadtest
            live = n < POINTS - 34 * 24
            cpu = np.where(live, rng.uniform(5, 25, POINTS), rng.uniform(0.5, 1.5, POINTS))
            conns = np.where(live, np.round(rng.uniform(20, 200, POINTS)), 0.0)
            free = ram * rng.uniform(0.79, 0.81, POINTS)
            rd = np.where(live, rng.uniform(200, 2000, POINTS), rng.uniform(0.5, 3.0, POINTS))
            wr = np.where(live, rng.uniform(100, 900, POINTS), rng.uniform(0.2, 1.5, POINTS))
        return {(RDS_NS, "CPUUtilization"): np.clip(cpu, 0.1, 100.0), (RDS_NS, "DatabaseConnections"): np.round(conns),
                (RDS_NS, "FreeableMemory"): free, (RDS_NS, "ReadIOPS"): rd, (RDS_NS, "WriteIOPS"): wr}

    # ---- NAT
    def _nat(self, e: dict[str, Any]) -> dict[tuple[str, str], np.ndarray]:
        ck, role = self.ck, e["role"]
        rng = np.random.default_rng(_seed(e["resource_id"], "nat"))
        shape = _shape(ck, rng, 0.15, 0.7, 0.7)
        if role == "active":
            out_b, in_b, conn = 20e9 * shape / shape.max(), 30e9 * shape / shape.max(), 2000 + 7000 * shape / shape.max()
        else:
            live = np.arange(POINTS) < POINTS - (75 * 24 if role == "idle75" else 90 * 24)
            out_b = np.where(live, rng.uniform(1e6, 5e7, POINTS), 0.0)
            in_b = np.where(live, rng.uniform(1e6, 8e7, POINTS), 0.0)
            conn = np.where(live, np.round(rng.uniform(1, 20, POINTS)), 0.0)
        return {(NAT_NS, "BytesOutToDestination"): np.round(out_b), (NAT_NS, "BytesInFromSource"): np.round(in_b),
                (NAT_NS, "ActiveConnectionCount"): np.round(conn)}

    # ---- EBS
    def _ebs(self, e: dict[str, Any]) -> dict[tuple[str, str], np.ndarray]:
        ck, rid = self.ck, e["resource_id"]
        rng = np.random.default_rng(_seed(rid, "ebs"))
        shape = _shape(ck, rng, 0.2, 0.8, 0.6)
        big = e["size"] >= 1000
        rd = (3.0e5 if big else 6.0e4) * shape
        wr = (1.5e5 if big else 4.0e4) * shape
        if e["detached_days"] is not None:
            live = np.arange(POINTS) < POINTS - e["detached_days"] * 24
            rd, wr = np.where(live, rd, 0.0), np.where(live, wr, 0.0)
        return {(EBS_NS, "VolumeReadOps"): np.round(rd), (EBS_NS, "VolumeWriteOps"): np.round(wr)}


def _aggregate(times: list[datetime], values: np.ndarray, metric: str, start: datetime, end: datetime, period: int) -> list[tuple[datetime, float]]:
    out: list[tuple[datetime, float]] = []
    if period <= 3600:
        return [(t, float(v)) for t, v in zip(times, values) if start <= t <= end]
    buckets: dict[int, list[float]] = {}
    for t, v in zip(times, values):
        if start <= t <= end:
            buckets.setdefault(int(t.timestamp()) // period * period, []).append(float(v))
    use_sum = metric in _SUM_METRICS
    for b in sorted(buckets):
        vals = buckets[b]
        out.append((datetime.fromtimestamp(b, tz=timezone.utc), float(sum(vals)) if use_sum else float(sum(vals) / len(vals))))
    return out


# --------------------------------------------------------------------------------------------
# World
# --------------------------------------------------------------------------------------------
@dataclass
class DemoWorld:
    now: datetime
    volumes: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    instances: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    rds: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    nats: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    addresses: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    snapshots: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    _clock: _Clock | None = None
    _metrics: dict[str, dict[tuple[str, str], np.ndarray]] = field(default_factory=dict)
    _factory: MetricFactory | None = None

    # ---- telemetry
    @property
    def clock(self) -> _Clock:
        if self._clock is None:
            self._clock = _Clock.make(floor_hour(self.now))
            self._factory = MetricFactory(self._clock)
        return self._clock

    def series(self, resource_id: str, namespace: str, metric_name: str, start: datetime, end: datetime,
               period: int = 3600, dimensions: list[dict[str, str]] | None = None) -> list[tuple[datetime, float]]:
        rid = resource_id if resource_id in BY_ID else next((d["Value"] for d in (dimensions or []) if d.get("Value") in BY_ID), "")
        if rid not in BY_ID:
            return []
        ck = self.clock
        if rid not in self._metrics:
            assert self._factory is not None
            self._metrics[rid] = self._factory.build(BY_ID[rid])
        arr = self._metrics[rid].get((namespace, metric_name))
        if arr is None:
            return []
        utc = timezone.utc
        s = start if start.tzinfo else start.replace(tzinfo=utc)
        en = end if end.tzinfo else end.replace(tzinfo=utc)
        return _aggregate(ck.times, arr, metric_name, s, en, max(int(period), 3600))

    # ---- CloudTrail
    def cloudtrail(self, resource_id: str, lookback_days: int = 90) -> list[dict[str, Any]]:
        e = BY_ID.get(resource_id)
        if e is None:
            return []
        now = floor_hour(self.now)
        raw: list[tuple[datetime, str, str, dict[str, Any], list[tuple[str, str]]]] = []

        def ev(days: float, name: str, user: str, params: dict[str, Any], res: list[tuple[str, str]]) -> None:
            raw.append((now - timedelta(days=days, hours=3), name, user, params, res))

        vol, inst, ec2t, region = "AWS::EC2::Volume", "AWS::EC2::Instance", "AWS::EC2::Instance", e["region"]
        if e["kind"] == "ebs":
            if e["detached_days"] is not None:
                last = e.get("last_instance", "")
                user = "eks-ebs-csi-driver" if e.get("extra_tags") else "priya.sharma@acme.io"
                ev(e["age_days"], "CreateVolume", "eks-ebs-csi-driver" if e.get("extra_tags") else "terraform-ci",
                   {"size": e["size"], "volumeType": e["vtype"]}, [(vol, resource_id)])
                ev(e["age_days"] - 0.01, "AttachVolume", user, {"volumeId": resource_id, "instanceId": last, "device": e["device"]},
                   [(vol, resource_id), (inst, last)])
                if e.get("attach_days"):
                    raw.pop()
                    ev(e["attach_days"], "AttachVolume", user, {"volumeId": resource_id, "instanceId": last, "device": e["device"]},
                       [(vol, resource_id), (inst, last)])
                ev(e["detached_days"], "DetachVolume", user, {"volumeId": resource_id, "instanceId": last}, [(vol, resource_id), (inst, last)])
            elif e.get("attached"):
                host = BY_KEY[e["attached"]]["resource_id"]
                ev(e["age_days"], "CreateVolume", "terraform-ci", {"size": e["size"], "volumeType": e["vtype"]}, [(vol, resource_id)])
                ev(e["age_days"] - 0.01, "AttachVolume", "terraform-ci", {"volumeId": resource_id, "instanceId": host, "device": e["device"]},
                   [(vol, resource_id), (inst, host)])
        elif e["kind"] == "ec2":
            if e["role"] == "etl":
                tg = TG_ARN % (ACCOUNT_ID, "staging-etl-api-tg", "5c3a9e1b7d2f4a60")
                ev(45, "DeregisterTargets", "priya.sharma@acme.io", {"targetGroupArn": tg, "targets": [{"id": resource_id, "port": 8080}]},
                   [("AWS::ElasticLoadBalancingV2::TargetGroup", tg), (ec2t, resource_id)])
            ev(e["age_days"], "RunInstances", "terraform-ci", {"instanceType": e["itype"], "imageId": GOLDEN_AMI}, [(ec2t, resource_id)])
            if e["role"] == "search":
                ev(38, "ModifyInstanceAttribute", "priya.sharma@acme.io", {"instanceId": resource_id, "instanceType": {"value": "m5.2xlarge"}}, [(ec2t, resource_id)])
            if e["role"] == "analytics":
                ev(61, "ModifyInstanceAttribute", "terraform-ci", {"instanceId": resource_id, "instanceType": {"value": "m5.2xlarge"}}, [(ec2t, resource_id)])
            if e["role"] == "ingest":
                ev(83, "ModifyInstanceAttribute", "terraform-ci", {"instanceId": resource_id, "ebsOptimized": {"value": True}}, [(ec2t, resource_id)])
        elif e["kind"] == "eip":
            ev(max(e["age_days"], (e["unassoc_days"] or 0) + 5), "AllocateAddress", "terraform-ci" if e["tf"] else "priya.sharma@acme.io", {"domain": "vpc"}, [("AWS::EC2::EIP", resource_id)])
            if e["unassoc_days"]:
                ev(e["unassoc_days"], "DisassociateAddress", "terraform-ci" if e["tf"] else "priya.sharma@acme.io",
                   {"associationId": "eipassoc-" + resource_id[-12:]}, [("AWS::EC2::EIP", resource_id)])
        cutoff = now - timedelta(days=lookback_days)
        items = []
        for t, name, user, params, res in sorted(raw, key=lambda r: r[0], reverse=True):
            if t < cutoff or t > now:
                continue
            eid = str(int.from_bytes(_digest("ct", resource_id, name, t.isoformat())[:16], "big"))
            eid = f"{eid[:8]}-{eid[8:12]}-{eid[12:16]}-{eid[16:20]}-{eid[20:32]:0<12}"
            detail = {"eventVersion": "1.09", "eventTime": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "eventSource": "ec2.amazonaws.com",
                      "eventName": name, "awsRegion": region, "userIdentity": {"type": "IAMUser", "userName": user, "accountId": ACCOUNT_ID},
                      "requestParameters": params, "eventID": eid}
            items.append({"EventId": eid, "EventName": name, "EventTime": t, "Username": user,
                          "Resources": [{"ResourceType": rt, "ResourceName": rn} for rt, rn in res if rn],
                          "CloudTrailEvent": json.dumps(detail, sort_keys=True)})
        return items

    # ---- Network
    def network(self, resource_id: str, region: str) -> dict[str, Any]:
        from worker.domain import NetworkDependencies

        e = BY_ID.get(resource_id)
        hourly = monthly_cost(e) / 730.0 if e else 0.0
        d: dict[str, Any] = {"resource_id": resource_id, "region": region, "hourly_usd": round(hourly, 6)}
        if e is None:
            return NetworkDependencies(**d).model_dump(mode="json")
        sgd = lambda key, frm=(), by=(): {"group_id": SG[key][0], "group_name": SG[key][1],  # noqa: E731
                                          "inbound_from_groups": [SG[x][0] for x in frm], "referenced_by_groups": [SG[x][0] for x in by]}
        tg = lambda name, health, req, lb, port=8080: {"arn": TG_ARN % (ACCOUNT_ID, name, _digest(name).hex()[:16]), "name": name,  # noqa: E731
                                                       "load_balancer_names": [lb], "health_check_enabled": True, "target_health": health,
                                                       "request_count_30d": req, "protocol": "HTTP", "port": port}
        if e["kind"] == "ec2":
            role = e["role"]
            d["kind"] = "ec2"
            d["network_interfaces"] = [{"eni_id": "eni-" + _digest("eni", resource_id).hex()[:17], "private_ip": self._instance_ip(e),
                                        "public_ip": _fake_ip(resource_id, "43") if role == "dr" else None, "attachment_instance_id": resource_id, "status": "in-use"}]
            if role in ("checkout", "search", "ingest"):
                d["target_groups"] = [tg({"checkout": "prod-checkout-tg", "search": "prod-search-tg", "ingest": "prod-ingest-tg"}[role], "healthy",
                                         {"checkout": 41_800_000, "search": 63_250_000, "ingest": 118_400_000}[role], "prod-public-alb")]
            if role in ("checkout", "search", "ingest", "analytics"):
                d["security_groups"] = [sgd("app", frm=("alb",), by=("orders_db",))]
            if role == "etl":
                d["target_groups"] = [tg("staging-etl-api-tg", "unused", 0, "staging-internal-alb")]
                d["security_groups"] = [sgd("stg_etl")]
            if role == "payroll":
                d["security_groups"] = [sgd("mumbai_batch")]
            if role == "dr":
                ip = _fake_ip(resource_id, "43")
                d["route53_records"] = [{"zone_id": "Z0ACMEINPUBLIC01", "zone_name": "acme.in", "name": "checkout.acme.in", "type": "A",
                                         "values": [ip], "set_identifier": "mumbai-secondary", "failover": "SECONDARY"}]
                d["cloudwatch_alarms"] = [{"alarm_name": "prod-dr-standby-mumbai-status-check", "metric_name": "StatusCheckFailed", "state": "OK", "actions_enabled": True}]
                d["security_groups"] = [sgd("mumbai_app")]
        elif e["kind"] == "rds":
            d["kind"], d["engine"] = "rds", "postgres"
            role = e["role"]
            d["security_groups"] = [sgd("orders_db", frm=("app",))] if role != "loadtest" else [sgd("stg_db")]
            if role == "replica":
                d["route53_records"] = [{"zone_id": "Z0ACMEINTERNAL01", "zone_name": "acme.internal", "name": "orders-ro.acme.internal", "type": "CNAME",
                                         "values": [self._rds_endpoint(e)], "set_identifier": "replica-1" if resource_id.endswith("1") else "replica-2"}]
            elif role == "primary":
                d["route53_records"] = [{"zone_id": "Z0ACMEINTERNAL01", "zone_name": "acme.internal", "name": "orders-db.acme.internal", "type": "CNAME",
                                         "values": [self._rds_endpoint(e)]}]
            else:
                d["route53_records"] = [{"zone_id": "Z0STAGING1234567", "zone_name": "staging.acme.internal", "name": "loadtest-pg.staging.acme.internal",
                                         "type": "CNAME", "values": [self._rds_endpoint(e)]}]
        elif e["kind"] == "nat":
            rt = "rtb-" + _digest("rt", resource_id).hex()[:17]
            d["route_tables"] = [{"route_table_id": rt, "vpc_id": e["vpc"], "routes": [{"destination": "0.0.0.0/0", "target": resource_id, "state": "active"}],
                                  "associated_subnets": [SUBNET["legacy-priv"]] if e["role"] == "idle75" else [SUBNET["us-east-1a"], SUBNET["us-east-1b"], SUBNET["us-east-1c"]] if e["role"] == "active" else []}]
            if e["role"] == "active":
                d["network_interfaces"] = [{"eni_id": "eni-" + _digest("natenis", resource_id).hex()[:17], "private_ip": "10.20.97.14", "public_ip": _fake_ip(resource_id), "status": "in-use"}]
            d["vpc_flow_bytes_30d"] = 0 if e["role"] != "active" else 12_400_000_000_000
        return NetworkDependencies(**d).model_dump(mode="json")

    # ---- Resource factories
    def _instance_ip(self, e: dict[str, Any]) -> str:
        octet = 40 if e["region"] == "ap-south-1" else 60 if e["env"] == "staging" else 20
        return _private_ip(e["resource_id"], octet)

    @staticmethod
    def _rds_endpoint(e: dict[str, Any]) -> str:
        return f"{e['resource_id']}.c9akciq32.{e['region']}.rds.amazonaws.com"

    def _created(self, e: dict[str, Any]) -> datetime:
        return floor_hour(self.now) - timedelta(days=e["age_days"])

    def _std_tags(self, e: dict[str, Any], name: str) -> dict[str, str]:
        t = {"Name": name, "Environment": e["env"]}
        if e.get("service"):
            t["Service"] = e["service"]
        if e["tf"] is not None:
            t["ManagedBy"] = "terraform"
        return t


def _dev_tf_skip(e: dict[str, Any]) -> bool:
    return e["tf"] is None


def build_world(now: datetime | None = None) -> DemoWorld:
    """Build the full demo world for ``now`` (default: current UTC time)."""
    now = floor_hour(now or datetime.now(timezone.utc))
    w = DemoWorld(now=now)
    for r in REGIONS:
        for attr in ("volumes", "instances", "rds", "nats", "addresses", "snapshots"):
            getattr(w, attr)[r] = []
    attach: dict[str, list[dict[str, Any]]] = {}
    for e in ROSTER:
        if e["kind"] == "ebs" and e.get("attached"):
            attach.setdefault(e["attached"], []).append(e)
    for e in ROSTER:
        region, rid, created = e["region"], e["resource_id"], w._created(e)
        k = e["kind"]
        if k == "ec2":
            mappings = []
            for v in sorted(attach.get(e["key"], []), key=lambda x: x["device"]):
                mappings.append({"DeviceName": v["device"], "Ebs": {"VolumeId": v["resource_id"], "Status": "attached", "AttachTime": created,
                                                                     "DeleteOnTermination": bool(v.get("root"))}})
            if not mappings:
                mappings = [{"DeviceName": "/dev/xvda", "Ebs": {"VolumeId": "vol-0e" + _digest("root", rid).hex()[:15], "Status": "attached",
                                                                 "AttachTime": created, "DeleteOnTermination": True}}]
            sgid, sgname = SG[e["sg"]]
            inst = {"InstanceId": rid, "ImageId": MUMBAI_AMI if region == "ap-south-1" else GOLDEN_AMI, "InstanceType": e["itype"],
                    "Architecture": "x86_64", "State": {"Code": 16, "Name": "running"}, "LaunchTime": created,
                    "Placement": {"AvailabilityZone": e["az"], "Tenancy": "default"}, "SubnetId": e["subnet"], "VpcId": e["vpc"],
                    "SecurityGroups": [{"GroupId": sgid, "GroupName": sgname}], "BlockDeviceMappings": mappings,
                    "PrivateIpAddress": w._instance_ip(e), "Monitoring": {"State": "enabled"}, "EbsOptimized": True,
                    "PlatformDetails": "Linux/UNIX", "RootDeviceName": "/dev/xvda", "RootDeviceType": "ebs",
                    "Tags": _tags({**w._std_tags(e, e["name"]), **e["extra_tags"]})}
            if e["role"] == "dr":
                inst["PublicIpAddress"] = _fake_ip(rid, "43")
            w.instances[region].append(inst)
        elif k == "rds":
            ep = w._rds_endpoint(e)
            item = {"DBInstanceIdentifier": rid, "DBInstanceClass": e["cls"], "Engine": "postgres", "EngineVersion": "16.4",
                    "MultiAZ": e["multi_az"], "StorageType": e["storage_type"], "AllocatedStorage": e["size"], "StorageEncrypted": True,
                    "Endpoint": {"Address": ep, "Port": 5432, "HostedZoneId": "Z2R2ITUGPM61AM"}, "DBInstanceStatus": "available",
                    "DBInstanceArn": f"arn:aws:rds:{region}:{ACCOUNT_ID}:db:{rid}", "InstanceCreateTime": created,
                    "AvailabilityZone": "us-east-1a", "PubliclyAccessible": False, "DbiResourceId": "db-" + _digest(rid).hex()[:26].upper(),
                    "TagList": _tags({"Environment": e["env"], "Service": "orders", "ManagedBy": "terraform"})}
            if e["role"] == "replica":
                item["ReadReplicaSourceDBInstanceIdentifier"] = e["source"]
            if e["role"] == "primary":
                item["ReadReplicaDBInstanceIdentifiers"] = ["acme-prod-orders-replica-1", "acme-prod-orders-replica-2"]
            w.rds[region].append(item)
        elif k == "nat":
            allocation = next(x["resource_id"] for x in ROSTER if x.get("nat") == e["key"])
            w.nats[region].append({"NatGatewayId": rid, "State": "available", "SubnetId": e["subnet"], "VpcId": e["vpc"], "CreateTime": created,
                                   "ConnectivityType": "public", "NatGatewayAddresses": [{"AllocationId": allocation, "PublicIp": _fake_ip(allocation),
                                                                                         "PrivateIp": "10.%d.0.%d" % (20 + int(rid[-1]), 10 + int(rid[-1])),
                                                                                         "NetworkInterfaceId": "eni-" + _digest("nateni", rid).hex()[:17]}],
                                   "Tags": _tags(w._std_tags(e, e["name"]))})
        elif k == "ebs":
            iops = e["iops"] or (_gp2_iops(e["size"]) if e["vtype"] == "gp2" else 3000)
            tags = {**w._std_tags(e, e["name"]), **(e["extra_tags"] or {})} if not e["extra_tags"] else {"Name": e["name"], **e["extra_tags"]}
            if e["extra_tags"]:
                tags["Environment"] = e["env"]
            vol: dict[str, Any] = {"VolumeId": rid, "Size": e["size"], "VolumeType": e["vtype"], "Iops": iops, "State": "available",
                                   "AvailabilityZone": e.get("az") or BY_KEY[e["attached"]]["az"], "CreateTime": created, "Encrypted": True,
                                   "SnapshotId": "", "Attachments": [], "MultiAttachEnabled": False, "Tags": _tags(tags)}
            if e["vtype"] == "gp3":
                vol["Throughput"] = e["throughput"] or 125
            if e.get("attached"):
                host = BY_KEY[e["attached"]]
                vol["State"] = "in-use"
                vol["Attachments"] = [{"VolumeId": rid, "InstanceId": host["resource_id"], "Device": e["device"], "State": "attached",
                                       "AttachTime": w._created(host), "DeleteOnTermination": bool(e.get("root"))}]
            w.volumes[region].append(vol)
        elif k == "eip":
            ip = _fake_ip(rid)
            tags = e["extra_tags"] if e["extra_tags"] is not None else _tags(w._std_tags(e, e["name"]))
            if e["tf"] is None and e["extra_tags"] is None:
                tags = [{"Key": "Name", "Value": e["name"]}]
            addr = {"AllocationId": rid, "PublicIp": ip, "Domain": "vpc", "PublicIpv4Pool": "amazon", "NetworkBorderGroup": region, "Tags": tags}
            if e["nat"]:
                n = BY_KEY[e["nat"]]
                addr.update({"AssociationId": "eipassoc-" + rid[-12:], "NetworkInterfaceId": "eni-" + _digest("nateni", n["resource_id"]).hex()[:17],
                             "NetworkInterfaceOwnerId": ACCOUNT_ID, "PrivateIpAddress": "10.%d.0.%d" % (20 + int(n["resource_id"][-1]), 10 + int(n["resource_id"][-1]))})
            w.addresses[region].append(addr)
        else:
            tg = {"Name": e["name"], "Environment": e["env"]} if e["env"] != "unknown" else {"Name": e["name"]}
            w.snapshots[region].append({"SnapshotId": rid, "VolumeId": e["parent"], "VolumeSize": e["size"], "StartTime": created, "State": "completed",
                                        "Progress": "100%", "OwnerId": ACCOUNT_ID, "Encrypted": True, "StorageTier": "standard",
                                        "Description": f"{e['name']} ({e['size']} GiB)", "Tags": _tags(tg),
                                        "SnipOpsReferencedByImages": [e["ami"]] if e["ami"] else [], "SnipOpsParentVolumeExists": False})
    return w


# --------------------------------------------------------------------------------------------
# Costs
# --------------------------------------------------------------------------------------------
_REMAINDER_WEIGHTS = {"EC2-Instances": 0.32, "S3": 0.12, "EKS": 0.15, "CloudFront": 0.10, "DataTransfer": 0.12,
                      "ElastiCache": 0.08, "CloudWatch": 0.06, "EC2-Other": 0.03, "Support": 0.02}
_remainder_cache: dict[str, float] = {}


def _tracked_totals() -> dict[str, float]:
    t: dict[str, float] = {}
    for e in ROSTER:
        t[service_of(e)] = t.get(service_of(e), 0.0) + monthly_cost(e)
    return t


def untracked_monthly() -> dict[str, float]:
    """Monthly spend per service that is not part of the 42-resource roster (fills the account to ~$58k)."""
    if not _remainder_cache:
        rem = TARGET_MONTHLY_SPEND - sum(_tracked_totals().values())
        _remainder_cache.update({s: rem * w for s, w in _REMAINDER_WEIGHTS.items()})
    return dict(_remainder_cache)


def _noise(key: str, day: date, pct: float = 0.015) -> float:
    return 1.0 + pct * _unit("cost", key, day.isoformat())


def _day_range(start: datetime, end: datetime) -> list[date]:
    s, en = start.date(), end.date()
    if en <= s:
        return [s]
    return [s + timedelta(days=i) for i in range((en - s).days)]


def _applied_factor(rid: str, day: date, applied: dict[str, dict[str, Any]] | None) -> float:
    """Multiplier on the resource's cost for ``day`` given merged changes (1.0 when none applies)."""
    ch = (applied or {}).get(rid)
    if not ch:
        return 1.0
    merged = ch["merged_at"]
    md = merged.date() if isinstance(merged, datetime) else merged
    if day <= md:
        return 1.0
    cur = monthly_cost(BY_ID[rid])
    return max(0.0, float(ch["projected_monthly_usd"])) / cur if cur > 0 else 1.0


def cost_rows(resource_id: str, start: datetime, end: datetime, applied_changes: dict[str, dict[str, Any]] | None = None,
              now: datetime | None = None) -> list[dict[str, Any]]:
    """Daily Cost-Explorer-style rows (``end`` exclusive). ``"*"`` = account totals grouped by service."""
    today = (now or datetime.now(timezone.utc)).date()
    rows: list[dict[str, Any]] = []
    days = _day_range(start, end)
    if resource_id == "*":
        tracked = _tracked_totals()
        extra = untracked_monthly()
        for d in days:
            wk = 0.97 if d.weekday() >= 5 else 1.0125
            for svc in sorted(set(tracked) | set(extra)):
                amount = (extra.get(svc, 0.0) * wk) * _noise(svc, d, 0.02)
                for e in ROSTER:
                    if service_of(e) == svc:
                        amount += monthly_cost(e) * _applied_factor(e["resource_id"], d, applied_changes) * _noise(e["resource_id"], d)
                rows.append({"date": d.isoformat(), "amount_usd": round(amount / DAYS_PER_MONTH, 4), "service": svc, "usage_type": "Total",
                             "resource_id": "*", "estimated": d > today})
        return rows
    e = BY_ID.get(resource_id)
    if e is None:
        return rows
    for d in days:
        if e["kind"] == "rds":
            c = catalog()
            inst = c.rds_instance_monthly(e["region"], e["cls"], "postgres", multi_az=e["multi_az"])
            stor = c.rds_storage_monthly(e["region"], e["storage_type"], e["size"], multi_az=e["multi_az"])
            parts = [(usage_type(e), inst), (f"RDS:{e['storage_type'].upper()}-Storage", stor)]
        else:
            parts = [(usage_type(e), monthly_cost(e))]
        pf = _applied_factor(resource_id, d, applied_changes)
        for ut, m in parts:
            rows.append({"date": d.isoformat(), "amount_usd": round(m * pf * _noise(resource_id + ut, d) / DAYS_PER_MONTH, 4), "service": service_of(e),
                         "usage_type": ut, "resource_id": resource_id, "estimated": d > today})
    return rows


# --------------------------------------------------------------------------------------------
# Terraform state
# --------------------------------------------------------------------------------------------
def _state_attrs(e: dict[str, Any], tf: dict[str, Any]) -> dict[str, Any]:
    rid, region, kind = e["resource_id"], e["region"], e["kind"]
    tags = {"Name": e["name"], "Environment": e["env"], "ManagedBy": "terraform"}
    if e.get("service"):
        tags["Service"] = e["service"]
    tags.update(e.get("extra_tags") or {}) if kind == "ec2" else None
    tags_all = {**tags, "Repository": REPO_FULL_NAME, "CostCenter": "platform"}
    if kind == "ec2":
        root = BY_KEY.get(next((x["key"] for x in ROSTER if x.get("attached") == e["key"] and x.get("root")), ""), None)
        rbd = [{"volume_id": root["resource_id"] if root else "vol-0e" + _digest("root", rid).hex()[:15], "volume_type": root["vtype"] if root else "gp3",
                "volume_size": root["size"] if root else 100, "encrypted": True, "delete_on_termination": True, "iops": _gp2_iops(root["size"]) if root else 3000,
                "throughput": 0, "device_name": "/dev/xvda", "tags": {"Name": root["name"]} if root else {}}]
        return {"id": rid, "arn": f"arn:aws:ec2:{region}:{ACCOUNT_ID}:instance/{rid}", "ami": MUMBAI_AMI if region == "ap-south-1" else GOLDEN_AMI,
                "instance_type": e["itype"], "availability_zone": e["az"], "subnet_id": e["subnet"], "vpc_security_group_ids": [SG[e["sg"]][0]],
                "private_ip": _private_ip(rid, 40 if region == "ap-south-1" else 60 if e["env"] == "staging" else 20),
                "public_ip": _fake_ip(rid, "43") if e["role"] == "dr" else "", "ebs_optimized": True, "monitoring": True, "instance_state": "running",
                "root_block_device": rbd, "tags": tags, "tags_all": tags_all}
    if kind == "rds":
        attrs = {"id": rid, "identifier": rid, "arn": f"arn:aws:rds:{region}:{ACCOUNT_ID}:db:{rid}", "engine": "postgres", "engine_version": "16.4",
                 "instance_class": e["cls"], "multi_az": e["multi_az"], "storage_type": e["storage_type"], "allocated_storage": e["size"],
                 "storage_encrypted": True, "address": DemoWorld._rds_endpoint(e), "port": 5432, "status": "available", "tags": {k: v for k, v in tags.items() if k != "Name"},
                 "tags_all": tags_all}
        if e["role"] == "replica":
            attrs["replicate_source_db"] = e["source"]
        if e["role"] == "loadtest":
            attrs["username"] = "loadtest_admin"
            attrs["password"] = "FAKE-hunter2-loadtest-not-a-real-secret"  # deliberately fake sensitive value
        return attrs
    if kind == "nat":
        return {"id": rid, "arn": "", "subnet_id": e["subnet"], "allocation_id": next(x["resource_id"] for x in ROSTER if x.get("nat") == e["key"]),
                "connectivity_type": "public", "tags": tags, "tags_all": tags_all}
    if kind == "eip":
        return {"id": rid, "allocation_id": rid, "domain": "vpc", "public_ip": _fake_ip(rid), "tags": tags, "tags_all": tags_all}
    return {"id": rid, "arn": f"arn:aws:ec2:{region}:{ACCOUNT_ID}:volume/{rid}", "availability_zone": e.get("az") or BY_KEY[e["attached"]]["az"],
            "type": e["vtype"], "size": e["size"], "iops": e["iops"] or (_gp2_iops(e["size"]) if e["vtype"] == "gp2" else 3000),
            "throughput": e["throughput"] or 0, "encrypted": True, "tags": tags, "tags_all": tags_all}


def build_tfstate() -> dict[str, dict[str, Any]]:
    """Terraform state (format v4) for ``prod`` and ``staging``. There is deliberately no ``dev`` state."""
    out: dict[str, dict[str, Any]] = {}
    for env in ("prod", "staging"):
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for e in ROSTER:
            tf = e["tf"]
            if tf is None or tf["env"] != env or not tf["in_state"] or tf["nested"]:
                continue
            gk = (tf["module"], tf["type"], tf["name"], tf["provider"])
            prov = 'provider["registry.terraform.io/hashicorp/aws"]' + (".mumbai" if tf["provider"] == "mumbai" else "")
            res = groups.setdefault(gk, {"mode": "managed", "type": tf["type"], "name": tf["name"], "provider": prov, "instances": []})
            if tf["module"]:
                res["module"] = f"module.{tf['module']}"
            inst: dict[str, Any] = {"schema_version": 1 if tf["type"] != "aws_eip" else 0, "attributes": _state_attrs(e, tf), "sensitive_attributes": [],
                                    "dependencies": []}
            if tf["index"] is not None:
                inst = {"index_key": tf["index"], **inst}
            res["instances"].append(inst)
        extra = _extra_state(env)
        resources = sorted([*groups.values(), *extra], key=lambda r: (r.get("module", ""), r["type"], r["name"]))
        outputs: dict[str, Any] = {}
        if env == "prod":
            outputs = {"legacy_bastion_ip": {"value": _fake_ip(BY_KEY["eip_unassoc_bastion"]["resource_id"]), "type": "string"},
                       "core_nat_public_ip": {"value": _fake_ip(BY_KEY["eip_core_nat"]["resource_id"]), "type": "string"},
                       "orders_primary_endpoint": {"value": DemoWorld._rds_endpoint(BY_KEY["rds_healthy_primary"]), "type": "string"}}
        out[env] = {"version": 4, "terraform_version": "1.10.5", "serial": 214 if env == "prod" else 97,
                    "lineage": "c1a7e0de-5b2f-4f0a-9a31-" + _digest("lineage", env).hex()[:12], "outputs": outputs, "resources": resources, "check_results": None}
    return out


def _extra_state(env: str) -> list[dict[str, Any]]:
    aws = 'provider["registry.terraform.io/hashicorp/aws"]'
    if env == "prod":
        return [{"mode": "managed", "type": "aws_vpc", "name": "core", "provider": aws,
                 "instances": [{"schema_version": 1, "attributes": {"id": VPC["prod"], "cidr_block": "10.20.0.0/16", "tags": {"Name": "prod-core-vpc"}}, "sensitive_attributes": [], "dependencies": []}]},
                {"mode": "managed", "type": "aws_security_group", "name": "app", "provider": aws,
                 "instances": [{"schema_version": 1, "attributes": {"id": SG["app"][0], "name": SG["app"][1], "vpc_id": VPC["prod"], "tags": {"Name": SG["app"][1]}},
                                "sensitive_attributes": [], "dependencies": ["aws_vpc.core"]}]}]
    return [{"mode": "managed", "type": "aws_route", "name": "legacy_batch_private_nat", "provider": aws,
             "instances": [{"schema_version": 0, "attributes": {"id": "r-rtb0a1b2c3d4e5f601" + "1080289494", "destination_cidr_block": "0.0.0.0/0",
                                                                "nat_gateway_id": BY_KEY["nat_idle_legacy_batch"]["resource_id"], "route_table_id": "rtb-0a1b2c3d4e5f60601"},
                            "sensitive_attributes": [], "dependencies": ["aws_nat_gateway.legacy_batch", "aws_route_table.legacy_batch_private"]}]}]


def write_tfstate(root: Path | None = None) -> list[Path]:
    root = root or HERE / "tfstate-bucket"
    paths = []
    for env, doc in build_tfstate().items():
        p = root / "envs" / env / "terraform.tfstate"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, indent=2, sort_keys=False) + "\n", encoding="utf-8", newline="\n")
        paths.append(p)
    return paths


# --------------------------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------------------------
def summary(now: datetime | None = None) -> dict[str, Any]:
    waste = detectable_waste()
    tracked = sum(monthly_cost(e) for e in ROSTER)
    return {"resources": len(ROSTER), "tracked_monthly_usd": round(tracked, 2), "untracked_monthly_usd": round(sum(untracked_monthly().values()), 2),
            "account_monthly_usd": round(tracked + sum(untracked_monthly().values()), 2), "detectable_waste_monthly_usd": round(sum(waste.values()), 2),
            "waste_target_usd": TARGET_WASTE, "waste_by_resource": {k: round(v, 2) for k, v in waste.items()}}


def _json_default(o: Any) -> Any:
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, np.ndarray):
        return o.tolist()
    raise TypeError(type(o))


def export(out_dir: Path, now: datetime | None = None) -> None:
    w = build_world(now)
    out_dir.mkdir(parents=True, exist_ok=True)
    res = {a: getattr(w, a) for a in ("volumes", "instances", "rds", "nats", "addresses", "snapshots")}
    (out_dir / "resources.json").write_text(json.dumps(res, indent=2, default=_json_default), encoding="utf-8")
    start, end = w.now - timedelta(days=90), w.now
    metrics = {}
    for e in ROSTER:
        for ns, name in [(EC2_NS, "CPUUtilization"), (CWAGENT_NS, "mem_used_percent"), (RDS_NS, "CPUUtilization"), (RDS_NS, "DatabaseConnections"),
                         (NAT_NS, "BytesOutToDestination"), (EBS_NS, "VolumeReadOps")]:
            s = w.series(e["resource_id"], ns, name, start, end)
            if s:
                metrics[f"{e['resource_id']}/{ns}/{name}"] = [[t.isoformat(), v] for t, v in s]
    (out_dir / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    (out_dir / "network.json").write_text(json.dumps({e["resource_id"]: w.network(e["resource_id"], e["region"]) for e in ROSTER}, indent=2), encoding="utf-8")
    (out_dir / "cloudtrail.json").write_text(json.dumps({e["resource_id"]: w.cloudtrail(e["resource_id"]) for e in ROSTER}, indent=2, default=_json_default), encoding="utf-8")
    rows = cost_rows("*", start, end, None, now=w.now)
    (out_dir / "cost_account.json").write_text(json.dumps(rows), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summary", action="store_true")
    ap.add_argument("--export", type=Path, metavar="DIR")
    ap.add_argument("--write-tfstate", action="store_true")
    ap.add_argument("--now", help="ISO timestamp (default: current time)")
    a = ap.parse_args(argv)
    now = datetime.fromisoformat(a.now).astimezone(timezone.utc) if a.now else None
    if a.write_tfstate:
        for p in write_tfstate():
            print("wrote", p)
    if a.export:
        export(a.export, now)
        print("exported to", a.export)
    if a.summary or not (a.export or a.write_tfstate):
        print(json.dumps(summary(now), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
