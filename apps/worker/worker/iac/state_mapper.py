"""Tier 1: Terraform state graph (tfstate v4) -> exact resource address (SPEC §6.1)."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from worker.domain import DiscoveredResource, ResourceType

_INDEX_SUFFIX = re.compile(r"(\[[^\]]*\])+$")

# Terraform types that can describe a cloud resource type.
TF_TYPES: dict[ResourceType, tuple[str, ...]] = {
    ResourceType.EBS_VOLUME: ("aws_ebs_volume", "aws_instance"),  # aws_instance: root/ebs_block_device
    ResourceType.EC2_INSTANCE: ("aws_instance",),
    ResourceType.RDS_INSTANCE: ("aws_db_instance", "aws_rds_cluster_instance"),
    ResourceType.NAT_GATEWAY: ("aws_nat_gateway",),
    ResourceType.EIP: ("aws_eip",),
    ResourceType.LOG_GROUP: ("aws_cloudwatch_log_group",),
    ResourceType.EBS_SNAPSHOT: ("aws_ebs_snapshot",),
}
_ID_ATTRS = ("id", "arn", "allocation_id", "identifier", "public_ip")
_NESTED_DEVICES = ("root_block_device", "ebs_block_device")


def strip_index(address: str) -> str:
    """``aws_instance.worker["a"]`` -> ``aws_instance.worker`` (module indexes are kept)."""
    return _INDEX_SUFFIX.sub("", address)


def _instance_address(base: str, key: Any) -> str:
    if key is None:
        return base
    if isinstance(key, int):
        return f"{base}[{key}]"
    return f'{base}["{key}"]'


@dataclass(frozen=True, slots=True)
class StateMatch:
    address: str  # module.a.aws_instance.worker["x"]
    base_address: str  # index-stripped
    resource_type: str
    name: str
    module_path: str  # "module.a.module.b" or ""
    index_key: int | str | None
    state_key: str
    matched_by: str  # attribute that matched (id, arn, ...)
    nested: str | None = None  # "root_block_device" when an EBS volume is an instance's disk
    dependencies: tuple[str, ...] = ()
    dependents: tuple[str, ...] = ()
    sibling_ids: tuple[str, ...] = ()  # ids of every instance of the same resource block


@dataclass(slots=True)
class _Entry:
    address: str
    base: str
    rtype: str
    name: str
    module: str
    index_key: int | str | None
    state_key: str
    nested: str | None
    deps: tuple[str, ...]
    ident: str | None


@dataclass(slots=True)
class StateIndex:
    _by_value: dict[str, list[tuple[str, _Entry]]] = field(default_factory=dict)
    _dependents: dict[str, set[str]] = field(default_factory=dict)
    _instances: dict[str, list[_Entry]] = field(default_factory=dict)
    _asg: dict[str, _Entry] = field(default_factory=dict)
    addresses: set[str] = field(default_factory=set)

    @classmethod
    def from_state_files(cls, files: Iterable[Mapping[str, Any]]) -> StateIndex:
        index = cls()
        dependents: dict[str, set[str]] = defaultdict(set)
        for file in files:
            content = file.get("content") or {}
            if not isinstance(content, Mapping):
                continue
            key = str(file.get("key", ""))
            for res in content.get("resources", []) or []:
                index._add_resource(key, res, dependents)
        index._dependents = dict(dependents)
        return index

    def _add_resource(self, state_key: str, res: Mapping[str, Any], dependents: dict[str, set[str]]) -> None:
        mode = res.get("mode", "managed")
        rtype, name = str(res.get("type", "")), str(res.get("name", ""))
        module = str(res.get("module", "") or "")
        base = ".".join(p for p in (module, "data" if mode == "data" else "", rtype, name) if p)
        res_deps = tuple(res.get("dependencies", []) or [])
        for inst in res.get("instances", []) or []:
            key = inst.get("index_key")
            attrs = inst.get("attributes") or {}
            deps = tuple(sorted({strip_index(d) for d in (*res_deps, *(inst.get("dependencies") or []))}))
            address = _instance_address(base, key)
            self.addresses.add(address)
            for dep in deps:
                dependents[dep].add(base)
            if mode == "data":
                continue
            ident = attrs.get("id") if isinstance(attrs.get("id"), str) else None
            entry = _Entry(address, base, rtype, name, module, key, state_key, None, deps, ident)
            self._instances.setdefault(base, []).append(entry)
            for attr in _ID_ATTRS:
                value = attrs.get(attr)
                if isinstance(value, str) and value:
                    self._by_value.setdefault(value, []).append((attr, entry))
            if rtype == "aws_autoscaling_group" and isinstance(attrs.get("name"), str):
                self._asg[attrs["name"]] = entry
            if rtype == "aws_instance":
                for device in _NESTED_DEVICES:
                    for block in attrs.get(device) or []:
                        vol = block.get("volume_id") if isinstance(block, Mapping) else None
                        if isinstance(vol, str) and vol:
                            nested = _Entry(address, base, rtype, name, module, key, state_key, device, deps, ident)
                            self._by_value.setdefault(vol, []).append(("volume_id", nested))

    # ------------------------------------------------------------------------------
    def dependents_of(self, base_address: str) -> list[str]:
        return sorted(self._dependents.get(strip_index(base_address), set()))

    def _match(self, entry: _Entry, matched_by: str) -> StateMatch:
        siblings = tuple(e.ident for e in self._instances.get(entry.base, []) if e.ident)
        return StateMatch(
            address=entry.address,
            base_address=entry.base,
            resource_type=entry.rtype,
            name=entry.name,
            module_path=entry.module,
            index_key=entry.index_key,
            state_key=entry.state_key,
            matched_by=matched_by,
            nested=entry.nested,
            dependencies=entry.deps,
            dependents=tuple(self.dependents_of(entry.base)),
            sibling_ids=siblings,
        )

    def lookup(self, resource: DiscoveredResource) -> StateMatch | None:
        values: list[str] = [resource.resource_id, resource.resource_arn]
        for key in ("allocation_id", "public_ip", "identifier"):
            v = resource.specs.get(key)
            if isinstance(v, str):
                values.append(v)
        allowed = TF_TYPES.get(resource.resource_type, ())
        best: tuple[int, str, _Entry] | None = None
        for value in values:
            for attr, entry in self._by_value.get(value, []):
                if entry.rtype not in allowed:
                    continue
                if entry.rtype == "aws_instance" and resource.resource_type is ResourceType.EBS_VOLUME:
                    if entry.nested is None:
                        continue
                elif entry.nested is not None:
                    continue
                rank = {"id": 0, "arn": 1, "identifier": 1, "allocation_id": 1, "volume_id": 1}.get(attr, 3)
                if best is None or rank < best[0]:
                    best = (rank, attr, entry)
        return self._match(best[2], best[1]) if best else None

    def lookup_asg(self, name: str) -> StateMatch | None:
        entry = self._asg.get(name)
        return self._match(entry, "name") if entry else None
