"""Resolve external executables (CONTRACTS §0): env var -> repo-local -> PATH."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Literal

BinaryName = Literal["hcl-patcher", "terraform", "tflint", "docker"]

_ENV_VARS: dict[str, str] = {
    "hcl-patcher": "SNIPOPS_HCL_PATCHER_BIN",
    "terraform": "SNIPOPS_TERRAFORM_BIN",
    "tflint": "SNIPOPS_TFLINT_BIN",
}
_LOCAL_DIRS: dict[str, tuple[str, ...]] = {
    "hcl-patcher": ("packages", "hcl-patcher", "bin"),
    "terraform": (".tools", "terraform"),
    "tflint": (".tools", "tflint"),
}


def _exe(name: str) -> str:
    return f"{name}.exe" if sys.platform == "win32" else name


def find_repo_root(start: Path | None = None) -> Path | None:
    """Walk up from this file until a directory containing both ``apps`` and ``packages``."""
    here = (start or Path(__file__)).resolve()
    for parent in [here, *here.parents]:
        if (parent / "apps").is_dir() and (parent / "packages").is_dir():
            return parent
    return None


def resolve_binary(name: BinaryName) -> str | None:
    """Return an absolute path (or PATH-resolved command) for ``name`` or ``None``."""
    env_var = _ENV_VARS.get(name)
    if env_var:
        override = os.environ.get(env_var)
        if override and Path(override).is_file():
            return str(Path(override))
    root = find_repo_root()
    if root is not None and name in _LOCAL_DIRS:
        candidate = root.joinpath(*_LOCAL_DIRS[name]) / _exe(name)
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def tf_providers_mirror() -> Path | None:
    """Offline provider mirror used for ``terraform init -plugin-dir`` (``None`` if absent)."""
    override = os.environ.get("SNIPOPS_TF_PROVIDERS_MIRROR")
    if override and Path(override).is_dir():
        return Path(override)
    root = find_repo_root()
    if root is not None and (root / ".tools" / "tf-providers-mirror").is_dir():
        return root / ".tools" / "tf-providers-mirror"
    return None
