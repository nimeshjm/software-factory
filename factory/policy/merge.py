"""Merge policy. Pure."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .autonomy import classify_autonomy

GREEN = {"success", "neutral", "skipped"}
CRON_TRIGGERS = {"cron", "schedule"}
# Generated lockfiles (matched by basename) do not count toward limits.max_diff_lines; they still count as files.
# Deleted files (changeType == "DELETED" or status == "removed") do not count toward limits.max_diff_lines or
# limits.max_diff_files; they are still checked by plan_files and classify_autonomy.
LOCKFILES = frozenset({
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock",
    "Cargo.lock", "poetry.lock", "uv.lock", "Pipfile.lock", "Gemfile.lock", "composer.lock", "go.sum",
})
DELETED_STATUSES = frozenset({"DELETED", "REMOVED"})


def _is_deleted(f: dict[str, Any]) -> bool:
    status = str(f.get("changeType") or f.get("status") or "").upper()
    return status in DELETED_STATUSES


def diff_stats(files: list[dict[str, Any]]) -> tuple[int, int]:
    """Return (non_deleted_file_count, non_deleted_non_lockfile_line_count)."""
    non_deleted = [f for f in files if not _is_deleted(f)]
    lines = sum(
        int(f.get("additions", 0)) + int(f.get("deletions", 0))
        for f in non_deleted
        if f["path"].rsplit("/", 1)[-1] not in LOCKFILES
    )
    return len(non_deleted), lines


@dataclass
class MergeDecision:
    merge: bool
    reasons: list[str] = field(default_factory=list)  # blockers when merge is False, basis when True
    approved: bool = False  # dark, or a qualifying human APPROVED review, whatever else blocks the merge


def _bumped_deps(pr: dict[str, Any]) -> list[str]:
    m = re.match(r"(?i)\s*(?:chore(?:\([^)]*\))?:\s*)?bump\s+(\S+)", pr.get("title", ""))
    return [m.group(1)] if m else []


def amigo_logins(factory_cfg: dict[str, Any]) -> set[str]:
    """Lowercased logins named in the profile's amigos section; empty when none."""
    section = factory_cfg.get("amigos")
    if not isinstance(section, dict):
        return set()
    return {str(x).lower() for role in ("product", "development", "testing") for x in section.get(role) or []}


def merge_policy(pr: dict[str, Any], factory_cfg: dict[str, Any], plan_files: list[str] | None,
                 is_dependabot: bool, trigger: str) -> MergeDecision:
    blockers: list[str] = []
    files = pr.get("files") or []
    paths = [f["path"] for f in files]
    limits = factory_cfg.get("limits") or {}
    max_lines = int(limits.get("max_diff_lines", 300))
    max_files = int(limits.get("max_diff_files", 8))

    if is_dependabot and trigger not in CRON_TRIGGERS:
        blockers.append("dependabot PRs are merged from the cron trigger only")
    if pr.get("isDraft"):
        blockers.append("PR is a draft")
    if pr.get("mergeable") == "CONFLICTING":
        blockers.append("PR has merge conflicts")

    checks = pr.get("checks") or []
    if not checks:
        blockers.append("no CI checks reported")
    elif not all(c.get("status", "").lower() == "completed" and (c.get("conclusion") or "").lower() in GREEN
                 for c in checks):
        bad = [c.get("name", "?") for c in checks
               if not (c.get("status", "").lower() == "completed" and (c.get("conclusion") or "").lower() in GREEN)]
        blockers.append(f"CI not green: {', '.join(bad)}")

    unresolved = [t for t in pr.get("reviewThreads") or [] if not t.get("isResolved")]
    if unresolved:
        blockers.append(f"{len(unresolved)} unresolved review thread(s)")

    head = pr.get("headRefName", "")
    factory_pr = head.startswith(("feat/", "fix/")) and not is_dependabot
    if factory_pr:
        if not re.search(r"(?i)\bcloses\s+#\d+", pr.get("body") or ""):
            blockers.append("PR body lacks 'Closes #N'")
        if plan_files is None:
            blockers.append("no plan file list available for factory PR")
        else:
            norm = {p.lstrip("./") for p in plan_files}
            extra = [p for p in paths if p not in norm]
            if extra:
                blockers.append(f"files outside plan: {', '.join(extra[:5])}")

    file_count, lines = diff_stats(files)
    if lines > max_lines:
        blockers.append(f"diff too large: {lines} lines > {max_lines} (lockfiles and deleted files excluded)")
    if file_count > max_files:
        blockers.append(f"too many files: {file_count} > {max_files} (deleted files excluded)")

    deps = _bumped_deps(pr) if is_dependabot else []
    # Dependency-only Dependabot bumps are dark only when the profile sets dark_dependency_bumps (see classify_autonomy).
    autonomy = classify_autonomy(files, factory_cfg, deps)
    amigos = amigo_logins(factory_cfg)
    human_approved = any(
        r.get("state") == "APPROVED" and not str(r.get("author", "")).endswith("[bot]")
        and r.get("author") != pr.get("author")
        and (not amigos or str(r.get("author", "")).lower() in amigos)
        for r in pr.get("reviews") or []
    )
    approved = autonomy == "dark" or human_approved
    if not approved:
        blockers.append("autonomy:lit requires an APPROVED review from a named amigo" if amigos
                        else "autonomy:lit requires a human APPROVED review")

    if blockers:
        return MergeDecision(False, blockers, approved)
    return MergeDecision(True, ["autonomy:dark" if autonomy == "dark" else "human approved"], approved)
