"""Browser smoke test of the demo scream flow (Playwright, Python).

Starts its own API (port 8011, SQLite in a temp dir, inline tasks) and Next.js dev server (port 3111),
then: launch the demo, open staging-report-builder, start a scream test, simulate the stop-PR merge,
press "someone screamed" and check the card shows the "someone screamed" stage.

Opt-in (slow, needs Node and the Playwright browsers)::

    set SNIPOPS_E2E=1
    python -m pytest tests/e2e -q
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.environ.get("SNIPOPS_E2E") != "1", reason="set SNIPOPS_E2E=1 to run the UI smoke test")

ROOT = Path(__file__).resolve().parents[2]
API_PORT, WEB_PORT = 8011, 3111
API, WEB = f"http://127.0.0.1:{API_PORT}", f"http://localhost:{WEB_PORT}"


def _free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _wait(url: str, timeout: float, proc: subprocess.Popen[bytes]) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"{url}: server exited with {proc.returncode}")
        try:
            with urllib.request.urlopen(url, timeout=5):
                return
        except Exception:
            time.sleep(1)
    raise TimeoutError(url)


def _kill(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":  # the dev server spawns children: kill the whole tree
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        proc.terminate()
    try:
        proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.fixture(scope="module")
def servers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    for port in (API_PORT, WEB_PORT):
        if not _free(port):
            pytest.skip(f"port {port} is busy")
    tmp = tmp_path_factory.mktemp("e2e")
    logs = tmp / "logs"
    logs.mkdir()
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": os.pathsep.join([str(ROOT / "apps" / "api"), str(ROOT / "apps" / "worker")]),
        "SNIPOPS_DATABASE_URL": "sqlite+aiosqlite:///" + (tmp / "e2e.db").as_posix(),
        "SNIPOPS_TASK_MODE": "inline",
        "SNIPOPS_RATE_LIMIT_ENABLED": "false",
        "SNIPOPS_SANDBOX_ROOT": str(tmp / "sandbox"),
        "SNIPOPS_CORS_ORIGINS": WEB,
        "SNIPOPS_PUBLIC_WEB_URL": WEB,
        "SNIPOPS_JWT_SECRET": "e2e-only-jwt-secret-" + "x" * 40,
        "SNIPOPS_ENCRYPTION_KEY": "ZTJlLW9ubHktZW5jcnlwdGlvbi1rZXktMDEyMzQ1Njc=",
        "SNIPOPS_GITHUB_APP_ID": "", "SNIPOPS_GITHUB_APP_PRIVATE_KEY": "",
        "SNIPOPS_GITHUB_CLIENT_ID": "", "SNIPOPS_GITHUB_CLIENT_SECRET": "",
        "ANTHROPIC_API_KEY": "", "SNIPOPS_ANTHROPIC_API_KEY": "",
    }
    api = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(API_PORT)],
        cwd=ROOT / "apps" / "api", env=env, stdout=open(logs / "api.log", "wb"), stderr=subprocess.STDOUT,
    )
    web_env = {**env, "SNIPOPS_API_ORIGIN": API, "NODE_OPTIONS": "--max-old-space-size=4096",
               "NEXT_DIST_DIR": ".next-e2e", "NEXT_TELEMETRY_DISABLED": "1"}
    npx = "npx.cmd" if os.name == "nt" else "npx"
    web = subprocess.Popen(
        [npx, "next", "dev", "-p", str(WEB_PORT)], cwd=ROOT / "apps" / "web", env=web_env,
        stdout=open(logs / "web.log", "wb"), stderr=subprocess.STDOUT,
    )
    tsconfig = ROOT / "apps" / "web" / "tsconfig.json"
    tsconfig_text = tsconfig.read_bytes()  # next dev adds the custom distDir to it; put it back afterwards
    try:
        _wait(f"{API}/api/v1/health", 120, api)
        _wait(f"{WEB}/login", 300, web)
        yield
    finally:
        _kill(web)
        _kill(api)
        tsconfig.write_bytes(tsconfig_text)


def test_demo_scream_flow_in_the_browser(servers: None) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()
        page.set_default_timeout(120_000)
        page.goto(f"{WEB}/login")
        page.get_by_role("button", name="Launch Live Demo Workspace").click()
        page.wait_for_url("**/dashboard**", timeout=300_000)

        # Find the showcase instance through the same session the UI uses.
        found = page.request.get(f"{WEB}/api/v1/findings?limit=500&finding_type=zombie_ec2").json()
        deadline = time.time() + 300
        while not any(f["resource"]["name"] == "staging-report-builder" for f in found.get("items", [])):
            assert time.time() < deadline, "demo scan never produced the report-builder finding"
            time.sleep(3)
            found = page.request.get(f"{WEB}/api/v1/findings?limit=500&finding_type=zombie_ec2").json()
        fid = next(f["id"] for f in found["items"] if f["resource"]["name"] == "staging-report-builder")

        page.goto(f"{WEB}/findings/{fid}")
        page.get_by_role("button", name="Start 14-day scream test").click()
        expect(page.get_by_text("stop PR open", exact=True)).to_be_visible(timeout=300_000)

        page.get_by_role("link", name="View stop PR").click()
        page.get_by_role("button", name="Simulate merge & verify savings").click()
        page.wait_for_timeout(1500)
        page.goto(f"{WEB}/findings/{fid}")

        page.get_by_role("button", name="Demo: someone screamed (start it again)").click()
        expect(page.get_by_text("someone screamed", exact=True)).to_be_visible()
        expect(page.get_by_text("SnipOps will not offer the delete", exact=False)).to_be_visible()
        browser.close()
