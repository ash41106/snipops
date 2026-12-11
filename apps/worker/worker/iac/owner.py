"""Owner detective: who should review a finding, even when the resource has no owner tag.

Signals, strongest first:

1. ``tag``        an ``owner`` / ``team`` / ``created-by`` style tag on the resource;
2. ``codeowners`` the last matching rule in the repo's CODEOWNERS for the mapped Terraform file;
3. ``git``        the most frequent author among the recent commits that touched that file;
4. ``cloudtrail`` the IAM identity that created the resource (``Create*`` / ``Run*`` / ``Allocate*``).

The result is advisory: it names who to ask and why, it never changes the safety score.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

OWNER_TAG_KEYS = ("owner", "team", "created-by", "createdby", "created_by", "maintainer", "contact")
CODEOWNERS_PATHS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
CREATE_PREFIXES = ("Create", "Run", "Allocate", "Import", "Register")
SNIPOPS_BOT_NAMES = {"snipops[bot]", "snipops", "snipops-bot"}


def _is_bot(author: str) -> bool:
    a = author.strip().lower()
    return a in SNIPOPS_BOT_NAMES or a.endswith("[bot]")


def _glob_re(pat: str) -> str:
    """gitignore-style glob to regex: ``*`` and ``?`` stay inside one segment, ``**`` crosses them."""
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if pat.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pat.startswith("/**", i) and i + 3 == len(pat):
            out.append("/.*")
            i += 3
        elif pat.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = pat.find("]", i + 1)
            if j == -1:
                out.append(re.escape(c))
                i += 1
            else:
                body = pat[i + 1:j].replace("\\", "\\\\")
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def owner_from_tags(tags: dict[str, str] | None) -> dict[str, Any] | None:
    for key, value in (tags or {}).items():
        if key.lower() in OWNER_TAG_KEYS and str(value).strip():
            return {"source": "tag", "who": str(value).strip(), "detail": f"resource tag {key}={value}"}
    return None


def _codeowners_match(pattern: str, path: str) -> bool:
    """CODEOWNERS (gitignore) matching: anchors, directories, ``*`` within a segment and ``**`` across them."""
    path = path.lstrip("/")
    if pattern == "*":
        return True
    directory = pattern.endswith("/")
    pat = pattern.rstrip("/")
    anchored = pat.startswith("/") or "/" in pat  # a slash anywhere but the end anchors to the repo root
    pat = pat.lstrip("/")
    if not pat:
        return False
    body = _glob_re(pat)
    head = "" if anchored else "(?:.*/)?"
    # the pattern names the file itself, or (always for "dir/") a directory that contains it. As on GitHub,
    # a wildcard last segment ("docs/*") matches only direct children, not deeper files.
    last = pat.rsplit("/", 1)[-1]
    tail = "/.*" if directory else ("" if any(ch in last for ch in "*?[") and last != "**" else "(?:/.*)?")
    return re.fullmatch(head + body + tail, path) is not None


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
    authors = [a for c in commits if c.get("author") and not _is_bot(a := str(c.get("author")).strip())]
    if not authors:
        return None
    who, count = Counter(authors).most_common(1)[0]
    return {
        "source": "git",
        "who": who,
        "detail": f"{count} of the last {len(authors)} commits to {file_path}",
    }


_AUTOMATION = re.compile(
    r"terraform|terragrunt|atlantis|spacelift|env0|scalr|github|gitlab|jenkins|circleci|buildkite|codebuild|"
    r"codepipeline|pipeline|deploy|automation|(^|[-_.@/])(ci|cd|cicd|bot)([-_.@/]|$)|cloudformation|"
    r"autoscaling|karpenter|eks-|botocore|boto3|aws-sdk|aws-cli|snipops",
    re.IGNORECASE,
)


def _is_automation(user: str, event: dict[str, Any]) -> bool:
    """Root, AWS service roles and CI / IaC sessions are not a person to ask."""
    u = user.strip()
    if u.lower() == "root" or u.startswith("AWSServiceRoleFor") or u.endswith(".amazonaws.com"):
        return True
    raw = event.get("CloudTrailEvent")
    if isinstance(raw, str) and raw:
        import json

        try:
            ident = (json.loads(raw) or {}).get("userIdentity") or {}
        except ValueError:
            ident = {}
        if ident.get("type") in ("Root", "AWSService"):
            return True
        role = str(((ident.get("sessionContext") or {}).get("sessionIssuer") or {}).get("userName") or "")
        if role.startswith("AWSServiceRoleFor") or (role and _AUTOMATION.search(role)):
            return True
    return bool(_AUTOMATION.search(u))


def owner_from_cloudtrail(events: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    for ev in sorted(events or [], key=lambda e: str(e.get("EventTime") or "")):
        name = str(ev.get("EventName") or "")
        user = ev.get("Username")
        if name.startswith(CREATE_PREFIXES) and user and not _is_automation(str(user), ev):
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
