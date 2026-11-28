"""Tier 3: bounded contextual resolution for dynamic HCL (SPEC §6.1).

Two questions are answered here:

* **Where does the value live?** A resource found by Tier 1/2 whose attribute is reached through
  ``for_each`` / ``count`` / ``each.value`` / variable maps. Claude is shown only the candidate
  ``.tf`` / ``.tfvars`` snippets (scrubbed) and must name the literal; the answer is verified against
  the parsed AST (the literal at that location must hold the live value) before it is trusted.
* **Which block is it?** A resource Tier 2 matched ambiguously or below threshold.

Without an LLM (``get_llm_client()`` returned ``None``) or when the model's answer does not verify, a
deterministic heuristic is used and labelled ``resolver="heuristic"``: the patch planner's static
trace of ``each.value.<attr>`` through ``for_each = var.<map>`` into the ``.tfvars`` map key, and an
environment / instance-key tie-break for ambiguous block matches.
"""

from __future__ import annotations

import json
import logging
import posixpath
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, Field

from worker.domain import CandidateFinding, DiscoveredResource, FindingType, PatchOp
from worker.iac.ast_indexer import MATCH_THRESHOLD, AstCandidate, AstIndex, Location, TfBlock
from worker.iac.hcl_eval import values_equal
from worker.iac.hcl_parser import Expr, HclAttribute, static_value
from worker.iac.patch_planner import PlanResult, hcl_literal
from worker.llm.client import LLMClient, LLMError, scrub_sensitive
from worker.llm.prompts import IAC_RESOLVER

logger = logging.getLogger(__name__)

HEURISTIC_VALUE_CONFIDENCE = 0.85
HEURISTIC_LOCATION_CONFIDENCE = 0.6
MIN_LLM_CONFIDENCE = 0.6
MAX_SNIPPET_LINES = 120
MAX_CANDIDATES = 5

BlockKind = Literal["attribute", "locals", "module", "resource", "variable"]


class IacResolverAnswer(BaseModel):
    """Structured output of the Tier-3 resolver prompt (SPEC §6.1 JSON shape)."""

    matched: bool
    confidence: float = Field(ge=0.0, le=1.0)
    file_path: str | None = None
    hcl_block_type: BlockKind | None = None
    target_address: str | None = None
    patch_operation: Literal["update_attribute"] = "update_attribute"
    new_value: str | None = None
    reasoning: str = ""


@dataclass(frozen=True, slots=True)
class ValueChange:
    attribute: str  # attribute path inside the resource block, e.g. "root_block_device.volume_type"
    current: Any
    new: Any


@dataclass(slots=True)
class Tier3Result:
    resolver: Literal["llm", "heuristic"]
    confidence: float
    reasoning: str
    ops: list[PatchOp] = field(default_factory=list)
    location: Location | None = None
    ok: bool = True


# --------------------------------------------------------------------------------------------
# Change description
# --------------------------------------------------------------------------------------------


def value_change_for(
    resource: DiscoveredResource, finding: CandidateFinding, loc: Location
) -> ValueChange | None:
    """The attribute a value-changing finding edits (``None`` for teardown / runbook findings)."""
    act = finding.recommended_action
    ft = finding.finding_type
    if ft is FindingType.RIGHTSIZE_EC2:
        new = act.target.get("instance_type") or (
            finding.rightsizing.target_type if finding.rightsizing else None
        )
        cur = act.current.get("instance_type") or resource.specs.get("instance_type")
        return ValueChange("instance_type", cur, new) if new else None
    if ft is FindingType.RIGHTSIZE_RDS:
        new = act.target.get("instance_class") or (
            finding.rightsizing.target_type if finding.rightsizing else None
        )
        cur = act.current.get("instance_class") or resource.specs.get("instance_class")
        return ValueChange("instance_class", cur, new) if new else None
    if ft is FindingType.GP2_TO_GP3:
        if loc.nested:
            path = f"{loc.nested}.volume_type"
        elif loc.block.type == "aws_instance":
            path = "root_block_device.volume_type"
        else:
            path = "type"
        cur = act.current.get("volume_type") or resource.specs.get("volume_type")
        return ValueChange(path, cur, act.target.get("volume_type") or "gp3")
    return None


# --------------------------------------------------------------------------------------------
# Snippets
# --------------------------------------------------------------------------------------------


def _snippet(ast: AstIndex, file: str, start: int, end: int) -> str:
    end = min(end, start + MAX_SNIPPET_LINES - 1)
    body = ast.block_source(file, start, end)
    return f"# file: {file} (lines {start}-{end})\n{body}"


def _whole_file(ast: AstIndex, file: str) -> str:
    doc = ast.docs.get(file)
    if doc is None:
        return ""
    lines = doc.lines
    return _snippet(ast, file, 1, max(len(lines), 1))


def _variable_names(block: TfBlock) -> set[str]:
    return set(re.findall(r"\bvar\.([A-Za-z_][\w-]*)", ast_text(block)))


def ast_text(block: TfBlock) -> str:
    return "\n".join(block.doc.lines[block.line_start - 1 : block.line_end])


def build_snippets(ast: AstIndex, loc: Location) -> list[str]:
    """Candidate ``.tf`` / ``.tfvars`` snippets for one located block (never whole repositories)."""
    block = loc.block
    out = [_snippet(ast, block.file, block.line_start, block.line_end)]
    seen = {block.file + str(block.line_start)}
    for caller in loc.chain:
        key = caller.file + str(caller.line_start)
        if key not in seen:
            out.append(_snippet(ast, caller.file, caller.line_start, caller.line_end))
            seen.add(key)
    names = _variable_names(block)
    for name in sorted(names):
        var = ast.find("variable", (name,), block.directory)
        if var is not None:
            out.append(_snippet(ast, var.file, var.line_start, var.line_end))
    for path in sorted(ast.docs):
        if path.endswith(".tfvars") and (posixpath.dirname(path) or ".") == block.directory:
            if any(name in ast.docs[path].attributes for name in names):
                out.append(_whole_file(ast, path))
    for b in ast.blocks:
        if b.kind == "locals" and b.directory == block.directory and re.search(r"\blocal\.", ast_text(block)):
            out.append(_snippet(ast, b.file, b.line_start, b.line_end))
    return out


def _resource_text(resource: DiscoveredResource, instance_key: int | str | None) -> str:
    payload: dict[str, Any] = {
        "resource_id": resource.resource_id,
        "resource_type": resource.resource_type.value,
        "region": resource.region,
        "name": resource.name,
        "environment": resource.environment.value,
        "tags": resource.tags,
        "specs": {
            k: v for k, v in resource.specs.items() if isinstance(v, str | int | float | bool) or v is None
        },
    }
    if instance_key is not None:
        payload["terraform_instance"] = instance_key
    return json.dumps(payload, indent=2, sort_keys=True, default=str)


def render_prompt(
    resource: DiscoveredResource,
    change: str,
    context: str,
    snippets: list[str],
    instance_key: int | str | None,
) -> tuple[str, str]:
    user = IAC_RESOLVER.render_user(
        resource=_resource_text(resource, instance_key),
        change=change,
        context=context,
        snippets="\n\n".join(snippets),
    )
    return IAC_RESOLVER.system, scrub_sensitive(user)


# --------------------------------------------------------------------------------------------
# Answer verification
# --------------------------------------------------------------------------------------------


def _walk(ast: AstIndex, attr: HclAttribute | None, keys: list[str]) -> Expr | None:
    if attr is None:
        return None
    return ast.object_item(attr, keys) if keys else attr.expr


def _block_in_file(ast: AstIndex, file: str, kind: str, labels: tuple[str, ...]) -> TfBlock | None:
    for b in ast.blocks:
        if b.file == file and b.kind == kind and (not labels or b.labels == labels):
            return b
    return None


def answer_to_op(ast: AstIndex, answer: IacResolverAnswer, change: ValueChange) -> tuple[PatchOp | None, str]:
    """Verify an LLM answer against the AST and turn it into a ``PatchOp`` (``None`` + reason if invalid)."""
    if not answer.matched or not answer.file_path or not answer.target_address or not answer.hcl_block_type:
        return None, "the model did not identify a location"
    file = answer.file_path.strip().lstrip("./").replace("\\", "/")
    doc = ast.docs.get(file)
    if doc is None:
        return None, f"the model named a file that is not in the repository ({file})"
    parts = [p for p in re.split(r"\.(?![^\[]*\])", answer.target_address.strip()) if p]
    parts = [p.strip('"[]') for p in parts]
    kind = answer.hcl_block_type
    expr: Expr | None = None
    btype, attr_path = "", ""
    labels: tuple[str, ...] = ()
    if kind == "attribute":
        if not file.endswith(".tfvars") or len(parts) < 1:
            return None, "a top-level attribute answer must point into a .tfvars file"
        expr = _walk(ast, doc.attributes.get(parts[0]), parts[1:])
        btype, labels, attr_path = "", (), ".".join(parts)
    elif kind == "resource":
        if len(parts) < 3:
            return None, "resource answers need <type>.<name>.<attribute>"
        block = _block_in_file(ast, file, "resource", (parts[0], parts[1]))
        if block is None:
            return None, f"resource {parts[0]}.{parts[1]} is not declared in {file}"
        rest = parts[2:]
        found: HclAttribute | None = None
        split = len(rest)
        while split > 0 and found is None:
            found = block.find_attr(".".join(rest[:split]))
            if found is None:
                split -= 1
        expr = _walk(ast, found, rest[split:]) if found is not None else None
        btype, labels, attr_path = "resource", block.labels, ".".join(rest)
    elif kind == "module":
        if len(parts) < 2:
            return None, "module answers need <module>.<argument>"
        block = _block_in_file(ast, file, "module", (parts[0],))
        if block is None:
            return None, f"module {parts[0]} is not called in {file}"
        expr = _walk(ast, block.attr(parts[1]), parts[2:])
        btype, labels, attr_path = "module", block.labels, ".".join(parts[1:])
    elif kind == "locals":
        block = next(
            (
                b
                for b in ast.blocks
                if b.file == file and b.kind == "locals" and parts[0] in b.block.attributes
            ),
            None,
        )
        if block is None:
            return None, f"local {parts[0]} is not defined in {file}"
        expr = _walk(ast, block.attr(parts[0]), parts[1:])
        btype, labels, attr_path = "locals", (), ".".join(parts)
    elif kind == "variable":
        if len(parts) < 2 or parts[1] != "default":
            return None, "variable answers need <variable>.default[.<keys>]"
        block = _block_in_file(ast, file, "variable", (parts[0],))
        if block is None:
            return None, f"variable {parts[0]} is not declared in {file}"
        expr = _walk(ast, block.attr("default"), parts[2:])
        btype, labels, attr_path = "variable", block.labels, ".".join(parts[1:])
    if expr is None:
        return None, f"{answer.target_address} does not exist in {file}"
    ok, value = static_value(expr)
    if not ok:
        return None, f"{answer.target_address} in {file} is not a literal"
    if change.current is not None and not values_equal(value, change.current):
        return None, f"{answer.target_address} in {file} is {value!r}, but AWS reports {change.current!r}"
    op = PatchOp(
        op="update_attribute",
        file=file,
        block_type=btype,
        block_labels=list(labels),
        attr=attr_path,
        value=hcl_literal(change.new),
    )
    return op, ""


# --------------------------------------------------------------------------------------------
# Value resolution (dynamic blocks)
# --------------------------------------------------------------------------------------------


def _same_target(op: PatchOp, target: tuple[str, str, str, tuple[str, ...]] | None) -> bool:
    if target is None:
        return False
    file, btype, attr, labels = target
    return op.file == file and op.block_type == btype and op.attr == attr and tuple(op.block_labels) == labels


def heuristic_value(plan: PlanResult, change: ValueChange | None) -> Tier3Result:
    """Deterministic trace: ``each.value.<k>`` -> ``for_each = var.<map>`` -> tfvars ``<map>.<key>.<k>``."""
    if not plan.ok:
        return Tier3Result("heuristic", 0.0, plan.reasoning or "static trace failed", ok=False)
    where = ""
    if plan.value_target is not None:
        file, _, attr, _ = plan.value_target
        where = f"`{attr}` in {file}"
    what = change.attribute if change else "value"
    reasoning = f"Heuristic static trace of {what} through for_each/variables to {where or 'its literal'}."
    if plan.reasoning:
        reasoning += f" {plan.reasoning}"
    return Tier3Result("heuristic", HEURISTIC_VALUE_CONFIDENCE, reasoning, ops=list(plan.ops))


async def resolve_value(
    *,
    llm: LLMClient | None,
    ast: AstIndex,
    resource: DiscoveredResource,
    finding: CandidateFinding,
    loc: Location,
    plan: PlanResult,
    address: str,
) -> Tier3Result:
    """Tier 3 for an attribute whose value is reached through dynamic HCL."""
    change = value_change_for(resource, finding, loc)
    fallback = heuristic_value(plan, change)
    if llm is None or change is None:
        return fallback
    change_text = json.dumps(
        {"attribute": change.attribute, "current_value": change.current, "new_value": change.new}, default=str
    )
    context = (
        f"Terraform address: {address}\n"
        f"Declaring block: {loc.block.local_address} in {loc.block.file}"
        + (f"\nfor_each/count instance: {loc.instance_key!r}" if loc.instance_key is not None else "")
    )
    system, user = render_prompt(resource, change_text, context, build_snippets(ast, loc), loc.instance_key)
    try:
        answer = await llm.structured(system=system, user=user, schema=IacResolverAnswer)
    except LLMError as exc:
        logger.warning("Tier-3 resolver call failed for %s: %s", resource.resource_id, exc)
        fallback.reasoning += f" (LLM unavailable: {exc}; deterministic heuristic used.)"
        return fallback
    op, why = answer_to_op(ast, answer, change)
    if op is None or answer.confidence < MIN_LLM_CONFIDENCE:
        reason = why or f"confidence {answer.confidence:.2f} < {MIN_LLM_CONFIDENCE}"
        fallback.reasoning += f" (LLM answer rejected: {reason}; deterministic heuristic used.)"
        return fallback
    agrees = _same_target(op, plan.value_target)
    if plan.ok:
        primary = [o for o in plan.ops if _same_target(o, plan.value_target)]
        extras = [o for o in plan.ops if o not in primary]
        if not plan.ops and agrees:
            ops: list[PatchOp] = []
        else:
            ops = [op, *extras]
    else:
        ops = [op]
    verdict = "agrees with" if agrees else "differs from"
    confidence = round(answer.confidence if agrees else min(answer.confidence, 0.75), 3)
    reasoning = (
        f"Claude resolved {change.attribute} to `{op.attr}` in {op.file} "
        f"(verified literal {change.current!r}); "
        f"{verdict} the static trace. {scrub_sensitive(answer.reasoning).strip()}"
    ).strip()
    return Tier3Result("llm", confidence, reasoning, ops=ops)


# --------------------------------------------------------------------------------------------
# Location resolution (ambiguous / weak Tier-2 matches)
# --------------------------------------------------------------------------------------------


def _env_dir_match(block: TfBlock, env: str) -> bool:
    return env != "unknown" and env in block.directory.split("/")


def _key_in_name(cand: AstCandidate, resource: DiscoveredResource) -> bool:
    if cand.instance_key is None or not resource.name:
        return False
    tokens = set(re.split(r"[^A-Za-z0-9]+", resource.name.lower()))
    return str(cand.instance_key).lower() in tokens or str(cand.instance_key).lower() == resource.name.lower()


def heuristic_location(
    ast: AstIndex, resource: DiscoveredResource, candidates: list[AstCandidate]
) -> tuple[AstCandidate | None, str]:
    """Pick a block among plausible Tier-2 candidates by environment directory and instance key."""
    strong = [c for c in candidates if c.score >= MATCH_THRESHOLD]
    if not strong:
        return None, "no candidate block reached the Tier-2 match threshold"
    env = resource.environment.value
    pool = [c for c in strong if _env_dir_match(c.block, env)] or strong
    keyed = [c for c in pool if _key_in_name(c, resource)]
    pool = keyed or pool
    top = max(c.score for c in pool)
    best = [c for c in pool if c.score == top]
    distinct = {(c.block.key, c.instance_key, c.nested) for c in best}
    if len(distinct) != 1:
        names = ", ".join(sorted({c.block.local_address for c in best}))
        return None, f"still ambiguous after environment/key tie-break: {names}"
    chosen = best[0]
    return chosen, (
        f"Heuristic tie-break chose {chosen.block.local_address} in {chosen.block.file} "
        f"(environment '{env}', {', '.join(chosen.reasons)})."
    )


async def resolve_location(
    *,
    llm: LLMClient | None,
    ast: AstIndex,
    resource: DiscoveredResource,
    candidates: list[AstCandidate],
) -> tuple[AstCandidate | None, Literal["llm", "heuristic"], float, str]:
    """Tier 3 block identification among plausible candidates."""
    plausible = [c for c in candidates if c.score > 0][:MAX_CANDIDATES]
    chosen, why = heuristic_location(ast, resource, plausible)
    fallback_conf = HEURISTIC_LOCATION_CONFIDENCE if chosen else 0.0
    if llm is None or not any(c.score >= MATCH_THRESHOLD for c in plausible):
        return chosen, "heuristic", fallback_conf, why
    snippets = [_snippet(ast, c.block.file, c.block.line_start, c.block.line_end) for c in plausible]
    change = json.dumps(
        {"attribute": "tags.Name", "current_value": resource.name, "new_value": resource.name}
    )
    context = (
        "Identify which resource block (and instance) declares this resource. Answer hcl_block_type "
        '"resource" with target_address <type>.<name>.tags.Name.'
    )
    system, user = render_prompt(resource, change, context, snippets, None)
    try:
        answer = await llm.structured(system=system, user=user, schema=IacResolverAnswer)
    except LLMError as exc:
        return chosen, "heuristic", fallback_conf, f"{why} (LLM unavailable: {exc})"
    usable = answer.matched and answer.confidence >= MIN_LLM_CONFIDENCE
    if usable and answer.file_path and answer.target_address:
        labels = tuple(answer.target_address.split(".")[:2])
        file = answer.file_path.strip().lstrip("./")
        if chosen is not None and chosen.block.file == file and chosen.block.labels == labels:
            return chosen, "llm", round(answer.confidence, 3), scrub_sensitive(answer.reasoning)
        for c in plausible:
            if c.block.file == file and c.block.labels == labels:
                return c, "llm", round(answer.confidence, 3), scrub_sensitive(answer.reasoning)
    return chosen, "heuristic", fallback_conf, f"{why} (LLM answer not verifiable)"
