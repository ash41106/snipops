"""Build the deterministic bare git repo that backs the demo VCS provider.

The history is scripted (fixed dates, fictional authors) from the final content of
``demo-data/sample-infra-repo``. The bare repo is cached at
``<repo>/.cache/demo-git/acme-infrastructure.git`` and rebuilt whenever the sample repo content hash
changes. Concurrent builders are serialised with a lock file.

    python build_demo_repo.py [--force]
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent
SAMPLE_REPO = HERE / "sample-infra-repo"
# Containers have a read-only filesystem outside /tmp, so the location is overridable.
DEFAULT_CACHE = Path(os.environ.get("SNIPOPS_DEMO_CACHE_DIR") or REPO_ROOT / ".cache" / "demo-git")
BARE_NAME = "acme-infrastructure.git"
HASH_FILE = "acme-infrastructure.hash"

PRIYA = ("Priya Sharma", "priya.sharma@acme.io")
RAHUL = ("Rahul Verma", "rahul.verma@acme.io")
MEERA = ("Meera Iyer", "meera.iyer@acme.io")
ARJUN = ("Arjun Nair", "arjun.nair@acme.io")

# (date, author, message, [paths or directories relative to the sample repo])
COMMITS: list[tuple[str, tuple[str, str], str, list[str]]] = [
    ("2025-01-14T10:12:00+05:30", MEERA, "chore: bootstrap repo layout, providers and remote state",
     [".tflint.hcl", "README.md", "envs/prod/main.tf", "envs/prod/variables.tf", "envs/staging/main.tf", "envs/staging/variables.tf", "envs/dev/main.tf"]),
    ("2025-02-03T15:40:00+05:30", MEERA, "feat(prod): core VPC, public ALB, NAT gateway and Route53 zones",
     ["envs/prod/network.tf", "envs/prod/outputs.tf"]),
    ("2025-03-11T11:05:00+05:30", RAHUL, "feat(prod): checkout and search API tier on m5.2xlarge",
     ["envs/prod/compute.tf", "envs/prod/workers.tf", "envs/prod/terraform.tfvars"]),
    ("2025-04-22T17:30:00+05:30", RAHUL, "feat(orders): orders-db primary plus two read replicas behind orders-ro",
     ["envs/prod/database.tf"]),
    ("2025-05-19T09:50:00+05:30", ARJUN, "feat(storage): ebs_storage module and data volumes for orders, search and media",
     ["modules/ebs_storage"]),
    ("2025-06-02T14:20:00+05:30", ARJUN, "feat(mumbai): payroll batch node and Mumbai VPC", ["envs/prod/mumbai.tf"]),
    ("2025-06-17T12:45:00+05:30", PRIYA,
     "chore(dr): add Mumbai cold-standby node - keep warm for Diwali/Black-Friday failover, do not downsize before Q4\n\n"
     "Route53 failover (SECONDARY) points checkout.acme.in at this node when the primary health check fails.\n"
     "Approved in the DR readiness review (OPS-2210).", ["envs/prod/dr.tf"]),
    ("2025-07-08T10:00:00+05:30", RAHUL, "feat(staging): ETL workers for the nightly order export", ["envs/staging/workers.tf"]),
    ("2025-08-12T16:15:00+05:30", PRIYA, "chore(staging): spin up loadtest-pg clone of prod for Q3 load tests", ["envs/staging/database.tf"]),
    ("2025-09-30T13:25:00+05:30", ARJUN, "feat(kafka): migrate brokers to MSK; keep old broker volumes for a 30-day rollback window",
     ["envs/prod/storage.tf"]),
    ("2025-10-14T11:35:00+05:30", MEERA, "chore(network): legacy-batch VPC NAT and ml-poc VPC NAT with their EIPs",
     ["envs/staging/network.tf", "envs/dev/network.tf"]),
    ("2025-11-04T18:05:00+05:30", RAHUL, "feat(logs): ship API access and worker logs to CloudWatch",
     ["envs/prod/logs.tf"]),
    ("2025-11-20T10:30:00+05:30", MEERA, "chore(security): audit trail log group, retained for SOC 2 evidence",
     ["envs/prod/security.tf"]),
    ("2025-11-26T15:10:00+05:30", RAHUL, "feat(staging): report-builder node for the weekly finance PDF export",
     ["envs/staging/reports.tf"]),
]


def content_hash(root: Path = SAMPLE_REPO) -> str:
    h = hashlib.sha256()
    for p in sorted(x for x in root.rglob("*") if x.is_file() and ".git" not in x.parts):
        h.update(p.relative_to(root).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n"))
        h.update(b"\0")
    h.update(repr(COMMITS).encode())
    return h.hexdigest()


class FileLock:
    """Minimal cross-platform lock based on atomic ``O_EXCL`` file creation."""

    def __init__(self, path: Path, timeout: float = 180.0, stale: float = 300.0) -> None:
        self.path, self.timeout, self.stale = path, timeout, stale

    def __enter__(self) -> FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode())
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - self.path.stat().st_mtime > self.stale:
                        self.path.unlink()
                        continue
                except FileNotFoundError:
                    continue
                if time.monotonic() > deadline:
                    raise TimeoutError(f"timed out waiting for {self.path}") from None
                time.sleep(0.1)

    def __exit__(self, *exc: object) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass


def _git(args: list[str], cwd: Path | None = None, env: dict[str, str] | None = None) -> str:
    full_env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    res = subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=cwd, env=full_env, capture_output=True, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr.decode('utf-8', 'replace').strip()}")
    return res.stdout.decode("utf-8", "replace")


def _copy(src_rel: str, dst_root: Path) -> None:
    src = SAMPLE_REPO / src_rel
    dst = dst_root / src_rel
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True)
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes().replace(b"\r\n", b"\n"))


def _build(target: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="snipops-demo-build-") as tmp:
        work = Path(tmp) / "work"
        work.mkdir()
        _git(["init", "-q", "-b", "main"], cwd=work)
        _git(["config", "core.autocrlf", "false"], cwd=work)
        covered: set[str] = set()
        for date, (name, email), message, paths in COMMITS:
            for rel in paths:
                _copy(rel, work)
                covered.add(rel)
            env = {"GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": date,
                   "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": date}
            _git(["add", "-A"], cwd=work, env=env)
            msg = work.parent / "msg.txt"
            msg.write_text(message + "\n", encoding="utf-8", newline="\n")
            _git(["commit", "-q", "-F", str(msg)], cwd=work, env=env)
        expected = {p.relative_to(SAMPLE_REPO).as_posix() for p in SAMPLE_REPO.rglob("*") if p.is_file()}
        tracked = set(_git(["ls-files"], cwd=work).split("\n")) - {""}
        if tracked != expected:
            raise RuntimeError(f"scripted history does not cover the sample repo: {sorted(expected ^ tracked)}")
        # Clone beside the target: a cross-drive move cannot delete git's read-only objects on Windows.
        target.parent.mkdir(parents=True, exist_ok=True)
        staging = target.with_name(target.name + ".tmp")
        _force_rmtree(staging)
        _git(["clone", "-q", "--bare", str(work), str(staging)])
        _force_rmtree(target)
        staging.replace(target)


def _force_rmtree(path: Path) -> None:
    """``rmtree`` that also removes read-only files (git objects on Windows)."""

    def _retry(func: Callable[[str], object], failed: str, _exc: BaseException) -> None:
        os.chmod(failed, stat.S_IWRITE)
        func(failed)

    if path.exists():
        shutil.rmtree(path, onexc=_retry)


def ensure_demo_repo(cache_dir: Path | None = None, force: bool = False) -> Path:
    """Return the path of the bare repo, (re)building it when missing or stale."""
    cache = cache_dir or DEFAULT_CACHE
    bare, stamp = cache / BARE_NAME, cache / HASH_FILE
    digest = content_hash()
    if not force and bare.exists() and stamp.exists() and stamp.read_text().strip() == digest:
        return bare
    with FileLock(cache / "build.lock"):
        if not force and bare.exists() and stamp.exists() and stamp.read_text().strip() == digest:
            return bare
        _build(bare)
        stamp.write_text(digest + "\n")
    return bare


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--cache-dir", type=Path)
    a = ap.parse_args()
    print(ensure_demo_repo(a.cache_dir, a.force))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
