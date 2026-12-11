"""Patch planner: trace where a value really lives and emit hcl-patcher ``PatchOp`` lists.

Literal -> update in place; ``var.x`` inside a module -> the caller's module argument;
``each.value.k`` with ``for_each = var.map`` -> ``.tfvars`` path ``map.<key>.k``; removals of
resource blocks together with everything that only exists for them (NAT routes/EIP, attachments).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from typing import Any

from worker.domain import CandidateFinding, DiscoveredResource, FindingType, PatchOp
from worker.iac.ast_indexer import AstIndex, Location, TfBlock
from worker.iac.hcl_eval import values_equal
from worker.iac.hcl_parser import Expr, static_value, traversal_of
from worker.iac.state_mapper import StateMatch


def hcl_literal(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(int(value)) if isinstance(value, float) and value.is_integer() else str(value)
    return json.dumps(str(value))


@dataclass
class PlanResult:
    ops: list[PatchOp] = field(default_factory=list)
    removed: set[tuple[str, str]] = field(default_factory=set)  # (file, local block address)
    dynamic: bool = False  # value reached through for_each/count/variable-map indirection
    ok: bool = True
    reasoning: str = ""
    value_target: tuple[str, str, str, tuple[str, ...]] | None = None  # (file, block_type, attr, labels)
    new_value: Any = None
    current_value: Any = None


@dataclass
class _Out:
    ops: list[PatchOp] = field(default_factory=list)
    dynamic: bool = False
    error: str | None = None
    last_attr: str | None = None
    note: str = ""
    target: tuple[str, str, str, tuple[str, ...]] | None = None
    current: Any = None


@dataclass(frozen=True)
class _Ctx:
    new: Any
    chain: tuple[TfBlock, ...]
    key: int | str | None
    expect: Any = None
    after: str | None = None
    add_ok: bool = False
    dynamic: bool = False


def _fail(msg: str) -> _Out:
    return _Out(error=msg)


class PatchPlanner:
    def __init__(self, ast: AstIndex, dead_resource_ids: set[str] | None = None) -> None:
        self.ast = ast
        self.dead_ids = dead_resource_ids

    # ------------------------------------------------------------------ entry
    def plan(
        self, resource: DiscoveredResource, finding: CandidateFinding, loc: Location, state: StateMatch | None
    ) -> PlanResult:
        ft = finding.finding_type
        act = finding.recommended_action
        if not act.automatable or ft in (
            FindingType.IDLE_RDS, FindingType.STALE_SNAPSHOT, FindingType.BURSTY_EC2_ADVISORY,
            FindingType.NAT_GATEWAY_ENDPOINT,
        ):
            return PlanResult(reasoning=f"{ft.value} is advisory/runbook-only; no code change is generated.")
        if ft is FindingType.RIGHTSIZE_EC2:
            return self._single(loc, "instance_type", act.target.get("instance_type") or
                                (finding.rightsizing.target_type if finding.rightsizing else None),
                                act.current.get("instance_type") or resource.specs.get("instance_type"))
        if ft is FindingType.RIGHTSIZE_RDS:
            return self._single(loc, "instance_class", act.target.get("instance_class") or
                                (finding.rightsizing.target_type if finding.rightsizing else None),
                                act.current.get("instance_class") or resource.specs.get("instance_class"))
        if ft is FindingType.GP2_TO_GP3:
            return self._gp3(resource, finding, loc)
        if ft is FindingType.ZOMBIE_EC2:
            return self._zombie(loc, state)
        if ft is FindingType.UNATTACHED_EBS:
            return self._unattached(loc, state)
        if ft is FindingType.IDLE_NAT:
            return self._nat(loc)
        if ft is FindingType.UNASSOCIATED_EIP:
            return self._remove_simple(loc, "aws_eip")
        if ft is FindingType.LOG_NO_RETENTION:
            target = act.target.get("retention_in_days")
            if target is None:
                return PlanResult(ok=False, reasoning="The finding has no target retention.")
            out = self._set_at(loc.block, "retention_in_days", [],
                               _Ctx(new=target, chain=loc.chain, key=loc.instance_key, expect=None, add_ok=True))
            return self._finish(out, target)
        return PlanResult(reasoning=f"No patch strategy for {ft.value}.")

    def plan_asg(self, block: TfBlock) -> PlanResult:
        ops, notes = [], []
        for attr, new in (("desired_capacity", 0), ("min_size", 0)):
            a = block.attr(attr)
            if a is None:
                continue
            ok, val = static_value(a.expr)
            if ok and isinstance(val, int | float) and val != 0:
                ops.append(PatchOp(op="update_attribute", file=block.file, block_type="resource",
                                   block_labels=list(block.labels), attr=attr, value=hcl_literal(new)))
            elif not ok:
                notes.append(f"{attr} is not a literal")
        if not ops:
            return PlanResult(ok=False, reasoning="ASG desired_capacity/min_size are not literals" + (f" ({', '.join(notes)})" if notes else "") + ".")
        return PlanResult(ops=ops, reasoning=f"Scale {block.local_address} to zero (desired_capacity = 0).")

    # ------------------------------------------------------------------ value changes
    def _single(self, loc: Location, attr: str, new: Any, expect: Any) -> PlanResult:
        if new is None:
            return PlanResult(ok=False, reasoning=f"The finding has no target value for {attr}.")
        out = self._set_at(loc.block, attr, [], _Ctx(new=new, chain=loc.chain, key=loc.instance_key, expect=expect))
        return self._finish(out, new)

    def _gp3(self, resource: DiscoveredResource, finding: CandidateFinding, loc: Location) -> PlanResult:
        act = finding.recommended_action
        block = loc.block
        path = f"{loc.nested}.volume_type" if loc.nested else ("type" if block.type != "aws_instance" else "root_block_device.volume_type")
        expect = act.current.get("volume_type") or resource.specs.get("volume_type")
        new_type = act.target.get("volume_type") or "gp3"
        ctx = _Ctx(new=new_type, chain=loc.chain, key=loc.instance_key, expect=expect, add_ok=True)
        out = self._set_at(block, path, [], ctx)
        if out.error:
            return self._finish(out, new_type)
        ops, dynamic, last = list(out.ops), out.dynamic, out.last_attr or path.split(".")[-1]
        prefix = path.rsplit(".", 1)[0] + "." if "." in path else ""
        for extra in ("iops", "throughput"):
            want = act.target.get(extra)
            if want is None:
                continue
            sub = self._set_at(block, prefix + extra, [], replace(ctx, new=want, expect=None, after=last))
            if sub.error:
                return self._finish(sub, new_type)
            ops += sub.ops
            dynamic = dynamic or sub.dynamic
            last = sub.last_attr or extra
        res = PlanResult(ops=ops, dynamic=dynamic, value_target=out.target, new_value=new_type, current_value=out.current)
        res.reasoning = "; ".join(filter(None, [out.note, f"gp2 -> {new_type}" + "".join(f", {k}={act.target[k]}" for k in ("iops", "throughput") if act.target.get(k) is not None)]))
        return res

    def _finish(self, out: _Out, new: Any) -> PlanResult:
        if out.error:
            return PlanResult(ok=False, reasoning=out.error)
        return PlanResult(
            ops=out.ops, dynamic=out.dynamic, new_value=new, value_target=out.target, current_value=out.current,
            reasoning=out.note or ("Value already set." if not out.ops else ""),
        )

    # ------------------------------------------------------------------ tracing
    def _set_at(self, block: TfBlock, base: str, rest: list[str], ctx: _Ctx) -> _Out:
        attr = block.find_attr(base)
        op_path = ".".join([base, *rest])
        if attr is None:
            if not ctx.add_ok or rest:
                return _fail(f"{block.local_address} has no attribute '{op_path}' to change.")
            return _Out(
                ops=[PatchOp(op="add_attribute", file=block.file, block_type=block.kind, block_labels=list(block.labels),
                             attr=base, value=hcl_literal(ctx.new), after=ctx.after)],
                last_attr=base.split(".")[-1],
                note=f"added {base} to {block.local_address}",
            )
        expr: Expr | None = attr.expr if not rest else self.ast.object_item(attr, rest)
        if expr is None:
            return _fail(f"'{op_path}' not found in {block.file}:{attr.line_start}.")
        ok, val = static_value(expr)
        if ok:
            return self._literal(block.file, block.kind, block.labels, op_path, val, ctx)
        trav = traversal_of(expr)
        if trav is None:
            return _fail(
                f"{block.local_address}.{op_path} is `{block.doc.source(expr)}` (not a literal or simple reference); "
                "not patched automatically."
            )
        names: list[str] = []
        for kind, value in trav.steps:
            if kind == "attr":
                names.append(str(value))
            else:
                sok, sval = static_value(value) if isinstance(value, Expr) else (False, None)
                if not sok:
                    return _fail(f"{block.local_address}.{op_path} indexes `{block.doc.source(expr)}` dynamically.")
                names.append(str(sval))
        if trav.root == "var" and names:
            return self._set_var(block, names, ctx)
        if trav.root == "local" and names:
            return self._set_local(block, names, ctx)
        if trav.root == "each" and names[:1] == ["value"]:
            return self._set_each(block, names[1:], ctx)
        return _fail(f"{block.local_address}.{op_path} = `{block.doc.source(expr)}` cannot be traced to a literal.")

    def _literal(self, file: str, btype: str, labels: tuple[str, ...], path: str, val: Any, ctx: _Ctx) -> _Out:
        target = (file, btype, path, tuple(labels))
        if ctx.expect is not None and val is not None and not values_equal(val, ctx.expect):
            return _fail(
                f"Terraform sets {path} = {val!r} in {file} but AWS reports {ctx.expect!r}: configuration drift, "
                "not patching automatically."
            )
        if val is not None and values_equal(val, ctx.new):
            return _Out(target=target, current=val, note=f"{path} already {ctx.new!r} in {file}.", last_attr=path.split(".")[-1])
        op = PatchOp(op="update_attribute", file=file, block_type=btype, block_labels=list(labels), attr=path, value=hcl_literal(ctx.new))
        return _Out(ops=[op], target=target, current=val, last_attr=path.split(".")[-1], dynamic=ctx.dynamic)

    def _set_var(self, block: TfBlock, names: list[str], ctx: _Ctx) -> _Out:
        name, rest = names[0], names[1:]
        if ctx.chain:
            caller = ctx.chain[-1]
            sub = replace(ctx, chain=ctx.chain[:-1])
            if caller.attr(name) is None:
                if rest:
                    return _fail(f"module.{caller.name} does not set '{name}'; cannot patch nested keys.")
                return _Out(
                    ops=[PatchOp(op="add_attribute", file=caller.file, block_type="module", block_labels=[caller.name],
                                 attr=name, value=hcl_literal(ctx.new), after=ctx.after or "source")],
                    last_attr=name, note=f"var.{name} resolved via module.{caller.name} argument",
                )
            out = self._set_at(caller, name, rest, sub)
            if not out.error:
                out.note = out.note or f"var.{name} -> module.{caller.name} argument"
            return out
        d = block.directory
        tv = self.ast.tfvars_attr(d, name)
        if tv is not None:
            expr = self.ast.object_item(tv, rest) if rest else tv.expr
            if expr is None:
                return _fail(f"'{'.'.join(names)}' not found in tfvars.")
            ok, val = static_value(expr)
            if not ok:
                return _fail(f"'{'.'.join(names)}' in tfvars is not a literal.")
            path = ".".join(names)
            out = self._literal(self._tfvars_path(d, name), "", (), path, val, ctx)
            out.note = f"value lives in tfvars `{path}`"
            return out
        var = self.ast.find("variable", (name,), d)
        default = var.attr("default") if var is not None else None
        if var is not None and default is not None:
            expr = self.ast.object_item(default, rest) if rest else default.expr
            if expr is None:
                return _fail(f"'{'.'.join(names)}' not found in the default of variable {name}.")
            ok, val = static_value(expr)
            if not ok:
                return _fail(f"default of variable {name} is not a literal.")
            return self._literal(var.file, "variable", (name,), ".".join(["default", *rest]), val, ctx)
        return _fail(f"var.{name} has no tfvars entry or default in the repository (supplied externally).")

    def _tfvars_path(self, directory: str, name: str) -> str:
        for path, doc in self.ast.docs.items():
            if path.endswith(".tfvars") and name in doc.attributes and (path.rsplit("/", 1)[0] if "/" in path else ".") == directory:
                return path
        return f"{directory}/terraform.tfvars"

    def _set_local(self, block: TfBlock, names: list[str], ctx: _Ctx) -> _Out:
        for b in self.ast._by_dir.get(block.directory, []):
            if b.kind == "locals" and names[0] in b.block.attributes:
                attr = b.block.attributes[names[0]]
                expr = self.ast.object_item(attr, names[1:]) if names[1:] else attr.expr
                if expr is None:
                    return _fail(f"local.{'.'.join(names)} not found.")
                ok, val = static_value(expr)
                if not ok:
                    return _fail(f"local.{'.'.join(names)} is not a literal.")
                out = self._literal(b.file, "locals", (), ".".join(names), val, ctx)
                out.note = "value lives in a locals block (shared by every user of the local)"
                return out
        return _fail(f"local.{names[0]} not found in {block.directory}.")

    def _set_each(self, block: TfBlock, rest: list[str], ctx: _Ctx) -> _Out:
        fe = block.attr("for_each")
        if fe is None or ctx.key is None:
            return _fail(f"{block.local_address} uses each.value but the instance key is unknown.")
        trav = traversal_of(fe.expr)
        if trav is None or trav.root not in ("var", "local") or len(trav.steps) != 1 or trav.steps[0][0] != "attr":
            return _fail(f"for_each of {block.local_address} is not a plain var/local map.")
        names = [str(trav.steps[0][1]), str(ctx.key), *rest]
        sub = replace(ctx, dynamic=True)
        out = self._set_var(block, names, sub) if trav.root == "var" else self._set_local(block, names, sub)
        out.dynamic = True
        return out

    # ------------------------------------------------------------------ removals
    def _all_dead(self, block: TfBlock, state: StateMatch | None) -> str | None:
        if not block.is_dynamic:
            return None
        ids = state.sibling_ids if state else ()
        if not ids or not self.dead_ids:
            return (f"{block.local_address} uses count/for_each and the liveness of its other instances is unknown; "
                    "removing it would delete live infrastructure.")
        alive = [i for i in ids if i not in self.dead_ids]
        if alive:
            return (f"{block.local_address} has instances that are not dead ({', '.join(alive)}); "
                    "the block cannot be removed as a whole.")
        return None

    @staticmethod
    def _remove_op(block: TfBlock) -> PatchOp:
        return PatchOp(op="remove_block", file=block.file, block_type=block.kind, block_labels=list(block.labels))

    def _zombie(self, loc: Location, state: StateMatch | None) -> PlanResult:
        block = loc.block
        if loc.chain:
            return PlanResult(ok=False, reasoning=f"{block.local_address} is created inside module.{loc.chain[0].name}; remove the module call manually.")
        if (why := self._all_dead(block, state)) is not None:
            return PlanResult(ok=False, reasoning=why)
        return PlanResult(ops=[self._remove_op(block)], removed={block.key},
                          reasoning=f"Remove {block.local_address} (all instances are dead).")

    def _remove_simple(self, loc: Location, rtype: str) -> PlanResult:
        block = loc.block
        if loc.chain or block.type != rtype:
            return PlanResult(ok=False, reasoning=f"{block.local_address} cannot be removed standalone.")
        return PlanResult(ops=[self._remove_op(block)], removed={block.key}, reasoning=f"Remove {block.local_address}.")

    def _unattached(self, loc: Location, state: StateMatch | None) -> PlanResult:
        block = loc.block
        if loc.chain or block.type != "aws_ebs_volume":
            return PlanResult(ok=False, reasoning=f"{block.local_address} is not a standalone aws_ebs_volume; remove manually.")
        if (why := self._all_dead(block, state)) is not None:
            return PlanResult(ok=False, reasoning=why)
        ops, removed = [], {block.key}
        for ref in self.ast.references_to(block.local_address, directory=block.directory, instance_key=loc.instance_key):
            if ref.block_address and ref.block_address.startswith("aws_volume_attachment."):
                att = self.ast.find_resource("aws_volume_attachment", ref.block_address.split(".", 1)[1], block.directory)
                if att is not None and att.key not in removed:
                    ops.append(self._remove_op(att))
                    removed.add(att.key)
        ops.append(self._remove_op(block))
        return PlanResult(ops=ops, removed=removed, reasoning=f"Remove {block.local_address} and {len(ops) - 1} aws_volume_attachment block(s).")

    def _nat(self, loc: Location) -> PlanResult:
        nat = loc.block
        if loc.chain or nat.type != "aws_nat_gateway":
            return PlanResult(ok=False, reasoning=f"{nat.local_address} is not a standalone aws_nat_gateway.")
        removed = {nat.key}
        ops: list[PatchOp] = []
        for ref in self.ast.references_to(nat.local_address, directory=nat.directory):
            addr = ref.block_address or ""
            if addr.startswith("aws_route.") and (route := self.ast.find_resource("aws_route", addr.split(".", 1)[1], nat.directory)):
                if route.key not in removed:
                    ops.append(self._remove_op(route))
                    removed.add(route.key)
        ops.append(self._remove_op(nat))
        eip_note = ""
        alloc = nat.attr("allocation_id")
        trav = traversal_of(alloc.expr) if alloc is not None else None
        if trav is not None and trav.root == "aws_eip" and trav.steps and trav.steps[0][0] == "attr":
            eip = self.ast.find_resource("aws_eip", str(trav.steps[0][1]), nat.directory)
            if eip is not None:
                others = [r for r in self.ast.references_to(eip.local_address, directory=nat.directory)
                          if (r.file_path, r.block_address) not in removed]
                if others:
                    eip_note = f" Kept {eip.local_address}: still referenced by {others[0].block_address}."
                else:
                    ops.append(self._remove_op(eip))
                    removed.add(eip.key)
                    eip_note = f" Also removed {eip.local_address}."
        n_routes = sum(1 for o in ops if o.block_labels[:1] == ["aws_route"])
        return PlanResult(ops=ops, removed=removed,
                          reasoning=f"Remove {nat.local_address} and {n_routes} aws_route block(s).{eip_note}")
