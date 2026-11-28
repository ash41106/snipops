"""Tier 2: static HCL AST + tag/attribute index over a cloned repository (SPEC §6.1)."""

from __future__ import annotations

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from worker.domain import DiscoveredResource, IacReference, ResourceType
from worker.iac.hcl_eval import (
    UNKNOWN,
    LazyNamespace,
    PartialMap,
    PartialStr,
    Unknown,
    evaluate,
    is_known,
)
from worker.iac.hcl_parser import (
    Expr,
    HclAttribute,
    HclBlock,
    HclDocument,
    HclSyntaxError,
    ObjectExpr,
    find_traversals,
    iter_block_attributes,
    parse_hcl,
    static_string,
    static_value,
)
from worker.iac.state_mapper import TF_TYPES

_SKIP_DIRS = {".terraform", ".git", "node_modules", ".terragrunt-cache"}
_RESERVED_ROOTS = {"var", "local", "each", "count", "self", "path", "terraform", "module", "data"}
_MODULE_NAME = re.compile(r"module\.([\w-]+)(?:\[[^\]]*\])?")
MATCH_THRESHOLD = 0.5
MATCH_MARGIN = 0.1


@dataclass(eq=False)
class TfBlock:
    kind: str  # resource | data | module | variable | locals | output
    labels: tuple[str, ...]
    file: str
    line_start: int
    line_end: int
    block: HclBlock
    doc: HclDocument
    directory: str
    source_dir: str | None = None  # module blocks: resolved callee directory

    @property
    def type(self) -> str:
        return self.labels[0] if self.kind in ("resource", "data") and self.labels else ""

    @property
    def name(self) -> str:
        return self.labels[-1] if self.labels else ""

    @property
    def local_address(self) -> str:
        if self.kind == "resource":
            return ".".join(self.labels)
        if self.kind == "data":
            return "data." + ".".join(self.labels)
        if self.kind == "module":
            return f"module.{self.name}"
        if self.kind == "variable":
            return f"var.{self.name}"
        if self.kind == "output":
            return f"output.{self.name}"
        return "locals"

    @property
    def key(self) -> tuple[str, str]:
        return (self.file, self.local_address)

    def attr(self, name: str) -> HclAttribute | None:
        return self.block.attributes.get(name)

    def find_attr(self, path: str) -> HclAttribute | None:
        """Attribute at a dotted path through nested blocks (``root_block_device.volume_type``)."""
        *blocks, leaf = path.split(".")
        node = self.block
        for name in blocks:
            nested = node.nested(name)
            if not nested:
                return None
            node = nested[0]
        return node.attributes.get(leaf)

    @property
    def is_dynamic(self) -> bool:
        return "for_each" in self.block.attributes or "count" in self.block.attributes


@dataclass(frozen=True, slots=True)
class Location:
    block: TfBlock
    chain: tuple[TfBlock, ...] = ()  # module call blocks, outermost first
    instance_key: int | str | None = None
    nested: str | None = None


@dataclass(frozen=True, slots=True)
class AstCandidate:
    block: TfBlock
    score: float
    reasons: tuple[str, ...]
    instance_key: int | str | None = None
    nested: str | None = None


class _Scope:
    def __init__(self, index: AstIndex, directory: str, env: dict[str, Any] | None = None) -> None:
        self.index, self.directory, self.env = index, directory, env or {}
        self._var = LazyNamespace(lambda n: index.var_value(directory, n), label="var")
        self._local = LazyNamespace(lambda n: index.local_value(directory, n), label="local")

    def lookup(self, name: str) -> Any:
        if name == "var":
            return self._var
        if name == "local":
            return self._local
        return self.env.get(name, UNKNOWN)


@dataclass
class AstIndex:
    repo_dir: Path | None = None
    docs: dict[str, HclDocument] = field(default_factory=dict)
    blocks: list[TfBlock] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    _by_dir: dict[str, list[TfBlock]] = field(default_factory=lambda: defaultdict(list))

    # ------------------------------------------------------------------ build
    @classmethod
    def build(cls, repo_dir: Path | str, *, only_under: str | None = None) -> AstIndex:
        root = Path(repo_dir)
        index = cls(repo_dir=root)
        for path in sorted(root.rglob("*")):
            if not path.is_file() or path.suffix not in (".tf", ".tfvars"):
                continue
            rel = path.relative_to(root).as_posix()
            if any(part in _SKIP_DIRS for part in rel.split("/")):
                continue
            if only_under and only_under not in (".", "") and not rel.startswith(only_under.strip("/") + "/"):
                continue
            try:
                doc = parse_hcl(path.read_text(encoding="utf-8", errors="replace"), rel)
            except HclSyntaxError as exc:
                index.warnings.append(f"{rel}: unparseable HCL ({exc})")
                continue
            index.add_document(doc)
        return index

    @classmethod
    def from_texts(cls, files: dict[str, str]) -> AstIndex:
        index = cls()
        for rel, text in sorted(files.items()):
            index.add_document(parse_hcl(text, rel))
        return index

    def add_document(self, doc: HclDocument) -> None:
        self.docs[doc.path] = doc
        if doc.path.endswith(".tfvars"):
            return
        directory = posixpath.dirname(doc.path) or "."
        for block in doc.blocks:
            if block.type not in ("resource", "data", "module", "variable", "locals", "output"):
                continue
            tb = TfBlock(block.type, block.labels, doc.path, block.line_start, block.line_end, block, doc, directory)
            if block.type == "module":
                src = static_string(block.attributes["source"].expr) if "source" in block.attributes else None
                if src and src.startswith((".", "/")):
                    tb.source_dir = posixpath.normpath(posixpath.join(directory, src))
            self.blocks.append(tb)
            self._by_dir[directory].append(tb)

    # ------------------------------------------------------------------ lookups
    @property
    def directories(self) -> list[str]:
        return sorted(self._by_dir)

    def find(self, kind: str, labels: tuple[str, ...], directory: str) -> TfBlock | None:
        for b in self._by_dir.get(directory, []):
            if b.kind == kind and b.labels == labels:
                return b
        return None

    def find_resource(self, rtype: str, name: str, directory: str) -> TfBlock | None:
        return self.find("resource", (rtype, name), directory)

    def resources(self, *types: str) -> Iterator[TfBlock]:
        for b in self.blocks:
            if b.kind == "resource" and (not types or b.type in types):
                yield b

    def callers_of(self, directory: str) -> list[TfBlock]:
        return [b for b in self.blocks if b.kind == "module" and b.source_dir == directory]

    def chain_for_dir(self, directory: str) -> tuple[TfBlock, ...] | None:
        """Module-call chain (outermost first) leading to ``directory``; ``()`` for a root, None if ambiguous."""
        chain: list[TfBlock] = []
        seen: set[str] = set()
        while directory not in seen:
            seen.add(directory)
            callers = self.callers_of(directory)
            if not callers:
                return tuple(reversed(chain))
            if len(callers) > 1:
                return None
            chain.append(callers[0])
            directory = callers[0].directory
        return None

    def tfvars_attr(self, directory: str, name: str) -> HclAttribute | None:
        files = sorted(
            (p for p in self.docs if p.endswith(".tfvars") and (posixpath.dirname(p) or ".") == directory),
            key=lambda p: (not p.endswith("/terraform.tfvars") and p != "terraform.tfvars", p),
        )
        for path in files:
            attr = self.docs[path].attributes.get(name)
            if attr is not None:
                return attr
        return None

    def block_source(self, file: str, start: int, end: int) -> str:
        doc = self.docs.get(file)
        if doc is None:
            return ""
        return "\n".join(doc.text.splitlines()[max(start, 1) - 1 : end])

    # ------------------------------------------------------------------ evaluation
    def scope(self, directory: str, env: dict[str, Any] | None = None) -> _Scope:
        return _Scope(self, directory, env)

    def evaluate(self, expr: Expr, directory: str, env: dict[str, Any] | None = None) -> Any:
        return evaluate(expr, self.scope(directory, env))

    def var_value(self, directory: str, name: str) -> Any:
        attr = self.tfvars_attr(directory, name)
        if attr is not None:
            return self.evaluate(attr.expr, directory)
        callers = self.callers_of(directory)
        if len(callers) == 1 and name in callers[0].block.attributes:
            return self.evaluate(callers[0].block.attributes[name].expr, callers[0].directory)
        var = self.find("variable", (name,), directory)
        if var is not None and "default" in var.block.attributes:
            return self.evaluate(var.block.attributes["default"].expr, directory)
        return Unknown(f"variable {name} has no known value")

    def local_value(self, directory: str, name: str) -> Any:
        for b in self._by_dir.get(directory, []):
            if b.kind == "locals" and name in b.block.attributes:
                return self.evaluate(b.block.attributes[name].expr, directory)
        return Unknown(f"local {name} not found")

    def attr_value(self, block: TfBlock, path: str, env: dict[str, Any] | None = None) -> Any:
        attr = block.find_attr(path)
        if attr is None:
            return UNKNOWN
        return self.evaluate(attr.expr, block.directory, env)

    def instances(self, block: TfBlock) -> list[tuple[int | str | None, dict[str, Any]]]:
        """Expand count / for_each into ``(key, env)`` pairs (empty if not statically known)."""
        if "for_each" in block.block.attributes:
            value = self.evaluate(block.block.attributes["for_each"].expr, block.directory)
            if isinstance(value, PartialMap):
                value = dict(value.known)
            if isinstance(value, dict):
                return [(k, {"each": {"key": k, "value": v}}) for k, v in value.items()]
            if isinstance(value, list) and is_known(value):
                return [(str(k), {"each": {"key": str(k), "value": k}}) for k in value]
            return []
        if "count" in block.block.attributes:
            value = self.evaluate(block.block.attributes["count"].expr, block.directory)
            if isinstance(value, int | float) and not isinstance(value, bool):
                return [(i, {"count": {"index": i}}) for i in range(int(value))]
            return []
        return [(None, {})]

    def tags_of(self, block: TfBlock, env: dict[str, Any] | None = None, nested: str | None = None) -> dict[str, Any]:
        node = block.block
        if nested:
            found = node.nested(nested)
            if not found:
                return {}
            node = found[0]
        attr = node.attributes.get("tags")
        if attr is None:
            return {}
        value = self.evaluate(attr.expr, block.directory, env)
        if isinstance(value, PartialMap):
            value = dict(value.known)
        return {k: v for k, v in value.items() if isinstance(v, str | PartialStr)} if isinstance(value, dict) else {}

    # ------------------------------------------------------------------ Tier 2 matching
    def match(self, resource: DiscoveredResource) -> list[AstCandidate]:
        want = set(TF_TYPES.get(resource.resource_type, ()))
        out: list[AstCandidate] = []
        for block in self.resources(*want):
            nested_opts: list[str | None] = [None]
            if block.type == "aws_instance":
                nested_opts = ["root_block_device"] if resource.resource_type is ResourceType.EBS_VOLUME else [None]
            elif resource.resource_type is ResourceType.EBS_VOLUME and block.type != "aws_ebs_volume":
                continue
            for nested in nested_opts:
                if nested == "root_block_device" and not block.block.nested(nested):
                    continue
                for key, env in self.instances(block):
                    cand = self._score(block, resource, key, env, nested)
                    if cand is not None:
                        out.append(cand)
        out.sort(key=lambda c: (-c.score, c.block.file, c.block.line_start))
        return out

    def best(self, resource: DiscoveredResource) -> tuple[AstCandidate | None, str]:
        cands = self.match(resource)
        if not cands:
            return None, "no Terraform block matched tags/attributes"
        top = cands[0]
        if top.score < MATCH_THRESHOLD:
            return None, f"best candidate {top.block.local_address} scored {top.score:.2f} (< {MATCH_THRESHOLD})"
        rival = next((c for c in cands[1:] if c.block is not top.block), None)
        if rival is not None and top.score - rival.score < MATCH_MARGIN:
            return None, f"ambiguous: {top.block.local_address} and {rival.block.local_address} both match"
        return top, ""

    def _score(
        self, block: TfBlock, res: DiscoveredResource, key: int | str | None, env: dict[str, Any], nested: str | None
    ) -> AstCandidate | None:
        score, reasons = 0.0, []
        tags = self.tags_of(block, env, nested)
        actual = dict(res.tags)
        if res.name:
            actual.setdefault("Name", res.name)

        def tag_equal(tf_value: Any, value: str) -> bool:
            if isinstance(tf_value, PartialStr):
                return tf_value.match(value) is not None
            return tf_value == value

        if "Name" in tags and "Name" in actual:
            if not tag_equal(tags["Name"], actual["Name"]):
                return None
            score += 0.5
            reasons.append(f"Name tag '{actual['Name']}'")
        elif nested and not tags:
            return None
        if "yor_trace" in tags and tag_equal(tags["yor_trace"], actual.get("yor_trace", "")):
            score += 0.9
            reasons.append("yor_trace tag")
        for tag, weight in (("Service", 0.1), ("Environment", 0.1), ("ManagedBy", 0.05)):
            if tag in tags and tag in actual:
                if tag_equal(tags[tag], actual[tag]):
                    score += weight
                    reasons.append(f"{tag} tag")
                elif tag != "ManagedBy":
                    score -= 0.2
        specs = res.specs
        pairs: list[tuple[str, Any, float]] = []
        rt = res.resource_type
        if rt is ResourceType.EC2_INSTANCE:
            pairs = [("instance_type", specs.get("instance_type"), 0.1), ("availability_zone", specs.get("az"), 0.05),
                     ("subnet_id", specs.get("subnet_id"), 0.05), ("ami", specs.get("image_id"), 0.1)]
        elif rt is ResourceType.EBS_VOLUME and not nested:
            pairs = [("size", specs.get("size_gib"), 0.1), ("type", specs.get("volume_type"), 0.05),
                     ("availability_zone", specs.get("az"), 0.05)]
        elif rt is ResourceType.RDS_INSTANCE:
            pairs = [("identifier", res.resource_id, 0.8), ("instance_class", specs.get("instance_class"), 0.1),
                     ("engine", specs.get("engine"), 0.05)]
        elif rt is ResourceType.NAT_GATEWAY:
            pairs = [("subnet_id", specs.get("subnet_id"), 0.1)]
        for attr, want, weight in pairs:
            if want is None or block.attr(attr) is None:
                continue
            got = self.attr_value(block, attr, env)
            if isinstance(got, str | int | float) and str(got).lower() == str(want).lower():
                score += weight
                reasons.append(f"{attr}={got}")
        if score <= 0:
            return None
        return AstCandidate(block, min(round(score, 3), 1.0), tuple(reasons), key, nested)

    # ------------------------------------------------------------------ Tier 1 location
    def locate(self, module_path: str, rtype: str, name: str, state_key: str | None = None) -> Location | None:
        modules = _MODULE_NAME.findall(module_path)
        roots = self._roots_for(state_key)
        for root in roots:
            cur, chain, ok = root, [], True
            for mod in modules:
                mb = self.find("module", (mod,), cur)
                if mb is None or mb.source_dir is None:
                    ok = False
                    break
                chain.append(mb)
                cur = mb.source_dir
            if not ok:
                continue
            block = self.find_resource(rtype, name, cur)
            if block is not None:
                return Location(block, tuple(chain))
        return None

    def _roots_for(self, state_key: str | None) -> list[str]:
        dirs = self.directories
        callee = {b.source_dir for b in self.blocks if b.kind == "module" and b.source_dir}
        roots = [d for d in dirs if d not in callee]
        if state_key:
            hint = posixpath.dirname(state_key) or "."
            preferred = [d for d in roots if d == hint or d.endswith("/" + hint) or hint.endswith("/" + d)]
            return preferred + [d for d in roots if d not in preferred]
        return roots

    # ------------------------------------------------------------------ references
    def references_to(
        self, address: str, *, directory: str | None = None, instance_key: int | str | None = None
    ) -> list[IacReference]:
        """HCL references to ``address`` (``aws_eip.x`` or ``module.x``) from blocks of the same directory."""
        parts = address.split(".")
        refs: list[IacReference] = []
        dirs = [directory] if directory is not None else self.directories
        for d in dirs:
            for block in self._by_dir.get(d, []):
                if block.kind in ("variable", "data") or block.local_address == address:
                    continue
                for container, attr_path, attr in self._attrs_of(block):
                    for trav in find_traversals(attr.expr):
                        if trav.root != parts[0]:
                            continue
                        names = trav.attr_names(len(parts) - 1)
                        if names[: len(parts) - 1] != parts[1:]:
                            continue
                        if instance_key is not None and not _index_compatible(trav, len(parts) - 1, instance_key):
                            continue
                        line, col = block.doc.line_col(trav.expr.start)
                        refs.append(
                            IacReference(
                                file_path=block.file,
                                line=line,
                                column=col,
                                block_address=container,
                                attribute=attr_path,
                                expression=block.doc.source(trav.expr),
                            )
                        )
        refs.sort(key=lambda r: (r.file_path, r.line, r.column))
        return refs

    @staticmethod
    def _attrs_of(block: TfBlock) -> Iterator[tuple[str, str, HclAttribute]]:
        for path, attr in iter_block_attributes(block.block):
            container = f"local.{path}" if block.kind == "locals" else block.local_address
            yield container, path, attr

    def dependencies_of(self, block: TfBlock) -> list[str]:
        deps: set[str] = set()
        for _, _, attr in self._attrs_of(block):
            for trav in find_traversals(attr.expr):
                names = trav.attr_names(2)
                if trav.root == "module" and names and names[0]:
                    deps.add(f"module.{names[0]}")
                elif trav.root == "data" and len(names) == 2 and all(names):
                    deps.add(f"data.{names[0]}.{names[1]}")
                elif trav.root not in _RESERVED_ROOTS and names and names[0]:
                    deps.add(f"{trav.root}.{names[0]}")
        deps.discard(block.local_address)
        return sorted(deps)

    # ------------------------------------------------------------------ misc
    def match_asg(self, name: str) -> TfBlock | None:
        for block in self.resources("aws_autoscaling_group"):
            attr = block.attr("name")
            if attr is not None and static_string(attr.expr) == name:
                return block
        return None

    def object_item(self, attr: HclAttribute, keys: list[str]) -> Expr | None:
        """Walk ``keys`` through nested object constructors; the final value expression or None."""
        expr: Expr = attr.expr
        for key in keys:
            if not isinstance(expr, ObjectExpr):
                return None
            item = expr.get(key)
            if item is None:
                return None
            expr = item.value
        return expr

    @staticmethod
    def literal(expr: Expr) -> tuple[bool, Any]:
        return static_value(expr)


def _index_compatible(trav: Any, name_steps: int, instance_key: int | str) -> bool:
    """True unless the reference indexes a *different* literal instance of the target."""
    seen_attrs = 0
    for kind, value in trav.steps:
        if kind == "attr":
            seen_attrs += 1
            continue
        if seen_attrs == name_steps:
            ok, literal = static_value(value) if isinstance(value, Expr) else (False, None)
            return not ok or str(literal) == str(instance_key)
    return True
