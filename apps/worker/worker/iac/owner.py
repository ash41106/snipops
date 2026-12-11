"""Owner detective: who should review a finding, even when the resource has no owner tag.

Signals, strongest first:

1. ``tag``        an ``owner`` / ``team`` / ``created-by`` style tag on the resource;
2. ``codeowners`` the last matching rule in the repo's CODEOWNERS for the mapped Terraform file;
3. ``git``        the most frequent author among the recent commits that touched that file;
4. ``cloudtrail`` the IAM identity that created the resource (``Create*`` / ``Run*`` / ``Allocate*``).

The result is advisory: it names who to ask and why, it never changes the safety score.
"""

from __future__ import annotations

import fnmatch
import logging
from collections import Counter
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

OWNER_TAG_KEYS = ("owner", "team", "created-by", "createdby", "created_by", "maintainer", "contact")
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
CREATE_PREFIXES = ("Create", "Run", "Allocate", "Import", "Register")


def owner_from_tags(tags: dict[str, str] | None) -> dict[str, Any] | None:
    for key, value in (tags or {}).items():
        if key.lower() in OWNER_TAG_KEYS and str(value).strip():
            return {"source": "tag", "who": str(value).strip(), "detail": f"resource tag {key}={value}"}
    return None


def _codeowners_match(pattern: str, path: str) -> bool:
    """Small subset of the CODEOWNERS (gitignore) rules: anchors, directories and globs."""
    path = path.lstrip("/")
    anchored = pattern.startswith("/")
    pat = pattern.lstrip("/")
    if pat.endswith("/"):
        pat += "**"
    if pat.endswith("/**"):
        prefix = pat[:-3]
        return path.startswith(prefix + "/") if anchored or "/" in prefix else (
            path.startswith(prefix + "/") or f"/{prefix}/" in f"/{path}"
        )
    if "/" not in pat and not anchored:  # bare name or glob: matches at any depth
        return any(fnmatch.fnmatch(part, pat) for part in path.split("/")) or fnmatch.fnmatch(path, pat)
    return fnmatch.fnmatch(path, pat.replace("**", "*")) or path.startswith(pat + "/")


def owner_from_codeowners(text: str, file_path: str) -> dict[str, Any] | None:
    match: tuple[str, list[str]] | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        pattern, *owners = line.split()
        if owners and _codeowners_match(pattern, file_path):
            match = (pattern, owners)  # the last matching rule wins
    if match is None:
        return None
    pattern, owners = match
    return {"source": "codeowners", "who": " ".join(owners), "detail": f"CODEOWNERS rule `{pattern}`"}


def read_codeowners(repo_dir: Path | None) -> str | None:
    if repo_dir is None:
        return None
    for rel in CODEOWNERS_PATHS:
        p = repo_dir / rel
        if p.is_file():
            try:
                return p.read_text(encoding="utf-8", errors="replace")
            except OSError:
                return None
    return None


def owner_from_commits(commits: list[dict[str, Any]], file_path: str) -> dict[str, Any] | None:
    authors = [str(c.get("author") or "").strip() for c in commits if c.get("author")]
    if not authors:
        return None
    who, count = Counter(authors).most_common(1)[0]
    return {
        "source": "git",
        "who": who,
        "detail": f"{count} of the last {len(authors)} commits to {file_path}",
    }


def owner_from_cloudtrail(events: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    for ev in sorted(events or [], key=lambda e: str(e.get("EventTime") or "")):
        name = str(ev.get("EventName") or "")
        user = ev.get("Username")
        if name.startswith(CREATE_PREFIXES) and user:
            when = str(ev.get("EventTime") or "")[:10]
            return {"source": "cloudtrail", "who": str(user), "detail": f"{name} on {when}"}
    return None


async def detect_owner(
    *,
    tags: dict[str, str] | None,
    repo_dir: Path | None,
    file_path: str | None,
    vcs: Any | None,
    repo_full_name: str | None,
    cloudtrail_events: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    """Collect every signal, pick the strongest. ``None`` when nothing points at anyone."""
    signals: list[dict[str, Any]] = []
    if (t := owner_from_tags(tags)) is not None:
        signals.append(t)
    if file_path:
        text = read_codeowners(repo_dir)
        if text and (c := owner_from_codeowners(text, file_path)) is not None:
            signals.append(c)
        if vcs is not None and repo_full_name:
            try:
                commits = await vcs.get_recent_commits(repo_full_name, file_path, limit=10)
            except Exception as exc:  # advisory only
                log.info("owner lookup: commits unavailable for %s: %s", file_path, exc)
                commits = []
            if (g := owner_from_commits(commits, file_path)) is not None:
                signals.append(g)
    if (ct := owner_from_cloudtrail(cloudtrail_events)) is not None:
        signals.append(ct)
    if not signals:
        return None
    return {"suggested": signals[0], "signals": signals}


def owner_markdown(owner: dict[str, Any]) -> str:
    s = owner["suggested"]
    lines = [f"Suggested reviewer: **{s['who']}** ({s['detail']}).", ""]
    others = owner.get("signals", [])[1:]
    if others:
        lines += ["Other signals:", *[f"- {o['source']}: {o['who']} ({o['detail']})" for o in others]]
    return "\n".join(lines)


__all__ = [
    "detect_owner",
    "owner_from_cloudtrail",
    "owner_from_codeowners",
    "owner_from_commits",
    "owner_from_tags",
    "owner_markdown",
]
