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
    peers = [Peer(kind="ec2", type="m6i.large", environment="staging", p999_cpu=20.0, p999_mem=30.0)]
    plan = _plan(_rc("module.staging.aws_instance.api", "aws_instance", {"instance_type": "m6i.4xlarge"}))
    [s] = review_plan(plan, peers=peers, catalog=CAT)
    # peers peak at 20 % of 2 vCPU = 2.5 % of the planned 16 vCPU
    assert s.evidence["peer_cpu_p999_on_planned_pct"] == 2.5
    assert s.suggested and s.suggested != "m6i.4xlarge" and s.monthly_savings_usd > 0
    md = render_comment([s])
    assert "<!-- snipops-cost-gate -->" in md and "m6i.4xlarge" in md and "1 suggestion(s)" in md


def test_no_peers_or_busy_peers_means_no_suggestion():
    plan = _plan(_rc("aws_instance.api_prod", "aws_instance", {"instance_type": "m6i.large"}))
    [s] = review_plan(plan, peers=[], catalog=CAT)
    assert s.suggested is None and "No scanned" in s.reason and s.monthly_usd
    busy = [Peer(kind="ec2", type="m6i.large", environment="prod", p999_cpu=90.0, p999_mem=None)]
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
