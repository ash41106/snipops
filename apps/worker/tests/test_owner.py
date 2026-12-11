import asyncio

from worker.iac.owner import (
    detect_owner,
    owner_from_cloudtrail,
    owner_from_codeowners,
    owner_from_commits,
    owner_from_tags,
    owner_markdown,
)

CODEOWNERS = """
# global default
*                @acme/platform
/modules/disk/   @acme/storage @priya
*.tfvars         @acme/finops
"""


def test_tags_win_and_are_case_insensitive():
    assert owner_from_tags({"Owner": "payments-team"})["who"] == "payments-team"
    assert owner_from_tags({"Name": "x"}) is None


def test_codeowners_last_matching_rule_wins():
    assert owner_from_codeowners(CODEOWNERS, "modules/disk/main.tf")["who"] == "@acme/storage @priya"
    assert owner_from_codeowners(CODEOWNERS, "envs/prod/prod.tfvars")["who"] == "@acme/finops"
    assert owner_from_codeowners(CODEOWNERS, "main.tf")["who"] == "@acme/platform"
    assert owner_from_codeowners("# nothing\n", "main.tf") is None


def test_most_frequent_recent_committer():
    commits = [{"author": "priya"}, {"author": "ravi"}, {"author": "priya"}]
    got = owner_from_commits(commits, "main.tf")
    assert got["who"] == "priya" and "2 of the last 3" in got["detail"]


def test_cloudtrail_creator_is_earliest_create_event():
    events = [
        {"EventName": "ModifyVolume", "Username": "bot", "EventTime": "2026-12-02T00:00:00Z"},
        {"EventName": "CreateVolume", "Username": "ex-intern", "EventTime": "2026-11-01T00:00:00Z"},
    ]
    got = owner_from_cloudtrail(events)
    assert got["who"] == "ex-intern" and got["detail"] == "CreateVolume on 2026-11-01"


class _Vcs:
    async def get_recent_commits(self, repo, path, limit=5):
        return [{"author": "priya"}]


def test_detect_owner_orders_signals(tmp_path):
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "CODEOWNERS").write_text(CODEOWNERS)
    got = asyncio.run(
        detect_owner(
            tags={},
            repo_dir=tmp_path,
            file_path="modules/disk/main.tf",
            vcs=_Vcs(),
            repo_full_name="acme/infra",
            cloudtrail_events=[{"EventName": "CreateVolume", "Username": "ex-intern", "EventTime": "2026-11-01"}],
        )
    )
    assert [s["source"] for s in got["signals"]] == ["codeowners", "git", "cloudtrail"]
    assert "Suggested reviewer: **@acme/storage @priya**" in owner_markdown(got)


def test_detect_owner_none_without_signals():
    got = asyncio.run(
        detect_owner(tags=None, repo_dir=None, file_path=None, vcs=None, repo_full_name=None, cloudtrail_events=[])
    )
    assert got is None


def test_codeowners_star_stays_in_one_segment_and_double_star_crosses():
    from worker.iac.owner import _codeowners_match as m

    assert m("/envs/*.tf", "envs/main.tf")
    assert not m("/envs/*.tf", "envs/prod/main.tf")
    assert m("envs/*", "envs/main.tf") and not m("envs/*", "envs/prod/main.tf")
    assert m("/envs/**/main.tf", "envs/prod/eu/main.tf") and m("/envs/**/main.tf", "envs/main.tf")
    assert m("**/main.tf", "a/b/main.tf") and m("**/main.tf", "main.tf")
    assert m("/envs/**", "envs/prod/x.tf") and not m("/envs/**", "other/envs/x.tf")
    assert m("*.tf", "a/b/c.tf") and m("*", "anything/at/all")
    assert m("modules/", "modules/x/main.tf") and m("modules/", "infra/modules/x/main.tf")
    assert not m("/modules/", "infra/modules/x/main.tf")
    assert not m("env?/main.tf", "envs/x/main.tf") and m("env?/main.tf", "envs/main.tf")


def test_commit_owner_skips_bots():
    from worker.iac.owner import owner_from_commits

    commits = [{"author": "snipops[bot]"}] * 5 + [{"author": "dependabot[bot]"}] * 3 + [
        {"author": "Priya"}, {"author": "Priya"}, {"author": "Sam"}]
    out = owner_from_commits(commits, "main.tf")
    assert out is not None and out["who"] == "Priya" and "of the last 3 commits" in out["detail"]
    assert owner_from_commits([{"author": "snipops[bot]"}, {"author": "SnipOps"}], "main.tf") is None


def test_cloudtrail_creator_skips_root_service_roles_and_ci():
    import json

    def ev(user, t, extra=None):
        e = {"EventName": "RunInstances", "Username": user, "EventTime": t}
        if extra:
            e["CloudTrailEvent"] = json.dumps({"userIdentity": extra})
        return e

    events = [
        ev("root", "2026-01-01"),
        ev("AWSServiceRoleForAutoScaling", "2026-01-02"),
        ev("terraform-apply-1234", "2026-01-03"),
        ev("GitHubActions", "2026-01-04"),
        ev("i-session", "2026-01-05", {"type": "AssumedRole",
                                       "sessionContext": {"sessionIssuer": {"userName": "ci-deploy-role"}}}),
        ev("anything", "2026-01-06", {"type": "Root"}),
        ev("priya@acme.com", "2026-01-07"),
    ]
    out = owner_from_cloudtrail(events)
    assert out is not None and out["who"] == "priya@acme.com"
    assert owner_from_cloudtrail(events[:-1]) is None
    assert owner_from_cloudtrail([ev("cicero", "2026-01-01")])["who"] == "cicero"  # "ci" only as a word
