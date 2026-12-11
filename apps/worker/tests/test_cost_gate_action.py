"""The cost-gate GitHub Action is advisory: SnipOps being down must never fail the PR."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ACTION = Path(__file__).resolve().parents[3] / "infra" / "github-action" / "snipops-cost-gate.yml"


def _steps():
    doc = yaml.safe_load(ACTION.read_text(encoding="utf-8"))
    return {s.get("name"): s for s in doc["jobs"]["cost-gate"]["steps"]}


def test_every_step_is_advisory():
    steps = _steps()
    assert steps["Plan"]["continue-on-error"] is True
    assert steps["Ask SnipOps"]["if"] == "always()"
    assert "curl -sSf" not in steps["Ask SnipOps"]["run"]  # -f would turn HTTP errors into a red build
    assert steps["Comment"]["if"] == "always()" and steps["Comment"]["continue-on-error"] is True


def _bash():
    b = shutil.which("bash")
    if b is None or "system32" in b.lower():  # WSL launcher, not a usable bash
        return None
    return b


@pytest.mark.skipif(_bash() is None, reason="bash not available")
@pytest.mark.parametrize(("curl_exit", "http", "expect"), [
    (7, "000", "could not connect"),
    (0, "502", "HTTP 502"),
    (0, "413", "too large to check"),
])
def test_unreachable_api_posts_a_note_and_exits_zero(tmp_path, curl_exit, http, expect):
    stub = tmp_path / "bin"
    stub.mkdir()
    (stub / "curl").write_text(f"#!/bin/sh\nprintf '{http}'\nexit {curl_exit}\n", newline="\n")
    (stub / "jq").write_text("#!/bin/sh\necho '{}'\nexit 0\n", newline="\n")
    for f in stub.iterdir():
        f.chmod(0o755)
    (tmp_path / "plan.json").write_text("{}")
    script = _steps()["Ask SnipOps"]["run"]
    env = {**os.environ, "RUNNER_TEMP": tmp_path.as_posix(), "SNIPOPS_API_URL": "https://x.invalid",
           "SNIPOPS_TOKEN": "t", "PR_REF": "a/b#1", "PLAN_OUTCOME": "success"}
    bash = _bash()
    prefix = f'export PATH="$(cygpath -u "{stub}" 2>/dev/null || echo "{stub.as_posix()}"):$PATH"\n'
    proc = subprocess.run([bash, "-e", "-c", prefix + script], env=env, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    comment = (tmp_path / "comment.md").read_text()
    assert "<!-- snipops-cost-gate -->" in comment and expect in comment
    assert ("SnipOps unreachable" in comment) == (http != "413")


@pytest.mark.skipif(_bash() is None, reason="bash not available")
def test_failed_plan_is_a_note(tmp_path):
    env = {**os.environ, "RUNNER_TEMP": tmp_path.as_posix(), "PLAN_OUTCOME": "failure",
           "SNIPOPS_API_URL": "", "SNIPOPS_TOKEN": "", "PR_REF": "a/b#1"}
    proc = subprocess.run([_bash(), "-e", "-c", _steps()["Ask SnipOps"]["run"]], env=env, capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0 and "did not finish" in (tmp_path / "comment.md").read_text()
