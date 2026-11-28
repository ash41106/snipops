"""Cloud-to-code IaC mapping (SPEC §6.1, CONTRACTS §2.5).

Waterfall per finding: Tier 1 (Terraform state graph) -> Tier 2 (HCL AST + tag index of the cloned
repository) -> Tier 3 (bounded Claude resolver, or a deterministic heuristic when no LLM client is
configured) -> ClickOps (Verified Ops Runbook). The mapping carries the hcl-patcher ``patch_plan``
(traced to where the value really lives), HCL ``references`` and ``downstream_dependents`` for the
blast-radius graph, and a ``runbook_sh`` for runbook-only / unmanaged changes.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path
from typing import Literal

from worker.domain import (
    CandidateFinding,
    DiscoveredResource,
    FindingType,
    IacMapping,
    IacReference,
    PatchOp,
    ResourceType,
    ScanConfig,
)
from worker.iac.ast_indexer import AstIndex, Location, TfBlock
from worker.iac.clickops_runbook import generate_runbook, generate_snapshot_batch_runbook
from worker.iac.context import IacContext
from worker.iac.llm_resolver import resolve_location, resolve_value
from worker.iac.patch_planner import PatchPlanner, PlanResult
from worker.iac.state_mapper import StateIndex, StateMatch
from worker.llm.client import get_llm_client
from worker.providers.base import ICloudProvider, IVCSProvider

__all__ = [
    "IacContext",
    "build_iac_context",
    "generate_runbook",
    "generate_snapshot_batch_runbook",
    "map_finding",
]

logger = logging.getLogger(__name__)

RUNBOOK_ONLY = {FindingType.IDLE_RDS, FindingType.STALE_SNAPSHOT}
_K8S_TAGS = ("kubernetes.io/created-for/pvc/name", "CSIVolumeName", "ebs.csi.aws.com/cluster")
Origin = Literal["terraform", "console", "kubernetes", "aws_backup", "unknown"]


# --------------------------------------------------------------------------------------------
# Context
# --------------------------------------------------------------------------------------------


async def build_iac_context(
    *, cloud: ICloudProvider, vcs: IVCSProvider | None, config: ScanConfig, workspace_dir: Path
) -> IacContext:
    """Load the state graph, clone + index the repository and attach the LLM client (if any).

    ``workspace_dir`` is owned by the caller (deleted in its ``finally``); the clone goes to
    ``workspace_dir / "repo"``. Failures degrade to lower tiers and are reported in ``warnings``.
    """
    warnings: list[str] = []
    state = StateIndex()
    if config.tf_state_bucket:
        try:
            files = await cloud.get_tfstate_files(config.tf_state_bucket, config.tf_state_prefix)
            state = StateIndex.from_state_files(files)
            if not files:
                warnings.append(
                    f"no .tfstate objects found in s3://{config.tf_state_bucket}/{config.tf_state_prefix}"
                )
        except Exception as exc:  # provider errors must not abort the scan; Tier 2 still works
            logger.warning("reading Terraform state failed: %s", exc)
            warnings.append(f"Terraform state unavailable ({type(exc).__name__}: {exc}); Tier 1 disabled")
    repo_dir: Path | None = None
    ast = AstIndex()
    if vcs is not None and config.repo_full_name:
        target = Path(workspace_dir) / "repo"
        try:
            await vcs.clone_repo_ephemeral(config.repo_full_name, config.default_branch, str(target))
            repo_dir = target
            only_under = config.root_dir if config.root_dir not in (".", "", "/") else None
            ast = await asyncio.to_thread(AstIndex.build, target, only_under=only_under)
            warnings.extend(ast.warnings)
        except Exception as exc:
            logger.warning("cloning %s failed: %s", config.repo_full_name, exc)
            warnings.append(
                f"repository {config.repo_full_name} unavailable ({type(exc).__name__}); Tier 2/3 disabled"
            )
            ast = AstIndex()
    llm = get_llm_client() if config.llm_enabled else None
    return IacContext(
        repo_full_name=config.repo_full_name,
        repo_dir=repo_dir,
        state_index=state,
        ast_index=ast,
        llm=llm,
        warnings=warnings,
    )


# --------------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------------


def _instance_suffix(key: int | str | None) -> str:
    if key is None:
        return ""
    return f"[{key}]" if isinstance(key, int) else f'["{key}"]'


def _address(loc: Location) -> str:
    prefix = "".join(f"{c.local_address}." for c in loc.chain)
    return f"{prefix}{loc.block.local_address}{_instance_suffix(loc.instance_key)}"


def _origin_hint(resource: DiscoveredResource) -> Origin:
    tags = resource.tags
    if any(k in tags for k in _K8S_TAGS) or any(k.startswith("kubernetes.io/cluster/") for k in tags):
        return "kubernetes"
    if any(k.startswith("aws:backup") for k in tags) or "AWS Backup" in str(
        resource.specs.get("description") or ""
    ):
        return "aws_backup"
    managed = (tags.get("ManagedBy") or tags.get("managed-by") or "").lower()
    if managed == "terraform":
        return "unknown"  # claims Terraform but no state/code matched: do not guess
    return "console"


def _scoped_dependents(
    ast: AstIndex, loc: Location, state: StateMatch | None, removed: set[tuple[str, str]]
) -> tuple[list[IacReference], list[str]]:
    """HCL references to the resource and the addresses that depend on it (minus co-removed blocks)."""
    removed_addrs = {addr for _, addr in removed}
    refs: list[IacReference] = []
    if loc.chain:
        outer = loc.chain[0]
        refs.extend(ast.references_to(outer.local_address, directory=outer.directory))
        prefix = "".join(f"{c.local_address}." for c in loc.chain)
        for ref in ast.references_to(loc.block.local_address, directory=loc.block.directory):
            refs.append(ref.model_copy(update={"block_address": f"{prefix}{ref.block_address}"}))
    else:
        refs.extend(
            ast.references_to(
                loc.block.local_address, directory=loc.block.directory, instance_key=loc.instance_key
            )
        )
    refs = [r for r in refs if (r.file_path, r.block_address or "") not in removed]
    dependents = {r.block_address for r in refs if r.block_address}
    if state is not None:
        self_base = state.base_address
        all_key_refs = (
            {
                r.block_address
                for r in ast.references_to(loc.block.local_address, directory=loc.block.directory)
                if r.block_address
            }
            if loc.instance_key is not None and not loc.chain
            else set()
        )
        for dep in state.dependents:
            if dep == self_base or dep in removed_addrs:
                continue
            # For count/for_each blocks the state only knows block-level edges: keep a dependent unless
            # the code shows it references a *different* instance only.
            if dep in all_key_refs and dep not in dependents:
                continue
            dependents.add(dep)
    dependents.discard(loc.block.local_address)
    return refs, sorted(dependents)


def _plan_target_file(ops: list[PatchOp]) -> str | None:
    return ops[0].file if ops else None


def _clickops(
    ctx: IacContext, resource: DiscoveredResource, finding: CandidateFinding, why: str
) -> IacMapping:
    origin = _origin_hint(resource)
    checked = []
    if ctx.state_index is not None and ctx.state_index.addresses:
        checked.append("Terraform state")
    if ctx.ast_index is not None and ctx.ast_index.docs:
        checked.append("repository HCL")
    confidence = 0.95 if len(checked) == 2 else (0.75 if checked else 0.4)
    origin_text = {
        "kubernetes": "created by the Kubernetes EBS CSI driver (PVC tags)",
        "aws_backup": "created by AWS Backup",
        "console": "created outside Terraform (console / CLI)",
        "unknown": "tagged as Terraform-managed, but no state entry or HCL block was found",
    }[origin]
    reasoning = (
        f"Not managed by Terraform: {why}. "
        f"Checked {', '.join(checked) or 'nothing (no state bucket or repository configured)'}; "
        f"origin: {origin_text}. A Verified Ops Runbook is provided instead of a PR."
    )
    return IacMapping(
        mode="clickops",
        tier=None,
        resolver="none",
        confidence=confidence,
        origin_hint=origin,
        repo=ctx.repo_full_name,
        patch_plan=[],
        runbook_sh=generate_runbook(resource, finding),
        reasoning=reasoning,
    )


# --------------------------------------------------------------------------------------------
# Waterfall
# --------------------------------------------------------------------------------------------


async def map_finding(ctx: IacContext, resource: DiscoveredResource, finding: CandidateFinding) -> IacMapping:
    """Map one finding to its Terraform location (Tier 1 -> 2 -> 3) or to a ClickOps runbook."""
    ast = ctx.ast_index or AstIndex()
    state_index = ctx.state_index
    notes: list[str] = []

    tier: Literal[1, 2, 3] | None = None
    resolver: Literal["tfstate", "ast_tags", "llm", "heuristic", "none"] = "none"
    confidence = 0.0
    loc: Location | None = None
    match: StateMatch | None = None

    # ---- Tier 1: state graph -------------------------------------------------------------
    if state_index is not None:
        match = state_index.lookup(resource)
    if match is not None:
        tier, resolver, confidence = 1, "tfstate", 1.0
        found = ast.locate(match.module_path, match.resource_type, match.name, match.state_key)
        if found is not None:
            loc = replace(found, instance_key=match.index_key, nested=match.nested)
            notes.append(
                f"Tier 1: {match.address} found in {match.state_key} (matched by {match.matched_by})."
            )
        else:
            notes.append(
                f"Tier 1: {match.address} found in {match.state_key}, but the declaring block is not in the "
                "repository (wrong repo/branch/root_dir?)."
            )

    # ---- Tier 2: AST + tags --------------------------------------------------------------
    if match is None and ast.docs:
        best, why = ast.best(resource)
        if best is not None:
            chain = ast.chain_for_dir(best.block.directory)
            if chain is None:
                notes.append(
                    f"Tier 2: {best.block.local_address} lives in a module that is called more than once."
                )
            else:
                tier, resolver, confidence = 2, "ast_tags", best.score
                loc = Location(best.block, chain, best.instance_key, best.nested)
                notes.append(
                    f"Tier 2: matched {best.block.local_address} in {best.block.file} "
                    f"via {', '.join(best.reasons)}."
                )
        if loc is None:
            # ---- Tier 3: block identification for ambiguous matches -----------------------
            candidates = ast.match(resource)
            chosen, how, conf, reason = await resolve_location(
                llm=ctx.llm, ast=ast, resource=resource, candidates=candidates
            )
            if chosen is not None:
                chain = ast.chain_for_dir(chosen.block.directory) or ()
                tier, resolver, confidence = 3, how, conf
                loc = Location(chosen.block, chain, chosen.instance_key, chosen.nested)
                notes.append(f"Tier 3 ({how}): {reason}")
            elif any(c.score >= 0.5 for c in candidates):
                tier, resolver, confidence = 3, how, 0.0
                notes.append(f"Tier 3 ({how}): {reason}")
            else:
                notes.append(f"Tier 2: {why}.")

    # ---- ClickOps ------------------------------------------------------------------------
    if match is None and loc is None and tier is None:
        reason = (
            "; ".join(n.removeprefix("Tier 2: ").rstrip(".") for n in notes)
            or "no Terraform state or code matched"
        )
        if not ast.docs and (state_index is None or not state_index.addresses):
            reason = "no Terraform state bucket or repository is configured"
        return _clickops(ctx, resource, finding, reason)

    # ---- Terraform-managed: location, plan, Tier-3 value resolution ------------------------
    mapping = IacMapping(
        mode="terraform",
        tier=tier,
        resolver=resolver,
        confidence=round(confidence, 3),
        origin_hint="terraform",
        repo=ctx.repo_full_name,
        tf_address=match.address if match else (_address(loc) if loc else None),
        state_key=match.state_key if match else None,
        dependencies=list(match.dependencies) if match else [],
        downstream_dependents=list(match.dependents) if match else [],
    )
    if loc is None:
        mapping.reasoning = " ".join(notes)
        if finding.finding_type in RUNBOOK_ONLY:
            mapping.runbook_sh = generate_runbook(resource, finding)
        return mapping

    outer: TfBlock = loc.chain[0] if loc.chain else loc.block
    mapping.file_path = outer.file
    mapping.line_start = outer.line_start
    mapping.line_end = outer.line_end
    mapping.module_dir = loc.block.directory
    if not mapping.dependencies:
        mapping.dependencies = ast.dependencies_of(loc.block)

    dead = set(ctx.dead_resource_ids)
    if finding.finding_type is FindingType.ZOMBIE_EC2:
        dead.add(resource.resource_id)
    plan: PlanResult = PatchPlanner(ast, dead_resource_ids=dead).plan(resource, finding, loc, match)
    ops = list(plan.ops) if plan.ok else []
    notes.append(plan.reasoning or ("" if plan.ok else "No patch could be planned."))

    if plan.dynamic or (not plan.ok and loc.block.is_dynamic and finding.finding_type not in RUNBOOK_ONLY):
        t3 = await resolve_value(
            llm=ctx.llm,
            ast=ast,
            resource=resource,
            finding=finding,
            loc=loc,
            plan=plan,
            address=mapping.tf_address or _address(loc),
        )
        if t3.ok:
            ops = t3.ops
            mapping.tier, mapping.resolver = 3, t3.resolver
            mapping.confidence = round(min(mapping.confidence or 1.0, t3.confidence), 3)
            target = _plan_target_file(ops)
            notes.append(
                f"Tier 3 ({t3.resolver}): the value is not written in the resource block"
                + (f"; it lives in {target}." if target else ".")
                + f" {t3.reasoning}"
            )
        else:
            notes.append(f"Tier 3 could not resolve the value location: {t3.reasoning}")

    mapping.patch_plan = ops
    refs, dependents = _scoped_dependents(ast, loc, match, plan.removed)
    mapping.references = refs
    mapping.downstream_dependents = dependents
    if finding.finding_type in RUNBOOK_ONLY:
        mapping.runbook_sh = generate_runbook(resource, finding)
    if resource.resource_type is ResourceType.EBS_VOLUME and loc.nested:
        notes.append(f"The volume is the {loc.nested} of {mapping.tf_address}.")
    mapping.reasoning = " ".join(n for n in notes if n).strip()
    return mapping
