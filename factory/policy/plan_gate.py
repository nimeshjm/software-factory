"""Plan hold. Pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..schemas.target_profile import Limits, PlanReview, TargetProfile
from .globs import match_glob
from .protected import protected_globs

APPROVED = "plan:approved"
SPIKE = "spike"
EMPTY_PLAN = "empty_plan"
OVERSIZE_PLAN = "oversize_plan"
SPLIT_TO_SMALL = "split_to_small"
INVALID_SPLIT = "invalid_split"
SPLIT_DEPTH_EXCEEDED = "split_depth_exceeded"
DEFAULT_MAX_PLAN_FILES = 3
MAX_SPLIT_DEPTH = 3
_SPLIT_DEPTH_RE = re.compile(r"<!--\s*factory:split-depth\s+(\d+)\s*-->")


@dataclass
class PlanGateDecision:
    hold: bool
    reasons: list[str] = field(default_factory=list)


def _hold_on(profile: dict[str, Any] | TargetProfile | None) -> list[str]:
    if isinstance(profile, TargetProfile):
        return list(profile.plan_review.hold_on)
    section = (profile or {}).get("plan_review")
    if isinstance(section, dict) and section.get("hold_on") is not None:
        return [str(x) for x in section["hold_on"]]
    return list(PlanReview().hold_on)


def _max_plan_files(profile: dict[str, Any] | TargetProfile | None) -> int:
    if isinstance(profile, TargetProfile):
        return profile.limits.max_plan_files
    section = (profile or {}).get("limits")
    if isinstance(section, dict) and section.get("max_plan_files") is not None:
        return max(1, int(section["max_plan_files"]))
    return Limits().max_plan_files


def parse_split_depth(body: str | None) -> int:
    """Read `<!-- factory:split-depth N -->` from an issue body; 0 when absent."""
    if not body:
        return 0
    m = _SPLIT_DEPTH_RE.search(body)
    return int(m.group(1)) if m else 0


def plan_gate(labels: list[str], profile: dict[str, Any] | TargetProfile | None, needs_human: bool,
              files: list[str] | None = None, *, split_count: int = 0, split_depth: int = 0) -> PlanGateDecision:
    """Hold after the plan when it needs a human, proposes a split, names a protected path, lists no files
    (`empty_plan`, not for a spike), exceeds `limits.max_plan_files` (`oversize_plan`, not for a spike),
    or a hold_on label is set without plan:approved.

    `files=None` means the caller did not pass the plan's files (no protected, empty, or oversize check)."""
    reasons: list[str] = ["needs_human"] if needs_human else []
    if split_count > 0:
        if split_count < 2:
            reasons.append(INVALID_SPLIT)
        elif split_depth >= MAX_SPLIT_DEPTH:
            reasons.append(SPLIT_DEPTH_EXCEEDED)
        else:
            reasons.append(SPLIT_TO_SMALL)
        return PlanGateDecision(bool(reasons), reasons)
    globs = protected_globs(profile)
    reasons += [f"protected:{f}" for f in (files or []) if any(match_glob(str(f), g) for g in globs)]
    if files is not None and not files and SPIKE not in labels:
        reasons.append(EMPTY_PLAN)
    if files is not None and len(files) > _max_plan_files(profile) and SPIKE not in labels:
        reasons.append(OVERSIZE_PLAN)
    if APPROVED not in labels:
        reasons += [f"label:{x}" for x in _hold_on(profile) if x in labels]
    return PlanGateDecision(bool(reasons), reasons)
