import json
import subprocess
import sys
from pathlib import Path

import snipops_mcp as m

HERE = Path(__file__).parent

FID = "3f2b8c1e-0d4a-4c1b-9a7e-2b6f1e0c9d11"

FINDING = {
    "id": FID,
    "finding_type": "rightsize_ec2",
    "status": "open",
    "resource": {"name": "api", "resource_id": "i-1", "region": "us-east-1", "resource_type": "ec2_instance", "environment": "prod"},
    "monthly_savings_usd": 120.0,
    "current_monthly_usd": 240.0,
    "safety_score": 0.93,
    "iac": {"file_path": "envs/prod/compute.tf", "line_start": 12},
    "recommended_action": {"summary": "Resize m6i.2xlarge → m6i.large", "rationale": "low CPU", "advisories": []},
    "evidence": {
        "replay": {"passed": True, "minutes_simulated": 129600, "cpu": {"peak_pct": 64.0}},
        "owner": {"suggested": {"who": "@priya", "detail": "CODEOWNERS rule `/envs/`"}},
    },
    "safety_breakdown": [{"check": "env_prod", "impact": -0.08, "detail": "prod", "passed": False, "blocking": False}],
    "blast_radius_graph": {"nodes": [{"type": "dependency"}], "edges": []},
    "iac_mapping": {"mode": "terraform", "file_path": "envs/prod/compute.tf", "line_start": 12, "tier": 1,
                    "tf_address": "aws_instance.api", "downstream_dependents": []},
    "patch_preview": {"unified_diff": "-  instance_type = \"m6i.2xlarge\"\n+  instance_type = \"m6i.large\"\n"},
}


class FakeClient:
    def __init__(self):
        self.calls = []

    def get(self, path, **params):
        self.calls.append(("GET", path, params))
        if path == "/findings":
            return {"items": [FINDING], "total": 1}
        return FINDING

    def post(self, path, body=None):
        self.calls.append(("POST", path, body))
        return {"job_id": "j-1"}


def _call(name, args, client=None):
    reply = m.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}},
                     client or FakeClient())
    return reply["result"]


def test_initialize_and_list_tools():
    init = m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}, FakeClient())
    assert init["result"]["serverInfo"]["name"] == "snipops"
    tools = m.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, FakeClient())["result"]["tools"]
    names = {t["name"] for t in tools}
    assert {"snipops_list_findings", "snipops_check_safety", "snipops_get_patch", "snipops_open_pr"} <= names
    assert all("handler" not in t for t in tools)
    assert m.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, FakeClient()) is None


def test_list_and_file_lookup():
    text = _call("snipops_list_findings", {})["content"][0]["text"]
    assert "saves $120/mo" in text and "envs/prod/compute.tf:12" in text
    assert "1 finding(s) in prod/compute.tf" in _call("snipops_findings_for_file", {"file_path": "prod/compute.tf"})["content"][0]["text"]
    assert "no open findings" in _call("snipops_findings_for_file", {"file_path": "other.tf"})["content"][0]["text"]
    assert "no open findings" in _call("snipops_findings_for_file", {"file_path": "compute.tf"})["content"][0]["text"]


def test_finding_safety_and_patch_text():
    detail = _call("snipops_get_finding", {"finding_id": FID})["content"][0]["text"]
    assert "Load replay: PASSED over 129,600 minutes" in detail and "Suggested owner: @priya" in detail
    safety = _call("snipops_check_safety", {"finding_id": FID})["content"][0]["text"]
    assert "[warn] env_prod (-0.08)" in safety and "1 dependent" in safety
    patch = _call("snipops_get_patch", {"finding_id": FID})["content"][0]["text"]
    assert "```diff" in patch and 'm6i.large' in patch


def test_open_pr_posts_remediate():
    c = FakeClient()
    _call("snipops_open_pr", {"finding_id": FID}, c)
    assert c.calls[-1][:2] == ("POST", f"/findings/{FID}/remediate")


def test_errors_are_tool_errors_not_crashes():
    class Down(FakeClient):
        def get(self, path, **params):
            raise m.ApiError("cannot reach SnipOps")

    out = _call("snipops_list_findings", {}, Down())
    assert out["isError"] and "cannot reach" in out["content"][0]["text"]
    bad = m.handle({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}}, FakeClient())
    assert bad["error"]["code"] == -32602


def test_stdio_round_trip():
    msgs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    proc = subprocess.run(
        [sys.executable, str(HERE / "snipops_mcp.py")],
        input="\n".join(json.dumps(x) for x in msgs) + "\n",
        capture_output=True, text=True, timeout=30,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2]
    assert len(replies[1]["result"]["tools"]) == len(m.TOOLS)


def test_bad_input_never_kills_the_server():
    c = FakeClient()
    # non-dict arguments / params -> JSON-RPC invalid params
    for params in ({"name": "snipops_list_findings", "arguments": [1, 2]},
                   {"name": "snipops_list_findings", "arguments": "x"}, [1], "p", {"name": ["x"]}):
        r = m.handle({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": params}, c)
        assert r["error"]["code"] == -32602
    # any exception inside a tool is an isError result
    out = _call("snipops_list_findings", {"limit": "lots"})
    assert not out["isError"]  # a bad limit falls back to the default

    class Boom(FakeClient):
        def get(self, path, **params):
            raise RuntimeError("kaboom")

    assert _call("snipops_get_finding", {"finding_id": FID}, Boom())["isError"]
    assert m.handle([1, 2], c)["error"]["code"] == -32600
    assert m.handle({"id": 3, "method": "initialize", "params": "x"}, c)["result"]["protocolVersion"]


def test_finding_ids_must_be_uuids_and_are_quoted():
    c = FakeClient()
    for bad in ("../auth/api-tokens", "f-1", "", None, 5, {"a": 1}):
        out = _call("snipops_get_finding", {"finding_id": bad}, c)
        assert out["isError"] and "UUID" in out["content"][0]["text"]
    assert _call("snipops_open_pr", {"finding_id": "../../x"}, c)["isError"]
    assert not [x for x in c.calls if x[0] == "POST"]
    _call("snipops_check_safety", {"finding_id": FID.upper()}, c)
    assert c.calls[-1][1] == f"/findings/{FID}"


def test_initialize_returns_a_supported_version():
    def init(v):
        return m.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": v}},
                        FakeClient())["result"]["protocolVersion"]

    assert init("2099-01-01") == m.PROTOCOL_VERSION
    assert init("2024-11-05") == "2024-11-05"
    assert init(None) == m.PROTOCOL_VERSION


def test_path_matching_uses_whole_segments():
    assert m.path_matches("main.tf", "./main.tf")
    assert not m.path_matches("main.tf", "modules/x/main.tf")
    assert not m.path_matches("modules/x/main.tf", "main.tf")
    assert m.path_matches("modules/x/main.tf", "x/main.tf")
    assert m.path_matches("modules/x/main.tf", "/home/me/repo/modules/x/main.tf")
    assert not m.path_matches("modules/x/main.tf", "modules/xx/main.tf")
    assert not m.path_matches("a/xmain.tf", "main.tf")
    assert m.path_matches("envs/prod/compute.tf", "./envs/prod/compute.tf")


def test_limit_is_clamped_and_docstring_recommends_api_token():
    for given, want in ((0, 1), (-5, 1), (500, 100), ("7", 7), ("abc", 20), (None, 20), (2.9, 2), (float("inf"), 20)):
        c = FakeClient()
        _call("snipops_list_findings", {"limit": given}, c)
        assert c.calls[-1][2]["limit"] == want, given
    assert "long-lived API token" in m.__doc__
    try:
        m.SnipOpsClient(base_url="file:///etc/passwd")
    except m.ApiError:
        pass
    else:
        raise AssertionError("non-http URL accepted")
