"""File tools (read/list/search/edit), all confined to WORKSPACE."""

from __future__ import annotations

import os
import re
from pathlib import Path

from strands import tool

from .profile import get_profile
from .workspace import PathEscape, rel, resolve_in_workspace, workspace_root

MAX_READ_CHARS = 16_000
SEARCH_SUMMARY_THRESHOLD = 50
SEARCH_MAX_SCAN_MATCHES = 2_000
SEARCH_SUMMARY_MAX_FILES = 50
SKIP_DIRS = {".git", ".venv", "node_modules", "dist", "build", "__pycache__"}


def _skip_dirs() -> set[str]:
    return SKIP_DIRS | set(get_profile().toolchain.ignore_dirs)


def _err(msg: str) -> str:
    return f"error: {msg}"


@tool
def read_file(path: str, start_line: int = 1, max_lines: int = 800) -> str:
    """Read a text file from the workspace with line numbers.

    Args:
        path: File path relative to the workspace root.
        start_line: 1-based first line to return.
        max_lines: Maximum number of lines to return.
    """
    try:
        p = resolve_in_workspace(path)
    except PathEscape as e:
        return _err(str(e))
    if not p.is_file():
        return _err(f"not a file: {path}")
    try:
        text = p.read_text(encoding="utf-8", errors="replace")
    except OSError as e:
        return _err(str(e))
    lines = text.splitlines()
    start = max(1, int(start_line))
    limit = max(1, int(max_lines))
    chunk = lines[start - 1 : start - 1 + limit]
    kept: list[str] = []
    chars = 0
    for offset, line in enumerate(chunk):
        line_no = start + offset
        entry = f"{line_no}\t{line}"
        sep = 1 if kept else 0
        more = line_no < len(lines)
        reserve = len(f"\n[{len(lines)} lines total; continue with start_line={line_no + 1}]") if more else 0
        if chars + sep + len(entry) + reserve <= MAX_READ_CHARS:
            kept.append(entry)
            chars += sep + len(entry)
        else:
            if not kept:
                trunc = "\n[truncated]"
                budget = max(0, MAX_READ_CHARS - len(trunc) - reserve)
                kept.append(entry[:budget] + trunc)
            break
    out = "\n".join(kept)
    if kept and start - 1 + len(kept) < len(lines):
        out += f"\n[{len(lines)} lines total; continue with start_line={start + len(kept)}]"
    return out


@tool
def list_files(path: str = ".", max_entries: int = 200) -> str:
    """List files under a workspace directory (recursive, skipping VCS, dependency and build directories).

    Args:
        path: Directory relative to the workspace root.
        max_entries: Maximum number of entries to return.
    """
    try:
        root = resolve_in_workspace(path)
    except PathEscape as e:
        return _err(str(e))
    if not root.is_dir():
        return _err(f"not a directory: {path}")
    ws = workspace_root()
    entries: list[str] = []
    limit = max(1, int(max_entries))
    skip = _skip_dirs()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            entries.append(rel(Path(dirpath) / name, ws))
            if len(entries) >= limit:
                return "\n".join(entries) + f"\n[truncated at {limit} entries]"
    return "\n".join(entries) if entries else "(empty)"


@tool
def search_files(pattern: str, path_glob: str = "**/*") -> str:
    """Search file contents with a regular expression (ripgrep-like).

    Args:
        pattern: Python regular expression to search for.
        path_glob: Glob (relative to the workspace) restricting which files are searched, e.g. 'src/**/*.py'.
    """
    try:
        rx = re.compile(pattern)
    except re.error as e:
        return _err(f"bad regex: {e}")
    if ".." in Path(path_glob).parts or Path(path_glob).is_absolute():
        return _err("path_glob must be relative and without '..'")
    ws = workspace_root()
    glob_rx = _glob_to_regex(path_glob)
    hits: list[str] = []
    per_file: dict[str, int] = {}
    total = 0
    capped = False
    skip = _skip_dirs()
    for dirpath, dirnames, filenames in os.walk(ws):
        dirnames[:] = sorted(d for d in dirnames if d not in skip)
        for name in sorted(filenames):
            fp = Path(dirpath) / name
            r = rel(fp, ws)
            if not glob_rx.match(r):
                continue
            try:
                if fp.stat().st_size > 1_000_000 or fp.is_symlink():
                    continue
                text = fp.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            for n, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    if len(hits) < SEARCH_SUMMARY_THRESHOLD:
                        hits.append(f"{r}:{n}:{line[:200]}")
                    per_file[r] = per_file.get(r, 0) + 1
                    total += 1
                    if total >= SEARCH_MAX_SCAN_MATCHES:
                        capped = True
                        break
            if capped:
                break
        if capped:
            break
    if total == 0:
        return "no matches"
    if total <= SEARCH_SUMMARY_THRESHOLD:
        return "\n".join(hits)
    top = sorted(per_file.items(), key=lambda kv: (-kv[1], kv[0]))[:SEARCH_SUMMARY_MAX_FILES]
    plus = "+" if capped else ""
    shown = f" (showing top {SEARCH_SUMMARY_MAX_FILES})" if len(per_file) > SEARCH_SUMMARY_MAX_FILES else ""
    header = (
        f"[search_files summary: {total}{plus} matches across {len(per_file)} files{shown} "
        f"(threshold {SEARCH_SUMMARY_THRESHOLD}); narrow pattern or path_glob for matching lines]"
    )
    return "\n".join(
        [header, *(f"{path}: {count} {'match' if count == 1 else 'matches'}" for path, count in top)]
    )


def _glob_to_regex(glob: str) -> re.Pattern[str]:
    from factory.policy.globs import glob_to_regex

    return glob_to_regex(glob)


@tool
def edit_file(
    path: str,
    command: str,
    file_text: str = "",
    old_str: str = "",
    new_str: str = "",
    insert_line: int = 0,
    insert_text: str = "",
) -> str:
    """Create or edit a file in the workspace.

    Args:
        path: File path relative to the workspace root.
        command: One of 'create' (needs file_text), 'str_replace' (needs old_str and new_str; old_str must match exactly once), 'insert' (needs insert_line and insert_text; text goes after that line, 0 = top).
        file_text: Full file content for 'create'.
        old_str: Exact text to replace for 'str_replace'.
        new_str: Replacement text for 'str_replace'.
        insert_line: Line number after which to insert for 'insert'.
        insert_text: Text to insert for 'insert'.
    """
    try:
        p = resolve_in_workspace(path)
    except PathEscape as e:
        return _err(str(e))
    cmd = command.strip()
    if cmd == "create":
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(file_text, encoding="utf-8")
        return f"created {rel(p)} ({len(file_text)} chars)"
    if not p.is_file():
        return _err(f"not a file: {path}")
    text = p.read_text(encoding="utf-8")
    if cmd == "str_replace":
        count = text.count(old_str) if old_str else 0
        if count != 1:
            return _err(f"old_str must match exactly once, matched {count} times")
        p.write_text(text.replace(old_str, new_str, 1), encoding="utf-8")
        return f"edited {rel(p)}"
    if cmd == "insert":
        lines = text.splitlines(keepends=True)
        n = int(insert_line)
        if n < 0 or n > len(lines):
            return _err(f"insert_line out of range 0..{len(lines)}")
        ins = insert_text if insert_text.endswith("\n") else insert_text + "\n"
        if n > 0 and lines and not lines[n - 1].endswith("\n"):
            lines[n - 1] += "\n"
        lines.insert(n, ins)
        p.write_text("".join(lines), encoding="utf-8")
        return f"inserted into {rel(p)} after line {n}"
    return _err("command must be create, str_replace or insert")


__all__ = ["read_file", "list_files", "search_files", "edit_file"]
