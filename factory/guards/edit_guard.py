"""EditGuard: tell an implement or revise run to start editing when it has spent its budget reading.

The PR 137 revise (2026-11-24) read and searched 22 times, made no edit, and reached the budget guard's
85% nudge with nothing to commit. This guard fires earlier and does not end the turn: it appends a short
instruction to the tool result the model is about to read, at most twice per run, and only while no
`edit_file` has succeeded yet.
"""

from __future__ import annotations

from typing import Any

from strands.hooks import AfterToolCallEvent, AfterToolsEvent, HookProvider, HookRegistry

from factory.tools.workspace import PathEscape, rel, resolve_in_workspace, workspace_root

from .events import GuardLog
from .tool_log import BLOCKED_PREFIX

READ_TOOLS = frozenset({"read_file", "search_files", "list_files"})
EDIT_PHASES = frozenset({"implement", "revise"})
GOAL = {"implement": "the plan's steps", "revise": "what the review asks for"}

NUDGE = ("[edit_guard] {why} and no file has been edited yet. Stop exploring: make the edits for {goal} now "
         "with edit_file, then run_checks. Read only what a specific edit needs, as a narrow search_files or a "
         "read_file line range. If the work does not fit the remaining budget, make the smallest change that "
         "fixes the failing check and list the rest in notes.")

EDIT_ERROR_NUDGE = (
    "[edit_guard] edit_file has failed {count} times on {path}. Stop retrying the same str_replace: "
    "read the exact line range once or use command='create' / 'insert' with exact file content."
)
EDIT_ERROR_HARD_SUFFIX = " Reaching {hard_limit} failures on one file will hard-stop this run."


class EditGuard(HookProvider):
    def __init__(
        self,
        phase: str,
        limits: dict[str, int],
        log: GuardLog,
        token_fraction: float = 0.35,
        read_limit: int = 12,
        *,
        is_spike: bool = False,
        hard_turn_fraction: float = 0.60,
        hard_read_multiplier: int = 3,
        edit_error_nudge_limit: int = 3,
        edit_error_hard_limit: int = 6,
    ) -> None:
        self.phase = phase
        self.log = log
        self.enabled = (phase in EDIT_PHASES) and not is_spike
        self.tokens_cap = int(token_fraction * limits["total_tokens"]) if limits.get("total_tokens") else None
        self.read_limit = read_limit
        self.hard_read_limit = hard_read_multiplier * read_limit
        self.hard_turn_limit = int(hard_turn_fraction * limits["turns"]) if limits.get("turns") else None
        self.edit_error_nudge_limit = edit_error_nudge_limit
        self.edit_error_hard_limit = edit_error_hard_limit
        self.reads = 0
        self.turns = 0
        self.edited = False
        self.nudges = 0  # at most two: at the first threshold, and again at twice the read limit
        self.edit_errors_by_path: dict[str, int] = {}
        self.edit_error_nudged_paths: set[str] = set()
        self.hard_stopped = False
        self.hard_stop_kind: str | None = None
        self.hard_stop_reason: str | None = None
        self._pending_edit_error_stop: tuple[str, str] | None = None

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(AfterToolCallEvent, self.after_tool)
        registry.add_callback(AfterToolsEvent, self.after_tools)

    def after_tool(self, event: AfterToolCallEvent) -> None:
        if not self.enabled:
            return
        try:
            name = event.tool_use.get("name", "")
            if name == "edit_file":
                text = _result_text(event.result) if isinstance(event.result, dict) else ""
                cancel_msg = str(getattr(event, "cancel_message", None) or "")
                if text.startswith(BLOCKED_PREFIX) or cancel_msg.startswith(BLOCKED_PREFIX):
                    return
                path = _edit_path(event.tool_use)
                if (
                    isinstance(event.result, dict)
                    and event.result.get("status") == "success"
                    and not text.startswith("error:")
                ):
                    self.edited = True
                    self.edit_errors_by_path.pop(path, None)
                    self.edit_error_nudged_paths.discard(path)
                    if self._pending_edit_error_stop is not None and self._pending_edit_error_stop[0] == path:
                        self._pending_edit_error_stop = None
                    return
                count = self.edit_errors_by_path.get(path, 0) + 1
                self.edit_errors_by_path[path] = count
                if self.edit_error_hard_limit > 0 and count >= self.edit_error_hard_limit:
                    self._pending_edit_error_stop = (path, f"{count} consecutive edit_file errors on {path}")
                    return
                if (
                    self.edit_error_nudge_limit > 0
                    and count >= self.edit_error_nudge_limit
                    and path not in self.edit_error_nudged_paths
                ):
                    self.edit_error_nudged_paths.add(path)
                    msg = EDIT_ERROR_NUDGE.format(count=count, path=path)
                    if self.edit_error_hard_limit > 0:
                        msg += EDIT_ERROR_HARD_SUFFIX.format(hard_limit=self.edit_error_hard_limit)
                    _append_text(event, msg)
                    self.log.record("edit_guard", "edit_error_nudge", f"{path}:{count}")
                return
            if self.edited or name not in READ_TOOLS:
                return
            self.reads += 1
            why = self._why(event)
            if why is None:
                return
            self.nudges += 1
            _append_text(event, NUDGE.format(why=why, goal=GOAL[self.phase]))
            self.log.record("edit_guard", "nudge", why)
        except Exception:  # noqa: BLE001 - a hook must never break the run
            return

    def after_tools(self, event: AfterToolsEvent) -> None:
        if not self.enabled or self.hard_stopped:
            return
        try:
            if self._pending_edit_error_stop is not None:
                _, why = self._pending_edit_error_stop
                self.hard_stopped = True
                self.hard_stop_kind = "edit_error_stall"
                self.hard_stop_reason = why
                self.log.record("edit_guard", "edit_error_hard_stop", why)
                event.end_turn = f"[edit_guard] Hard stop: {why}. Ending run."
                return
            if self.edited:
                return
            self.turns += 1
            if self.reads >= self.hard_read_limit:
                why = f"{self.reads} reads without edit"
            elif self.hard_turn_limit is not None and self.turns >= self.hard_turn_limit:
                why = f"{self.turns} turns without edit"
            else:
                return
            self.hard_stopped = True
            self.hard_stop_kind = "no_edits_stall"
            self.hard_stop_reason = why
            self.log.record("edit_guard", "hard_stop", why)
            event.end_turn = f"[edit_guard] Hard stop: {why}. Ending run without edits."
        except Exception:  # noqa: BLE001 - a hook must never break the run
            return

    def _why(self, event: Any) -> str | None:
        if self.nudges >= 2:
            return None
        if self.nudges == 1:
            return f"{self.reads} reads" if self.reads >= 2 * self.read_limit else None
        if self.reads >= self.read_limit:
            return f"{self.reads} reads"
        tokens = _tokens(event)
        if self.tokens_cap is not None and tokens >= self.tokens_cap:
            return f"{tokens} of the phase's tokens used"
        return None


def _edit_path(tool_use: Any) -> str:
    inp = tool_use.get("input") if isinstance(tool_use, dict) else None
    raw = str((inp.get("path") if isinstance(inp, dict) else "") or "").strip()
    if not raw:
        return "<unknown>"
    try:
        ws = workspace_root()
        return rel(resolve_in_workspace(raw, ws), ws)
    except (PathEscape, OSError, ValueError, RuntimeError):
        return raw


def _append_text(event: AfterToolCallEvent, text: str) -> None:
    result = event.result if isinstance(event.result, dict) else {}
    event.result = {**result, "content": [*(result.get("content") or []), {"text": text}]}


def _result_text(result: dict[str, Any]) -> str:
    return "".join(
        b["text"]
        for b in (result.get("content") or [])
        if isinstance(b, dict) and isinstance(b.get("text"), str)
    )


def _tokens(event: Any) -> int:
    agent = getattr(event, "agent", None)
    inv = getattr(getattr(agent, "event_loop_metrics", None), "latest_agent_invocation", None)
    usage = getattr(inv, "usage", None) or {}
    return int(usage.get("totalTokens", 0) or 0)
