"""Sandboxed validation of a patched Terraform workspace (SPEC §8.4, §13.4).

Chain: docker (``--network none`` hardened container) -> local terraform/tflint -> native
``hcl-patcher`` (always). The repo is copied into an isolated temp dir first so the caller's
clone is never touched by ``terraform init`` artefacts. ``skipped`` is never reported as passed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from worker.domain import ValidationReport, ValidationStep
from worker.remediation.binaries import resolve_binary, tf_providers_mirror
from worker.remediation.fs import rmtree_force

logger = logging.getLogger(__name__)

STEP_TIMEOUT_S = 30
OUTPUT_LIMIT = 8 * 1024
Runner = Literal["docker", "local", "native"]
Status = Literal["passed", "failed", "skipped"]
StepName = Literal[
    "terraform_fmt", "terraform_init", "terraform_validate", "tflint", "hcl_syntax", "hcl_references"
]
_REFERENCE_HINTS = ("reference", "undeclared", "not declared", "undefined", "unknown resource")


def _timeout() -> int:
    try:
        return int(os.environ.get("SNIPOPS_TF_STEP_TIMEOUT", STEP_TIMEOUT_S))
    except ValueError:
        return STEP_TIMEOUT_S


def _truncate(text: str, limit: int = OUTPUT_LIMIT) -> str:
    data = text.encode("utf-8", "replace")
    if len(data) <= limit:
        return text
    return data[: limit - 16].decode("utf-8", "ignore") + "\n...[truncated]"


# The discard port on loopback: anything that honours a proxy fails here instead of reaching the network.
BLACKHOLE_PROXY = "http://127.0.0.1:9"


# ``terraform init`` errors that mean "this needs a module we refuse to download".
_REMOTE_MODULE_ERRORS = (
    "Error: Failed to download module",
    "Error: Error accessing remote module registry",
    "Error: Failed to retrieve available versions for module",
)

# ``terraform init`` errors that mean "the repo asks for a provider version the offline mirror lacks".
_PROVIDER_UNAVAILABLE_ERRORS = (
    "Error: Failed to query available provider packages",
    "Error: Failed to install provider",
    "Error: Incompatible provider version",
)


def offline_env() -> dict[str, str]:
    """Environment for running Terraform over repository content, which is untrusted.

    ``-plugin-dir`` pins providers but ``terraform init`` still downloads remote *modules*, so a module
    source in a repo could make the worker call any address. Send HTTP(S) to a dead proxy and forbid
    every git transport. Local modules are unaffected. This is not a sandbox: only the validator
    container (``--network none``) removes the network itself.
    """
    proxies = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "ALL_PROXY")
    env = {k: v for k, v in sanitized_env().items() if k.upper() not in proxies}
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        env[name] = env[name.lower()] = BLACKHOLE_PROXY
    env["NO_PROXY"] = env["no_proxy"] = ""
    env["GIT_ALLOW_PROTOCOL"] = "none"
    return env


def sanitized_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("AWS_")}
    env.update({"TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1", "TF_INPUT": "0"})
    return env


class _Run:
    __slots__ = ("code", "ms", "output")

    def __init__(self, code: int, output: str, ms: int) -> None:
        self.code, self.output, self.ms = code, output, ms


def _run(argv: list[str], cwd: Path | None, env: dict[str, str], timeout: int) -> _Run:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv, cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        return _Run(-1, f"timed out after {timeout}s", int((time.monotonic() - start) * 1000))
    except OSError as exc:
        return _Run(-1, f"could not execute: {exc}", int((time.monotonic() - start) * 1000))
    return _Run(proc.returncode, (proc.stdout or "") + (proc.stderr or ""), int((time.monotonic() - start) * 1000))


def _step(name: StepName, status: Status, runner: Runner, ms: int, output: str) -> ValidationStep:
    return ValidationStep(name=name, status=status, runner=runner, duration_ms=ms, output=_truncate(output))


def root_module_dirs(workspace: Path, changed_files: Iterable[str]) -> list[str]:
    """Distinct repo-relative directories containing changed Terraform files (``.`` for root)."""
    dirs: list[str] = []
    for f in changed_files:
        if not f.endswith((".tf", ".tfvars", ".tf.json")):
            continue
        d = Path(f).parent.as_posix()
        if d not in dirs and (workspace / d).is_dir():
            dirs.append(d)
    return dirs or ["."]


def docker_available() -> bool:
    docker = resolve_binary("docker")
    if docker is None or not os.environ.get("SNIPOPS_TF_VALIDATOR_IMAGE"):
        return False
    return _run([docker, "info", "--format", "{{.ServerVersion}}"], None, os.environ.copy(), 10).code == 0


def docker_run_argv(docker: str, image: str, workspace: Path, module_dir: str) -> list[str]:
    """Hardened ``docker run`` argv (SPEC §13.4). The image entrypoint receives ``--dir`` and must
    print ``{"steps": [{"name", "status", "output", "duration_ms"}]}`` as JSON on stdout."""
    return [
        docker, "run", "--rm", "--network", "none", "--read-only", "--cap-drop=ALL",
        "--security-opt", "no-new-privileges", "--pids-limit", "256", "--memory", "512m",
        "--cpus", "1", "--tmpfs", "/tmp",
        "-v", f"{workspace}:/workspace:ro", image, "--dir", f"/workspace/{module_dir}",
    ]


def _docker_steps(workspace: Path, dirs: list[str], timeout: int) -> list[ValidationStep] | None:
    docker = resolve_binary("docker")
    image = os.environ.get("SNIPOPS_TF_VALIDATOR_IMAGE", "")
    if docker is None or not image:
        return None
    steps: list[ValidationStep] = []
    names = {"terraform_fmt", "terraform_init", "terraform_validate", "tflint"}
    for d in dirs:
        res = _run(docker_run_argv(docker, image, workspace, d), None, {"PATH": os.environ.get("PATH", "")}, timeout)
        try:
            payload = json.loads(res.output)
            for s in payload["steps"]:
                if s["name"] in names and s["status"] in ("passed", "failed", "skipped"):
                    steps.append(
                        _step(s["name"], s["status"], "docker", int(s.get("duration_ms", res.ms)), str(s.get("output", "")))
                    )
        except (ValueError, KeyError, TypeError):
            logger.warning("docker validator produced unparsable output; falling back to local")
            return None
    return steps or None


def _local_steps(workspace: Path, dirs: list[str], timeout: int) -> list[ValidationStep]:
    env = offline_env()
    terraform = resolve_binary("terraform")
    tflint = resolve_binary("tflint")
    if terraform is None:
        return [
            _step(n, "skipped", "local", 0, "terraform binary not found")
            for n in ("terraform_fmt", "terraform_init", "terraform_validate")
        ]
    steps: list[ValidationStep] = []
    r = _run([terraform, "fmt", "-check", "-diff", "-recursive"], workspace, env, timeout)
    steps.append(_step("terraform_fmt", "passed" if r.code == 0 else "failed", "local", r.ms, r.output))
    mirror = tf_providers_mirror()
    for d in dirs:
        mod = workspace / d
        label = f"[{d}] "
        init_ok = False
        if mirror is None:
            steps.append(
                _step("terraform_init", "skipped", "local", 0,
                      label + "offline provider mirror not found; init skipped (network access is not allowed)")
            )
        else:
            r = _run([terraform, "init", "-backend=false", "-input=false", "-no-color", f"-plugin-dir={mirror}"], mod, env, timeout)
            init_ok = r.code == 0
            if init_ok:
                steps.append(_step("terraform_init", "passed", "local", r.ms, label + r.output))
            elif any(error in r.output for error in _REMOTE_MODULE_ERRORS):
                # Not a fault in the patch: report it as not run, never as passed.
                note = "remote modules are not downloaded during validation; init skipped.\n"
                steps.append(_step("terraform_init", "skipped", "local", r.ms, label + note + r.output))
            elif any(error in r.output for error in _PROVIDER_UNAVAILABLE_ERRORS):
                # The repo pins a provider the offline mirror does not hold: also not a fault in the patch.
                note = "the required provider version is not in the offline mirror; init skipped.\n"
                steps.append(_step("terraform_init", "skipped", "local", r.ms, label + note + r.output))
            else:
                steps.append(_step("terraform_init", "failed", "local", r.ms, label + r.output))
        if init_ok:
            r = _run([terraform, "validate", "-no-color"], mod, env, timeout)
            steps.append(_step("terraform_validate", "passed" if r.code == 0 else "failed", "local", r.ms, label + r.output))
        else:
            steps.append(_step("terraform_validate", "skipped", "local", 0, label + "init did not complete; validate skipped"))
        if tflint is None:
            steps.append(_step("tflint", "skipped", "local", 0, label + "tflint binary not found"))
        else:
            r = _run([tflint, "--no-color", "--minimum-failure-severity=error"], mod, env, timeout)
            status: Status = "passed" if r.code == 0 else "failed" if r.code == 2 else "skipped"
            steps.append(_step("tflint", status, "local", r.ms, label + r.output))
    return steps


def _json_or_none(text: str) -> dict[str, Any] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _native_steps(workspace: Path, dirs: list[str], timeout: int) -> list[ValidationStep]:
    patcher = resolve_binary("hcl-patcher")
    names: tuple[StepName, ...] = ("terraform_fmt", "hcl_syntax", "hcl_references")
    if patcher is None:
        return [_step(n, "skipped", "native", 0, "hcl-patcher binary not found") for n in names]
    env = sanitized_env()
    steps: list[ValidationStep] = []
    r = _run([patcher, "fmt", "--check", "--repo-root", str(workspace), "--dir", str(workspace)], None, env, timeout)
    data = _json_or_none(r.output)
    ok = r.code == 0 and not (
        data is not None and any(data.get(k) is False for k in ("formatted", "valid", "ok", "success"))
    )
    steps.append(_step("terraform_fmt", "passed" if ok else "failed", "native", r.ms, r.output))
    syntax_diags: list[str] = []
    ref_diags: list[str] = []
    total_ms = 0
    for d in dirs:
        r = _run([patcher, "validate", "--repo-root", str(workspace), "--dir", str(workspace / d)], None, env, timeout)
        total_ms += r.ms
        data = _json_or_none(r.output)
        if data is None:
            syntax_diags.append(f"[{d}] {r.output.strip()}")
            continue
        for diag in data.get("diagnostics") or []:
            if isinstance(diag, dict) and str(diag.get("severity", "error")).lower() != "error":
                continue
            text = diag if isinstance(diag, str) else json.dumps(diag)
            bucket = ref_diags if any(h in text.lower() for h in _REFERENCE_HINTS) else syntax_diags
            bucket.append(f"[{d}] {text}")
    steps.append(_step("hcl_syntax", "failed" if syntax_diags else "passed", "native", total_ms, "\n".join(syntax_diags)))
    steps.append(_step("hcl_references", "failed" if ref_diags else "passed", "native", 0, "\n".join(ref_diags)))
    return steps


def decide_passed(steps: list[ValidationStep]) -> bool:
    if any(s.status == "failed" for s in steps):
        return False
    fmt_ok = any(s.name == "terraform_fmt" and s.status == "passed" for s in steps)
    sem_ok = any(s.name in ("terraform_validate", "hcl_references") and s.status == "passed" for s in steps)
    return fmt_ok and sem_ok


def validate_workspace_sync(repo_root: str | Path, changed_files: list[str]) -> ValidationReport:
    timeout = _timeout()
    tmp = Path(tempfile.mkdtemp(prefix="snipops-validate-"))
    try:
        work = tmp / "ws"
        shutil.copytree(Path(repo_root), work, ignore=shutil.ignore_patterns(".git", ".terraform"))
        dirs = root_module_dirs(work, changed_files)
        steps: list[ValidationStep] = []
        runner: Runner = "native"
        docker_steps = _docker_steps(work, dirs, timeout) if docker_available() else None
        if docker_steps is not None:
            steps += docker_steps
            runner = "docker"
        else:
            local = _local_steps(work, dirs, timeout)
            steps += local
            if any(s.status != "skipped" for s in local):
                runner = "local"
        steps += _native_steps(work, dirs, timeout)
        return ValidationReport(passed=decide_passed(steps), runner=runner, steps=steps)
    finally:
        rmtree_force(tmp)


async def validate_workspace(repo_root: str | Path, changed_files: list[str]) -> ValidationReport:
    return await asyncio.to_thread(validate_workspace_sync, repo_root, changed_files)
