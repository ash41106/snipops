"""Cost gate for Terraform pull requests (``POST /cost-gate``).

The GitHub Action posts ``terraform show -json`` output; the answer compares each new or resized
resource with this organisation's own scanned resources and returns a ready PR comment.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from worker.costgate import Peer, render_comment, review_plan
from worker.pricing.catalog import PricingCatalog

from app.core.errors import ApiError
from app.db.models import CloudResource
from app.deps import Ctx, viewer
from app.services.common import add_audit

router = APIRouter(tags=["cost-gate"])
MAX_BODY_BYTES = 5 * 1024 * 1024
_KINDS = {"ec2_instance": ("ec2", "instance_type"), "rds_instance": ("rds", "instance_class")}


class CostGateBody(BaseModel):
    plan: dict[str, Any]
    default_region: str = Field("us-east-1", max_length=32)
    pull_request: str | None = Field(None, max_length=300)  # e.g. "acme/infra#42", for the audit log


@router.post("/cost-gate")
async def cost_gate(request: Request, ctx: Ctx = viewer) -> dict[str, Any]:
    # Size first (header, then the bytes actually read), like the webhook route: plans can be huge.
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise ApiError(413, "payload_too_large", "Terraform plan JSON is larger than 5 MiB")
    raw = bytearray()
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large", "Terraform plan JSON is larger than 5 MiB")
    try:
        body = CostGateBody.model_validate_json(bytes(raw))
    except ValidationError as exc:
        raise RequestValidationError(exc.errors(include_url=False)) from None
    async with ctx.tx() as s:
        rows = (
            await s.execute(
                select(CloudResource).where(
                    CloudResource.org_id == ctx.org_id, CloudResource.resource_type.in_(list(_KINDS))
                )
            )
        ).scalars().all()
        peers = []
        for r in rows:
            kind, attr = _KINDS[r.resource_type]
            m = r.metrics_summary or {}
            peers.append(Peer(kind=kind, type=str((r.specs or {}).get(attr) or ""), environment=r.environment,
                              p999_cpu=m.get("p999_cpu"), p999_mem=m.get("p999_mem"), name=r.name or r.resource_id,
                              tags=dict(r.tags or {})))
        try:
            suggestions = review_plan(body.plan, peers=peers, catalog=PricingCatalog.load_default(),
                                      default_region=body.default_region)
        except (TypeError, ValueError, KeyError, AttributeError) as exc:  # belt and braces: never a 500
            raise ApiError(422, "invalid_plan", "The Terraform plan JSON could not be read") from exc
        add_audit(s, org_id=ctx.org_id, actor_user_id=ctx.user_id, action="cost_gate_run",
                  metadata={"pull_request": body.pull_request, "suggestions": sum(1 for x in suggestions if x.suggested)})
    return {
        "suggestions": [x.__dict__ for x in suggestions],
        "monthly_savings_usd": round(sum(x.monthly_savings_usd for x in suggestions if x.suggested), 2),
        "comment_markdown": render_comment(suggestions),
    }
