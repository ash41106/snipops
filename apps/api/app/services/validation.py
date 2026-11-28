"""Input hygiene shared by the routers."""

from __future__ import annotations

import unicodedata


def clean_text(value: str, *, minimum: int = 1, multiline: bool = False) -> str:
    """Strip, reject control characters and enforce a minimum length on what is left."""
    text = value.strip()
    allowed = {"\n", "\r", "\t"} if multiline else set()
    if any(ch not in allowed and unicodedata.category(ch) in {"Cc", "Cs"} for ch in text):
        raise ValueError("control characters are not allowed")
    if len(text) < minimum:
        raise ValueError(f"must have at least {minimum} non-blank character(s)")
    return text
