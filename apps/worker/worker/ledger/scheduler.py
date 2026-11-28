"""Which verification windows are due for a merged PR (SPEC §9.2)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Literal

Window = Literal["T+7d", "T+30d"]
_OFFSETS: dict[Window, timedelta] = {"T+7d": timedelta(days=7), "T+30d": timedelta(days=30)}


def due_at(merged_at: datetime, window: Window) -> datetime:
    return merged_at + _OFFSETS[window]


def due_verifications(merged_at: datetime, now: datetime) -> list[Window]:
    """Windows whose post-merge period has fully elapsed at ``now`` (post-window needs ``N`` days
    plus the excluded merge day, so a one-day billing-lag buffer is added)."""
    buffer = timedelta(days=1)
    return [w for w, off in _OFFSETS.items() if merged_at + off + buffer <= now]
