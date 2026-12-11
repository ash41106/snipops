"""Scream test: stop first, wait, then delete, all through reviewed Terraform pull requests.

Deleting a "dead" server is where teams freeze: what if a monthly job or a forgotten caller still
needs it? A scream test makes the decision reversible:

1. **Stop PR**: appends an ``aws_ec2_instance_state`` block (``state = "stopped"``) next to the
   instance. Merging and applying stops it; the disk stays, so starting it again is a ``git revert``.
2. **Wait**: ``wait_days`` (default 14). If anyone needs the server back ("screams"), they revert the
   PR or start it; the next scan then sees it running and SnipOps will not offer the delete.
3. **Delete PR**: after a quiet wait, removes the instance block *and* the state block together.

Scope: zombie EC2 instances that are a single, top-level ``aws_instance`` (no ``count`` /
``for_each`` instance and no module), because only then does one appended block address exactly
that server. Everything else keeps the normal flow.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from worker.domain import EvaluatedFinding, FindingType, PatchOp

DEFAULT_WAIT_DAYS = 14
MIN_WAIT_DAYS, MAX_WAIT_DAYS = 3, 60
STATE_TYPE = "aws_ec2_instance_state"
BRANCH_PREFIX = "finops/scream-"


def _instance_op(finding: EvaluatedFinding) -> PatchOp | None:
    ops = [
        op for op in finding.iac_mapping.patch_plan
        if op.op == "remove_block" and op.block_type == "resource" and op.block_labels[:1] == ["aws_instance"]
    ]
    return ops[0] if len(ops) == 1 and len(op_labels := ops[0].block_labels) == 2 and op_labels[1] else None


def unsupported_reason(finding: EvaluatedFinding) -> str | None:
    """``None`` when a scream test can run on this finding, else why not."""
    return unsupported_reason_raw(finding.candidate.finding_type.value, finding.iac_mapping.model_dump(mode="json"))


def unsupported_reason_raw(finding_type: str, mapping: dict[str, Any] | None) -> str | None:
    """Same check on stored JSON (``finding_type`` and the ``iac_mapping`` column)."""
    if finding_type != FindingType.ZOMBIE_EC2.value:
        return "scream tests are available for idle (zombie) EC2 instances"
    mapping = mapping or {}
    if mapping.get("mode") != "terraform":
        return "the instance is not managed by Terraform"
    address = str(mapping.get("tf_address") or "")
    if address.startswith("module.") or "[" in address:
        return "the instance is inside a module or a count/for_each loop"
    plan = mapping.get("patch_plan") or []
    ok = (
        len(plan) == 1 and plan[0].get("op") == "remove_block" and plan[0].get("block_type", "resource") == "resource"
        and len(plan[0].get("block_labels") or []) == 2 and plan[0]["block_labels"][0] == "aws_instance"
        and plan[0]["block_labels"][1]
    )
    return None if ok else "the teardown patch is not a single aws_instance block"


def state_block_name(instance_name: str) -> str:
    return "snipops_scream_" + re.sub(r"[^A-Za-z0-9_]", "_", instance_name)


def stop_plan(finding: EvaluatedFinding, *, wait_days: int, now: datetime) -> list[PatchOp]:
    op = _instance_op(finding)
    if op is None or unsupported_reason(finding):
        raise ValueError(unsupported_reason(finding) or "unsupported")
    name = op.block_labels[1]
    until = (now + timedelta(days=wait_days)).date().isoformat()
    block = (
        f"# snipops:scream-test stopped on {now.date().isoformat()}; SnipOps proposes deleting it after {until}\n"
        "# if nobody needs it. Need it back? Revert this change (the disk is kept).\n"
        f'resource "{STATE_TYPE}" "{state_block_name(name)}" {{\n'
        f"  instance_id = aws_instance.{name}.id\n"
        '  state       = "stopped"\n'
        "}"
    )
    return [PatchOp(op="append_block", file=op.file, block_type="resource", block_labels=list(op.block_labels),
                    value=block)]


def finish_plan(finding: EvaluatedFinding) -> list[PatchOp]:
    op = _instance_op(finding)
    if op is None:
        raise ValueError("unsupported")
    state = PatchOp(op="remove_block", file=op.file, block_type="resource",
                    block_labels=[STATE_TYPE, state_block_name(op.block_labels[1])])
    return [state, op]


STOP_BLOCK_MISSING = "stop block not found on the base branch; the stop PR may have been reverted"


class StopBlockMissingError(ValueError):
    """The live base branch no longer has the scream-test stop block."""


def drop_missing_state_block(ops: list[PatchOp], repo_dir: Path, *, simulated: bool) -> tuple[list[PatchOp], bool]:
    """Check the stop block before the delete PR. Returns ``(ops, removes_stop_block)``.

    Live repos: the merged stop PR put the block on the base branch, so a missing block means the stop
    was reverted; raise instead of deleting an instance that may be running again. Demo (``simulated``):
    a simulated merge never changes the repository, so only the instance is removed."""
    out, removes = [], False
    for op in ops:
        if op.op == "remove_block" and op.block_labels[:1] == [STATE_TYPE]:
            path = repo_dir / op.file
            text = path.read_text(encoding="utf-8") if path.is_file() else ""
            if not re.search(rf'resource\s+"{STATE_TYPE}"\s+"{re.escape(op.block_labels[1])}"', text):
                if not simulated:
                    raise StopBlockMissingError(STOP_BLOCK_MISSING)
                continue
            removes = True
        out.append(op)
    return out, removes


def stop_rollback(resource_id: str, region: str, commit_sha: str) -> str:
    return "\n".join([
        "#!/usr/bin/env bash",
        "# Rollback for a SnipOps scream test (stop stage): start the instance again.",
        "set -euo pipefail",
        f'REGION="{region}"',
        f'RESOURCE_ID="{resource_id}"',
        "# 1. Revert the stop in Terraform (preferred), then apply.",
        f"git revert --no-edit {commit_sha}",
        "terraform init -input=false && terraform apply -input=false",
        "# 2. Or start it right away and revert afterwards:",
        '# aws ec2 start-instances --region "$REGION" --instance-ids "$RESOURCE_ID"',
        'echo "Rollback complete for $RESOURCE_ID."',
        "",
    ])


def stop_section(*, wait_days: int, now: datetime) -> str:
    until = (now + timedelta(days=wait_days)).date().isoformat()
    return (
        "## Scream Test\n\n"
        f"This PR only **stops** the instance (its disk is kept). SnipOps watches it for **{wait_days} days** "
        f"(until {until}). If nobody needs it, SnipOps offers a second PR that deletes it. If someone does, revert "
        "this PR: the server starts again exactly as it was.\n"
    )


def finish_section(*, stopped_at: datetime | None, wait_days: int, removes_stop_block: bool = True) -> str:
    since = f" since {stopped_at.date().isoformat()}" if stopped_at else ""
    what = "it and the temporary stop block" if removes_stop_block else (
        "it (the stop was simulated, so there is no stop block in the code to remove)")
    return (
        "## Scream Test Result\n\n"
        f"The instance has been stopped{since} ({wait_days}-day scream test) and nobody started it again or asked "
        f"for it back. This PR deletes {what}.\n"
    )


__all__ = [
    "BRANCH_PREFIX", "DEFAULT_WAIT_DAYS", "MAX_WAIT_DAYS", "MIN_WAIT_DAYS",
    "STOP_BLOCK_MISSING", "StopBlockMissingError", "drop_missing_state_block", "finish_plan", "finish_section", "state_block_name", "stop_plan", "stop_rollback", "stop_section",
    "unsupported_reason", "unsupported_reason_raw",
]
