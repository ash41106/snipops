"""AWS onboarding: personalised cross-account read-only role templates and live AssumeRole checks."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode

from app.core.config import Settings
from app.core.errors import ApiError

logger = logging.getLogger(__name__)

ROLE_NAME = "SnipOpsReadOnly"
STACK_NAME = "SnipOps-ReadOnly-Access"
ROLE_ARN_RE = re.compile(r"^arn:aws(?:-[a-z]+)*:iam::(\d{12}):role/[\w+=,.@/-]{1,512}$")
REGION_RE = re.compile(r"^[a-z]{2}(?:-gov)?-[a-z]+-\d$")

CFN_TEMPLATE_FILE = "customer-iam-template.yaml"
TF_MODULE_FILE = "customer-iam-module.tf"


def _infra_file(settings: Settings, name: str) -> str:
    path = Path(settings.infra_dir) / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ApiError(500, "template_missing", f"onboarding template {name} is not available") from exc


def _inject_after(text: str, anchor: str, first_line_after: str, insert: str) -> str:
    """Insert ``insert`` on the line after the first ``first_line_after`` that follows ``anchor``."""
    start = text.index(anchor)
    pos = text.index(first_line_after, start) + len(first_line_after)
    eol = text.index("\n", pos) + 1
    return text[:eol] + insert + text[eol:]


def cloudformation_yaml(settings: Settings, *, external_id: str) -> str:
    """``infra/customer-iam-template.yaml`` with SnipOpsAccountId / ExternalId defaults pre-filled."""
    text = _infra_file(settings, CFN_TEMPLATE_FILE)
    text = _inject_after(
        text, "\n  SnipOpsAccountId:\n", "Type: String", f'    Default: "{settings.snipops_aws_account_id}"\n'
    )
    return _inject_after(text, "\n  ExternalId:\n", "Type: String", f'    Default: "{external_id}"\n')


def terraform_hcl(settings: Settings, *, external_id: str) -> str:
    """``infra/customer-iam-module.tf`` with ``snipops_account_id`` / ``external_id`` defaults pre-filled."""
    text = _infra_file(settings, TF_MODULE_FILE)
    text = _inject_after(
        text, 'variable "snipops_account_id" {', "type        = string",
        f'  default     = "{settings.snipops_aws_account_id}"\n',
    )
    return _inject_after(
        text, 'variable "external_id" {', "type        = string", f'  default     = "{external_id}"\n'
    )


def launch_stack_url(settings: Settings, *, external_id: str) -> str:
    params = urlencode(
        {
            "templateURL": settings.cfn_template_url,
            "stackName": STACK_NAME,
            "param_ExternalId": external_id,
            "param_SnipOpsAccountId": settings.snipops_aws_account_id,
        },
        quote_via=quote,
    )
    region = settings.aws_region
    return f"https://{region}.console.aws.amazon.com/cloudformation/home?region={region}#/stacks/create/review?{params}"


def account_id_from_role_arn(role_arn: str) -> str | None:
    match = ROLE_ARN_RE.match(role_arn.strip())
    return match.group(1) if match else None


@dataclass(frozen=True)
class AssumeRoleCheck:
    ok: bool
    account_id: str | None
    reason: str | None = None


def _assume_role_sync(role_arn: str, external_id: str, region: str) -> AssumeRoleCheck:
    import boto3
    from botocore.config import Config
    from botocore.exceptions import BotoCoreError, ClientError

    cfg = Config(retries={"max_attempts": 4, "mode": "standard"}, connect_timeout=5, read_timeout=10)
    try:
        sts = boto3.client("sts", region_name=region, config=cfg)
        creds = sts.assume_role(
            RoleArn=role_arn, RoleSessionName="snipops-onboarding-check", ExternalId=external_id, DurationSeconds=900
        )["Credentials"]
        assumed = boto3.client(
            "sts",
            region_name=region,
            config=cfg,
            aws_access_key_id=creds["AccessKeyId"],
            aws_secret_access_key=creds["SecretAccessKey"],
            aws_session_token=creds["SessionToken"],
        )
        identity = assumed.get_caller_identity()
        return AssumeRoleCheck(ok=True, account_id=str(identity["Account"]))
    except ClientError as exc:
        err = exc.response.get("Error", {})
        return AssumeRoleCheck(ok=False, account_id=None, reason=f"{err.get('Code', 'ClientError')}: {err.get('Message', '')}".strip())
    except BotoCoreError as exc:
        return AssumeRoleCheck(ok=False, account_id=None, reason=f"{type(exc).__name__}: {exc}")


async def verify_assume_role(role_arn: str, external_id: str, region: str = "us-east-1") -> AssumeRoleCheck:
    """Live ``sts:AssumeRole`` (with ExternalId) followed by ``sts:GetCallerIdentity`` as the role."""
    return await asyncio.to_thread(_assume_role_sync, role_arn, external_id, region)
