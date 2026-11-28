"""Offline fakes for the safety-gate tests (no network, no git, no API key)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from worker.domain import (
    ActionKind,
    CandidateFinding,
    DiscoveredResource,
    Environment,
    FindingType,
    IacMapping,
    IacReference,
    NetworkDependencies,
    RecommendedAction,
    ResourceType,
    WorkloadClass,
)
from worker.providers.base import ICloudProvider, IVCSProvider, ProviderError
from worker.providers.demo_sandbox import find_demo_data_dir, load_demo_module

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
ACCOUNT = "491325678104"
REPO = "acme-corp/infrastructure"
DEMO_DIR = find_demo_data_dir()
SAMPLE_REPO = DEMO_DIR / "sample-infra-repo"


class FakeCloud(ICloudProvider):
    def __init__(
        self,
        network: dict[str, NetworkDependencies] | None = None,
        cloudtrail: dict[str, list[dict[str, Any]]] | None = None,
        *,
        network_error: bool = False,
    ) -> None:
        self.network = network or {}
        self.trail = cloudtrail or {}
        self.network_error = network_error

    async def _unused(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("not used by the safety gate")

    async def list_ebs_volumes(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def list_ec2_instances(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def list_rds_instances(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def list_nat_gateways(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def list_elastic_ips(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def list_ebs_snapshots(self, region: str) -> list[dict[str, Any]]:
        return await self._unused()

    async def get_metric_timeseries(self, *args: Any, **kwargs: Any) -> list[tuple[datetime, float]]:
        return await self._unused()

    async def lookup_cloudtrail_events(
        self, resource_id: str, lookback_days: int = 90
    ) -> list[dict[str, Any]]:
        return list(self.trail.get(resource_id, []))

    async def get_network_dependencies(self, resource_id: str, region: str) -> dict[str, Any]:
        if self.network_error:
            raise ProviderError("throttled", code="throttling")
        deps = self.network.get(resource_id) or NetworkDependencies(resource_id=resource_id, region=region)
        return deps.model_dump(mode="json")

    async def get_tfstate_files(self, bucket: str, prefix: str = "") -> list[dict[str, Any]]:
        return await self._unused()

    async def get_cost_and_usage(
        self, resource_id: str, start: datetime, end: datetime
    ) -> list[dict[str, Any]]:
        return await self._unused()

    async def get_unit_pricing(self, service_code: str, region: str, filters: dict[str, str]) -> float:
        return await self._unused()


class FixtureVCS(IVCSProvider):
    """Serves the demo repo's commit history (``build_demo_repo.COMMITS``) without git.

    Each commit's patch is the full-file addition of the file as it exists in the sample repo,
    mirroring ``git log -p`` for files added in a single commit.
    """

    def __init__(self, repo_root: Path = SAMPLE_REPO) -> None:
        self.repo_root = repo_root
        builder = load_demo_module(DEMO_DIR, "build_demo_repo.py", "snipops_demo_build_repo")
        self.commits: list[tuple[str, tuple[str, str], str, list[str]]] = list(builder.COMMITS)
        self.calls: list[str] = []

    def _touches(self, paths: list[str], file_path: str) -> bool:
        return any(file_path == p or file_path.startswith(p.rstrip("/") + "/") for p in paths)

    async def get_recent_commits(
        self, repo_full_name: str, file_path: str, limit: int = 5
    ) -> list[dict[str, Any]]:
        self.calls.append(file_path)
        source = self.repo_root / file_path
        content = source.read_text(encoding="utf-8") if source.is_file() else ""
        lines = content.splitlines()
        patch = f"--- /dev/null\n+++ b/{file_path}\n@@ -0,0 +1,{len(lines)} @@\n" + "\n".join(
            "+" + x for x in lines
        )
        out: list[dict[str, Any]] = []
        for index, (date, (author, _email), message, paths) in enumerate(reversed(self.commits)):
            if self._touches(paths, file_path):
                out.append(
                    {
                        "sha": f"{index:02d}" + "ab" * 19,
                        "author": author,
                        "date": date,
                        "message": message,
                        "patch": patch,
                    }
                )
        return out[:limit]

    async def clone_repo_ephemeral(self, repo_full_name: str, branch: str, target_dir: str) -> None:
        raise AssertionError("not used by the safety gate")

    async def create_pull_request(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("not used by the safety gate")


class FakeLLM:
    def __init__(self, answer: dict[str, Any] | None = None, *, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.prompts: list[str] = []

    async def structured(self, *, system: str, user: str, schema: Any, max_tokens: int = 1024) -> Any:
        self.prompts.append(user)
        if self.error is not None:
            raise self.error
        return schema.model_validate(self.answer)


def ec2(
    resource_id: str, name: str, env: Environment, region: str = "us-east-1", **specs: Any
) -> DiscoveredResource:
    tags = {"Name": name, "Environment": env.value, "ManagedBy": "terraform"}
    tags.update(specs.pop("tags", {}))
    return DiscoveredResource(
        resource_id=resource_id,
        resource_arn=f"arn:aws:ec2:{region}:{ACCOUNT}:instance/{resource_id}",
        resource_type=ResourceType.EC2_INSTANCE,
        region=region,
        account_id=ACCOUNT,
        name=name,
        environment=env,
        tags=tags,
        specs={
            "instance_type": "m5.2xlarge",
            "vcpu": 8,
            "ram_gb": 32,
            "arch": "x86_64",
            "state": "running",
            **specs,
        },
        monthly_cost_usd=280.32,
    )


def resource(
    resource_id: str,
    rtype: ResourceType,
    name: str,
    env: Environment,
    *,
    region: str = "us-east-1",
    tags: dict[str, str] | None = None,
    specs: dict[str, Any] | None = None,
) -> DiscoveredResource:
    all_tags = {"Name": name}
    if env is not Environment.UNKNOWN:
        all_tags["Environment"] = env.value
    all_tags.update(tags or {})
    return DiscoveredResource(
        resource_id=resource_id,
        resource_arn=f"arn:aws:ec2:{region}:{ACCOUNT}:{rtype.value}/{resource_id}",
        resource_type=rtype,
        region=region,
        account_id=ACCOUNT,
        name=name,
        environment=env,
        tags=all_tags,
        specs=specs or {},
    )


def finding(
    res: DiscoveredResource,
    ftype: FindingType,
    action: ActionKind,
    *,
    wclass: WorkloadClass,
    savings: float = 100.0,
    memory: bool | None = None,
    window: float = 90.0,
    destructive: bool | None = None,
    automatable: bool = True,
    target: dict[str, Any] | None = None,
) -> CandidateFinding:
    return CandidateFinding(
        resource_id=res.resource_id,
        resource_type=res.resource_type,
        finding_type=ftype,
        workload_class=wclass,
        detector=f"test.{ftype.value}",
        current_monthly_usd=savings * 2,
        projected_monthly_usd=savings,
        monthly_savings_usd=savings,
        recommended_action=RecommendedAction(
            action=action,
            summary=f"{action.value} {res.name}",
            rationale="test",
            target=target or {},
            destructive=action is ActionKind.TEARDOWN if destructive is None else destructive,
            automatable=automatable,
        ),
        observation_window_days=window,
        memory_metric_available=memory,
    )


def tf_mapping(
    file_path: str,
    address: str,
    *,
    tier: int = 1,
    resolver: str = "tfstate",
    references: list[IacReference] | None = None,
    downstream: list[str] | None = None,
) -> IacMapping:
    return IacMapping(
        mode="terraform",
        tier=tier,  # type: ignore[arg-type]
        resolver=resolver,  # type: ignore[arg-type]
        confidence=1.0 if tier == 1 else 0.86,
        origin_hint="terraform",
        repo=REPO,
        file_path=file_path,
        tf_address=address,
        references=references or [],
        downstream_dependents=downstream or [],
    )


def clickops_mapping(runbook: str = "#!/usr/bin/env bash\nset -euo pipefail\n") -> IacMapping:
    return IacMapping(mode="clickops", origin_hint="console", runbook_sh=runbook)


def trail_event(name: str, days_ago: float) -> dict[str, Any]:
    return {
        "EventId": f"evt-{name}-{days_ago}",
        "EventName": name,
        "EventTime": NOW - timedelta(days=days_ago),
        "Username": "terraform",
        "Resources": [],
        "CloudTrailEvent": "{}",
    }
