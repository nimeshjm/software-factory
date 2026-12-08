"""Deterministic branch slugs."""

from __future__ import annotations

import re


def slug(title: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (title or "").lower()).strip("-")
    if len(s) > max_len:
        cut = s[:max_len]
        s = cut[: cut.rfind("-")] if "-" in cut and s[max_len] != "-" else cut
        s = s.strip("-")
    return s or "change"
