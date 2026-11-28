"""Invoke the Go ``hcl-patcher`` binary (``--stdin`` JSON protocol)."""

from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Any

from worker.domain import IacReference, PatchOp, PatchPreview
from worker.remediation.binaries import resolve_binary

PATCH_TIMEOUT_S = 30


class PatchRunnerError(RuntimeError):
    """The patcher could not be run or returned a failure."""

    def __init__(self, message: str, *, code: str = "patcher_error") -> None:
        super().__init__(message)
        self.code = code


def _call(args: list[str], payload: dict[str, Any] | None, cwd: str | None = None) -> dict[str, Any]:
    binary = resolve_binary("hcl-patcher")
    if binary is None:
        raise PatchRunnerError("hcl-patcher binary not found", code="binary_missing")
    try:
        proc = subprocess.run(
            [binary, *args],
            input=json.dumps(payload) if payload is not None else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=PATCH_TIMEOUT_S,
            check=False,
            cwd=cwd,
        )
    except subprocess.TimeoutExpired as exc:
        raise PatchRunnerError("hcl-patcher timed out", code="timeout") from exc
    except OSError as exc:
        raise PatchRunnerError(f"hcl-patcher could not start: {exc}", code="exec_failed") from exc
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise PatchRunnerError(
            f"hcl-patcher returned invalid JSON (exit {proc.returncode}): {proc.stderr[:500]}",
            code="bad_output",
        ) from exc
    if not isinstance(data, dict):
        raise PatchRunnerError("hcl-patcher returned a non-object", code="bad_output")
    return data


def run_cli(args: list[str], cwd: str | None = None) -> dict[str, Any]:
    """Run a non-stdin patcher subcommand (``fmt --check`` / ``validate``) returning parsed JSON."""
    return _call(args, None, cwd)


def _reference(raw: dict[str, Any]) -> IacReference:
    """hcl-patcher names the location ``file`` / ``block`` (the containing block)."""
    return IacReference(
        file_path=raw["file"],
        line=raw["line"],
        column=raw.get("column") or 1,
        block_address=raw.get("block") or None,
        expression=raw["expression"],
    )


def run_patch(ops: list[PatchOp], repo_root: str | Path, *, dry_run: bool) -> PatchPreview:
    """Apply (or dry-run) ``ops`` against ``repo_root``. Failures become ``success=False`` previews
    when the patcher reports them, and raise :class:`PatchRunnerError` for infrastructure errors."""
    payload = {
        "repo_root": str(repo_root),
        "dry_run": dry_run,
        "ops": [op.model_dump(mode="json", exclude_none=True) for op in ops],
    }
    data = _call(["--stdin"], payload)
    if not data.get("success"):
        err = data.get("error") or {}
        return PatchPreview(
            success=False,
            error=f"{err.get('code', 'error')}: {err.get('message', 'patch failed')}",
        )
    orphans = [_reference(o) for o in data.get("orphaned_references") or []]
    return PatchPreview(
        success=True,
        unified_diff=data.get("unified_diff") or "",
        files_changed=list(data.get("files") or []),
        lines_changed=int(data.get("lines_changed") or 0),
        orphaned_references=orphans,
    )


async def run_patch_async(ops: list[PatchOp], repo_root: str | Path, *, dry_run: bool) -> PatchPreview:
    return await asyncio.to_thread(run_patch, ops, repo_root, dry_run=dry_run)
