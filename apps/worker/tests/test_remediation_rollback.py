from __future__ import annotations

import subprocess
import shutil
from pathlib import Path

import pytest

from remediation_fixtures import make_finding, make_resource
from worker.domain import ActionKind, ResourceType
from worker.remediation.rollback_gen import generate_rollback_script, rollback_filename

GOLDEN = Path(__file__).parent / "golden"


def _gen(**kw):
    return generate_rollback_script(commit_sha="abc1234", **kw)


def test_filename() -> None:
    assert rollback_filename("i-0abc123") == "rollback_i-0abc123.sh"
    assert rollback_filename("a/b c") == "rollback_a_b_c.sh"


def test_gp2_to_gp3_golden() -> None:
    f = make_finding(action=ActionKind.MODIFY_VOLUME_TYPE, rtype=ResourceType.EBS_VOLUME, rid="vol-0f00",
                     current={"volume_type": "gp2"}, target={"volume_type": "gp3"})
    r = make_resource(ResourceType.EBS_VOLUME, "vol-0f00", volume_type="gp2")
    script = _gen(finding=f, resource=r)
    assert script == _gen(finding=f, resource=r)  # deterministic
    assert script == (GOLDEN / "rollback_gp2_to_gp3.sh").read_text(encoding="utf-8")


def test_ec2_resize() -> None:
    s = _gen(finding=make_finding(), resource=make_resource())
    assert s.startswith("#!/usr/bin/env bash")
    assert "set -euo pipefail" in s and "REGION=us-east-1" in s
    assert "ORIGINAL_TYPE=m5.2xlarge" in s
    for cmd in ("stop-instances", "modify-instance-attribute", "start-instances", 'git revert --no-edit "$COMMIT_SHA"'):
        assert cmd in s
    assert '"${1:-}" != "--yes"' in s


def test_rds_resize() -> None:
    f = make_finding(rtype=ResourceType.RDS_INSTANCE, rid="orders-db", current={"instance_class": "db.r5.2xlarge"})
    s = _gen(finding=f, resource=make_resource(ResourceType.RDS_INSTANCE, "orders-db"))
    assert "aws rds modify-db-instance" in s and "--apply-immediately" in s
    assert "ORIGINAL_CLASS=db.r5.2xlarge" in s


def test_ebs_deletion_uses_snapshot_and_az() -> None:
    f = make_finding(action=ActionKind.TEARDOWN, rtype=ResourceType.EBS_VOLUME, rid="vol-1",
                     pre_actions=["aws ec2 create-snapshot ... snap-0123abc"])
    r = make_resource(ResourceType.EBS_VOLUME, "vol-1", volume_type="gp3", az="us-east-1b")
    s = _gen(finding=f, resource=r, snapshot_id="snap-0123abc")
    assert "aws ec2 create-volume" in s and "SNAPSHOT_ID=snap-0123abc" in s
    assert "AZ=us-east-1b" in s and "ORIGINAL_TYPE=gp3" in s
    s2 = _gen(finding=f, resource=r)
    assert "${SNAPSHOT_ID:?" in s2


def test_nat_eip_instance_scale() -> None:
    nat = _gen(finding=make_finding(action=ActionKind.TEARDOWN, rtype=ResourceType.NAT_GATEWAY),
               resource=make_resource(ResourceType.NAT_GATEWAY, "nat-1"))
    assert "terraform apply" in nat and "git revert" in nat
    eip = _gen(finding=make_finding(action=ActionKind.TEARDOWN, rtype=ResourceType.EIP),
               resource=make_resource(ResourceType.EIP, "eipalloc-1", public_ip="203.0.113.5"))
    assert "cannot guarantee" in eip and "203.0.113.5" in eip
    ec2 = _gen(finding=make_finding(action=ActionKind.TEARDOWN), resource=make_resource(), ami_id="ami-0aa11")
    assert "aws ec2 run-instances" in ec2 and "AMI_ID=ami-0aa11" in ec2
    sc = _gen(finding=make_finding(action=ActionKind.SCALE_TO_ZERO, current={"asg_name": "web", "desired_capacity": 4}),
              resource=make_resource())
    assert "set-desired-capacity" in sc and "DESIRED_CAPACITY=4" in sc


def test_shell_quoting_neutralises_injection() -> None:
    f = make_finding(current={"instance_type": "x; rm -rf /"})
    s = _gen(finding=f, resource=make_resource())
    assert "ORIGINAL_TYPE='x; rm -rf /'" in s


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash not available")
def test_script_is_valid_bash_and_guarded(tmp_path: Path) -> None:
    p = tmp_path / "r.sh"
    p.write_text(_gen(finding=make_finding(), resource=make_resource()), encoding="utf-8", newline="\n")
    assert subprocess.run(["bash", "-n", str(p)]).returncode == 0
    run = subprocess.run(["bash", str(p)], capture_output=True, text=True)
    assert run.returncode == 1 and "--yes" in run.stdout
