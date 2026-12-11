from worker.costgate import Peer, infer_env, render_comment, review_plan
from worker.domain import Environment
from worker.pricing.catalog import PricingCatalog

CAT = PricingCatalog.load_default()


def _plan(*changes):
    return {"resource_changes": list(changes)}


def _rc(address, rtype, after, actions=("create",), before=None):
    return {"address": address, "type": rtype, "mode": "managed",
            "change": {"actions": list(actions), "after": after, "before": before}}


def test_env_inference():
    assert infer_env("module.staging_api.aws_instance.web") is Environment.STAGING
    assert infer_env("aws_db_instance.main", "production") is Environment.PROD
    assert infer_env("aws_instance.x") is Environment.UNKNOWN


def test_oversized_staging_instance_gets_a_smaller_suggestion():
    peers = [Peer(kind="ec2", type="m6i.large", environment="staging", p999_cpu=20.0, p999_mem=30.0)] * 3
    plan = _plan(_rc("module.staging.aws_instance.api", "aws_instance", {"instance_type": "m6i.4xlarge"}))
    [s] = review_plan(plan, peers=peers, catalog=CAT)
    # peers peak at 20 % of 2 vCPU = 2.5 % of the planned 16 vCPU
    assert s.evidence["peer_cpu_p999_on_planned_pct"] == 2.5
    assert s.suggested and s.suggested != "m6i.4xlarge" and s.monthly_savings_usd > 0
    md = render_comment([s])
    assert "<!-- snipops-cost-gate -->" in md and "m6i.4xlarge" in md and "1 suggestion(s)" in md and "3 similar" in s.reason


def test_no_peers_or_busy_peers_means_no_suggestion():
    plan = _plan(_rc("aws_instance.api_prod", "aws_instance", {"instance_type": "m6i.large"}))
    [s] = review_plan(plan, peers=[], catalog=CAT)
    assert s.suggested is None and "No scanned" in s.reason and s.monthly_usd
    busy = [Peer(kind="ec2", type="m6i.large", environment="prod", p999_cpu=90.0, p999_mem=None)] * 3
    [s] = review_plan(plan, peers=busy, catalog=CAT)
    assert s.suggested is None and "Sized about right" in s.reason


def test_gp2_volume_log_group_and_unchanged_update():
    plan = _plan(
        _rc("aws_ebs_volume.data", "aws_ebs_volume", {"type": "gp2", "size": 100}),
        _rc("aws_cloudwatch_log_group.app", "aws_cloudwatch_log_group", {"name": "/app"}),
        _rc("aws_instance.same", "aws_instance", {"instance_type": "t3.micro"}, ("update",), {"instance_type": "t3.micro"}),
        _rc("aws_s3_bucket.b", "aws_s3_bucket", {}),
        _rc("aws_instance.gone", "aws_instance", {"instance_type": "m6i.large"}, ("delete",)),
    )
    out = review_plan(plan, peers=[], catalog=CAT)
    assert [s.kind for s in out] == ["ebs", "logs"]
    assert out[0].suggested == "gp3" and out[0].monthly_savings_usd > 0
    assert out[1].suggested == "retention_in_days = 30"


def test_empty_plan_comment():
    assert "No new compute" in render_comment([])


def test_too_few_or_unrelated_peers_give_no_suggestion():
    plan = _plan(_rc("module.staging.aws_instance.api", "aws_instance", {"instance_type": "m6i.4xlarge"}))
    two = [Peer(kind="ec2", type="m6i.large", environment="staging", p999_cpu=5.0, p999_mem=5.0)] * 2
    [s] = review_plan(plan, peers=two, catalog=CAT)
    assert s.suggested is None and s.evidence["confidence"] == "low"
    # Different family and no shared service/Name tag: not comparable at all.
    other = [Peer(kind="ec2", type="c5.large", environment="staging", p999_cpu=5.0, p999_mem=5.0)] * 5
    [s] = review_plan(plan, peers=other, catalog=CAT)
    assert s.suggested is None and "No scanned" in s.reason
    # ...but the same service tag makes them comparable.
    tagged = [Peer(kind="ec2", type="c5.large", environment="staging", p999_cpu=5.0, p999_mem=5.0,
                   tags={"service": "API"})] * 3
    plan2 = _plan(_rc("module.staging.aws_instance.api", "aws_instance",
                      {"instance_type": "m6i.4xlarge", "tags": {"service": "api"}}))
    [s] = review_plan(plan2, peers=tagged, catalog=CAT)
    assert s.suggested


def test_malformed_plans_are_skipped_not_raised():
    bad = {"resource_changes": [
        None, 5, "x", {"type": "aws_instance"}, {"address": 7, "type": "aws_instance", "change": {}},
        {"address": "a.b", "type": "aws_instance", "change": "nope"},
        {"address": "a.c", "type": "aws_instance", "change": {"actions": "create"}},
        {"address": "a.d", "type": ["x"], "change": {"actions": ["create"]}},
        _rc("aws_instance.t", "aws_instance", {"instance_type": "m6i.large", "tags": ["not", "a", "dict"]}),
        _rc("aws_ebs_volume.v", "aws_ebs_volume", {"type": "gp2", "size": "huge"}),
        _rc("aws_ebs_volume.w", "aws_ebs_volume", {"type": "gp2", "size": -5}),
        _rc("aws_ebs_volume.x", "aws_ebs_volume", {"type": "gp2", "size": "20"}),
        {"address": "a.e", "type": "aws_instance", "change": {"actions": ["create"], "after": "str"}},
    ], "configuration": {"provider_config": {"aws": {"expressions": {"region": {"constant_value": ["x"]}}}}}}
    out = review_plan(bad, peers=[], catalog=CAT)
    assert [s.address for s in out] == ["aws_instance.t", "aws_ebs_volume.x"]
    for weird in ({}, {"resource_changes": "x"}, {"resource_changes": {"a": 1}}, [], "plan", None):
        assert review_plan(weird, peers=[], catalog=CAT) == []  # type: ignore[arg-type]


def test_numeric_string_retention_and_markdown_escaping():
    plan = _plan(
        _rc("aws_cloudwatch_log_group.a", "aws_cloudwatch_log_group", {"retention_in_days": "0"}),
        _rc("aws_cloudwatch_log_group.b", "aws_cloudwatch_log_group", {"retention_in_days": "14"}),
    )
    out = review_plan(plan, peers=[], catalog=CAT)
    assert [s.address for s in out] == ["aws_cloudwatch_log_group.a"]
    out[0].address = 'aws_x.y["a|b`c"]'
    out[0].reason = "line1\nline2 | `x`"
    md = render_comment(out)
    row = [ln for ln in md.splitlines() if ln.startswith("| `aws_x")][0]
    assert row.count(" | ") == 5  # still 6 columns
    assert "\\|" in row and "line1 line2" in row and "\\`x\\`" in row


def test_negative_or_nan_peer_peaks_are_dropped():
    plan = _plan(_rc("aws_instance.api_prod", "aws_instance", {"instance_type": "m6i.large"}))
    bad = [Peer(kind="ec2", type="m6i.large", environment="prod", p999_cpu=v, p999_mem=float("nan"))
           for v in (-12.0, float("nan"), "abc")]
    [s] = review_plan(plan, peers=bad, catalog=CAT)
    assert s.suggested is None and "No scanned" in s.reason
    mixed = bad + [Peer(kind="ec2", type="m6i.large", environment="prod", p999_cpu=90.0, p999_mem=-5.0)] * 3
    [s] = review_plan(plan, peers=mixed, catalog=CAT)
    assert s.evidence["peers"] == 3 and s.evidence["peer_mem_p999_on_planned_pct"] is None
    assert "-" not in s.reason.split("CPU")[0].split()[-2] and "nan" not in render_comment([s]).lower()
