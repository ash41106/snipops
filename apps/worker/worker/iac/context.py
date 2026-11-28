"""Shared IaC context passed from the IaC mapper to the safety gate and remediation engine.

Owned by the IaC module. ``StateIndex`` lives in ``worker.iac.state_mapper``, ``AstIndex`` in
``worker.iac.ast_indexer`` and ``LLMClient`` in ``worker.llm.client``. The safety gate only relies
on ``repo_full_name``, ``repo_dir`` (to read comments around a mapped block) and ``llm``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from worker.iac.ast_indexer import AstIndex
    from worker.iac.state_mapper import StateIndex
    from worker.llm.client import LLMClient


@dataclass
class IacContext:
    repo_full_name: str | None
    repo_dir: Path | None  # ephemeral clone; owned & deleted by the caller (finally block)
    state_index: StateIndex | None = None  # Tier 1 (.tfstate graph)
    ast_index: AstIndex | None = None  # Tier 2 (HCL AST + tag index)
    llm: LLMClient | None = None  # Tier 3 (bounded Claude resolver); None => heuristic
    warnings: list[str] = field(default_factory=list)
    # Ids of resources that detectors classified as dead (ZOMBIE_EC2). A count/for_each block is only
    # removed as a whole when every sibling instance is in this set; otherwise the planner refuses.
    dead_resource_ids: set[str] = field(default_factory=set)
