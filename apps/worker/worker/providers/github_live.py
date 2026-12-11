"""Live GitHub App VCS provider (SPEC §3.1 / §13).

* App JWT (RS256, iat-60s, exp+9min) -> short-lived installation token, cached and refreshed
  5 minutes before expiry.
* The token is only ever handed to git through ``GIT_CONFIG_*`` environment variables as an
  ``http.extraHeader`` (equivalent to ``git -c http.extraHeader=...`` but not visible in argv),
  so it never lands in URLs, process listings or ``.git/config``.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import logging
import os
import subprocess
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
import jwt

from worker.providers.base import IVCSProvider, ProviderError

logger = logging.getLogger(__name__)

API_BASE = "https://api.github.com"
GIT_BASE = "https://github.com"
TOKEN_REFRESH_MARGIN_S = 300
MAX_BACKOFF_S = 60.0
GIT_TIMEOUT_S = 300
PR_LABEL = "snipops"


def verify_webhook_signature(secret: str | bytes, body: bytes, signature_header: str | None) -> bool:
    """Constant-time check of the ``X-Hub-Signature-256`` header (``sha256=<hex>``)."""
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    key = secret.encode() if isinstance(secret, str) else secret
    expected = hmac.new(key, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header[len("sha256="):])


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        segs = part.split(";")
        if any(s.strip() == 'rel="next"' for s in segs[1:]):
            return segs[0].strip().lstrip("<").rstrip(">")
    return None


class GitHubAppVCSProvider(IVCSProvider):
    def __init__(
        self,
        *,
        app_id: str | int,
        private_key_pem: str,
        installation_id: int | str,
        api_base: str = API_BASE,
        git_base: str = GIT_BASE,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        max_retries: int = 4,
    ) -> None:
        self._app_id = str(app_id)
        self._key = private_key_pem
        self._installation_id = str(installation_id)
        self._api = api_base.rstrip("/")
        self._git_base = git_base.rstrip("/")
        self._client = client or httpx.AsyncClient(timeout=30.0)
        self._owns_client = client is None
        self._clock = clock
        self._sleep = sleep
        self._max_retries = max_retries
        self._tokens: dict[str, tuple[str, float]] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    # ------------------------------------------------------------------ auth

    def app_jwt(self) -> str:
        now = int(self._clock())
        payload = {"iat": now - 60, "exp": now + 540, "iss": self._app_id}
        return jwt.encode(payload, self._key, algorithm="RS256")

    async def installation_token(self, installation_id: int | str | None = None, *, force: bool = False) -> str:
        iid = str(installation_id or self._installation_id)
        cached = self._tokens.get(iid)
        if cached and not force and cached[1] - TOKEN_REFRESH_MARGIN_S > self._clock():
            return cached[0]
        resp = await self._send(
            "POST", f"/app/installations/{iid}/access_tokens",
            headers={"Authorization": f"Bearer {self.app_jwt()}"},
        )
        data = resp.json()
        expires = datetime.fromisoformat(str(data["expires_at"]).replace("Z", "+00:00")).timestamp()
        self._tokens[iid] = (data["token"], expires)
        return str(data["token"])

    # ------------------------------------------------------------------ http

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float | None:
        """Seconds to wait before retrying, or ``None`` if the response is not retryable."""
        status = resp.status_code
        retry_after = resp.headers.get("retry-after")
        remaining = resp.headers.get("x-ratelimit-remaining")
        reset = resp.headers.get("x-ratelimit-reset")
        limited = status == 429 or (status == 403 and (retry_after is not None or remaining == "0"))
        if limited:
            if retry_after:
                try:
                    return min(float(retry_after), MAX_BACKOFF_S)
                except ValueError:
                    try:
                        dt = parsedate_to_datetime(retry_after)
                        return min(max(dt.timestamp() - self._clock(), 0.0), MAX_BACKOFF_S)
                    except (TypeError, ValueError):
                        pass
            if reset and reset.isdigit():
                return min(max(float(reset) - self._clock(), 0.0) + 1.0, MAX_BACKOFF_S)
            return min(2.0**attempt, MAX_BACKOFF_S)
        if status in (500, 502, 503, 504):
            return min(2.0**attempt, MAX_BACKOFF_S)
        return None

    async def _send(
        self, method: str, url: str, *, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> httpx.Response:
        full = url if url.startswith("http") else f"{self._api}{url}"
        hdrs = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28", **(headers or {})}
        last: str = ""
        for attempt in range(self._max_retries + 1):
            try:
                resp = await self._client.request(method, full, headers=hdrs, **kwargs)
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}"
                if attempt >= self._max_retries:
                    raise ProviderError(f"GitHub request failed: {last}", code="github_unreachable", retryable=True) from exc
                await self._sleep(min(2.0**attempt, MAX_BACKOFF_S))
                continue
            if resp.status_code < 400:
                return resp
            delay = self._retry_delay(resp, attempt)
            if delay is not None and attempt < self._max_retries:
                await self._sleep(delay)
                continue
            raise ProviderError(
                f"GitHub {method} {url.split('?')[0]} returned {resp.status_code}: {resp.text[:300]}",
                code=f"github_{resp.status_code}",
                retryable=delay is not None,
            )
        raise ProviderError(f"GitHub request exhausted retries: {last}", code="github_retries", retryable=True)

    async def _api_call(self, method: str, path: str, *, installation_id: int | str | None = None, **kwargs: Any) -> httpx.Response:
        for attempt in (0, 1):
            token = await self.installation_token(installation_id, force=attempt == 1)
            try:
                return await self._send(method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs)
            except ProviderError as exc:
                if exc.code == "github_401" and attempt == 0:
                    continue
                raise
        raise ProviderError("unauthorized", code="github_401")  # pragma: no cover

    async def _paginate(
        self, path: str, *, key: str | None = None, params: dict[str, Any] | None = None,
        installation_id: int | str | None = None,
    ) -> list[Any]:
        items: list[Any] = []
        url: str | None = path
        query = {"per_page": 100, **(params or {})}
        seen: set[str] = set()
        while url and url not in seen:  # never follow a "next" link that loops back
            seen.add(url)
            resp = await self._api_call("GET", url, installation_id=installation_id, params=query if url == path else None)
            data = resp.json()
            items.extend(data[key] if key else data)
            url = _next_link(resp.headers.get("link"))
        return items

    # ------------------------------------------------------------------ git

    async def _git(self, args: list[str], *, cwd: str | None = None) -> None:
        token = await self.installation_token()
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "1",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
        }

        def run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["git", *args], cwd=cwd, env=env, capture_output=True, text=True,
                encoding="utf-8", timeout=GIT_TIMEOUT_S, check=False,
            )

        try:
            proc = await asyncio.to_thread(run)
        except (subprocess.TimeoutExpired, OSError) as exc:
            raise ProviderError(f"git {args[0]} failed: {type(exc).__name__}", code="git_failed", retryable=True) from exc
        if proc.returncode != 0:
            msg = proc.stderr.replace(token, "***").replace(basic, "***").strip()[:400]
            raise ProviderError(f"git {args[0]} failed: {msg}", code="git_failed")

    def _repo_url(self, repo_full_name: str) -> str:
        return f"{self._git_base}/{repo_full_name}.git"

    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None:
        await self._git(["clone", "--depth", "50", "--branch", branch, "--single-branch",
                         self._repo_url(repo_full_name), target_dir])

    # ------------------------------------------------------------------ IVCSProvider

    async def get_recent_commits(self, repo_full_name: str, file_path: str, limit: int = 5) -> list[dict[str, Any]]:
        resp = await self._api_call(
            "GET", f"/repos/{repo_full_name}/commits", params={"path": file_path, "per_page": min(limit, 100)}
        )
        out: list[dict[str, Any]] = []
        for item in resp.json()[:limit]:
            sha = item["sha"]
            detail = (await self._api_call("GET", f"/repos/{repo_full_name}/commits/{sha}")).json()
            patch = next((f.get("patch", "") for f in detail.get("files", []) if f.get("filename") == file_path), "")
            commit = item.get("commit", {})
            author = commit.get("author") or {}
            out.append({
                "sha": sha,
                "author": author.get("name") or (item.get("author") or {}).get("login") or "",
                "date": author.get("date") or datetime.now(UTC).isoformat(),
                "message": commit.get("message", ""),
                "patch": patch,
            })
        return out

    async def create_pull_request(
        self, repo_full_name: str, head_branch: str, base_branch: str, title: str,
        body_markdown: str, local_repo_dir: str,
    ) -> dict[str, Any]:
        ref = f"refs/heads/{head_branch}"
        await self._git(["push", self._repo_url(repo_full_name), f"{ref}:{ref}"], cwd=local_repo_dir)
        owner = repo_full_name.split("/")[0]
        try:
            resp = await self._api_call(
                "POST", f"/repos/{repo_full_name}/pulls",
                json={"title": title, "body": body_markdown, "head": head_branch, "base": base_branch},
            )
            pr = resp.json()
        except ProviderError as exc:
            if exc.code != "github_422":
                raise
            existing = (await self._api_call(
                "GET", f"/repos/{repo_full_name}/pulls",
                params={"head": f"{owner}:{head_branch}", "state": "open"},
            )).json()
            if not existing:
                raise
            pr = existing[0]
        number = int(pr["number"])
        try:
            await self._api_call("POST", f"/repos/{repo_full_name}/issues/{number}/labels", json={"labels": [PR_LABEL]})
        except ProviderError as exc:
            logger.info("could not label PR #%s: %s", number, exc.code)
        return {
            "number": number,
            "url": pr["html_url"],
            "state": "open",
            "head_sha": (pr.get("head") or {}).get("sha", ""),
            "simulated": False,
        }

    async def comment_on_pr(self, repo_full_name: str, number: int, body_markdown: str) -> bool:
        await self._api_call(
            "POST", f"/repos/{repo_full_name}/issues/{int(number)}/comments", json={"body": body_markdown}
        )
        return True

    async def list_installation_repositories(self, installation_id: int | str) -> list[dict[str, Any]]:
        repos = await self._paginate(
            "/installation/repositories", key="repositories", installation_id=installation_id
        )
        return [
            {
                "id": r["id"], "full_name": r["full_name"], "private": r.get("private", False),
                "default_branch": r.get("default_branch", "main"),
            }
            for r in repos
        ]
