#!/usr/bin/env python3
"""SnipOps MCP server: lets coding agents (Claude Code, Cursor, Copilot ...) ask SnipOps
"is this Terraform wasteful, and is it safe to change?" without leaving the editor.

Standard library only (no ``mcp`` package needed): the Model Context Protocol over stdio is
newline-delimited JSON-RPC 2.0, which this file speaks directly.

Configuration (environment variables):

* ``SNIPOPS_API_URL``   API base, default ``http://localhost:8000``
* ``SNIPOPS_TOKEN``     recommended: a long-lived API token from Settings > Organization > API tokens
                        (role viewer, or engineer if the agent may open PRs; revoke it there), or
* ``SNIPOPS_EMAIL`` + ``SNIPOPS_PASSWORD`` to log in on first use, or
* ``SNIPOPS_DEMO=1``    open a demo workspace (no AWS, no account needed)

Register it, for example in Claude Code::

    claude mcp add snipops -- python apps/mcp/snipops_mcp.py

Tools are read-only except ``snipops_open_pr``, which asks SnipOps to open a *validated pull
request*: nothing changes in AWS, and a human still reviews and merges.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "snipops", "version": "0.1.0"}
API_PREFIX = "/api/v1"
TIMEOUT_S = 60


class ApiError(RuntimeError):
    pass


class SnipOpsClient:
    def __init__(self, base_url: str | None = None, token: str | None = None) -> None:
        self.base = (base_url or os.environ.get("SNIPOPS_API_URL") or "http://localhost:8000").rstrip("/")
        if urllib.parse.urlsplit(self.base).scheme not in ("http", "https"):
            raise ApiError(f"SNIPOPS_API_URL must be an http(s) URL, got {self.base!r}")
        self.token = token or os.environ.get("SNIPOPS_TOKEN") or None

    # ------------------------------------------------------------------ http
    def _request(self, method: str, path: str, body: dict[str, Any] | None = None, *, auth: bool = True) -> Any:
        url = f"{self.base}{API_PREFIX}{path}"
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method)  # noqa: S310 (scheme checked in __init__)
        req.add_header("Accept", "application/json")
        if data is not None:
            req.add_header("Content-Type", "application/json")
        if auth:
            req.add_header("Authorization", f"Bearer {self._ensure_token()}")
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:  # noqa: S310 (configured URL)
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise ApiError(f"{method} {path} -> HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise ApiError(f"cannot reach SnipOps at {self.base}: {exc.reason}") from exc
        return json.loads(raw) if raw else None

    def _ensure_token(self) -> str:
        if self.token:
            return self.token
        email, password = os.environ.get("SNIPOPS_EMAIL"), os.environ.get("SNIPOPS_PASSWORD")
        if email and password:
            out = self._request("POST", "/auth/login", {"email": email, "password": password}, auth=False)
        elif os.environ.get("SNIPOPS_DEMO") == "1":
            out = self._request("POST", "/auth/demo-session", {}, auth=False)
        else:
            raise ApiError("not configured: set SNIPOPS_TOKEN, SNIPOPS_EMAIL + SNIPOPS_PASSWORD, or SNIPOPS_DEMO=1")
        self.token = str(out["access_token"])
        return self.token

    def get(self, path: str, **params: Any) -> Any:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return self._request("GET", path + (f"?{query}" if query else ""))

    def post(self, path: str, body: dict[str, Any] | None = None) -> Any:
        return self._request("POST", path, body or {})


# ---------------------------------------------------------------------- tool logic


def _money(v: Any) -> str:
    v = float(v or 0)
    return f"${v:,.0f}/mo" if v >= 10 else f"${v:,.2f}/mo"


def _line(f: dict[str, Any]) -> str:
    res = f.get("resource") or {}
    iac = f.get("iac") or {}
    where = f"{iac.get('file_path')}:{iac.get('line_start')}" if iac.get("file_path") else "not in Terraform (ClickOps)"
    return (
        f"- {f['id']} | {f.get('finding_type')} | {res.get('name') or res.get('resource_id')} "
        f"({res.get('region')}) | saves {_money(f.get('monthly_savings_usd'))} | "
        f"safety {float(f.get('safety_score') or 0):.3f} | {f.get('status')} | {where}"
    )


def _limit(value: Any, default: int = 20) -> int:
    """1-100, whatever the agent sends (bad values use the default)."""
    try:
        n = int(float(value)) if value not in (None, "") else default
    except (TypeError, ValueError, OverflowError):
        n = default
    return max(1, min(100, n))


def list_findings(c: SnipOpsClient, args: dict[str, Any]) -> str:
    out = c.get(
        "/findings",
        status=args.get("status") or "open",
        finding_type=args.get("finding_type"),
        min_savings=args.get("min_savings"),
        limit=_limit(args.get("limit")),
    )
    items = out.get("items", [])
    if not items:
        return "No findings match."
    total = sum(float(f.get("monthly_savings_usd") or 0) for f in items)
    return f"{out.get('total', len(items))} finding(s); these {len(items)} save {_money(total)}:\n" + "\n".join(
        _line(f) for f in items
    )


def _norm_path(path: Any) -> str:
    p = str(path or "").replace("\\", "/")
    while p.startswith("./"):
        p = p.removeprefix("./")
    return p


def path_matches(mapped: str, want: str) -> bool:
    """Same file, compared on whole path segments: ``main.tf`` never matches ``modules/x/main.tf``."""
    p, w = _norm_path(mapped).lstrip("/"), _norm_path(want)
    if not p or not w:
        return False
    if p == w.lstrip("/"):
        return True
    if "/" in w.lstrip("/") and p.endswith("/" + w.lstrip("/")):
        return True  # the caller gave a shorter, but multi-segment, repo path
    # the caller gave an absolute / longer path; the mapped path must be multi-segment to avoid root clashes
    return "/" in p and w.endswith("/" + p)


def findings_for_file(c: SnipOpsClient, args: dict[str, Any]) -> str:
    want = _norm_path(args.get("file_path"))
    if not want:
        raise ApiError("file_path is required")
    out = c.get("/findings", status="open,blocked_safety,pr_created", limit=500)
    hits = [f for f in out.get("items", []) if path_matches((f.get("iac") or {}).get("file_path") or "", want)]
    if not hits:
        return f"SnipOps has no open findings mapped to {want}."
    return f"{len(hits)} finding(s) in {want}:\n" + "\n".join(_line(f) for f in hits)


def _fid(args: dict[str, Any]) -> str:
    raw = args.get("finding_id")
    try:
        value = str(uuid.UUID(str(raw)))
    except (ValueError, TypeError, AttributeError):
        raise ApiError("finding_id must be a SnipOps finding UUID (from snipops_list_findings)") from None
    return urllib.parse.quote(value, safe="")


def get_finding(c: SnipOpsClient, args: dict[str, Any]) -> str:
    f = c.get(f"/findings/{_fid(args)}")
    res, action = f.get("resource") or {}, f.get("recommended_action") or {}
    ev = f.get("evidence") or {}
    parts = [
        f"{f.get('finding_type')} on {res.get('name') or res.get('resource_id')} ({res.get('resource_type')}, "
        f"{res.get('region')}, env {res.get('environment')})",
        f"Action: {action.get('summary')}",
        f"Why: {action.get('rationale')}",
        f"Savings: {_money(f.get('monthly_savings_usd'))} (current {_money(f.get('current_monthly_usd'))})",
        f"Safety score: {float(f.get('safety_score') or 0):.3f}; status {f.get('status')}",
    ]
    if isinstance(ev.get("replay"), dict):
        r = ev["replay"]
        parts.append(
            f"Load replay: {str(r.get('verdict') or ('passed' if r.get('passed') else 'failed')).upper()} over {r.get('minutes_simulated'):,} minutes "
            f"(peak CPU on target {((r.get('cpu') or {}).get('peak_pct'))}%)"
        )
    if isinstance(ev.get("owner"), dict) and ev["owner"].get("suggested"):
        s = ev["owner"]["suggested"]
        parts.append(f"Suggested owner: {s.get('who')} ({s.get('detail')})")
    for adv in action.get("advisories") or []:
        parts.append(f"Note: {adv}")
    return "\n".join(parts)


def check_safety(c: SnipOpsClient, args: dict[str, Any]) -> str:
    f = c.get(f"/findings/{_fid(args)}")
    lines = [f"Safety score {float(f.get('safety_score') or 0):.3f}; status {f.get('status')}."]
    for item in f.get("safety_breakdown") or []:
        mark = "ok " if item.get("passed") else ("BLOCK" if item.get("blocking") else "warn")
        lines.append(f"[{mark}] {item.get('check')} ({float(item.get('impact') or 0):+.2f}): {item.get('detail')}")
    graph = f.get("blast_radius_graph") or {}
    deps = [n for n in graph.get("nodes", []) if n.get("type") == "dependency"]
    lines.append(f"Blast radius: {len(deps)} dependent resource(s).")
    mapping = f.get("iac_mapping") or {}
    if mapping.get("downstream_dependents"):
        lines.append("Terraform that depends on it: " + ", ".join(mapping["downstream_dependents"]))
    if f.get("intent_explanation"):
        lines.append(f"Intent guardrail: {f['intent_explanation']}")
    if f.get("requires_override"):
        lines.append("Opening a PR needs an admin override with a reason.")
    return "\n".join(lines)


def get_patch(c: SnipOpsClient, args: dict[str, Any]) -> str:
    f = c.get(f"/findings/{_fid(args)}")
    mapping = f.get("iac_mapping") or {}
    preview = f.get("patch_preview") or {}
    if mapping.get("mode") != "terraform":
        runbook = f.get("runbook_sh")
        return "Not managed by Terraform (ClickOps)." + (f" Runbook:\n```bash\n{runbook}\n```" if runbook else "")
    diff = preview.get("unified_diff") or ""
    if not diff:
        return f"No code change for this finding ({preview.get('error') or mapping.get('reasoning') or 'advisory'})."
    return (
        f"Terraform: {mapping.get('file_path')} line {mapping.get('line_start')} "
        f"(address {mapping.get('tf_address')}, mapping tier {mapping.get('tier')}).\n"
        f"```diff\n{diff.rstrip()}\n```\n"
        "Apply it yourself, or call snipops_open_pr to get a validated PR with a rollback script."
    )


def open_pr(c: SnipOpsClient, args: dict[str, Any]) -> str:
    out = c.post(f"/findings/{_fid(args)}/remediate")
    return "Pull request requested; SnipOps validates the patch first. " + json.dumps(out)[:400]


_ID = {"finding_id": {"type": "string", "description": "SnipOps finding id (from snipops_list_findings)"}}
TOOLS: list[dict[str, Any]] = [
    {
        "name": "snipops_list_findings",
        "description": "List cloud-waste findings SnipOps proved from AWS telemetry, biggest savings first.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "open (default), pr_created, merged, blocked_safety; comma list ok"},
                "finding_type": {"type": "string", "description": "e.g. rightsize_ec2, gp2_to_gp3, log_no_retention"},
                "min_savings": {"type": "number", "description": "minimum monthly savings in USD"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
        },
        "handler": list_findings,
    },
    {
        "name": "snipops_findings_for_file",
        "description": "Findings whose resource is defined in this Terraform file (use on the file you are editing).",
        "inputSchema": {
            "type": "object",
            "properties": {"file_path": {"type": "string", "description": "repo-relative path, e.g. modules/disk/main.tf (matched on whole path segments; a bare main.tf means the root file)"}},
            "required": ["file_path"],
        },
        "handler": findings_for_file,
    },
    {
        "name": "snipops_get_finding",
        "description": "Evidence for one finding: what to change, why, savings, load replay and suggested owner.",
        "inputSchema": {"type": "object", "properties": _ID, "required": ["finding_id"]},
        "handler": get_finding,
    },
    {
        "name": "snipops_check_safety",
        "description": "Is it safe to change? Safety score, every check, blast radius, Terraform dependents, intent.",
        "inputSchema": {"type": "object", "properties": _ID, "required": ["finding_id"]},
        "handler": check_safety,
    },
    {
        "name": "snipops_get_patch",
        "description": "The exact Terraform diff SnipOps would apply (file, line, unified diff).",
        "inputSchema": {"type": "object", "properties": _ID, "required": ["finding_id"]},
        "handler": get_patch,
    },
    {
        "name": "snipops_open_pr",
        "description": "Ask SnipOps to open a validated pull request (with rollback script) for a finding. "
        "Changes nothing in AWS; a human still merges.",
        "inputSchema": {"type": "object", "properties": _ID, "required": ["finding_id"]},
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
        "handler": open_pr,
    },
]
for _t in TOOLS:
    _t.setdefault("annotations", {"readOnlyHint": True})
_BY_NAME = {t["name"]: t for t in TOOLS}


# ---------------------------------------------------------------------- JSON-RPC


def _error(mid: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(msg: Any, client: SnipOpsClient) -> dict[str, Any] | None:
    """Answer one JSON-RPC message; ``None`` for notifications. Never raises."""
    if not isinstance(msg, dict):
        return _error(None, -32600, "invalid request")
    try:
        return _handle(msg, client)
    except Exception as exc:  # the server must outlive any bad request
        mid = msg.get("id")
        return None if mid is None else _error(mid, -32603, f"internal error: {type(exc).__name__}")


def _handle(msg: dict[str, Any], client: SnipOpsClient) -> dict[str, Any] | None:
    method, mid = msg.get("method"), msg.get("id")
    if mid is None:  # notification (e.g. notifications/initialized)
        return None

    def ok(result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    if method == "initialize":
        params = msg.get("params")
        asked = params.get("protocolVersion") if isinstance(params, dict) else None
        return ok(
            {
                # the requested version if we speak it, otherwise our own (the client decides whether to continue)
                "protocolVersion": asked if asked in SUPPORTED_PROTOCOL_VERSIONS else PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
                "instructions": "Use SnipOps to check whether AWS resources in Terraform are wasteful and "
                "safe to change before editing them.",
            }
        )
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{k: v for k, v in t.items() if k != "handler"} for t in TOOLS]})
    if method == "tools/call":
        params = msg.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return _error(mid, -32602, "params must be an object")
        name = params.get("name")
        tool = _BY_NAME.get(name) if isinstance(name, str) else None
        if tool is None:
            return _error(mid, -32602, f"unknown tool {name!r}")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            return _error(mid, -32602, "arguments must be an object")
        try:
            text = tool["handler"](client, arguments)
            return ok({"content": [{"type": "text", "text": text}], "isError": False})
        except ApiError as exc:
            return ok({"content": [{"type": "text", "text": f"SnipOps error: {exc}"}], "isError": True})
        except Exception as exc:  # any bug in a tool is a tool error, never a dead server
            return ok({"content": [{"type": "text", "text": f"SnipOps error: {type(exc).__name__}: {exc}"}],
                       "isError": True})
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {method}"}}


def main() -> None:
    client = SnipOpsClient()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except (ValueError, RecursionError):  # JSONDecodeError is a ValueError
            reply: dict[str, Any] | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            reply = handle(msg, client)
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
