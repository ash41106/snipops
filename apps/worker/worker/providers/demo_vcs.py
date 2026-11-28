"""Demo VCS provider: a local bare git repo stands in for ``acme-corp/infrastructure``.

Pull requests are *simulated*: the head branch is pushed to the bare repo (never to a real remote) and a
sequential PR number is allocated starting at 1042.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from worker.providers.base import IVCSProvider, ProviderError
from worker.providers.demo_sandbox import find_demo_data_dir, load_demo_module

FIRST_PR_NUMBER = 1042
_RS, _US = "\x1e", "\x1f"


class DemoVCSProvider(IVCSProvider):
    REPO_FULL_NAME = "acme-corp/infrastructure"

    def __init__(self, demo_data_dir: Path | None = None, *, cache_dir: Path | None = None) -> None:
        self.demo_data_dir = Path(demo_data_dir) if demo_data_dir else find_demo_data_dir()
        self._cache_dir = cache_dir
        self._lock = asyncio.Lock()

    # ---------------------------------------------------------------- helpers
    def _builder(self) -> Any:
        return load_demo_module(self.demo_data_dir, "build_demo_repo.py", "snipops_demo_build_repo")

    def _bare(self) -> Path:
        b = self._builder()
        b.SAMPLE_REPO = self.demo_data_dir / "sample-infra-repo"  # honour a relocated demo dir
        return Path(b.ensure_demo_repo(self._cache_dir))

    @staticmethod
    def _git(args: list[str], cwd: Path | None = None) -> str:
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
        res = subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=env, capture_output=True, check=False)
        if res.returncode != 0:
            raise ProviderError(f"git {args[0]} failed: {res.stderr.decode('utf-8', 'replace').strip()}", code="vcs_error")
        return res.stdout.decode("utf-8", "replace")

    def _check_repo(self, repo_full_name: str) -> None:
        if repo_full_name != self.REPO_FULL_NAME:
            raise ProviderError(f"unknown demo repository {repo_full_name!r}", code="repo_not_found")

    # ---------------------------------------------------------------- interface
    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None:
        self._check_repo(repo_full_name)
        bare = await asyncio.to_thread(self._bare)
        Path(target_dir).mkdir(parents=True, exist_ok=True)

        def run() -> None:
            self._git(["clone", "-q", "--branch", branch, "--single-branch", str(bare), str(target_dir)])
            for k, v in (("user.name", "SnipOps Bot"), ("user.email", "bot@snipops.local"), ("core.autocrlf", "false")):
                self._git(["config", k, v], cwd=Path(target_dir))

        await asyncio.to_thread(run)

    async def get_recent_commits(self, repo_full_name: str, file_path: str, limit: int = 5) -> list[dict[str, Any]]:
        self._check_repo(repo_full_name)
        bare = await asyncio.to_thread(self._bare)
        fmt = f"--format={_RS}%H{_US}%an{_US}%aI{_US}%B{_US}"
        raw = await asyncio.to_thread(
            self._git, ["-c", "i18n.logOutputEncoding=utf-8", "-C", str(bare), "log", "-n", str(limit), "-p", "--follow", fmt,
                        "main", "--", file_path.replace("\\", "/")])
        commits: list[dict[str, Any]] = []
        for chunk in raw.split(_RS):
            if not chunk.strip():
                continue
            sha, author, date, message, patch = chunk.split(_US, 4)
            commits.append({"sha": sha, "author": author, "date": date, "message": message.strip(), "patch": patch.strip("\n")})
        return commits

    async def create_pull_request(self, repo_full_name: str, head_branch: str, base_branch: str, title: str,
                                  body_markdown: str, local_repo_dir: str) -> dict[str, Any]:
        self._check_repo(repo_full_name)
        bare = await asyncio.to_thread(self._bare)
        async with self._lock:
            return await asyncio.to_thread(self._push, bare, head_branch, Path(local_repo_dir), title)

    def _push(self, bare: Path, head_branch: str, local: Path, title: str) -> dict[str, Any]:
        lock = self._builder().FileLock(bare.parent / "pr.lock")
        with lock:
            registry = bare / "snipops-prs.json"
            known: dict[str, int] = json.loads(registry.read_text()) if registry.exists() else {}
            refs = [r.removeprefix("refs/heads/") for r in self._git(["-C", str(bare), "for-each-ref", "--format=%(refname)", "refs/heads/finops/"]).split()]
            for r in sorted(refs):
                known.setdefault(r, FIRST_PR_NUMBER + len(known))
            self._git(["push", "-q", "--force", str(bare), f"{head_branch}:refs/heads/{head_branch}"], cwd=local)
            number = known.setdefault(head_branch, FIRST_PR_NUMBER + len(known))
            registry.write_text(json.dumps(known, indent=2))
            sha = self._git(["rev-parse", head_branch], cwd=local).strip()
        return {"number": number, "url": f"snipops://demo/{self.REPO_FULL_NAME}/pull/{number}", "state": "simulated_open",
                "head_sha": sha, "simulated": True, "title": title}
