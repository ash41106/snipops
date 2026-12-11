from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from remediation_fixtures import NOW, LocalBareVCS, git, make_bare_repo, make_finding, make_resource
from worker.domain import PatchPreview, ValidationReport, ValidationStep
from worker.remediation import service
from worker.remediation.binaries import resolve_binary
from worker.remediation.fs import rmtree_force


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "sandbox"
    monkeypatch.setenv("SNIPOPS_SANDBOX_ROOT", str(root))
    return root


def _fake_patch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(ops, repo_root, *, dry_run):  # type: ignore[no-untyped-def]
        p = Path(repo_root) / ops[0].file
        text = p.read_text(encoding="utf-8")
        new = text.replace('"m5.2xlarge"', '"m6i.large"')
        if not dry_run:
            p.write_text(new, encoding="utf-8", newline="\n")
        return PatchPreview(success=True, unified_diff="-m5.2xlarge\n+m6i.large", files_changed=[ops[0].file],
                            lines_changed=2)
    monkeypatch.setattr(service, "run_patch_async", fake)


def _report(ok: bool) -> ValidationReport:
    return ValidationReport(passed=ok, runner="local", steps=[
        ValidationStep(name="terraform_fmt", status="passed" if ok else "failed", runner="local")])


def _workspaces(sandbox: Path) -> list[Path]:
    return list(sandbox.iterdir()) if sandbox.exists() else []


async def test_success_creates_branch_commit_pr_and_cleans(tmp_path: Path, sandbox: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_patch(monkeypatch)

    async def ok(repo_dir, files):  # type: ignore[no-untyped-def]
        return _report(True)
    monkeypatch.setattr(service, "validate_workspace", ok)
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    res = await service.remediate_finding(
        vcs=vcs, resource=make_resource(), finding=make_finding(), repo_full_name="acme/infra",
        base_branch="main", now=NOW, actor_email="dev@acme.test")
    assert res.branch_name == "finops/remediate-i-0abc123-20260310-120000"
    assert res.commit_sha and res.validation.passed and res.pr_number == 7 and res.pr_state == "open"
    assert "rollback_" not in res.rollback_script and "git revert --no-edit" in res.rollback_script
    assert res.commit_sha in res.rollback_script
    assert "## Executive Savings Summary" in res.pr_body_markdown and res.pr_title.startswith("finops: resize")
    assert res.workspace_cleaned and not _workspaces(sandbox)
    assert not os.path.exists(Path(vcs.clone_targets[0]).parent)
    # branch landed in origin with the bot as author and the patched content
    assert git(["log", "-1", "--format=%an <%ae>", res.branch_name], vcs.bare) == "snipops[bot] <bot@snipops.dev>"
    shown = subprocess.run(["git", "show", f"{res.branch_name}:envs/prod/main.tf"], cwd=vcs.bare,
                           capture_output=True, text=True, check=True).stdout
    assert "m6i.large" in shown
    assert "Requested-by: dev@acme.test" in git(["log", "-1", "--format=%B", res.branch_name], vcs.bare)


async def test_validation_failure_raises_and_cleans(tmp_path: Path, sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_patch(monkeypatch)

    async def bad(repo_dir, files):  # type: ignore[no-untyped-def]
        return _report(False)
    monkeypatch.setattr(service, "validate_workspace", bad)
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    with pytest.raises(service.RemediationValidationError) as ei:
        await service.remediate_finding(vcs=vcs, resource=make_resource(), finding=make_finding(),
                                        repo_full_name="acme/infra", base_branch="main", now=NOW)
    assert not ei.value.report.passed
    assert not _workspaces(sandbox) and not vcs.created
    assert not os.path.exists(Path(vcs.clone_targets[0]).parent)


async def test_patch_failure_cleans(tmp_path: Path, sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fail(ops, repo_root, *, dry_run):  # type: ignore[no-untyped-def]
        return PatchPreview(success=False, error="block_not_found: x")
    monkeypatch.setattr(service, "run_patch_async", fail)
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    with pytest.raises(service.RemediationPatchError):
        await service.remediate_finding(vcs=vcs, resource=make_resource(), finding=make_finding(),
                                        repo_full_name="a/b", base_branch="main", now=NOW)
    assert not _workspaces(sandbox)


@pytest.mark.parametrize("kwargs", [{"automatable": False}, {"mode": "clickops"}, {"plan": []}])
async def test_refuses_non_remediable(tmp_path: Path, sandbox: Path, kwargs: dict) -> None:  # type: ignore[type-arg]
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    with pytest.raises(service.RemediationNotAllowedError):
        await service.remediate_finding(vcs=vcs, resource=make_resource(), finding=make_finding(**kwargs),
                                        repo_full_name="a/b", base_branch="main", now=NOW)
    assert not vcs.clone_targets


async def test_preview_patch_cleans_and_dry_runs(tmp_path: Path, sandbox: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_patch(monkeypatch)
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    prev = await service.preview_patch(vcs=vcs, mapping=make_finding().iac_mapping, repo_full_name="a/b",
                                       base_branch="main")
    assert prev.success and "m6i.large" in prev.unified_diff
    assert not _workspaces(sandbox)
    empty = await service.preview_patch(vcs=vcs, mapping=make_finding(mode="clickops").iac_mapping,
                                        repo_full_name="a/b", base_branch="main")
    assert not empty.success


def test_rmtree_force_handles_readonly(tmp_path: Path) -> None:
    d = tmp_path / "x" / ".git"
    d.mkdir(parents=True)
    f = d / "obj"
    f.write_text("a")
    os.chmod(f, 0o444)
    assert rmtree_force(tmp_path / "x")


@pytest.mark.skipif(resolve_binary("hcl-patcher") is None, reason="hcl-patcher not built")
async def test_real_patcher_end_to_end(tmp_path: Path, sandbox: Path) -> None:
    vcs = LocalBareVCS(make_bare_repo(tmp_path))
    res = await service.remediate_finding(vcs=vcs, resource=make_resource(), finding=make_finding(),
                                          repo_full_name="a/b", base_branch="main", now=NOW)
    assert res.commit_sha and res.workspace_cleaned and "m6i.large" in res.unified_diff
    assert not _workspaces(sandbox)


DEMO = Path(__file__).resolve().parents[3] / "demo-data" / "sample-infra-repo"


def _demo_vcs_cls():  # type: ignore[no-untyped-def]
    try:
        from worker.providers.demo_vcs import DemoVCSProvider
    except ImportError:
        return None
    return DemoVCSProvider


@pytest.mark.skipif(resolve_binary("hcl-patcher") is None or _demo_vcs_cls() is None or not DEMO.exists(),
                    reason="needs hcl-patcher, DemoVCSProvider and the sample repo")
async def test_demo_vcs_integration_api_worker(sandbox: Path) -> None:
    from worker.domain import PatchOp

    cls = _demo_vcs_cls()
    vcs = cls()  # type: ignore[misc]
    candidates = list(DEMO.rglob("*.tf"))
    target = next((p for p in candidates if 'resource "aws_instance" "api_worker"' in p.read_text(encoding="utf-8")), None)
    if target is None:
        pytest.skip("sample repo has no aws_instance.api_worker")
    rel = target.relative_to(DEMO).as_posix()
    plan = [PatchOp(op="update_attribute", file=rel, block_labels=["aws_instance", "api_worker"],
                    attr="instance_type", value='"m6i.large"')]
    finding = make_finding(plan=plan)
    res = await service.remediate_finding(vcs=vcs, resource=make_resource(), finding=finding,
                                          repo_full_name=cls.REPO_FULL_NAME, base_branch="main", now=NOW)
    assert res.pr_state in ("open", "simulated_open") and res.workspace_cleaned
    assert "m6i.large" in res.unified_diff
    assert not _workspaces(sandbox)
