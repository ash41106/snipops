import asyncio
from datetime import UTC, datetime, timedelta

from worker.detectors import DetectionContext, apply_rules
from worker.detectors.hidden_tax import detect, endpoint_snippet
from worker.discovery import _log_group
from worker.domain import (
    ActionKind,
    DiscoveredResource,
    FindingType,
    MetricSeries,
    PolicyConfig,
    ResourceType,
)
from worker.iac.ast_indexer import AstIndex, Location
from worker.iac.patch_planner import PatchPlanner
from worker.pricing.catalog import PricingCatalog

NOW = datetime(2026, 12, 11, tzinfo=UTC)
REGION = "us-east-1"


class _Cloud:
    def __init__(self, endpoints):
        self.endpoints = endpoints

    async def list_vpc_endpoints(self, region):
        return self.endpoints


def _ctx(resources, series=None, endpoints=None):
    return DetectionContext(
        cloud=_Cloud(endpoints),
        resources=resources,
        series=series or {},
        analyses={},
        catalog=PricingCatalog.load_default(),
        now=NOW,
        policy=PolicyConfig(min_monthly_savings_usd=0),
    )


def _group(name, *, stored_gb, age_days, retention=None):
    raw = {
        "logGroupName": name,
        "storedBytes": int(stored_gb * 1e9),
        "creationTime": int((NOW - timedelta(days=age_days)).timestamp() * 1000),
        "retentionInDays": retention,
    }
    return _log_group(raw, REGION, "123456789012")


def test_log_group_normalizes_cost():
    g = _group("/aws/lambda/api", stored_gb=100, age_days=300)
    assert g.resource_type is ResourceType.LOG_GROUP
    assert g.monthly_cost_usd == 3.0  # 100 GB x $0.03


def test_forever_log_group_gets_retention_finding():
    g = _group("/aws/lambda/api", stored_gb=100, age_days=300)
    [f] = asyncio.run(detect(_ctx([g])))
    assert f.finding_type is FindingType.LOG_NO_RETENTION
    assert f.recommended_action.action is ActionKind.SET_RETENTION
    assert f.recommended_action.target == {"retention_in_days": 30}
    assert round(f.monthly_savings_usd, 2) == 2.7  # 90 % of the $3.00 is older than 30 days


def test_retention_set_young_or_audit_groups_are_skipped():
    groups = [
        _group("/app/with-retention", stored_gb=100, age_days=300, retention=14),
        _group("/app/young", stored_gb=100, age_days=20),
        _group("/org/cloudtrail-audit", stored_gb=100, age_days=900),
    ]
    assert asyncio.run(detect(_ctx(groups))) == []


def _nat(vpc="vpc-1"):
    return DiscoveredResource(
        resource_id="nat-1", resource_arn="arn:nat-1", resource_type=ResourceType.NAT_GATEWAY,
        region=REGION, account_id="1", name="main-nat", specs={"state": "available", "vpc_id": vpc},
        monthly_cost_usd=32.85,
    )


def _nat_series(gb_per_day):
    ts = [NOW - timedelta(days=d) for d in range(30, 0, -1)]
    vals = [gb_per_day * 1e9] * len(ts)
    return {
        "nat-1": {
            "BytesOutToDestination": MetricSeries(metric="BytesOutToDestination", namespace="AWS/NATGateway",
                                                  unit="bytes", period_seconds=86400, timestamps=ts, values=vals),
        }
    }


def test_busy_nat_without_endpoint_gets_advisory_with_snippet():
    found = asyncio.run(detect(_ctx([_nat()], _nat_series(5), endpoints=[])))
    [f] = found
    assert f.finding_type is FindingType.NAT_GATEWAY_ENDPOINT
    assert f.recommended_action.action is ActionKind.ADVISORY and not f.recommended_action.automatable
    assert f.monthly_savings_usd == 0.0 and f.evidence["max_monthly_savings_usd"] > 0
    assert f.evidence["missing_gateway_endpoints"] == ["s3", "dynamodb"]
    assert 'service_name      = "com.amazonaws.us-east-1.s3"' in f.evidence["terraform_snippet"]
    assert apply_rules(found, _ctx([_nat()])) == found  # advisories survive the savings filter


def test_nat_with_both_endpoints_or_unknown_endpoints_is_quiet():
    eps = [
        {"VpcId": "vpc-1", "ServiceName": f"com.amazonaws.{REGION}.{s}", "VpcEndpointType": "Gateway", "State": "available"}
        for s in ("s3", "dynamodb")
    ]
    assert asyncio.run(detect(_ctx([_nat()], _nat_series(5), endpoints=eps))) == []
    assert asyncio.run(detect(_ctx([_nat()], _nat_series(5), endpoints=None))) == []
    assert asyncio.run(detect(_ctx([_nat()], _nat_series(0.1), endpoints=[]))) == []  # 3 GB < 10 GB


def test_endpoint_snippet_shape():
    s = endpoint_snippet("vpc-9", "eu-north-1", ["s3"])
    assert 'resource "aws_vpc_endpoint" "s3_gateway"' in s and "eu-north-1" in s


def test_planner_adds_retention_attribute():
    idx = AstIndex.from_texts({"logs.tf": 'resource "aws_cloudwatch_log_group" "api" {\n  name = "/aws/lambda/api"\n}\n'})
    block = idx.find_resource("aws_cloudwatch_log_group", "api", ".")
    g = _group("/aws/lambda/api", stored_gb=100, age_days=300)
    [f] = asyncio.run(detect(_ctx([g])))
    plan = PatchPlanner(idx).plan(g, f, Location(block=block), None)
    assert plan.ok, plan.reasoning
    [op] = plan.ops
    assert op.op == "add_attribute" and op.attr == "retention_in_days" and op.value == "30"


def test_keep_or_compliance_tags_skip_the_retention_finding():
    def tagged(name, tags):
        g = _group(name, stored_gb=100, age_days=300)
        return g.model_copy(update={"tags": tags})

    kept = [
        tagged("/app/a", {"retention": "7y"}),
        tagged("/app/b", {"Compliance": "pci"}),
        tagged("/app/c", {"keep": "true"}),
        tagged("/app/d", {"purpose": "SOX evidence"}),
        tagged("/app/e", {"legal-hold": "yes"}),
    ]
    assert asyncio.run(detect(_ctx(kept))) == []
    # a falsy keep tag or an unrelated tag does not protect the group
    loose = [tagged("/app/f", {"keep": "false"}), tagged("/app/g", {"team": "web"})]
    assert len(asyncio.run(detect(_ctx(loose)))) == 2


def test_log_storage_price_is_per_region_with_fallback():
    from worker.detectors.hidden_tax import LOG_STORAGE_FALLBACK_USD, log_storage_price

    assert log_storage_price("us-east-1") == 0.03
    assert log_storage_price("sa-east-1") > 0.03
    assert log_storage_price("xx-nowhere-9") == LOG_STORAGE_FALLBACK_USD == log_storage_price(None)
    g = _log_group({"logGroupName": "/x", "storedBytes": int(100e9),
                    "creationTime": int((NOW - timedelta(days=300)).timestamp() * 1000),
                    "tags": {"Compliance": "hipaa"}}, "sa-east-1", "123456789012")
    assert g.specs["usd_per_gb_month"] == log_storage_price("sa-east-1") and g.tags == {"Compliance": "hipaa"}
    assert asyncio.run(detect(_ctx([g]))) == []


def test_keep_tag_words_need_whole_words_and_a_purpose_key():
    def tagged(name, tags):
        return _group(name, stored_gb=100, age_days=300).model_copy(update={"tags": tags})

    loose = [
        tagged("/app/h", {"service": "housekeeping-jobs"}),
        tagged("/app/i", {"team": "legal-tech"}),
        tagged("/app/j", {"app": "bookkeeping"}),
        tagged("/app/k", {"owner": "security-platform"}),
        tagged("/app/l", {"compliance": "false"}),
        tagged("/app/m", {"retention": "no"}),
        tagged("/app/n", {"purpose": "housekeeping"}),
    ]
    assert len(asyncio.run(detect(_ctx(loose)))) == len(loose)
    kept = [tagged("/app/o", {"classification": "PCI"}), tagged("/app/p", {"purpose": "legal-hold archive"})]
    assert asyncio.run(detect(_ctx(kept))) == []


def test_naive_created_at_is_utc_and_missing_created_at_is_recorded():
    g = _group("/app/naive", stored_gb=100, age_days=300)
    naive = g.model_copy(update={"created_at": g.created_at.replace(tzinfo=None)})
    [f] = asyncio.run(detect(_ctx([naive])))
    assert round(f.monthly_savings_usd, 2) == 2.7
    missing = g.model_copy(update={"created_at": None, "specs": dict(g.specs)})
    assert asyncio.run(detect(_ctx([missing]))) == []
    assert "creation time unknown" in missing.specs["retention_skip_reason"]
