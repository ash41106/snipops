"""Provider construction: demo providers for demo accounts, live providers otherwise.

The inputs are duck-typed (any object exposing the used attributes), so both ORM rows and plain
objects work. Live-provider constructors are called with only the keyword arguments they accept.
"""

from __future__ import annotations

import inspect
from datetime import datetime
from typing import Any

from worker.providers.base import ICloudProvider, IVCSProvider


def call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Call ``fn`` passing only the keyword arguments its signature accepts."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def build_cloud_provider(
    account: Any,
    settings: Any,
    applied_changes: dict[str, dict[str, Any]] | None = None,
    *,
    now: datetime | None = None,
) -> ICloudProvider:
    """``account``: provider, role_arn, external_id, regions, account_id."""
    if account.provider == "demo_aws":
        from worker.providers.demo_sandbox import DemoSandboxProvider

        return DemoSandboxProvider(
            getattr(settings, "demo_data_dir", None), now=now, applied_changes=applied_changes or {}
        )
    from worker.providers.aws_live import AwsLiveProvider

    return call_with_supported_kwargs(
        AwsLiveProvider,
        role_arn=account.role_arn,
        external_id=account.external_id,
        regions=list(account.regions or []),
        account_id=account.account_id,
        settings=settings,
    )


def build_vcs_provider(git_connection: Any, settings: Any) -> IVCSProvider:
    """``git_connection``: provider, installation_id, repo_full_name, default_branch."""
    if git_connection.provider == "demo_git":
        from worker.providers.demo_vcs import DemoVCSProvider

        return DemoVCSProvider()
    from worker.providers.github_live import GitHubAppVCSProvider

    return call_with_supported_kwargs(
        GitHubAppVCSProvider,
        installation_id=git_connection.installation_id,
        app_id=getattr(settings, "github_app_id", None),
        private_key=getattr(settings, "github_app_private_key", None),
        settings=settings,
    )
