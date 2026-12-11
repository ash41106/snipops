"""Hidden-tax detectors: costs that rightsizing tools never look at.

* ``logs.no_retention``  a CloudWatch Logs group with no retention keeps every byte forever. The fix
  is a one-line Terraform change (``retention_in_days = 30``) on ``aws_cloudwatch_log_group``.
  Savings assume steady ingestion: the share of stored data older than the retention window is
  ``1 - retention / age``. Audit / CloudTrail / compliance / security groups are skipped (they often
  must be kept for years).
* ``nat.gateway_endpoint``  a busy NAT gateway in a VPC that has no free S3 / DynamoDB *gateway*
  endpoint. Traffic to those services through the NAT is billed per GB; a gateway endpoint carries
  it for free. Without VPC Flow Logs the S3/DynamoDB share is unknown, so this is an advisory whose
  savings are an upper bound (all processed bytes), and it ships a ready Terraform snippet.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC
from typing import Any

import numpy as np

from worker.detectors import DetectionContext
from worker.detectors._common import of_type, r2, trailing_values
from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    RecommendedAction,
    ResourceType,
    WorkloadClass,
)
from worker.pricing.catalog import PricingNotFoundError

log = logging.getLogger(__name__)

RETENTION_DAYS = 30
LONG_LIVED = re.compile(r"audit|cloudtrail|compliance|security|forensic", re.IGNORECASE)
# Tags that say "this group is kept on purpose": a retention / legal-hold / keep marker, or any tag
# whose value mentions audit, compliance etc.
KEEP_TAG_KEYS = re.compile(r"^(retention|retain|retention[-_ ]?(policy|days|period)|keep|do[-_ ]?not[-_ ]?delete|"
                           r"legal[-_ ]?hold|compliance|data[-_ ]?retention)$", re.IGNORECASE)
# Only tags whose key says what the data is for are read for these words (whole words, so
# "housekeeping", "legal-tech" or "security-platform" never match).
PURPOSE_TAG_KEYS = re.compile(r"^(purpose|classification|data[-_ ]?classification|policy|regime|framework)$",
                              re.IGNORECASE)
KEEP_TAG_VALUES = re.compile(r"(?<![a-z0-9])(audit|cloudtrail|compliance|forensics?|legal[-_ ]?hold|regulatory|sox|"
                             r"pci|hipaa|gdpr|retain|do[-_ ]?not[-_ ]?delete)(?![a-z0-9])", re.IGNORECASE)
_FALSEY = {"", "false", "no", "0", "none", "off"}
# CloudWatch Logs stored-data price (USD per GB-month, standard class) by region; the saving comes from
# no longer storing old events. Unknown regions use the fallback.
LOG_STORAGE_USD_PER_GB_MONTH: dict[str, float] = {
    "us-east-1": 0.03, "us-east-2": 0.03, "us-west-1": 0.03, "us-west-2": 0.03,
    "ca-central-1": 0.033, "sa-east-1": 0.0405,
    "eu-west-1": 0.03, "eu-west-2": 0.0315, "eu-west-3": 0.0315, "eu-central-1": 0.0324, "eu-north-1": 0.0315,
    "eu-south-1": 0.0315,
    "ap-south-1": 0.0336, "ap-southeast-1": 0.033, "ap-southeast-2": 0.033, "ap-northeast-1": 0.033,
    "ap-northeast-2": 0.0324, "ap-northeast-3": 0.033, "ap-east-1": 0.0363,
    "me-south-1": 0.0363, "af-south-1": 0.0363,
}
LOG_STORAGE_FALLBACK_USD = 0.03


def log_storage_price(region: str | None) -> float:
    return LOG_STORAGE_USD_PER_GB_MONTH.get(str(region or ""), LOG_STORAGE_FALLBACK_USD)


def _kept_on_purpose(res: DiscoveredResource) -> bool:
    if LONG_LIVED.search(res.resource_id) or LONG_LIVED.search(res.name or ""):
        return True
    for key, value in (res.tags or {}).items():
        v = str(value or "").strip()
        if v.lower() in _FALSEY:
            continue  # compliance=false, keep=no ... do not protect anything
        if KEEP_TAG_KEYS.match(str(key).strip()):
            return True
        if PURPOSE_TAG_KEYS.match(str(key).strip()) and KEEP_TAG_VALUES.search(v):
            return True
    return False
NAT_ENDPOINT_MIN_GB_30D = 10.0
GB = 1e9
_GATEWAY_SERVICES = ("s3", "dynamodb")


def _log_retention(ctx: DetectionContext, res: DiscoveredResource) -> CandidateFinding | None:
    specs = res.specs
    if specs.get("retention_in_days") is not None or _kept_on_purpose(res):
        return None
    stored_gb = float(specs.get("stored_bytes") or 0) / GB
    if stored_gb <= 0:
        return None
    created = res.created_at
    if created is None:
        # Without a creation time the old-data share is unknown: say so instead of guessing.
        res.specs["retention_skip_reason"] = "creation time unknown; cannot estimate how much data is old"
        log.info("log group %s skipped: creation time unknown", res.resource_id)
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)  # CloudWatch times are UTC epoch millis
    now = ctx.now if ctx.now.tzinfo is not None else ctx.now.replace(tzinfo=UTC)
    age_days = max((now - created).total_seconds() / 86400, 0.0)
    if age_days <= RETENTION_DAYS:
        return None
    old_share = 1.0 - RETENTION_DAYS / age_days
    try:
        rate = float(specs.get("usd_per_gb_month") or 0) or log_storage_price(res.region)
    except (TypeError, ValueError):
        rate = log_storage_price(res.region)
    current = stored_gb * rate
    savings = current * old_share
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=ResourceType.LOG_GROUP,
        finding_type=FindingType.LOG_NO_RETENTION,
        workload_class=WorkloadClass.STATIC_WASTE,
        detector="logs.no_retention",
        current_monthly_usd=current,
        projected_monthly_usd=current - savings,
        monthly_savings_usd=savings,
        recommended_action=RecommendedAction(
            action=ActionKind.SET_RETENTION,
            summary=f"Set a {RETENTION_DAYS}-day retention on log group {res.resource_id}",
            rationale=(
                f"The group has no retention, so it has kept {stored_gb:,.1f} GB since it was created "
                f"{age_days:,.0f} days ago. About {old_share * 100:.0f}% of that is older than "
                f"{RETENTION_DAYS} days."
            ),
            current={"retention_in_days": "never expire"},
            target={"retention_in_days": RETENTION_DAYS},
            destructive=True,  # older log events are deleted by CloudWatch once the retention applies
            automatable=True,
            advisories=[
                f"CloudWatch deletes events older than {RETENTION_DAYS} days once this applies; export them "
                "to S3 first if anyone needs them (aws logs create-export-task).",
                "Pick a longer retention (90, 365 ...) if a policy or audit requires it.",
            ],
        ),
        evidence={
            "stored_gb": r2(stored_gb),
            "age_days": r2(age_days),
            "old_share_pct": r2(old_share * 100),
            "usd_per_gb_month": rate,
            "log_group_class": specs.get("log_group_class"),
            "retention_target_days": RETENTION_DAYS,
        },
        observation_window_days=age_days,
    )


def _nat_bytes_30d(ctx: DetectionContext, res: DiscoveredResource) -> float | None:
    series = ctx.series.get(res.resource_id, {})
    total, seen = 0.0, False
    for metric in ("BytesOutToDestination", "BytesInFromSource"):
        _ts, vals = trailing_values(series.get(metric), 30.0, ctx.now)
        if vals.size:
            seen = True
            total += float(np.sum(np.abs(vals)))
    return total if seen else None


def endpoint_snippet(vpc_id: str, region: str, services: list[str]) -> str:
    blocks = []
    for svc in services:
        blocks.append(
            f'resource "aws_vpc_endpoint" "{svc}_gateway" {{\n'
            f'  vpc_id            = "{vpc_id}"\n'
            f'  service_name      = "com.amazonaws.{region}.{svc}"\n'
            '  vpc_endpoint_type = "Gateway"\n'
            "  route_table_ids   = [] # the private route tables that use the NAT gateway\n"
            "}"
        )
    return "\n\n".join(blocks)


async def _nat_endpoints(
    ctx: DetectionContext, endpoints_by_region: dict[str, list[dict[str, Any]] | None]
) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for res in of_type(ctx, ResourceType.NAT_GATEWAY):
        if res.specs.get("state") not in (None, "available"):
            continue
        vpc = res.specs.get("vpc_id")
        bytes_30d = _nat_bytes_30d(ctx, res)
        if not vpc or bytes_30d is None or bytes_30d / GB < NAT_ENDPOINT_MIN_GB_30D:
            continue
        if res.region not in endpoints_by_region:
            try:
                endpoints_by_region[res.region] = await ctx.cloud.list_vpc_endpoints(res.region)
            except Exception as exc:
                log.warning("VPC endpoint lookup failed in %s: %s", res.region, exc)
                endpoints_by_region[res.region] = None
        endpoints = endpoints_by_region[res.region]
        if endpoints is None:
            continue  # cannot prove the endpoint is missing: say nothing
        have = {
            str(e.get("ServiceName", "")).rsplit(".", 1)[-1]
            for e in endpoints
            if e.get("VpcId") == vpc and str(e.get("VpcEndpointType", "")).lower() == "gateway"
            and str(e.get("State", "available")).lower() == "available"
        }
        missing = [s for s in _GATEWAY_SERVICES if s not in have]
        if not missing:
            continue
        try:
            per_gb = ctx.catalog.nat_per_gb(res.region)
        except PricingNotFoundError:
            per_gb = 0.045
        upper = bytes_30d / GB * per_gb
        snippet = endpoint_snippet(str(vpc), res.region, missing)
        out.append(
            CandidateFinding(
                resource_id=res.resource_id,
                resource_type=ResourceType.NAT_GATEWAY,
                finding_type=FindingType.NAT_GATEWAY_ENDPOINT,
                workload_class=WorkloadClass.STATIC_WASTE,
                detector="nat.gateway_endpoint",
                current_monthly_usd=upper,
                projected_monthly_usd=upper,
                monthly_savings_usd=0.0,  # advisory: the S3/DynamoDB share needs VPC Flow Logs to prove
                recommended_action=RecommendedAction(
                    action=ActionKind.ADVISORY,
                    summary=f"Add free {' and '.join(s.upper() if s == 's3' else 'DynamoDB' for s in missing)} "
                    f"gateway endpoint(s) to {vpc}",
                    rationale=(
                        f"{res.name or res.resource_id} processed {bytes_30d / GB:,.1f} GB in 30 days "
                        f"(${upper:,.2f} at ${per_gb}/GB) and the VPC has no gateway endpoint for "
                        f"{', '.join(missing)}. Any of that traffic going to {', '.join(missing)} would be free "
                        "through a gateway endpoint."
                    ),
                    current={"gateway_endpoints": sorted(have)},
                    target={"gateway_endpoints": sorted(have | set(missing))},
                    destructive=False,
                    automatable=False,
                    advisories=[
                        f"Savings are an upper bound (${upper:,.2f}/mo): enable VPC Flow Logs to measure the "
                        "S3/DynamoDB share.",
                        "Terraform to add:\n" + snippet,
                    ],
                ),
                evidence={
                    "vpc_id": vpc,
                    "bytes_processed_30d": int(bytes_30d),
                    "nat_usd_per_gb": per_gb,
                    "max_monthly_savings_usd": r2(upper),
                    "missing_gateway_endpoints": missing,
                    "terraform_snippet": snippet,
                },
                observation_window_days=30.0,
            )
        )
    return out


async def detect(ctx: DetectionContext) -> list[CandidateFinding]:
    out: list[CandidateFinding] = []
    for res in of_type(ctx, ResourceType.LOG_GROUP):
        finding = _log_retention(ctx, res)
        if finding is not None:
            out.append(finding)
    out += await _nat_endpoints(ctx, {})
    return out


__all__ = ["RETENTION_DAYS", "detect", "endpoint_snippet"]
