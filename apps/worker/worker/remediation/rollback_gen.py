"""Deterministic rollback script generator (SPEC §8.5).

The same inputs always produce byte-identical output (no timestamps, no randomness).
Every script: ``set -euo pipefail``, explicit region, ``shlex.quote`` on every interpolated value,
and a ``--yes`` guard so nothing runs by accident.
"""

from __future__ import annotations

import re
import shlex
from typing import Any

from worker.domain import (
    ActionKind,
    DiscoveredResource,
    EvaluatedFinding,
    ResourceType,
)

_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]")


def rollback_filename(resource_id: str) -> str:
    return f"rollback_{_SAFE_ID.sub('_', resource_id)}.sh"


def _first(*values: Any) -> str | None:
    for v in values:
        if v not in (None, ""):
            return str(v)
    return None


def _required_var(name: str, hint: str) -> str:
    # Left unquoted on purpose: shell parameter expansion with a clear error message.
    return f'"${{{name}:?{hint}}}"'


def _header(resource: DiscoveredResource, finding: EvaluatedFinding, commit_sha: str | None) -> list[str]:
    q = shlex.quote
    return [
        "#!/usr/bin/env bash",
        f"# Rollback for {finding.candidate.recommended_action.summary}",
        f"# Resource: {resource.resource_id} ({resource.resource_type.value}) in {resource.region}",
        f"# Finding: {finding.candidate.key}",
        "set -euo pipefail",
        "",
        f"REGION={q(resource.region)}",
        f"RESOURCE_ID={q(resource.resource_id)}",
        f"COMMIT_SHA={q(commit_sha or '')}",
        "",
        'if [[ "${1:-}" != "--yes" ]]; then',
        '  echo "This script reverts SnipOps change for $RESOURCE_ID in $REGION."',
        '  echo "Review it, then re-run with --yes to execute."',
        "  exit 1",
        "fi",
        "",
    ]


def _git_revert(step: int) -> list[str]:
    return [
        f"# {step}. Revert the Terraform change so state and code agree again.",
        'if [[ -n "$COMMIT_SHA" ]]; then',
        '  git revert --no-edit "$COMMIT_SHA"',
        "else",
        '  echo "No commit sha recorded; revert the merged PR from the GitHub UI." >&2',
        "fi",
        "",
    ]


def generate_rollback_script(
    *,
    finding: EvaluatedFinding,
    resource: DiscoveredResource,
    commit_sha: str | None,
    snapshot_id: str | None = None,
    ami_id: str | None = None,
) -> str:
    """Render the rollback script for ``finding``'s action."""
    q = shlex.quote
    action = finding.candidate.recommended_action
    cur = action.current
    lines = _header(resource, finding, commit_sha)
    rtype = resource.resource_type
    specs = resource.specs

    if action.action == ActionKind.RESIZE and rtype == ResourceType.RDS_INSTANCE:
        orig = _first(cur.get("instance_class"), cur.get("instance_type"), specs.get("instance_class")) or ""
        lines += _git_revert(1)
        lines += [
            "# 2. Emergency resize back to the original class (use if Terraform CI is slow).",
            f"ORIGINAL_CLASS={q(orig)}",
            'aws rds modify-db-instance --region "$REGION" --db-instance-identifier "$RESOURCE_ID" '
            '--db-instance-class "$ORIGINAL_CLASS" --apply-immediately',
        ]
    elif action.action == ActionKind.RESIZE:
        orig = _first(cur.get("instance_type"), specs.get("instance_type")) or ""
        lines += _git_revert(1)
        lines += [
            "# 2. Emergency resize back to the original type (use if Terraform CI is slow).",
            "#    The instance is stopped during the change and restarted afterwards.",
            f"ORIGINAL_TYPE={q(orig)}",
            'aws ec2 stop-instances --region "$REGION" --instance-ids "$RESOURCE_ID"',
            'aws ec2 wait instance-stopped --region "$REGION" --instance-ids "$RESOURCE_ID"',
            'aws ec2 modify-instance-attribute --region "$REGION" --instance-id "$RESOURCE_ID" '
            '--instance-type "{\\"Value\\": \\"$ORIGINAL_TYPE\\"}"',
            'aws ec2 start-instances --region "$REGION" --instance-ids "$RESOURCE_ID"',
        ]
    elif action.action == ActionKind.MODIFY_VOLUME_TYPE:
        orig = _first(cur.get("volume_type"), specs.get("volume_type"), "gp2") or "gp2"
        lines += [
            "# 1. Return the live volume to its original type.",
            f"ORIGINAL_TYPE={q(orig)}",
            'aws ec2 modify-volume --region "$REGION" --volume-id "$RESOURCE_ID" --volume-type "$ORIGINAL_TYPE"',
            "",
        ]
        lines += _git_revert(2)
    elif action.action == ActionKind.TEARDOWN and rtype == ResourceType.EBS_VOLUME:
        snap = snapshot_id or _first(cur.get("snapshot_id"), specs.get("snapshot_id"))
        lines += [
            "# 1. Recreate the volume from the pre-action snapshot.",
            f"SNAPSHOT_ID={q(snap) if snap else _required_var('SNAPSHOT_ID', 'set SNAPSHOT_ID to the pre-deletion snapshot')}",
            f"AZ={q(_first(specs.get('az')) or '')}",
            f"ORIGINAL_TYPE={q(_first(specs.get('volume_type'), cur.get('volume_type'), 'gp3') or 'gp3')}",
            'aws ec2 create-volume --region "$REGION" --snapshot-id "$SNAPSHOT_ID" '
            '--availability-zone "$AZ" --volume-type "$ORIGINAL_TYPE"',
            "",
        ]
        lines += _git_revert(2)
    elif action.action == ActionKind.TEARDOWN and rtype == ResourceType.NAT_GATEWAY:
        lines += _git_revert(1)
        lines += [
            "# 2. Re-create the NAT gateway from the reverted configuration.",
            "terraform init -input=false",
            "terraform apply -input=false -auto-approve",
        ]
    elif action.action == ActionKind.TEARDOWN and rtype == ResourceType.EIP:
        lines += [
            "# NOTE: AWS cannot guarantee the same public IP "
            f"({_first(specs.get('public_ip')) or 'unknown'}) is returned after release.",
            "# Anything that pinned the old address (allow-lists, DNS) must be updated.",
        ]
        lines += _git_revert(1)
        lines += ["terraform init -input=false", "terraform apply -input=false -auto-approve"]
    elif action.action == ActionKind.TEARDOWN and rtype == ResourceType.EC2_INSTANCE:
        ami = ami_id or _first(cur.get("ami_id"))
        lines += [
            "# 1. Launch a replacement from the pre-teardown AMI.",
            f"AMI_ID={q(ami) if ami else _required_var('AMI_ID', 'set AMI_ID to the pre-teardown AMI')}",
            f"INSTANCE_TYPE={q(_first(specs.get('instance_type'), cur.get('instance_type')) or '')}",
            f"SUBNET_ID={q(_first(specs.get('subnet_id')) or '')}",
            'aws ec2 run-instances --region "$REGION" --image-id "$AMI_ID" --instance-type "$INSTANCE_TYPE" '
            '--subnet-id "$SUBNET_ID" --count 1',
            "",
        ]
        lines += _git_revert(2)
    elif action.action == ActionKind.SCALE_TO_ZERO:
        asg = _first(cur.get("asg_name"), specs.get("asg_name"), resource.resource_id) or ""
        cap = _first(cur.get("desired_capacity"), cur.get("count"), "1") or "1"
        lines += [
            "# 1. Restore the original capacity.",
            f"ASG_NAME={q(asg)}",
            f"DESIRED_CAPACITY={q(cap)}",
            'aws autoscaling set-desired-capacity --region "$REGION" --auto-scaling-group-name "$ASG_NAME" '
            '--desired-capacity "$DESIRED_CAPACITY"',
            "",
        ]
        lines += _git_revert(2)
    elif action.action == ActionKind.SET_RETENTION:
        lines += [
            "# NOTE: log events CloudWatch already deleted under the new retention cannot be restored.",
            "# 1. Stop further expiry right away (the group keeps events forever again).",
            'aws logs delete-retention-policy --region "$REGION" --log-group-name "$RESOURCE_ID"',
            "",
        ]
        lines += _git_revert(2)
    else:
        lines += _git_revert(1)

    lines += ["", 'echo "Rollback complete for $RESOURCE_ID."', ""]
    return "\n".join(lines)
