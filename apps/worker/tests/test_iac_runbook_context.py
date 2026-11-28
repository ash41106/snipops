"""Verified Ops Runbooks (syntax, safety guards) and ``build_iac_context`` wiring."""

from __future__ import annotations

import asyncio
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
from iac_fixtures import DEMO_DIR, NOW, demo_resources, make_finding
from worker.domain import DiscoveredResource, FindingType, ScanConfig
from worker.iac import build_iac_context, generate_runbook, generate_snapshot_batch_runbook, map_finding
from worker.providers.demo_sandbox import DemoSandboxProvider

F = FindingType
BASH = shutil.which("bash")

RUNBOOK_CASES: list[tuple[str, FindingType, dict[str, Any], tuple[str, ...]]] = [
    (
        "vol-0b8d4f0a2c6e30004",
        F.UNATTACHED_EBS,
        {},
        ("create-snapshot", "wait snapshot-completed", "delete-volume"),
    ),
    (
        "eipalloc-0a1b2c3d4e5f60103",
        F.UNASSOCIATED_EIP,
        {},
        ("release-address", "allocate-address --domain vpc"),
    ),
    (
        "acme-staging-loadtest-pg",
        F.IDLE_RDS,
        {},
        ("create-db-snapshot", "db-snapshot-available", "stop-db-instance"),
    ),
    ("snap-0d4e5f6a7b8c90201", F.STALE_SNAPSHOT, {}, ("describe-images", "delete-snapshot")),
    (
        "i-0a3f9c27e41b6d801",
        F.ZOMBIE_EC2,
        {},
        ("create-image", "disableApiTermination", "terminate-instances"),
    ),
    (
        "i-0f8a92b1c3d4e5f60",
        F.RIGHTSIZE_EC2,
        {"instance_type": "m6i.large"},
        ("modify-instance-attribute", "Value=$want"),
    ),
    (
        "acme-prod-orders-replica-1",
        F.RIGHTSIZE_RDS,
        {"instance_class": "db.r5.4xlarge"},
        ("modify-db-instance",),
    ),
    (
        "vol-0c1d2e3f4a5b60016",
        F.GP2_TO_GP3,
        {"volume_type": "gp3", "iops": 6000, "throughput": 250},
        ("modify-volume", "--iops 6000 --throughput 250"),
    ),
    ("nat-0c4e9a7b2d1f30a01", F.IDLE_NAT, {}, ("delete-route", "delete-nat-gateway", "create-nat-gateway")),
]


@pytest.fixture(scope="module")
def resources() -> dict[str, DiscoveredResource]:
    return asyncio.run(demo_resources())


def _bash_syntax(script: str, tmp_path: Path) -> None:
    if BASH is None:
        pytest.skip("bash not available")
    path = tmp_path / "runbook.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    proc = subprocess.run([BASH, "-n", path.as_posix()], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize("rid,ft,target,needles", RUNBOOK_CASES, ids=[f"{c[1].value}" for c in RUNBOOK_CASES])
def test_runbook_content_and_syntax(
    resources: dict[str, DiscoveredResource],
    tmp_path: Path,
    rid: str,
    ft: FindingType,
    target: dict[str, Any],
    needles: tuple[str, ...],
) -> None:
    res = resources[rid]
    script = generate_runbook(res, make_finding(res, ft, target=target), now=NOW)
    assert script is not None
    assert script.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in script
    assert 'DRY_RUN="${DRY_RUN:-1}"' in script  # mutations only printed unless DRY_RUN=0
    assert 'ACTION="${1:-preflight}"' in script  # read-only by default
    for fn in ("preflight()", "backup()", "change()", "rollback()"):
        assert fn in script
    for needle in needles:
        assert needle in script, needle
    assert f"REGION={res.region}" in script
    _bash_syntax(script, tmp_path)


def test_delete_requires_backup_first(resources: dict[str, DiscoveredResource]) -> None:
    res = resources["vol-0b8d4f0a2c6e30004"]
    script = generate_runbook(res, make_finding(res, F.UNATTACHED_EBS), now=NOW) or ""
    change = script[script.index("change() {") :]
    assert change.index("backup_snapshot_id") < change.index("delete-volume")
    assert "refusing to delete" in change
    assert "existing_backup" in script  # idempotent: reuses a SnipOps snapshot


def test_rds_runbook_never_deletes(resources: dict[str, DiscoveredResource]) -> None:
    res = resources["acme-staging-loadtest-pg"]
    script = generate_runbook(res, make_finding(res, F.IDLE_RDS), now=NOW) or ""
    assert "delete-db-instance" not in script
    assert "snipops-acme-staging-loadtest-pg-20261128" in script


def test_bursty_has_no_runbook(resources: dict[str, DiscoveredResource]) -> None:
    res = resources["i-0d2a6b9c8e7f10a42"]
    assert generate_runbook(res, make_finding(res, F.BURSTY_EC2_ADVISORY)) is None


def test_shell_injection_is_quoted(resources: dict[str, DiscoveredResource], tmp_path: Path) -> None:
    res = resources["vol-0b8d4f0a2c6e30004"].model_copy(
        update={"tags": {"Name": "x'; rm -rf / #", "team": "$(whoami)"}}
    )
    script = generate_runbook(res, make_finding(res, F.UNATTACHED_EBS), now=NOW) or ""
    rollback = script[script.index("rollback() {") :]
    tag_line = next(line for line in rollback.splitlines() if "--tag-specifications" in line).strip()
    tokens = shlex.split(tag_line)
    assert tokens[0] == "--tag-specifications" and len(tokens) == 2  # one literal argument
    assert "$(whoami)" in tokens[1] and "rm -rf" in tokens[1]
    _bash_syntax(script, tmp_path)


def test_snapshot_batch_runbook(resources: dict[str, DiscoveredResource], tmp_path: Path) -> None:
    pairs = [
        (resources[s], make_finding(resources[s], F.STALE_SNAPSHOT, savings=s_))
        for s, s_ in (("snap-0d4e5f6a7b8c90201", 400.0), ("snap-0d4e5f6a7b8c90202", 300.0))
    ]
    script = generate_snapshot_batch_runbook(pairs, now=NOW)
    assert "SNAPSHOTS=(snap-0d4e5f6a7b8c90201 snap-0d4e5f6a7b8c90202)" in script
    assert "$700.00/month" in script
    _bash_syntax(script, tmp_path)
    with pytest.raises(ValueError):
        generate_snapshot_batch_runbook([pairs[0], (resources["snap-0d4e5f6a7b8c90203"], pairs[0][1])])


# ------------------------------------------------------------------------------ build_iac_context


class _DirVCS:
    """Offline VCS double: "clones" by copying the demo repository."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, str]] = []

    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None:
        self.calls.append((repo_full_name, branch, target_dir))
        if self.fail:
            raise RuntimeError("clone refused")
        await asyncio.to_thread(shutil.copytree, DEMO_DIR / "sample-infra-repo", target_dir)


def _config(**kw: Any) -> ScanConfig:
    base: dict[str, Any] = {
        "account_id": DemoSandboxProvider.ACCOUNT_ID,
        "regions": list(DemoSandboxProvider.REGIONS),
        "now": NOW,
        "tf_state_bucket": DemoSandboxProvider.STATE_BUCKET,
        "repo_full_name": DemoSandboxProvider.REPO_FULL_NAME,
        "is_demo": True,
    }
    base.update(kw)
    return ScanConfig(**base)


async def test_build_context_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resources: dict[str, DiscoveredResource]
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("SNIPOPS_ANTHROPIC_API_KEY", raising=False)
    vcs = _DirVCS()
    ctx = await build_iac_context(
        cloud=DemoSandboxProvider(DEMO_DIR, now=NOW),
        vcs=vcs,  # type: ignore[arg-type]
        config=_config(),
        workspace_dir=tmp_path,
    )
    assert vcs.calls == [("acme-corp/infrastructure", "main", str(tmp_path / "repo"))]
    assert ctx.repo_dir == tmp_path / "repo"
    assert ctx.llm is None
    assert ctx.state_index is not None and 'aws_instance.worker["analytics"]' in ctx.state_index.addresses
    assert ctx.ast_index is not None and "envs/prod/terraform.tfvars" in ctx.ast_index.docs
    assert ctx.warnings == []
    res = resources["i-0c5e8f1a2b3d4c705"]
    m = await map_finding(
        ctx,
        res,
        make_finding(
            res,
            F.RIGHTSIZE_EC2,
            current={"instance_type": "m5.2xlarge"},
            target={"instance_type": "m6i.large"},
        ),
    )
    assert (m.tier, m.resolver, m.patch_plan[0].file) == (3, "heuristic", "envs/prod/terraform.tfvars")


async def test_build_context_degrades(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, resources: dict[str, DiscoveredResource]
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-used")
    ctx = await build_iac_context(
        cloud=DemoSandboxProvider(DEMO_DIR, now=NOW),
        vcs=_DirVCS(fail=True),  # type: ignore[arg-type]
        config=_config(llm_enabled=False),
        workspace_dir=tmp_path,
    )
    assert ctx.llm is None  # disabled by config even with a key
    assert ctx.repo_dir is None
    assert any("unavailable" in w for w in ctx.warnings)
    res = resources["i-0f8a92b1c3d4e5f60"]
    m = await map_finding(ctx, res, make_finding(res, F.RIGHTSIZE_EC2, target={"instance_type": "m6i.large"}))
    assert (m.mode, m.tier, m.tf_address, m.file_path, m.patch_plan) == (
        "terraform",
        1,
        "aws_instance.api_worker",
        None,
        [],
    )

    no_state = await build_iac_context(
        cloud=DemoSandboxProvider(DEMO_DIR, now=NOW),
        vcs=None,
        config=_config(tf_state_bucket="missing-bucket"),
        workspace_dir=tmp_path,
    )
    assert any("no .tfstate" in w for w in no_state.warnings)
