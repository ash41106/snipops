from __future__ import annotations

from pathlib import Path

import pytest
from remediation_fixtures import MAIN_TF
from worker.domain import PatchOp
from worker.remediation import patch_runner
from worker.remediation.binaries import resolve_binary

needs_patcher = pytest.mark.skipif(resolve_binary("hcl-patcher") is None, reason="hcl-patcher not built")

OP = PatchOp(op="update_attribute", file="main.tf", block_labels=["aws_instance", "api_worker"],
             attr="instance_type", value='"m6i.large"')


def test_binary_resolution_env_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "tf-bin"
    fake.write_text("x")
    monkeypatch.setenv("SNIPOPS_TERRAFORM_BIN", str(fake))
    assert resolve_binary("terraform") == str(fake)
    monkeypatch.setenv("SNIPOPS_TERRAFORM_BIN", str(tmp_path / "missing"))
    assert resolve_binary("terraform") != str(tmp_path / "missing")


def test_missing_binary_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(patch_runner, "resolve_binary", lambda name: None)
    with pytest.raises(patch_runner.PatchRunnerError) as ei:
        patch_runner.run_patch([OP], tmp_path, dry_run=True)
    assert ei.value.code == "binary_missing"


def test_failure_payload_becomes_preview(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        patch_runner, "_call",
        lambda *a, **k: {"success": False, "error": {"code": "block_not_found", "message": "nope"}},
    )
    prev = patch_runner.run_patch([OP], tmp_path, dry_run=True)
    assert not prev.success and "block_not_found" in (prev.error or "")


@needs_patcher
def test_real_dry_run_and_apply(tmp_path: Path) -> None:
    (tmp_path / "main.tf").write_text(MAIN_TF, encoding="utf-8", newline="\n")
    dry = patch_runner.run_patch([OP], tmp_path, dry_run=True)
    assert dry.success, dry.error
    assert "m6i.large" in dry.unified_diff and dry.files_changed
    assert "m5.2xlarge" in (tmp_path / "main.tf").read_text(encoding="utf-8")  # untouched
    applied = patch_runner.run_patch([OP], tmp_path, dry_run=False)
    assert applied.success and "m6i.large" in (tmp_path / "main.tf").read_text(encoding="utf-8")


@needs_patcher
async def test_real_async_missing_block(tmp_path: Path) -> None:
    (tmp_path / "main.tf").write_text(MAIN_TF, encoding="utf-8", newline="\n")
    bad = OP.model_copy(update={"block_labels": ["aws_instance", "nope"]})
    prev = await patch_runner.run_patch_async([bad], tmp_path, dry_run=True)
    assert not prev.success and prev.error


def test_orphaned_references_from_the_patcher_are_parsed(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The Go CLI reports ``file`` / ``block``; a teardown with leftover references must not crash."""
    from worker.remediation import patch_runner

    reply = {
        "success": True, "unified_diff": "", "files": ["envs/prod/dr.tf"], "lines_changed": 3,
        "orphaned_references": [{
            "file": "envs/prod/dr.tf", "line": 40, "column": 14, "expression": "aws_instance.dr_standby.private_ip",
            "address": "aws_instance.dr_standby", "block": "aws_route53_record.checkout_secondary",
        }],
    }
    monkeypatch.setattr(patch_runner, "_call", lambda *_: reply)
    preview = patch_runner.run_patch([], tmp_path, dry_run=True)
    [ref] = preview.orphaned_references
    assert (ref.file_path, ref.line, ref.block_address) == (
        "envs/prod/dr.tf", 40, "aws_route53_record.checkout_secondary")
