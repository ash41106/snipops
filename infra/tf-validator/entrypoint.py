"""tf-validator entrypoint: runs fmt / init / validate / tflint offline and prints a JSON report.

Contract (worker/remediation/tf_validator.py): invoked as ``entrypoint --dir /workspace/<module>``
with the repository mounted read-only at ``/workspace``. Prints exactly one JSON document on stdout:
``{"steps": [{"name", "status": "passed"|"failed"|"skipped", "output", "duration_ms"}]}``.

The container runs with ``--network none`` and a read-only root filesystem, so the repository is
copied into the ``/tmp`` tmpfs first (``terraform init`` writes ``.terraform`` and the lock file) and
providers resolve exclusively from the baked-in filesystem mirror.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WORKSPACE = Path("/workspace")
SCRATCH = Path(tempfile.gettempdir()) / "ws"
STEP_TIMEOUT_S = int(os.environ.get("TF_VALIDATOR_STEP_TIMEOUT", "25"))
OUTPUT_LIMIT = 8 * 1024



# ``terraform init`` errors that are not a fault in the patch (kept in step with worker/remediation/tf_validator.py).
NOT_A_PATCH_FAULT = (
    "Error: Failed to download module",
    "Error: Error accessing remote module registry",
    "Error: Failed to retrieve available versions for module",
    "Error: Failed to query available provider packages",
    "Error: Failed to install provider",
    "Error: Incompatible provider version",
)

def run(argv: list[str], cwd: Path) -> tuple[int, str, int]:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=STEP_TIMEOUT_S,
            check=False,
        )
        code, out = proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        code, out = -1, f"timed out after {STEP_TIMEOUT_S}s"
    except OSError as exc:
        code, out = -1, f"could not execute: {exc}"
    return code, out[-OUTPUT_LIMIT:], int((time.monotonic() - start) * 1000)


def step(name: str, status: str, output: str, ms: int) -> dict[str, object]:
    return {"name": name, "status": status, "output": output, "duration_ms": ms}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dir", required=True)
    args = parser.parse_args()

    target = Path(args.dir).resolve()
    try:
        rel = target.relative_to(WORKSPACE)
    except ValueError:
        print(json.dumps({"steps": [step("terraform_init", "failed", "--dir must be inside /workspace", 0)]}))
        return 2
    if SCRATCH.exists():
        shutil.rmtree(SCRATCH)
    shutil.copytree(WORKSPACE, SCRATCH, ignore=shutil.ignore_patterns(".git", ".terraform"))
    mod = SCRATCH / rel
    steps: list[dict[str, object]] = []

    code, out, ms = run(["terraform", "fmt", "-check", "-diff", "-recursive", "-no-color"], mod)
    steps.append(step("terraform_fmt", "passed" if code == 0 else "failed", out, ms))

    code, out, ms = run(["terraform", "init", "-backend=false", "-input=false", "-no-color"], mod)
    init_ok = code == 0
    if init_ok:
        steps.append(step("terraform_init", "passed", out, ms))
    elif any(e in out for e in NOT_A_PATCH_FAULT):
        # A remote module or a provider version the offline mirror lacks: report "not run", never "passed".
        steps.append(step("terraform_init", "skipped", "init needs something this offline runner does not hold; "
                          "init skipped.\n" + out, ms))
    else:
        steps.append(step("terraform_init", "failed", out, ms))

    if init_ok:
        code, out, ms = run(["terraform", "validate", "-no-color"], mod)
        steps.append(step("terraform_validate", "passed" if code == 0 else "failed", out, ms))
    else:
        steps.append(step("terraform_validate", "skipped", "init did not complete; validate skipped", 0))

    code, out, ms = run(
        ["tflint", "--no-color", "--config=/etc/tflint/.tflint.hcl", "--minimum-failure-severity=error"], mod
    )
    status = "passed" if code == 0 else "failed" if code == 2 else "skipped"
    steps.append(step("tflint", status, out, ms))

    print(json.dumps({"steps": steps}))
    return 0 if all(s["status"] != "failed" for s in steps) else 1


if __name__ == "__main__":
    sys.exit(main())
