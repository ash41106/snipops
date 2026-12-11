"""IaC waterfall over the CONTRACTS §3 demo roster: tier, file, address and patch target per resource."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest
from iac_fixtures import demo_context, demo_resources, make_finding
from worker.domain import DiscoveredResource, FindingType, IacMapping
from worker.iac import map_finding
from worker.iac.context import IacContext

F = FindingType
DEAD_ETL = {"i-0a3f9c27e41b6d801", "i-0a3f9c27e41b6d802"}
PROD = "envs/prod"


@dataclass(frozen=True)
class Case:
    key: str
    rid: str
    finding: FindingType
    mode: str
    tier: int | None
    resolver: str
    file: str | None
    address: str | None
    ops: list[tuple[str, str, str, tuple[str, ...], str | None, str | None]] = field(default_factory=list)
    current: dict[str, Any] = field(default_factory=dict)
    target: dict[str, Any] = field(default_factory=dict)
    runbook: tuple[str, ...] = ()
    origin: str = "terraform"


def _upd(
    file: str, btype: str, labels: tuple[str, ...], attr: str, value: str
) -> tuple[str, str, str, tuple[str, ...], str, str]:
    return ("update_attribute", file, btype, labels, attr, value)


def _add(
    file: str, btype: str, labels: tuple[str, ...], attr: str, value: str
) -> tuple[str, str, str, tuple[str, ...], str, str]:
    return ("add_attribute", file, btype, labels, attr, value)


def _rm(file: str, *labels: str) -> tuple[str, str, str, tuple[str, ...], None, None]:
    return ("remove_block", file, "resource", tuple(labels), None, None)


EC2 = {"instance_type": "m5.2xlarge"}
GP2, GP3 = {"volume_type": "gp2"}, {"volume_type": "gp3"}
TFVARS = f"{PROD}/terraform.tfvars"

ROSTER: list[Case] = [
    Case(
        "ec2_dead_etl_1",
        "i-0a3f9c27e41b6d801",
        F.ZOMBIE_EC2,
        "terraform",
        1,
        "tfstate",
        "envs/staging/workers.tf",
        "aws_instance.etl_worker[0]",
        [_rm("envs/staging/workers.tf", "aws_instance", "etl_worker")],
    ),
    Case(
        "ec2_dead_etl_2",
        "i-0a3f9c27e41b6d802",
        F.ZOMBIE_EC2,
        "terraform",
        1,
        "tfstate",
        "envs/staging/workers.tf",
        "aws_instance.etl_worker[1]",
        [_rm("envs/staging/workers.tf", "aws_instance", "etl_worker")],
    ),
    Case(
        "ec2_dead_reports",
        "i-0b6c1d2e3f4a5b609",
        F.ZOMBIE_EC2,
        "terraform",
        1,
        "tfstate",
        "envs/staging/reports.tf",
        "aws_instance.report_builder",
        [_rm("envs/staging/reports.tf", "aws_instance", "report_builder")],
    ),
    Case(
        "ec2_overprov_checkout",
        "i-0f8a92b1c3d4e5f60",
        F.RIGHTSIZE_EC2,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/compute.tf",
        "aws_instance.api_worker",
        [
            _upd(
                f"{PROD}/compute.tf",
                "resource",
                ("aws_instance", "api_worker"),
                "instance_type",
                '"m6i.large"',
            )
        ],
        EC2,
        {"instance_type": "m6i.large"},
    ),
    Case(
        "ec2_overprov_search",
        "i-0b17d4e8a9c2f3016",
        F.RIGHTSIZE_EC2,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/compute.tf",
        "aws_instance.search_api",
        [
            _upd(
                f"{PROD}/compute.tf",
                "resource",
                ("aws_instance", "search_api"),
                "instance_type",
                '"m6i.xlarge"',
            )
        ],
        EC2,
        {"instance_type": "m6i.xlarge"},
    ),
    Case(
        "ec2_overprov_analytics",
        "i-0c5e8f1a2b3d4c705",
        F.RIGHTSIZE_EC2,
        "terraform",
        3,
        "heuristic",
        f"{PROD}/workers.tf",
        'aws_instance.worker["analytics"]',
        [_upd(TFVARS, "", (), "worker_nodes.analytics.instance_type", '"m6i.large"')],
        EC2,
        {"instance_type": "m6i.large"},
    ),
    Case(
        "ec2_bursty_payroll",
        "i-0d2a6b9c8e7f10a42",
        F.BURSTY_EC2_ADVISORY,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/mumbai.tf",
        "aws_instance.payroll_batch",
    ),
    Case(
        "ec2_dr_standby",
        "i-0e9d4c3b2a1f0e5d7",
        F.ZOMBIE_EC2,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/dr.tf",
        "aws_instance.dr_standby",
        [_rm(f"{PROD}/dr.tf", "aws_instance", "dr_standby")],
    ),
    Case(
        "ec2_healthy_ingest",
        "i-0f1e2d3c4b5a69788",
        F.RIGHTSIZE_EC2,
        "terraform",
        3,
        "heuristic",
        f"{PROD}/workers.tf",
        'aws_instance.worker["ingest"]',
        [_upd(TFVARS, "", (), "worker_nodes.ingest.instance_type", '"m6i.large"')],
        {"instance_type": "m6i.xlarge"},
        {"instance_type": "m6i.large"},
    ),
    Case(
        "rds_idle_loadtest",
        "acme-staging-loadtest-pg",
        F.IDLE_RDS,
        "terraform",
        1,
        "tfstate",
        "envs/staging/database.tf",
        "aws_db_instance.loadtest",
        runbook=("create-db-snapshot", "stop-db-instance", "start-db-instance"),
    ),
    Case(
        "rds_overprov_replica_a",
        "acme-prod-orders-replica-1",
        F.RIGHTSIZE_RDS,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/database.tf",
        "aws_db_instance.orders_replica_a",
        [
            _upd(
                f"{PROD}/database.tf",
                "resource",
                ("aws_db_instance", "orders_replica_a"),
                "instance_class",
                '"db.r5.4xlarge"',
            )
        ],
        {"instance_class": "db.r5.8xlarge"},
        {"instance_class": "db.r5.4xlarge"},
    ),
    Case(
        "rds_overprov_replica_b",
        "acme-prod-orders-replica-2",
        F.RIGHTSIZE_RDS,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/database.tf",
        "aws_db_instance.orders_replica_b",
        [
            _upd(
                f"{PROD}/database.tf",
                "resource",
                ("aws_db_instance", "orders_replica_b"),
                "instance_class",
                '"db.r5.4xlarge"',
            )
        ],
        {"instance_class": "db.r5.8xlarge"},
        {"instance_class": "db.r5.4xlarge"},
    ),
    Case(
        "rds_healthy_primary",
        "acme-prod-orders-primary",
        F.RIGHTSIZE_RDS,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/database.tf",
        "aws_db_instance.orders_primary",
        [
            _upd(
                f"{PROD}/database.tf",
                "resource",
                ("aws_db_instance", "orders_primary"),
                "instance_class",
                '"db.r5.4xlarge"',
            )
        ],
        {"instance_class": "db.r5.8xlarge"},
        {"instance_class": "db.r5.4xlarge"},
    ),
    Case(
        "nat_idle_legacy_batch",
        "nat-0c4e9a7b2d1f30a01",
        F.IDLE_NAT,
        "terraform",
        1,
        "tfstate",
        "envs/staging/network.tf",
        "aws_nat_gateway.legacy_batch",
        [
            _rm("envs/staging/network.tf", "aws_route", "legacy_batch_private_nat"),
            _rm("envs/staging/network.tf", "aws_nat_gateway", "legacy_batch"),
            _rm("envs/staging/network.tf", "aws_eip", "legacy_batch_nat"),
        ],
    ),
    Case(
        "nat_idle_ml_poc",
        "nat-0c4e9a7b2d1f30a02",
        F.IDLE_NAT,
        "terraform",
        2,
        "ast_tags",
        "envs/dev/network.tf",
        "aws_nat_gateway.ml_poc",
        [
            _rm("envs/dev/network.tf", "aws_nat_gateway", "ml_poc"),
            _rm("envs/dev/network.tf", "aws_eip", "ml_poc_nat"),
        ],
    ),
    Case(
        "nat_active_prod",
        "nat-0c4e9a7b2d1f30a03",
        F.IDLE_NAT,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/network.tf",
        "aws_nat_gateway.core",
        [
            _rm(f"{PROD}/network.tf", "aws_route", "private_nat"),
            _rm(f"{PROD}/network.tf", "aws_nat_gateway", "core"),
        ],
    ),
    *[
        Case(
            f"ebs_orphan_kafka_{i}",
            f"vol-0a7c3e9f1b5d2000{i + 1}",
            F.UNATTACHED_EBS,
            "terraform",
            1,
            "tfstate",
            f"{PROD}/storage.tf",
            f"aws_ebs_volume.kafka_broker_data_{i}",
            [_rm(f"{PROD}/storage.tf", "aws_ebs_volume", f"kafka_broker_data_{i}")],
        )
        for i in range(3)
    ],
    *[
        Case(
            key,
            rid,
            F.UNATTACHED_EBS,
            "clickops",
            None,
            "none",
            None,
            None,
            runbook=("create-snapshot", "wait snapshot-completed", "delete-volume", "create-volume"),
            origin="kubernetes",
        )
        for key, rid in (
            ("ebs_orphan_pvc_1", "vol-0b8d4f0a2c6e30004"),
            ("ebs_orphan_pvc_2", "vol-0b8d4f0a2c6e30005"),
            ("ebs_recent_pvc", "vol-0b8d4f0a2c6e30006"),
        )
    ],
    *[
        Case(
            key,
            rid,
            F.GP2_TO_GP3,
            "terraform",
            1,
            "tfstate",
            file,
            f"aws_instance.{name}",
            [_upd(file, "resource", ("aws_instance", name), "root_block_device.volume_type", '"gp3"')],
            GP2,
            GP3,
        )
        for key, rid, file, name in (
            ("ebs_gp2_checkout_root", "vol-0c1d2e3f4a5b60007", f"{PROD}/compute.tf", "api_worker"),
            ("ebs_gp2_search_root", "vol-0c1d2e3f4a5b60008", f"{PROD}/compute.tf", "search_api"),
            ("ebs_gp2_payroll_root", "vol-0c1d2e3f4a5b60011", f"{PROD}/mumbai.tf", "payroll_batch"),
            ("ebs_gp2_dr_root", "vol-0c1d2e3f4a5b60012", f"{PROD}/dr.tf", "dr_standby"),
        )
    ],
    *[
        Case(
            key,
            rid,
            F.GP2_TO_GP3,
            "terraform",
            3,
            "heuristic",
            f"{PROD}/workers.tf",
            f'aws_instance.worker["{node}"]',
            [_upd(TFVARS, "", (), f"worker_nodes.{node}.root_volume_type", '"gp3"')],
            GP2,
            GP3,
        )
        for key, rid, node in (
            ("ebs_gp2_analytics_root", "vol-0c1d2e3f4a5b60009", "analytics"),
            ("ebs_gp2_ingest_root", "vol-0c1d2e3f4a5b60010", "ingest"),
        )
    ],
    Case(
        "ebs_gp2_orders_data",
        "vol-0c1d2e3f4a5b60013",
        F.GP2_TO_GP3,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/storage.tf",
        "module.orders_data.aws_ebs_volume.this",
        [
            _upd(f"{PROD}/storage.tf", "module", ("orders_data",), "volume_type", '"gp3"'),
            _add(f"{PROD}/storage.tf", "module", ("orders_data",), "iops", "12000"),
            _add(f"{PROD}/storage.tf", "module", ("orders_data",), "throughput", "250"),
        ],
        GP2,
        {"volume_type": "gp3", "iops": 12000, "throughput": 250},
    ),
    *[
        Case(
            key,
            rid,
            F.GP2_TO_GP3,
            "terraform",
            1,
            "tfstate",
            f"{PROD}/storage.tf",
            f"module.{mod}.aws_ebs_volume.this",
            [
                _upd(f"{PROD}/storage.tf", "module", (mod,), "volume_type", '"gp3"'),
                _add(f"{PROD}/storage.tf", "module", (mod,), "throughput", "250"),
            ],
            GP2,
            {"volume_type": "gp3", "throughput": 250},
        )
        for key, rid, mod in (
            ("ebs_gp2_search_index", "vol-0c1d2e3f4a5b60014", "search_index_data"),
            ("ebs_gp2_media_cache", "vol-0c1d2e3f4a5b60015", "media_cache_data"),
        )
    ],
    Case(
        "ebs_gp2_ingest_spool",
        "vol-0c1d2e3f4a5b60016",
        F.GP2_TO_GP3,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/storage.tf",
        "aws_ebs_volume.ingest_spool",
        [
            _upd(f"{PROD}/storage.tf", "resource", ("aws_ebs_volume", "ingest_spool"), "type", '"gp3"'),
            _add(f"{PROD}/storage.tf", "resource", ("aws_ebs_volume", "ingest_spool"), "iops", "6000"),
            _add(f"{PROD}/storage.tf", "resource", ("aws_ebs_volume", "ingest_spool"), "throughput", "250"),
        ],
        GP2,
        {"volume_type": "gp3", "iops": 6000, "throughput": 250},
    ),
    Case(
        "eip_unassoc_bastion",
        "eipalloc-0a1b2c3d4e5f60101",
        F.UNASSOCIATED_EIP,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/network.tf",
        "aws_eip.legacy_bastion",
        [_rm(f"{PROD}/network.tf", "aws_eip", "legacy_bastion")],
    ),
    Case(
        "eip_unassoc_vpn",
        "eipalloc-0a1b2c3d4e5f60102",
        F.UNASSOCIATED_EIP,
        "terraform",
        1,
        "tfstate",
        "envs/staging/network.tf",
        "aws_eip.old_vpn",
        [_rm("envs/staging/network.tf", "aws_eip", "old_vpn")],
    ),
    *[
        Case(
            key,
            rid,
            F.UNASSOCIATED_EIP,
            "clickops",
            None,
            "none",
            None,
            None,
            runbook=("release-address", "allocate-address"),
            origin="console",
        )
        for key, rid in (
            ("eip_clickops_1", "eipalloc-0a1b2c3d4e5f60103"),
            ("eip_clickops_2", "eipalloc-0a1b2c3d4e5f60104"),
        )
    ],
    Case(
        "eip_core_nat",
        "eipalloc-0a1b2c3d4e5f60105",
        F.UNASSOCIATED_EIP,
        "terraform",
        1,
        "tfstate",
        f"{PROD}/network.tf",
        "aws_eip.core_nat",
        [_rm(f"{PROD}/network.tf", "aws_eip", "core_nat")],
    ),
    Case(
        "eip_legacy_batch_nat",
        "eipalloc-0a1b2c3d4e5f60106",
        F.UNASSOCIATED_EIP,
        "terraform",
        1,
        "tfstate",
        "envs/staging/network.tf",
        "aws_eip.legacy_batch_nat",
        [_rm("envs/staging/network.tf", "aws_eip", "legacy_batch_nat")],
    ),
    Case(
        "eip_ml_poc_nat",
        "eipalloc-0a1b2c3d4e5f60107",
        F.UNASSOCIATED_EIP,
        "terraform",
        2,
        "ast_tags",
        "envs/dev/network.tf",
        "aws_eip.ml_poc_nat",
        [_rm("envs/dev/network.tf", "aws_eip", "ml_poc_nat")],
    ),
    *[
        Case(
            key,
            rid,
            F.STALE_SNAPSHOT,
            "clickops",
            None,
            "none",
            None,
            None,
            runbook=(
                "delete-snapshot",
                "block-device-mapping.snapshot-id",
                "restore-snapshot-from-recycle-bin",
            ),
            origin="console",
        )
        for key, rid in (
            ("snap_stale_1", "snap-0d4e5f6a7b8c90201"),
            ("snap_stale_2", "snap-0d4e5f6a7b8c90202"),
            ("snap_stale_3", "snap-0d4e5f6a7b8c90203"),
            ("snap_ami_ref", "snap-0d4e5f6a7b8c90204"),
        )
    ],
]


async def _world() -> tuple[IacContext, dict[str, DiscoveredResource]]:
    return await demo_context(dead=DEAD_ETL), await demo_resources()


@pytest.fixture(scope="module")
def world() -> tuple[IacContext, dict[str, DiscoveredResource]]:
    return asyncio.run(_world())


async def _map(world: tuple[IacContext, dict[str, DiscoveredResource]], case: Case) -> IacMapping:
    ctx, resources = world
    resource = resources[case.rid]
    return await map_finding(
        ctx, resource, make_finding(resource, case.finding, current=case.current, target=case.target)
    )


def test_roster_is_complete() -> None:
    keys = {c.key for c in ROSTER}
    assert len(keys) == len(ROSTER) == 43


@pytest.mark.parametrize("case", ROSTER, ids=lambda c: c.key)
async def test_roster_mapping(world: tuple[IacContext, dict[str, DiscoveredResource]], case: Case) -> None:
    m = await _map(world, case)
    assert m.mode == case.mode, m.reasoning
    assert m.tier == case.tier, m.reasoning
    assert m.resolver == case.resolver
    assert m.file_path == case.file
    assert m.tf_address == case.address
    assert m.origin_hint == case.origin
    got = [(o.op, o.file, o.block_type, tuple(o.block_labels), o.attr, o.value) for o in m.patch_plan]
    assert got == case.ops, m.reasoning
    if case.mode == "terraform":
        assert m.repo == "acme-corp/infrastructure"
        assert m.line_start is not None and m.line_end is not None and m.line_start < m.line_end
        assert m.confidence > 0.5
    else:
        assert m.patch_plan == [] and m.file_path is None
    if case.runbook:
        assert m.runbook_sh is not None
        for needle in case.runbook:
            assert needle in m.runbook_sh
    elif case.mode == "terraform":
        assert m.runbook_sh is None


async def test_tier1_state_key_and_line_range(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    m = await _map(world, next(c for c in ROSTER if c.key == "ec2_overprov_checkout"))  # checkout
    assert m.state_key == "envs/prod/terraform.tfstate"
    ctx, _ = world
    assert ctx.ast_index is not None
    src = ctx.ast_index.block_source(m.file_path or "", m.line_start or 0, m.line_end or 0)
    assert src.startswith('resource "aws_instance" "api_worker"')
    assert '"prod-checkout-api"' in src


async def test_tier2_has_no_state_key_and_dev_dir(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    case = next(c for c in ROSTER if c.key == "nat_idle_ml_poc")
    m = await _map(world, case)
    assert m.state_key is None
    assert m.module_dir == "envs/dev"
    assert "aws_eip.ml_poc_nat" in m.dependencies
    assert m.downstream_dependents == []  # the EIP is removed together with the NAT


async def test_nat_teardown_excludes_co_removed_blocks(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    case = next(c for c in ROSTER if c.key == "nat_idle_legacy_batch")
    m = await _map(world, case)
    assert m.downstream_dependents == []
    assert m.references == []


async def test_downstream_dependents_for_blast_radius(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    dr = await _map(world, next(c for c in ROSTER if c.key == "ec2_dr_standby"))
    assert "aws_route53_record.checkout_secondary" in dr.downstream_dependents
    assert "aws_cloudwatch_metric_alarm.dr_standby_status_check" in dr.downstream_dependents
    assert {r.file_path for r in dr.references} == {"envs/prod/dr.tf"}

    bastion = await _map(world, next(c for c in ROSTER if c.key == "eip_unassoc_bastion"))
    assert bastion.downstream_dependents == ["output.legacy_bastion_ip"]
    ref = bastion.references[0]
    assert (ref.file_path, ref.attribute, ref.expression) == (
        "envs/prod/outputs.tf",
        "value",
        "aws_eip.legacy_bastion.public_ip",
    )

    checkout = await _map(world, next(c for c in ROSTER if c.key == "ec2_overprov_checkout"))
    assert "aws_lb_target_group_attachment.api_worker" in checkout.downstream_dependents
    assert "output.checkout_api_private_ip" in checkout.downstream_dependents


async def test_for_each_dependents_are_instance_scoped(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    analytics = await _map(world, next(c for c in ROSTER if c.key == "ec2_overprov_analytics"))
    ingest = await _map(world, next(c for c in ROSTER if c.key == "ec2_healthy_ingest"))
    assert "aws_lb_target_group_attachment.ingest" not in analytics.downstream_dependents
    assert "aws_volume_attachment.orders_data" in analytics.downstream_dependents
    assert "aws_lb_target_group_attachment.ingest" in ingest.downstream_dependents
    assert "aws_volume_attachment.ingest_spool" in ingest.downstream_dependents


async def test_module_mapping_lists_module_dir_and_references(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    m = await _map(world, next(c for c in ROSTER if c.key == "ebs_gp2_orders_data"))
    assert m.module_dir == "modules/ebs_storage"
    assert "aws_volume_attachment.orders_data" in m.downstream_dependents
    assert any(r.file_path == "modules/ebs_storage/outputs.tf" for r in m.references)
    assert "module.orders_data argument" in m.reasoning


async def test_count_block_not_removed_when_sibling_alive() -> None:
    ctx = await demo_context(dead=set())  # only the finding's own instance is known dead
    resources = await demo_resources()
    res = resources["i-0a3f9c27e41b6d801"]
    m = await map_finding(ctx, res, make_finding(res, F.ZOMBIE_EC2))
    assert m.mode == "terraform" and m.tier == 1
    assert m.patch_plan == []
    assert "i-0a3f9c27e41b6d802" in m.reasoning


async def test_drift_blocks_patch(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    ctx, resources = world
    res = resources["i-0f8a92b1c3d4e5f60"]
    finding = make_finding(
        res, F.RIGHTSIZE_EC2, current={"instance_type": "c5.4xlarge"}, target={"instance_type": "m6i.large"}
    )
    m = await map_finding(ctx, res, finding)
    assert m.tier == 1 and m.patch_plan == []
    assert "drift" in m.reasoning


async def test_without_state_everything_falls_to_tier2(
    world: tuple[IacContext, dict[str, DiscoveredResource]],
) -> None:
    ctx, resources = world
    no_state = IacContext(
        repo_full_name=ctx.repo_full_name,
        repo_dir=ctx.repo_dir,
        state_index=None,
        ast_index=ctx.ast_index,
        llm=None,
    )
    res = resources["i-0f8a92b1c3d4e5f60"]
    m = await map_finding(
        no_state, res, make_finding(res, F.RIGHTSIZE_EC2, current=EC2, target={"instance_type": "m6i.large"})
    )
    assert (m.tier, m.resolver, m.file_path, m.tf_address) == (
        2,
        "ast_tags",
        f"{PROD}/compute.tf",
        "aws_instance.api_worker",
    )
    assert m.patch_plan[0].attr == "instance_type"

    res = resources["i-0c5e8f1a2b3d4c705"]
    m = await map_finding(
        no_state, res, make_finding(res, F.RIGHTSIZE_EC2, current=EC2, target={"instance_type": "m6i.large"})
    )
    assert (m.tier, m.resolver, m.tf_address) == (3, "heuristic", 'aws_instance.worker["analytics"]')
    assert m.patch_plan[0].file == TFVARS


async def test_no_iac_configured_is_clickops(world: tuple[IacContext, dict[str, DiscoveredResource]]) -> None:
    _, resources = world
    empty = IacContext(repo_full_name=None, repo_dir=None)
    res = resources["eipalloc-0a1b2c3d4e5f60101"]
    m = await map_finding(empty, res, make_finding(res, F.UNASSOCIATED_EIP))
    assert m.mode == "clickops"
    assert m.confidence < 0.5
    assert "no Terraform state bucket or repository" in m.reasoning
    assert m.runbook_sh and "release-address" in m.runbook_sh
