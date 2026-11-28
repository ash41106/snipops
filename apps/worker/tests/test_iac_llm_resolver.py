"""Tier-3 resolver: verified Claude answers, rejection of unverifiable ones, heuristic fallback."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from iac_fixtures import TFVARS_PATH, demo_context, demo_resources, make_finding
from pydantic import BaseModel
from worker.domain import DiscoveredResource, FindingType
from worker.iac import map_finding
from worker.iac.ast_indexer import AstIndex
from worker.iac.context import IacContext
from worker.iac.llm_resolver import IacResolverAnswer, ValueChange, answer_to_op, resolve_location
from worker.llm.client import LLMError

ANALYTICS = "i-0c5e8f1a2b3d4c705"
RESIZE = {"current": {"instance_type": "m5.2xlarge"}, "target": {"instance_type": "m6i.large"}}


class FakeLLM:
    def __init__(self, answer: IacResolverAnswer | Exception) -> None:
        self.answer = answer
        self.calls: list[dict[str, Any]] = []

    async def structured(
        self, *, system: str, user: str, schema: type[BaseModel], max_tokens: int = 1024
    ) -> Any:
        self.calls.append({"system": system, "user": user, "schema": schema})
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


GOOD = IacResolverAnswer(
    matched=True,
    confidence=0.94,
    file_path=TFVARS_PATH,
    hcl_block_type="attribute",
    target_address="worker_nodes.analytics.instance_type",
    new_value="m6i.large",
    reasoning="Matched via Name tag 'prod-analytics-worker' to map key 'analytics' in var.worker_nodes.",
)


@pytest.fixture(scope="module")
def world() -> tuple[IacContext, dict[str, DiscoveredResource]]:
    async def build() -> tuple[IacContext, dict[str, DiscoveredResource]]:
        return await demo_context(), await demo_resources()

    return asyncio.run(build())


def _ctx(world: tuple[IacContext, dict[str, DiscoveredResource]], llm: FakeLLM) -> IacContext:
    base, _ = world
    return IacContext(
        repo_full_name=base.repo_full_name,
        repo_dir=base.repo_dir,
        state_index=base.state_index,
        ast_index=base.ast_index,
        llm=llm,
    )  # type: ignore[arg-type]


async def test_llm_answer_verified_and_used(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    llm = FakeLLM(GOOD)
    res = world[1][ANALYTICS]
    m = await map_finding(_ctx(world, llm), res, make_finding(res, FindingType.RIGHTSIZE_EC2, **RESIZE))
    assert (m.tier, m.resolver, m.confidence) == (3, "llm", 0.94)
    assert m.file_path == "envs/prod/workers.tf"
    assert [(o.file, o.block_type, o.attr, o.value) for o in m.patch_plan] == [
        (TFVARS_PATH, "", "worker_nodes.analytics.instance_type", '"m6i.large"')
    ]
    assert "agrees with the static trace" in m.reasoning
    call = llm.calls[0]
    assert call["schema"] is IacResolverAnswer
    user = call["user"]
    assert "envs/prod/workers.tf" in user and TFVARS_PATH in user  # only the candidate snippets
    assert "envs/prod/database.tf" not in user
    assert "491325678104" not in user  # account id scrubbed from ARNs
    assert '"terraform_instance": "analytics"' in user


async def test_llm_wrong_literal_rejected_falls_back(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    wrong = GOOD.model_copy(
        update={"target_address": "worker_nodes.ingest.instance_type"}
    )  # m6i.xlarge != live
    res = world[1][ANALYTICS]
    m = await map_finding(
        _ctx(world, FakeLLM(wrong)), res, make_finding(res, FindingType.RIGHTSIZE_EC2, **RESIZE)
    )
    assert (m.tier, m.resolver) == (3, "heuristic")
    assert m.patch_plan[0].attr == "worker_nodes.analytics.instance_type"
    assert "LLM answer rejected" in m.reasoning


@pytest.mark.parametrize(
    "update",
    [
        {"file_path": "envs/prod/secrets.tfvars"},
        {"matched": False},
        {"confidence": 0.3},
        {"target_address": "worker_nodes.analytics.nope"},
    ],
)
async def test_llm_invalid_answers_fall_back(
    world: tuple[IacContext, dict[str, DiscoveredResource]], update: dict[str, Any]
) -> None:
    res = world[1][ANALYTICS]
    m = await map_finding(
        _ctx(world, FakeLLM(GOOD.model_copy(update=update))),
        res,
        make_finding(res, FindingType.RIGHTSIZE_EC2, **RESIZE),
    )
    assert m.resolver == "heuristic"
    assert m.patch_plan[0].file == TFVARS_PATH


async def test_llm_error_falls_back(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    res = world[1][ANALYTICS]
    m = await map_finding(
        _ctx(world, FakeLLM(LLMError("overloaded"))),
        res,
        make_finding(res, FindingType.RIGHTSIZE_EC2, **RESIZE),
    )
    assert m.resolver == "heuristic" and m.tier == 3
    assert "LLM unavailable" in m.reasoning


async def test_llm_not_called_for_literal_tier1(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    llm = FakeLLM(GOOD)
    res = world[1]["i-0f8a92b1c3d4e5f60"]
    m = await map_finding(_ctx(world, llm), res, make_finding(res, FindingType.RIGHTSIZE_EC2, **RESIZE))
    assert (m.tier, m.resolver) == (1, "tfstate")
    assert llm.calls == []


async def test_llm_gp3_keeps_planner_extras(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    answer = GOOD.model_copy(
        update={"target_address": "worker_nodes.analytics.root_volume_type", "new_value": "gp3"}
    )
    res = world[1]["vol-0c1d2e3f4a5b60009"]
    finding = make_finding(
        res, FindingType.GP2_TO_GP3, current={"volume_type": "gp2"}, target={"volume_type": "gp3"}
    )
    m = await map_finding(_ctx(world, FakeLLM(answer)), res, finding)
    assert m.resolver == "llm"
    assert [o.attr for o in m.patch_plan] == ["worker_nodes.analytics.root_volume_type"]


def test_answer_to_op_block_kinds(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    ast = world[0].ast_index
    assert ast is not None
    resource_answer = IacResolverAnswer(
        matched=True,
        confidence=0.9,
        file_path="envs/prod/compute.tf",
        hcl_block_type="resource",
        target_address="aws_instance.api_worker.root_block_device.volume_type",
    )
    op, why = answer_to_op(ast, resource_answer, ValueChange("root_block_device.volume_type", "gp2", "gp3"))
    assert why == "" and op is not None
    assert (op.block_type, op.block_labels, op.attr, op.value) == (
        "resource",
        ["aws_instance", "api_worker"],
        "root_block_device.volume_type",
        '"gp3"',
    )
    module_answer = IacResolverAnswer(
        matched=True,
        confidence=0.9,
        file_path="envs/prod/storage.tf",
        hcl_block_type="module",
        target_address="orders_data.volume_type",
    )
    op, why = answer_to_op(ast, module_answer, ValueChange("type", "gp2", "gp3"))
    assert op is not None and (op.block_type, op.block_labels, op.attr) == (
        "module",
        ["orders_data"],
        "volume_type",
    )
    bad = module_answer.model_copy(update={"hcl_block_type": "attribute"})
    op, why = answer_to_op(ast, bad, ValueChange("type", "gp2", "gp3"))
    assert op is None and ".tfvars" in why


async def test_resolve_location_heuristic_tiebreak_by_environment() -> None:
    files = {
        "envs/prod/main.tf": 'resource "aws_eip" "edge" {\n  tags = {\n    Name = "edge-ip"\n  }\n}\n',
        "envs/staging/main.tf": 'resource "aws_eip" "edge" {\n  tags = {\n    Name = "edge-ip"\n  }\n}\n',
    }
    ast = AstIndex.from_texts(files)
    resources = await demo_resources()
    res = resources["eipalloc-0a1b2c3d4e5f60102"].model_copy(
        update={"tags": {"Name": "edge-ip"}, "name": "edge-ip"}
    )
    best, why = ast.best(res)
    assert best is None and "ambiguous" in why
    chosen, how, conf, _ = await resolve_location(
        llm=None, ast=ast, resource=res, candidates=ast.match(res)
    )
    assert chosen is not None and chosen.block.file == "envs/staging/main.tf"
    assert how == "heuristic" and conf > 0
    ctx = IacContext(repo_full_name="acme/x", repo_dir=None, ast_index=ast)
    m = await map_finding(ctx, res, make_finding(res, FindingType.UNASSOCIATED_EIP))
    assert (m.tier, m.resolver, m.file_path) == (3, "heuristic", "envs/staging/main.tf")
    assert m.patch_plan[0].op == "remove_block"
