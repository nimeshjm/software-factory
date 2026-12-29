"""ReadDedupeGuard: avoid re-sending unchanged file reads that are still untrimmed in context."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from strands import tool
from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from ..tools.workspace import PathEscape, rel, resolve_in_workspace, workspace_root
from .context_guard import TRIM_MARKER
from .events import GuardLog


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65_536), b""):
            h.update(chunk)
    return h.hexdigest()


def _result_text(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    return "".join(
        b["text"]
        for b in (result.get("content") or [])
        if isinstance(b, dict) and isinstance(b.get("text"), str)
    )


def _is_untrimmed_in_messages(messages: list[dict[str, Any]], tool_use_id: str) -> bool:
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            tr = block.get("toolResult")
            if not isinstance(tr, dict) or tr.get("toolUseId") != tool_use_id:
                continue
            if tr.get("status") != "success":
                return False
            text = _result_text(tr)
            return TRIM_MARKER not in text and "[Truncated" not in text
    return False


def _read_key(tool_input: dict[str, Any]) -> tuple[str, int, int, Path] | None:
    if not isinstance(tool_input, dict):
        return None
    path = tool_input.get("path")
    if not isinstance(path, str) or not path:
        return None
    try:
        raw_start = tool_input.get("start_line", 1)
        raw_max = tool_input.get("max_lines", 800)
        if isinstance(raw_start, bool) or isinstance(raw_max, bool):
            return None
        start_line = int(1 if raw_start is None else raw_start)
        max_lines = int(800 if raw_max is None else raw_max)
        ws = workspace_root()
        resolved = resolve_in_workspace(path, ws)
    except (PathEscape, RuntimeError, ValueError, TypeError, OSError):
        return None
    if not resolved.is_file():
        return None
    return rel(resolved, ws), start_line, max_lines, resolved


class ReadDedupeGuard(HookProvider):
    """Replace redundant unchanged `read_file` and `load_skill` calls with a short success stub."""

    def __init__(self, log: GuardLog) -> None:
        self.log = log
        self._seen: dict[tuple[str, int, int], tuple[str, str]] = {}
        self._seen_skills: dict[str, str] = {}

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def before_tool(self, event: BeforeToolCallEvent) -> None:
        try:
            if event.cancel_tool:
                return
            tool_name = event.tool_use.get("name")
            if tool_name == "load_skill":
                inp = event.tool_use.get("input") or {}
                skill_name = inp.get("name") if isinstance(inp, dict) else None
                if not isinstance(skill_name, str) or not skill_name or skill_name not in self._seen_skills:
                    return
                prev_id = self._seen_skills[skill_name]
                messages = getattr(event.agent, "messages", None) or []
                if _is_untrimmed_in_messages(messages, prev_id):
                    msg = (
                        f"[read_dedupe] skill {skill_name!r} is already in context above; "
                        "use the existing playbook instead of re-loading."
                    )

                    @tool(name="load_skill")
                    def _skill_dedupe_stub(name: str) -> str:
                        return msg

                    event.selected_tool = _skill_dedupe_stub
                    self.log.record("read_dedupe", "duplicate_read", f"skill:{skill_name}")
                    return
                self._seen_skills.pop(skill_name, None)
                return
            if tool_name != "read_file":
                return
            parsed = _read_key(event.tool_use.get("input") or {})
            if parsed is None:
                return
            rel_path, start_line, max_lines, resolved = parsed
            key = (rel_path, start_line, max_lines)
            if key not in self._seen:
                return
            sha = _file_sha256(resolved)
            prev_id, prev_sha = self._seen[key]
            messages = getattr(event.agent, "messages", None) or []
            if prev_sha == sha and _is_untrimmed_in_messages(messages, prev_id):
                msg = (
                    f"[read_dedupe] {rel_path} (start_line={start_line}, max_lines={max_lines}) "
                    "is already in context above and unchanged since the previous read; "
                    "use the existing content instead of re-reading."
                )

                @tool(name="read_file")
                def _dedupe_stub(path: str, start_line: int = 1, max_lines: int = 800) -> str:
                    return msg

                event.selected_tool = _dedupe_stub
                self.log.record("read_dedupe", "duplicate_read", f"{rel_path}:{start_line}:{max_lines}")
                return
            self._seen.pop(key, None)
        except Exception:  # noqa: BLE001 - a hook must never break the run
            return

    def after_tool(self, event: AfterToolCallEvent) -> None:
        try:
            name = event.tool_use.get("name", "")
            tool_input = event.tool_use.get("input") or {}
            if name == "edit_file":
                path = tool_input.get("path") if isinstance(tool_input, dict) else None
                if isinstance(path, str) and path:
                    try:
                        ws = workspace_root()
                        r = rel(resolve_in_workspace(path, ws), ws)
                    except (PathEscape, RuntimeError, ValueError, OSError):
                        return
                    for k in [k for k in self._seen if k[0] == r]:
                        self._seen.pop(k, None)
                return
            if name == "load_skill":
                if not isinstance(event.result, dict) or event.result.get("status") != "success":
                    return
                text = _result_text(event.result)
                if text.startswith("error:") or text.startswith("[read_dedupe]"):
                    return
                tool_use_id = event.tool_use.get("toolUseId") or ""
                if not tool_use_id:
                    return
                skill_name = tool_input.get("name") if isinstance(tool_input, dict) else None
                if isinstance(skill_name, str) and skill_name:
                    self._seen_skills[skill_name] = tool_use_id
                return
            if name == "read_file":
                if not isinstance(event.result, dict) or event.result.get("status") != "success":
                    return
                text = _result_text(event.result)
                if text.startswith("error:") or text.startswith("[read_dedupe]"):
                    return
                tool_use_id = event.tool_use.get("toolUseId") or ""
                if not tool_use_id:
                    return
                parsed = _read_key(tool_input)
                if parsed is None:
                    return
                rel_path, start_line, max_lines, resolved = parsed
                sha = _file_sha256(resolved)
                self._seen[(rel_path, start_line, max_lines)] = (tool_use_id, sha)
        except Exception:  # noqa: BLE001 - a hook must never break the run
            return
