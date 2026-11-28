"""Filesystem helpers (Windows-safe recursive removal)."""

from __future__ import annotations

import os
import shutil
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any


def _on_rm_error(func: Callable[..., Any], path: str, _exc: Any) -> None:
    """Clear the read-only bit (git objects on Windows) and retry the failed operation."""
    try:
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        func(path)
    except OSError:
        pass


def rmtree_force(path: str | Path) -> bool:
    """Remove ``path`` recursively, tolerating read-only files. Returns True if it is gone."""
    p = Path(path)
    if not p.exists():
        return True
    shutil.rmtree(p, onerror=_on_rm_error)
    return not p.exists()
