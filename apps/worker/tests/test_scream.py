from datetime import UTC, datetime
from pathlib import Path

import pytest
from worker.domain import (
    ActionKind,
    CandidateFinding,
    EvaluatedFinding,
    FindingType,
    IacMapping,
    PatchOp,
    RecommendedAction,
    ResourceType,
    SafetyEvaluation,
    WorkloadClass,
)
from worker.remediation import patch_runner
from worker.remediation import scream as st
from worker.remediation.binaries import resolve_binary

NOW = datetime(2026, 12, 11, tzinfo=UTC)
MAIN = 'resource "aws_instance" "legacy_report" {\n  ami           = "ami-1"\n  instance_type = "m5.large"\n}\n'


def _finding(address="aws_instance.legacy_report", ftype=FindingType.ZOMBIE_EC2, plan=None):
    cand = CandidateFinding(
        resource_id="i-1", resource_type=ResourceType.EC2_INSTANCE, finding_type=ftype,
        workload_class=WorkloadClass.DEAD, detector="ec2.zombie", current_monthly_usd=70,
        projected_monthly_usd=0, monthly_savings_usd=70,
        recommended_action=RecommendedAction(action=ActionKind.TEARDOWN, summary="remove", rationale="dead"),
    )
    ops = plan if plan is not None else [PatchOp(op="remove_block", file="main.tf", block_type="resource",
                                                 block_labels=["aws_instance", "legacy_report"])]
    return EvaluatedFinding(candidate=cand, iac_mapping=IacMapping(mode="terraform", tf_address=address, patch_plan=ops),
                            safety=SafetyEvaluation(safety_score=0.95))


def test_support_rules():
    assert st.unsupported_reason(_finding()) is None
    assert "module" in st.unsupported_reason(_finding("module.app.aws_instance.x"))
    assert "loop" in st.unsupported_reason(_finding('aws_instance.x["a"]'))
    assert "zombie" in st.unsupported_reason(_finding(ftype=FindingType.RIGHTSIZE_EC2))
    assert "single" in st.unsupported_reason(_finding(plan=[]))


@pytest.mark.skipif(resolve_binary("hcl-patcher") is None, reason="hcl-patcher not built")
def test_stop_then_finish_on_a_real_file(tmp_path: Path):
    (tmp_path / "main.tf").write_text(MAIN)
    f = _finding()
    stop = patch_runner.run_patch(st.stop_plan(f, wait_days=14, now=NOW), tmp_path, dry_run=False)
    assert stop.success, stop.error
    text = (tmp_path / "main.tf").read_text()
    assert 'resource "aws_ec2_instance_state" "snipops_scream_legacy_report"' in text
    assert "instance_id = aws_instance.legacy_report.id" in text and 'state       = "stopped"' in text
    assert "after 2026-12-25" in text and text.startswith(MAIN)  # original block untouched
    done = patch_runner.run_patch(st.finish_plan(f), tmp_path, dry_run=False)
    assert done.success, done.error
    assert "aws_instance" not in (tmp_path / "main.tf").read_text() if (tmp_path / "main.tf").exists() else True


def test_sections_and_rollback():
    assert "14 days" in st.stop_section(wait_days=14, now=NOW)
    assert "since 2026-12-11" in st.finish_section(stopped_at=NOW, wait_days=14)
    rb = st.stop_rollback("i-1", "us-east-1", "abc123")
    assert "git revert --no-edit abc123" in rb and "start-instances" in rb


def test_demo_sandbox_stops_instance_after_scream_merge():
    import asyncio

    from worker.providers.demo_sandbox import DemoSandboxProvider

    base = DemoSandboxProvider(now=NOW)
    region = base.REGIONS[0]
    raw = asyncio.run(base.list_ec2_instances(region))
    flat = [x for i in raw for x in (i.get("Instances") or [i])]
    target = flat[0]["InstanceId"]
    demo = DemoSandboxProvider(now=NOW, applied_changes={target: {"scream_stop": True}})
    after = [x for i in asyncio.run(demo.list_ec2_instances(region)) for x in (i.get("Instances") or [i])]
    states = {x["InstanceId"]: x["State"]["Name"] for x in after}
    assert states[target] == "stopped"


STOP_BLOCK = (MAIN + '\nresource "aws_ec2_instance_state" "snipops_scream_legacy_report" {\n'
              '  instance_id = aws_instance.legacy_report.id\n  state       = "stopped"\n}\n')


def test_missing_stop_block_fails_live_and_is_skipped_in_demo(tmp_path: Path):
    (tmp_path / "main.tf").write_text(MAIN)
    ops = st.finish_plan(_finding())
    with pytest.raises(st.StopBlockMissingError, match="may have been reverted"):
        st.drop_missing_state_block(ops, tmp_path, simulated=False)
    kept, removes = st.drop_missing_state_block(ops, tmp_path, simulated=True)
    assert [o.block_labels[0] for o in kept] == ["aws_instance"] and removes is False
    (tmp_path / "main.tf").write_text(STOP_BLOCK)
    for simulated in (False, True):
        kept, removes = st.drop_missing_state_block(ops, tmp_path, simulated=simulated)
        assert len(kept) == 2 and removes is True


def test_finish_section_only_claims_what_it_removes():
    assert "and the temporary stop block" in st.finish_section(stopped_at=NOW, wait_days=14)
    demo = st.finish_section(stopped_at=NOW, wait_days=14, removes_stop_block=False)
    assert "stop block in the code to remove" in demo and "and the temporary stop block" not in demo


def _service_finding():
    f = _finding()
    return f.model_copy(update={"iac_mapping": f.iac_mapping.model_copy(update={"file_path": "main.tf"})})


@pytest.mark.skipif(resolve_binary("hcl-patcher") is None, reason="hcl-patcher not built")
@pytest.mark.parametrize(("content", "simulated", "outcome"), [
    (MAIN, False, "refused"),
    (MAIN, True, "instance only"),
    (STOP_BLOCK, False, "both"),
])
async def test_finish_stage_on_a_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content, simulated, outcome):
    import sys

    sys.path.insert(0, str(Path(__file__).parent))
    from remediation_fixtures import LocalBareVCS, make_bare_repo, make_resource
    from worker.remediation import service

    monkeypatch.setenv("SNIPOPS_SANDBOX_ROOT", str(tmp_path / "sandbox"))
    vcs = LocalBareVCS(make_bare_repo(tmp_path, {"main.tf": content}))
    scream = {"stage": "finish", "wait_days": 14, "stopped_at": NOW, "simulated": simulated}
    kwargs = dict(vcs=vcs, resource=make_resource(rid="i-1"), finding=_service_finding(), repo_full_name="a/b",
                  base_branch="main", now=NOW, scream=scream)
    if outcome == "refused":
        with pytest.raises(service.RemediationNotAllowedError, match="stop block not found on the base branch"):
            await service.remediate_finding(**kwargs)
        assert vcs.created == []  # no PR opened
        return
    res = await service.remediate_finding(**kwargs)
    body = vcs.created[-1]["body"]
    assert 'aws_instance" "legacy_report"' in res.unified_diff
    if outcome == "both":
        assert "aws_ec2_instance_state" in res.unified_diff and "and the temporary stop block" in body
    else:
        assert "aws_ec2_instance_state" not in res.unified_diff and "no stop block in the code" in body
