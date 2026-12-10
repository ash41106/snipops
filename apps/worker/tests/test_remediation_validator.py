from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from remediation_fixtures import MAIN_TF
from worker.domain import ValidationStep
from worker.remediation import tf_validator as tv
from worker.remediation.binaries import resolve_binary, tf_providers_mirror

needs_tf = pytest.mark.skipif(resolve_binary("terraform") is None, reason="terraform not available")


def _repo(tmp_path: Path, content: str = MAIN_TF) -> Path:
    d = tmp_path / "repo" / "envs" / "prod"
    d.mkdir(parents=True)
    (d / "main.tf").write_text(content, encoding="utf-8", newline="\n")
    return tmp_path / "repo"


def _step(name: str, status: str, runner: str = "local") -> ValidationStep:
    return ValidationStep(name=name, status=status, runner=runner)  # type: ignore[arg-type]


def test_decide_never_counts_skipped_as_passed() -> None:
    assert not tv.decide_passed([_step("terraform_fmt", "passed"), _step("terraform_validate", "skipped")])
    assert not tv.decide_passed([_step("terraform_validate", "passed")])  # fmt missing
    assert tv.decide_passed([_step("terraform_fmt", "passed"), _step("terraform_init", "skipped"),
                             _step("hcl_references", "passed", "native")])
    assert not tv.decide_passed([_step("terraform_fmt", "passed"), _step("terraform_validate", "passed"),
                                 _step("tflint", "failed")])


def test_root_module_dirs(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    assert tv.root_module_dirs(repo, ["envs/prod/main.tf", "envs/prod/x.tf", "README.md"]) == ["envs/prod"]
    assert tv.root_module_dirs(repo, []) == ["."]


def test_docker_argv_is_hardened(tmp_path: Path) -> None:
    argv = tv.docker_run_argv("docker", "img:1", tmp_path, "envs/prod")
    joined = " ".join(argv)
    for flag in ("--rm", "--network none", "--read-only", "--cap-drop=ALL", "no-new-privileges",
                 "--pids-limit 256", "--memory 512m", "--cpus 1", "--tmpfs /tmp", ":/workspace:ro"):
        assert flag in joined
    assert argv[-3] == "img:1" and argv[-1] == "/workspace/envs/prod"


def test_docker_chain_used_when_available(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    calls: list[list[str]] = []
    payload = {"steps": [
        {"name": "terraform_fmt", "status": "passed", "output": "", "duration_ms": 5},
        {"name": "terraform_validate", "status": "passed", "output": "ok", "duration_ms": 9},
    ]}

    def fake_run(argv: list[str], cwd: object, env: object, timeout: int) -> tv._Run:
        calls.append(argv)
        return tv._Run(0, json.dumps(payload), 3)

    monkeypatch.setattr(tv, "docker_available", lambda: True)
    monkeypatch.setattr(tv, "_run", fake_run)
    monkeypatch.setenv("SNIPOPS_TF_VALIDATOR_IMAGE", "tf-validator:test")
    monkeypatch.setattr(tv, "resolve_binary", lambda n: "docker" if n == "docker" else None)
    rep = tv.validate_workspace_sync(repo, ["envs/prod/main.tf"])
    assert rep.runner == "docker" and rep.passed
    assert any(s.runner == "docker" and s.name == "terraform_validate" and s.status == "passed" for s in rep.steps)
    assert calls[0][:3] == ["docker", "run", "--rm"]
    assert all(s.status == "skipped" for s in rep.steps if s.runner == "native")


def test_docker_garbage_falls_back_to_local(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _repo(tmp_path)
    monkeypatch.setattr(tv, "docker_available", lambda: True)
    monkeypatch.setattr(tv, "_run", lambda *a, **k: tv._Run(0, "not json", 1))
    monkeypatch.setenv("SNIPOPS_TF_VALIDATOR_IMAGE", "x")
    monkeypatch.setattr(tv, "resolve_binary", lambda n: "docker" if n == "docker" else None)
    rep = tv.validate_workspace_sync(repo, ["envs/prod/main.tf"])
    assert rep.runner == "native" and not rep.passed
    assert all(s.status == "skipped" for s in rep.steps if s.runner != "docker")


@needs_tf
def test_local_fmt_and_skipped_init_without_mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv, "docker_available", lambda: False)
    monkeypatch.setattr(tv, "tf_providers_mirror", lambda: None)
    rep = tv.validate_workspace_sync(_repo(tmp_path), ["envs/prod/main.tf"])
    by = {s.name: s for s in rep.steps if s.runner == "local"}
    assert by["terraform_fmt"].status == "passed"
    assert by["terraform_init"].status == "skipped" and "mirror" in by["terraform_init"].output
    assert by["terraform_validate"].status == "skipped"
    assert rep.runner == "local"


@needs_tf
def test_local_fmt_failure_fails_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv, "docker_available", lambda: False)
    monkeypatch.setattr(tv, "tf_providers_mirror", lambda: None)
    repo = _repo(tmp_path, MAIN_TF.replace('instance_type = "m5.2xlarge"', 'instance_type   =    "m5.2xlarge"'))
    rep = tv.validate_workspace_sync(repo, ["envs/prod/main.tf"])
    assert not rep.passed
    fmt = next(s for s in rep.steps if s.name == "terraform_fmt" and s.runner == "local")
    assert fmt.status == "failed" and len(fmt.output.encode()) <= 8192


@needs_tf
@pytest.mark.skipif(tf_providers_mirror() is None, reason="no offline provider mirror")
def test_local_full_chain_with_real_mirror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv, "docker_available", lambda: False)
    monkeypatch.setenv("SNIPOPS_TF_STEP_TIMEOUT", "120")
    repo = _repo(tmp_path)
    rep = tv.validate_workspace_sync(repo, ["envs/prod/main.tf"])
    by = {s.name: s for s in rep.steps if s.runner == "local"}
    assert by["terraform_init"].status == "passed" and by["terraform_validate"].status == "passed"
    assert not (repo / "envs" / "prod" / ".terraform").exists()  # validation ran on an isolated copy


@pytest.mark.skipif(resolve_binary("hcl-patcher") is None, reason="hcl-patcher not built")
def test_native_steps_real_binary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tv, "docker_available", lambda: False)
    real = resolve_binary
    monkeypatch.setattr(tv, "resolve_binary", lambda n: real(n) if n == "hcl-patcher" else None)
    rep = tv.validate_workspace_sync(_repo(tmp_path), ["envs/prod/main.tf"])
    native = {s.name: s.status for s in rep.steps if s.runner == "native"}
    assert native["terraform_fmt"] == "passed" and native["hcl_syntax"] == "passed"


@needs_tf
def test_validation_never_fetches_remote_modules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A module source in an untrusted repo must not make the worker call out."""
    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            hits.append(self.path)
            self.send_response(404)
            self.end_headers()

        def log_message(self, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(tv, "docker_available", lambda: False)
        monkeypatch.setattr(tv, "tf_providers_mirror", lambda: tmp_path)
        source = f"git::http://127.0.0.1:{server.server_port}/mod.git"
        report = tv.validate_workspace_sync(
            _repo(tmp_path, f'module "x" {{\n  source = "{source}"\n}}\n'), ["envs/prod/main.tf"]
        )
    finally:
        server.shutdown()
    assert hits == []
    # Reported as not run (never as passed); the patch can still pass the native checks.
    by_name = {s.name: s for s in report.steps if s.runner == "local"}
    assert by_name["terraform_init"].status == by_name["terraform_validate"].status == "skipped"
    assert "not downloaded" in by_name["terraform_init"].output


def test_offline_env_blocks_proxies_and_git(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://corp-proxy:3128")
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "x")
    env = tv.offline_env()
    assert env["HTTPS_PROXY"] == env["https_proxy"] == env["HTTP_PROXY"] == tv.BLACKHOLE_PROXY
    assert env["NO_PROXY"] == "" and env["GIT_ALLOW_PROTOCOL"] == "none"
    assert "AWS_SECRET_ACCESS_KEY" not in env


@needs_tf
def test_provider_missing_from_mirror_is_skipped_not_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repo pinning a provider version the mirror lacks (e.g. aws ~> 5.0) must not block the PR."""
    mirror = tmp_path / "mirror"
    mirror.mkdir()
    monkeypatch.setattr(tv, "docker_available", lambda: False)
    monkeypatch.setattr(tv, "tf_providers_mirror", lambda: mirror)
    tf = (
        'terraform {\n  required_providers {\n    aws = {\n      source  = "hashicorp/aws"\n'
        '      version = "~> 5.0"\n    }\n  }\n}\n'
    )
    report = tv.validate_workspace_sync(_repo(tmp_path, tf), ["envs/prod/main.tf"])
    by_name = {s.name: s for s in report.steps if s.runner == "local"}
    assert by_name["terraform_init"].status == by_name["terraform_validate"].status == "skipped"
    assert "not in the offline mirror" in by_name["terraform_init"].output
    assert not any(s.status == "failed" for s in report.steps)
