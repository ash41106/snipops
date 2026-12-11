from datetime import UTC, datetime

from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    EvaluatedFinding,
    FindingStatus,
    FindingType,
    IacMapping,
    RecommendedAction,
    ResourceType,
    SafetyEvaluation,
    WorkloadClass,
)
from worker.safety.team_rules import (
    apply_team_rules,
    counter_proposal,
    load_repo_rules,
    parse_command,
    rule_for_finding,
)

NOW = datetime(2026, 12, 11, tzinfo=UTC)


def _finding(rid="i-1", address="aws_instance.dr"):
    res = DiscoveredResource(resource_id=rid, resource_arn=f"arn:{rid}", resource_type=ResourceType.EC2_INSTANCE,
                             region="ap-south-1", account_id="1", name="dr-standby")
    cand = CandidateFinding(
        resource_id=rid, resource_type=ResourceType.EC2_INSTANCE, finding_type=FindingType.ZOMBIE_EC2,
        workload_class=WorkloadClass.DEAD, detector="ec2.zombie", current_monthly_usd=100,
        projected_monthly_usd=0, monthly_savings_usd=100,
        recommended_action=RecommendedAction(action=ActionKind.TEARDOWN, summary="remove", rationale="dead"),
    )
    f = EvaluatedFinding(candidate=cand, iac_mapping=IacMapping(mode="terraform", tf_address=address),
                         safety=SafetyEvaluation(safety_score=0.95, auto_pr_eligible=True))
    return f, res


def test_parse_command():
    assert parse_command("nice\n/snipops keep warm for Diwali until 2027-01-15") == {
        "verb": "keep", "reason": "warm for Diwali", "until": "2027-01-15"}
    assert parse_command("/SnipOps ignore")["reason"] == "no reason given"
    assert parse_command("please keep this") is None


def test_learned_rule_matches_by_id_or_address_and_expires():
    f, res = _finding()
    rule = rule_for_finding(parse_command("/snipops keep DR standby until 2027-01-01"), resource_id="i-other",
                            tf_address="aws_instance.dr", name="dr", author="priya", source="acme/infra#6")
    assert apply_team_rules([f], {"i-1": res}, [rule], NOW) == 1  # address still matches after a re-create
    assert f.safety.status is FindingStatus.IGNORED_BY_POLICY and not f.safety.manual_pr_allowed
    assert "DR standby" in f.safety.breakdown[-1].detail and "priya" in f.safety.breakdown[-1].detail
    g, res2 = _finding()
    assert apply_team_rules([g], {"i-1": res2}, [rule], datetime(2027, 2, 1, tzinfo=UTC)) == 0  # expired
    assert g.safety.status is FindingStatus.OPEN


def test_repo_rules_file(tmp_path):
    (tmp_path / ".snipops").mkdir()
    (tmp_path / ".snipops" / "intent.yaml").write_text(
        "rules:\n  - match: {name: 'dr-*', finding_type: zombie_ec2}\n    reason: DR fleet\n"
        "  - match: {name: 'x'}\n    verb: delete\n"
    )
    rules = load_repo_rules(tmp_path)
    assert len(rules) == 1 and rules[0]["verb"] == "keep" and rules[0]["source"] == ".snipops/intent.yaml"
    f, res = _finding()
    assert apply_team_rules([f], {"i-1": res}, rules, NOW) == 1
    (tmp_path / ".snipops" / "intent.yaml").write_text(":: not yaml [")
    assert load_repo_rules(tmp_path) == []
    assert load_repo_rules(None) == []


def test_counter_proposals():
    f = {"recommended_action": {"action": "resize"}, "resource_type": "ec2_instance", "monthly_savings_usd": 120}
    assert "scheduled scaling" in counter_proposal(f, "/snipops keep for the Diwali sale")
    assert "110.00 USD/mo" in counter_proposal(f, "peak season")
    assert "pilot-light" in counter_proposal(f, "warm DR standby")
    assert "intent.yaml" in counter_proposal({"recommended_action": {}}, "owned by data team")


def test_bad_or_past_until_is_an_error_not_a_forever_rule():
    from datetime import date

    today = date(2026, 12, 11)
    bad = parse_command("/snipops keep x until 2027-02-30", today)
    assert bad == {"verb": "keep", "error": bad["error"]} and "not a real date" in bad["error"]
    past = parse_command("/snipops ignore old until 2026-12-10", today)
    assert "past" in past["error"]
    assert parse_command("/snipops keep x until 2026-12-11", today)["until"] == "2026-12-11"


def test_quoted_or_code_commands_are_not_commands():
    assert parse_command("> /snipops keep quoted from someone else") is None
    assert parse_command("Use `/snipops keep <reason>` to keep it") is None
    assert parse_command("Example:\n```\n/snipops ignore demo\n```\nthanks") is None
    assert parse_command("~~~text\n/snipops keep x\n~~~") is None
    got = parse_command("> /snipops ignore no\n```\n/snipops ignore no\n```\n/snipops keep real one")
    assert got["verb"] == "keep" and got["reason"] == "real one"
