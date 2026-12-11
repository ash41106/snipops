from __future__ import annotations

from remediation_fixtures import make_finding, make_resource
from worker.domain import ValidationReport, ValidationStep
from worker.remediation.pr_builder import build_pr, numbers_subset


def _report() -> ValidationReport:
    return ValidationReport(passed=True, runner="local", steps=[
        ValidationStep(name="terraform_fmt", status="passed", runner="local", duration_ms=12),
        ValidationStep(name="terraform_init", status="skipped", runner="local"),
        ValidationStep(name="terraform_validate", status="failed", runner="local", output="boom"),
        ValidationStep(name="tflint", status="passed", runner="local"),
    ])


def test_pr_has_every_section() -> None:
    f, r = make_finding(), make_resource()
    title, body = build_pr(f, r, unified_diff="--- a\n+++ b\n-x\n+y", validation=_report(),
                           rollback_script="#!/usr/bin/env bash\necho hi", branch="finops/remediate-i-0abc123-20260310")
    assert title == "finops: resize prod-checkout-api m5.2xlarge → m6i.large (−$210/mo)"
    for needle in (
        "## Executive Savings Summary", "Net annual savings", "$2,520.00", "$280.00", "$70.00",
        "## Telemetry Proof", "| Metric | Avg | P95 | P99 | P99.9 | Max |", "| CPU (%) |", "| Memory (%) |",
        "| Network |", "| Connections | n/a", "OVERPROVISIONED", "Daily seasonality", "Changepoint",
        "## Safety & Blast-Radius", "**Safety score: 0.920**", "`downstream_tf_refs`", "`env_prod`",
        "[ ] `env_prod`", "[x] `downstream_tf_refs`", "CloudTrail lookback", "Intent guardrail",
        "## Validation Status", "img.shields.io/badge/terraform_fmt-passed-brightgreen",
        "terraform_validate-failed-red", "terraform_init-skipped-lightgrey",
        "```diff", "<details>", "Rollback script", "```bash", "</details>",
        "Opened by SnipOps · Safety score 0.920 · Finding i-0abc123:rightsize_ec2",
    ):
        assert needle in body, needle


def test_summary_override_and_number_guard() -> None:
    f, r = make_finding(), make_resource()
    _, body = build_pr(f, r, unified_diff="d", validation=_report(), rollback_script="s", branch="b",
                       summary="Right-sized because load is low.")
    assert "Right-sized because load is low." in body
    assert numbers_subset("saves 210 monthly", "savings 210.00 monthly") is True
    assert numbers_subset("saves 999 monthly", "savings 210.00 monthly") is False


async def test_generate_summary_falls_back_without_llm() -> None:
    from worker.remediation.pr_builder import generate_summary
    # Either the LLM module is absent/unconfigured (None) or it returns a validated, number-safe text.
    out = await generate_summary(make_finding(), make_resource())
    assert out is None or isinstance(out, str)


def test_title_compares_like_with_like_and_keeps_cents() -> None:
    """gp2 -> gp3 reads as such (not "20 -> gp3"), and $0.40 is not rounded to $0."""
    f, r = make_finding(), make_resource()
    c = f.candidate
    action = c.recommended_action.model_copy(update={
        "action": type(c.recommended_action.action)("modify_volume_type"),
        "current": {"size_gib": 20, "volume_type": "gp2"},
        "target": {"volume_type": "gp3"},
    })
    f = f.model_copy(update={"candidate": c.model_copy(update={"recommended_action": action, "monthly_savings_usd": 0.4})})
    title, _ = build_pr(f, r, unified_diff="d", validation=_report(), rollback_script="s", branch="b")
    assert title == "finops: modify volume type prod-checkout-api gp2 → gp3 (−$0.40/mo)"


def test_shared_change_is_spelled_out() -> None:
    f, r = make_finding(), make_resource()
    shared = [{"resource_id": "vol-b", "name": "disk-b", "monthly_savings_usd": 70.0}]
    title, body = build_pr(f, r, unified_diff="d", validation=_report(), rollback_script="s", branch="b",
                           shared_with=shared)
    assert "+1 more" in title and "(−$280/mo)" in title
    assert "## Shared Change" in body and "shared by 2 resources" in body and "`vol-b` | disk-b" in body
    assert "Combined savings: $280.00/mo" in body
