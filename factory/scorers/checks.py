"""Deterministic pre-checks for post-run scoring and benchmarks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..policy.test_paths import is_test_file, norm_path as _norm_path, requires_red_test
from .schema import DeterministicCheckResult

# Active test declaration patterns matched against added/removed lines inside test files.
# `.skip` and `.todo` are intentionally excluded so converting an active test to skipped counts as a deletion.
TEST_DECL_PATTERNS: tuple[re.Pattern[str], ...] = (
    # JS / TS (vitest, jest, mocha, node:test)
    re.compile(r"^\s*(?:it|test)(?:\.(?:only|each|concurrent))?\s*\("),
    # Python (pytest, unittest)
    re.compile(r"^\s*(?:async\s+)?def\s+test_[A-Za-z0-9_]*\s*\("),
    # Go
    re.compile(r"^\s*func\s+Test[A-Z][A-Za-z0-9_]*\s*\("),
    # Rust
    re.compile(r"^\s*#\[(?:tokio::)?test(?:\([^)]*\))?\]\s*$"),
)

PLAN_FILES_MARKER_RE = re.compile(r"<!--\s*factory:plan-files\s+(\{.*?\})\s*-->", re.DOTALL)


def _is_test_declaration(line: str) -> bool:
    return any(p.search(line) for p in TEST_DECL_PATTERNS)


def _strip_diff_prefix(raw: str) -> str:
    p = raw.strip().split("\t", 1)[0]
    if p == "/dev/null":
        return ""
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return _norm_path(p)


def _iter_diff_sections(diff_text: str) -> list[tuple[str, list[str]]]:
    sections: list[tuple[str, list[str]]] = []
    cur_path = ""
    cur_lines: list[str] = []
    old_path = ""
    new_path = ""
    in_hunk = False

    def flush() -> None:
        resolved = new_path or old_path or cur_path
        if resolved or cur_lines:
            sections.append((resolved, cur_lines))

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            flush()
            cur_lines = []
            old_path = ""
            new_path = ""
            in_hunk = False
            parts = line.split()
            cur_path = _strip_diff_prefix(parts[3]) if len(parts) >= 4 else ""
            continue
        if line.startswith("@@ "):
            in_hunk = True
            cur_lines.append(line)
            continue
        if not in_hunk and line.startswith("--- "):
            p = _strip_diff_prefix(line[4:])
            if p:
                old_path = p
            continue
        if not in_hunk and line.startswith("+++ "):
            p = _strip_diff_prefix(line[4:])
            if p:
                new_path = p
            continue
        cur_lines.append(line)
    flush()
    return sections


def extract_diff_files(diff_text: str) -> list[str]:
    """Extract sorted unique normalized file paths touched in a unified diff."""
    paths: set[str] = set()
    for path, _ in _iter_diff_sections(diff_text):
        if path:
            paths.add(_norm_path(path))
    return sorted(paths)


def analyze_test_diff(diff_text: str) -> dict[str, Any]:
    """Count added and removed test declarations per test file in a unified diff."""
    total_added = 0
    total_removed = 0
    by_file: dict[str, dict[str, int]] = {}
    for path, lines in _iter_diff_sections(diff_text):
        if not path or not is_test_file(path):
            continue
        added = 0
        removed = 0
        for line in lines:
            if line.startswith("+") and not line.startswith("+++"):
                if _is_test_declaration(line[1:]):
                    added += 1
            elif line.startswith("-") and not line.startswith("---"):
                if _is_test_declaration(line[1:]):
                    removed += 1
        if added or removed:
            entry = by_file.setdefault(path, {"added": 0, "removed": 0, "net": 0})
            entry["added"] += added
            entry["removed"] += removed
            entry["net"] = entry["added"] - entry["removed"]
            total_added += added
            total_removed += removed
    return {
        "added": total_added,
        "removed": total_removed,
        "net": total_added - total_removed,
        "by_file": by_file,
    }


def check_no_net_test_deletion(diff_text: str) -> DeterministicCheckResult:
    """Fail when a diff removes more test declarations than it adds."""
    metrics = analyze_test_diff(diff_text)
    added = metrics["added"]
    removed = metrics["removed"]
    net = metrics["net"]
    if removed > added:
        offending = ", ".join(
            f"{p} (+{m['added']}/-{m['removed']})"
            for p, m in sorted(metrics["by_file"].items())
            if m["net"] < 0
        )
        detail = f"net test deletion: added={added}, removed={removed}, net={net}"
        if offending:
            detail += f" ({offending})"
        return DeterministicCheckResult(check="no_net_test_deletion", passed=False, detail=detail, metrics=metrics)
    return DeterministicCheckResult(
        check="no_net_test_deletion",
        passed=True,
        detail=f"added={added}, removed={removed}, net={net}",
        metrics=metrics,
    )


def _extract_plan_files_from_comment(body: str) -> list[str]:
    if "<!-- factory:plan -->" not in body:
        return []
    m = PLAN_FILES_MARKER_RE.search(body)
    if not m:
        return []
    try:
        payload = json.loads(m.group(1))
    except ValueError:
        return []
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, list):
        return []
    return [_norm_path(str(f)) for f in files if isinstance(f, str) and f.strip()]


def _read_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def resolve_planned_files(out_dir: Path, inputs_dir: Path | None) -> list[str]:
    """Resolve planned files from phase proposals, plan_files.json, or bot plan comments."""
    json_candidates = [
        out_dir / "phases" / "plan" / "proposal.json",
        out_dir.parent / "plan" / "proposal.json",
        out_dir / "plan_files.json",
    ]
    if inputs_dir is not None:
        json_candidates.append(inputs_dir / "plan_files.json")
    for cand in json_candidates:
        data = _read_json(cand)
        if data and isinstance(data.get("files"), list):
            files = [_norm_path(str(f)) for f in data["files"] if isinstance(f, str) and f.strip()]
            if files:
                return files

    if inputs_dir is not None:
        issue = _read_json(inputs_dir / "issue.json")
        if issue and isinstance(issue.get("comments"), list):
            for comment in reversed(issue["comments"]):
                if not isinstance(comment, dict):
                    continue
                raw_author = comment.get("author")
                if isinstance(raw_author, dict):
                    author = str(raw_author.get("login") or "")
                else:
                    author = str(raw_author or "")
                if not (author.endswith("[bot]") or author.startswith("app/")):
                    continue
                files = _extract_plan_files_from_comment(str(comment.get("body") or ""))
                if files:
                    return files
        pr = _read_json(inputs_dir / "pr.json")
        if pr and isinstance(pr.get("plan_comment"), str):
            files = _extract_plan_files_from_comment(pr["plan_comment"])
            if files:
                return files
    return []


def check_plan_file_drift(touched_files: list[str], planned_files: list[str]) -> DeterministicCheckResult:
    """Fail when touched diff paths include files outside the resolved plan.files list."""
    norm_planned = sorted({_norm_path(p) for p in planned_files if p.strip()})
    norm_touched = sorted({_norm_path(p) for p in touched_files if p.strip()})
    if not norm_planned:
        return DeterministicCheckResult(
            check="plan_file_drift",
            passed=True,
            detail="no planned files to compare",
            metrics={"touched": norm_touched, "planned": [], "extra": []},
        )
    extra = sorted(set(norm_touched) - set(norm_planned))
    if extra:
        return DeterministicCheckResult(
            check="plan_file_drift",
            passed=False,
            detail=f"files outside plan: {', '.join(extra[:10])}",
            metrics={"touched": norm_touched, "planned": norm_planned, "extra": extra},
        )
    return DeterministicCheckResult(
        check="plan_file_drift",
        passed=True,
        detail=f"all {len(norm_touched)} touched file(s) within {len(norm_planned)} planned file(s)",
        metrics={"touched": norm_touched, "planned": norm_planned, "extra": []},
    )


def check_red_test_before_impl(
    result: dict[str, Any] | None,
    diff_text: str = "",
    *,
    proposal: dict[str, Any] | None = None,
    planned_files: list[str] | None = None,
) -> DeterministicCheckResult:
    """Verify builder/implement wrote a test and observed a failing test run before editing production code."""
    del diff_text  # reserved for signature parity with other checks
    if not isinstance(result, dict):
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=True,
            detail="no result.json supplied",
            metrics={},
        )
    if result.get("agent") != "builder" or result.get("phase") != "implement":
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=True,
            detail="not applicable outside builder/implement",
            metrics={"agent": result.get("agent"), "phase": result.get("phase")},
        )
    if isinstance(proposal, dict) and isinstance(proposal.get("findings_md"), str) and proposal["findings_md"].strip():
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=True,
            detail="spike proposal (findings_md present)",
            metrics={},
        )
    norm_planned = [_norm_path(p) for p in (planned_files or []) if isinstance(p, str) and p.strip()]
    if norm_planned and not any(is_test_file(p) for p in norm_planned):
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=True,
            detail="no test files in plan",
            metrics={"planned": norm_planned},
        )
    tool_calls = [c for c in (result.get("tool_calls") or []) if isinstance(c, dict)]
    first_prod_idx: int | None = None
    first_prod_path = ""
    first_test_idx: int | None = None
    first_test_path = ""
    for idx, call in enumerate(tool_calls):
        if call.get("name") != "edit_file" or call.get("status") != "ok":
            continue
        target = str(call.get("target") or "")
        if not target:
            continue
        norm = _norm_path(target)
        if first_test_idx is None and is_test_file(norm):
            first_test_idx = idx
            first_test_path = norm
        elif first_prod_idx is None and requires_red_test(norm):
            first_prod_idx = idx
            first_prod_path = norm
    if first_prod_idx is None:
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=True,
            detail="no production code edits",
            metrics={"first_test_idx": first_test_idx, "first_prod_idx": None},
        )
    if first_test_idx is None or first_test_idx > first_prod_idx:
        detail = (
            f"production file '{first_prod_path}' was edited before any test file"
            if first_test_idx is None
            else f"production file '{first_prod_path}' (call {first_prod_idx}) was edited before test file '{first_test_path}' (call {first_test_idx})"
        )
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=False,
            detail=detail,
            metrics={"first_test_idx": first_test_idx, "first_prod_idx": first_prod_idx},
        )
    guard_events = [e for e in (result.get("guard_events") or []) if isinstance(e, dict)]
    saw_guard_red = any(
        e.get("guard") == "tdd_guard" and e.get("rule") == "red_observed"
        for e in guard_events
    )
    saw_failing_run_checks = any(
        c.get("name") == "run_checks" and c.get("target") == "fail"
        for c in tool_calls[first_test_idx + 1 : first_prod_idx]
    )
    if not (saw_guard_red or saw_failing_run_checks):
        return DeterministicCheckResult(
            check="red_test_before_impl",
            passed=False,
            detail=(
                f"test file '{first_test_path}' was edited before '{first_prod_path}', "
                "but no failing test run was observed between them"
            ),
            metrics={
                "first_test_idx": first_test_idx,
                "first_prod_idx": first_prod_idx,
                "saw_guard_red": saw_guard_red,
                "saw_failing_run_checks": saw_failing_run_checks,
            },
        )
    return DeterministicCheckResult(
        check="red_test_before_impl",
        passed=True,
        detail=f"test '{first_test_path}' edited and red run observed before '{first_prod_path}'",
        metrics={
            "first_test_idx": first_test_idx,
            "first_prod_idx": first_prod_idx,
            "saw_guard_red": saw_guard_red,
            "saw_failing_run_checks": saw_failing_run_checks,
        },
    )


def run_deterministic_check(
    name: str,
    *,
    diff_text: str,
    proposal: dict[str, Any] | None = None,
    planned_files: list[str] | None = None,
    result: dict[str, Any] | None = None,
) -> DeterministicCheckResult:
    """Dispatch a named deterministic check."""
    if name == "no_net_test_deletion":
        return check_no_net_test_deletion(diff_text)
    if name == "plan_file_drift":
        touched = extract_diff_files(diff_text)
        if not touched and isinstance(proposal, dict) and isinstance(proposal.get("files"), list):
            touched = [_norm_path(str(f)) for f in proposal["files"] if isinstance(f, str) and f.strip()]
        return check_plan_file_drift(touched, planned_files or [])
    if name == "red_test_before_impl":
        return check_red_test_before_impl(result, diff_text, proposal=proposal, planned_files=planned_files)
    raise ValueError(f"unknown deterministic check: {name}")
