from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import hcl2
import httpx
import pytest
import yaml
from app.services import onboarding
from app.services.onboarding import AssumeRoleCheck

from .conftest import register


async def test_policies_roundtrip_and_encrypted_slack(client: httpx.AsyncClient) -> None:
    s = await register(client)
    h = s["headers"]
    policy = (await client.get("/policies", headers=h)).json()
    assert policy["min_safety_score_manual_pr"] == 0.85
    assert policy["slack_webhook_configured"] is False
    body = {
        "min_monthly_savings_usd": 50, "min_safety_score_auto_pr": 0.95, "min_safety_score_manual_pr": 0.88,
        "auto_pr_enabled_types": ["unassociated_eip", "gp2_to_gp3"], "protected_tags": {"keep": "yes"},
        "prod_requires_manual_approval": True, "slack_webhook_url": "https://hooks.slack.com/services/T/B/X",
    }
    updated = await client.put("/policies", json=body, headers=h)
    assert updated.status_code == 200, updated.text
    out = updated.json()
    assert out["slack_webhook_configured"] is True and "slack_webhook_url" not in out
    assert out["auto_pr_enabled_types"] == ["gp2_to_gp3", "unassociated_eip"]
    assert out["protected_tags"] == {"keep": "yes"}
    bad = await client.put("/policies", json={**body, "auto_pr_enabled_types": ["nuke_everything"]}, headers=h)
    assert bad.status_code == 422
    inverted = await client.put("/policies", json={**body, "min_safety_score_auto_pr": 0.5}, headers=h)
    assert inverted.status_code == 422 and inverted.json()["detail"]["code"] == "invalid_policy"
    logs = (await client.get("/audit-logs?action=policy_updated", headers=h)).json()
    assert logs["total"] == 1
    assert "hooks.slack.com" not in str(logs)


class _CfnLoader(yaml.SafeLoader):
    """SafeLoader that understands CloudFormation short-form intrinsics (``!Ref`` etc.)."""


def _cfn_tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> object:
    if isinstance(node, yaml.ScalarNode):
        return {suffix: loader.construct_scalar(node)}
    if isinstance(node, yaml.SequenceNode):
        return {suffix: loader.construct_sequence(node, deep=True)}
    assert isinstance(node, yaml.MappingNode)
    return {suffix: loader.construct_mapping(node, deep=True)}


_CfnLoader.add_multi_constructor("!", _cfn_tag)


async def test_aws_template(client: httpx.AsyncClient) -> None:
    s = await register(client)
    tpl = (await client.get("/onboarding/aws-template", headers=s["headers"])).json()
    ext = tpl["external_id"]
    assert len(ext) >= 32
    assert (await client.get("/onboarding/aws-template", headers=s["headers"])).json()["external_id"] == ext

    doc = yaml.load(tpl["cloudformation_yaml"], Loader=_CfnLoader)
    assert doc["Parameters"]["ExternalId"]["Default"] == ext
    role = doc["Resources"]["SnipOpsReadOnlyRole"]["Properties"]
    trust = role["AssumeRolePolicyDocument"]["Statement"][0]
    assert trust["Condition"]["StringEquals"]["sts:ExternalId"] == {"Ref": "ExternalId"}
    statements = role["Policies"][0]["PolicyDocument"]["Statement"]
    allowed = [a for st in statements if st["Effect"] == "Allow" for a in st["Action"]]
    assert "ce:GetCostAndUsage" in allowed
    assert any(st["Effect"] == "Deny" for st in statements)
    assert not any(a.split(":")[1].startswith(("Delete", "Terminate", "Put", "Modify")) for a in allowed)

    hcl = tpl["terraform_hcl"]
    assert ext in hcl and '"sts:ExternalId"' in hcl
    parsed = hcl2.loads(hcl)
    assert parsed["resource"] and parsed["data"]

    url = urlparse(tpl["launch_stack_url"])
    assert url.netloc.endswith("console.aws.amazon.com")
    params = parse_qs(url.fragment.split("?", 1)[1])
    assert params["param_ExternalId"] == [ext]
    assert params["stackName"] == [onboarding.STACK_NAME]


async def test_cloud_account_assume_role(client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    s = await register(client)
    h = s["headers"]
    calls: list[tuple[str, str, str]] = []

    async def fake_verify(role_arn: str, external_id: str, region: str = "us-east-1") -> AssumeRoleCheck:
        calls.append((role_arn, external_id, region))
        if role_arn.endswith("/Denied"):
            return AssumeRoleCheck(ok=False, account_id=None, reason="AccessDenied: not authorized")
        return AssumeRoleCheck(ok=True, account_id=role_arn.split(":")[4])

    monkeypatch.setattr(onboarding, "verify_assume_role", fake_verify)
    base = {"display_name": "Prod", "regions": ["us-east-1", "ap-south-1"]}
    bad_arn = await client.post("/cloud-accounts", json={**base, "role_arn": "arn:aws:iam::123:role/xyzxyzxyz"},
                                headers=h)
    assert bad_arn.status_code == 422 and bad_arn.json()["detail"]["code"] == "invalid_role_arn"
    bad_region = await client.post("/cloud-accounts", headers=h, json={
        **base, "regions": ["mars-1"], "role_arn": "arn:aws:iam::210987654321:role/SnipOps"})
    assert bad_region.status_code == 422
    denied = await client.post("/cloud-accounts", json={**base, "role_arn": "arn:aws:iam::210987654321:role/Denied"},
                               headers=h)
    assert denied.status_code == 422
    assert denied.json()["detail"]["code"] == "assume_role_failed"
    assert "AccessDenied" in denied.json()["detail"]["message"]

    ok = await client.post("/cloud-accounts", json={**base, "role_arn": "arn:aws:iam::210987654321:role/SnipOps"},
                           headers=h)
    assert ok.status_code == 201, ok.text
    acct = ok.json()
    assert acct["account_id"] == "210987654321" and acct["status"] == "connected"
    assert acct["regions"] == ["us-east-1", "ap-south-1"]
    assert "external_id" not in acct
    tpl = (await client.get("/onboarding/aws-template", headers=h)).json()
    assert calls[-1][1] == tpl["external_id"]
    dup = await client.post("/cloud-accounts", json={**base, "role_arn": "arn:aws:iam::210987654321:role/SnipOps"},
                            headers=h)
    assert dup.status_code == 409
    assert (await client.get("/cloud-accounts", headers=h)).json()["total"] == 1
    upd = await client.patch(f"/cloud-accounts/{acct['id']}", headers=h,
                             json={"regions": [" eu-north-1", "us-east-1", "eu-north-1"]})
    assert upd.status_code == 200, upd.text
    assert upd.json()["regions"] == ["eu-north-1", "us-east-1"]
    assert (await client.patch(f"/cloud-accounts/{acct['id']}", headers=h, json={"regions": ["mars-1"]})).status_code == 422
    assert (await client.patch(f"/cloud-accounts/{acct['id']}", headers=h, json={"regions": []})).status_code == 422
    assert (await client.patch("/cloud-accounts/not-a-uuid", headers=h, json={"regions": ["us-east-1"]})).status_code == 404
    assert (await client.get("/cloud-accounts", headers=h)).json()["items"][0]["regions"] == ["eu-north-1", "us-east-1"]
    assert (await client.delete(f"/cloud-accounts/{acct['id']}", headers=h)).status_code == 204
    assert (await client.get("/cloud-accounts", headers=h)).json()["total"] == 0


async def test_live_assume_role_reports_failure_without_credentials(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object
) -> None:
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN", "AWS_PROFILE"):
        monkeypatch.delenv(var, raising=False)
    missing = str(tmp_path) + "/none"
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", missing)
    monkeypatch.setenv("AWS_CONFIG_FILE", missing)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    check = await onboarding.verify_assume_role("arn:aws:iam::210987654321:role/SnipOps", "ext", "us-east-1")
    assert check.ok is False and check.reason and "NoCredentials" in check.reason


async def test_git_connections_require_github_app(client: httpx.AsyncClient) -> None:
    s = await register(client)
    resp = await client.post("/git-connections/github/callback", json={"installation_id": 42}, headers=s["headers"])
    assert resp.status_code == 503
    assert resp.json()["detail"]["code"] == "github_not_configured"
    assert (await client.get("/git-connections", headers=s["headers"])).json() == {"items": [], "total": 0}


async def test_scan_trigger_without_account(client: httpx.AsyncClient) -> None:
    s = await register(client)
    resp = await client.post("/scans/trigger", json={}, headers=s["headers"])
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "no_cloud_account"
    assert (await client.get("/jobs/00000000-0000-0000-0000-000000000001", headers=s["headers"])).status_code == 404
