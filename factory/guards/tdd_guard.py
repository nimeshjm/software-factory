"""TddGuard: enforce writing a failing (red) test before editing production code in builder/implement."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterable
from typing import Any

from strands.hooks import AfterToolCallEvent, BeforeToolCallEvent, HookProvider, HookRegistry

from factory.policy.test_paths import is_test_file, norm_path, requires_red_test
from factory.schemas.target_profile import TargetProfile
from factory.tools.workspace import PathEscape, rel, resolve_in_workspace, workspace_root

from .events import GuardLog
from .tool_log import BLOCKED_PREFIX

_LEADING_CD_RE = re.compile(r"^\s*cd\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s*&&\s*")
_LEADING_ENV_RE = re.compile(r"^\s*(?:[A-Za-z_][A-Za-z0-9_]*=(?:'[^']*'|\"[^\"]*\"|\S*)\s+)+")
_EXIT_CODE_RE = re.compile(r"^exit_code=(\d+)\b")
_RUNNER_WRAPPER_RE = re.compile(
    r"^(?:(?:uv\s+run(?:\s+--\S+(?:\s+(?!pytest\b|vitest\b|jest\b|python\b|node\b|go\b|cargo\b)\S+)?)*|npx|pnpm(?:\s+(?:exec|dlx))?|yarn|npm\s+exec|bunx)\s+)+",
    re.IGNORECASE,
)
_TEST_RUNNER_RE = re.compile(
    r"^(?:"
    r"(?:\S+/)?(?:pytest|vitest|jest|mocha|ava|tap|rspec|phpunit)\b"
    r"|(?:go|cargo|bun|deno|mix|zig|dotnet|mvn|(?:\./)?gradlew?)\s+test\b"
    r"|(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b"
    r"|node\s+(?:--test\b)"
    r"|(?:\S+/)?python(?:3(?:\.\d+)?)?\s+-m\s+(?:pytest|unittest)\b"
    r")",
    re.IGNORECASE,
)


def _has_unquoted_shell_operator(command: str) -> bool:
    """Return True if command contains unquoted chaining/pipe/newline operators."""
    quote: str | None = None
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote is not None:
            if ch == "\\" and quote == '"' and i + 1 < n:
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in (";", "|", "\n"):
            return True
        if ch == "&" and i + 1 < n and command[i + 1] == "&":
            return True
        i += 1
    return False


def _strip_command_prefixes(command: str) -> str:
    """Strip simple leading `cd <dir> &&` and `KEY=VAL` env prefixes."""
    s = command.strip()
    while True:
        nxt = _LEADING_CD_RE.sub("", s, count=1)
        nxt = _LEADING_ENV_RE.sub("", nxt, count=1).strip()
        if nxt == s:
            return s
        s = nxt


def _hint_prefix(single_test_hint: str | None) -> str | None:
    if not single_test_hint:
        return None
    before_placeholder = single_test_hint.split("{", 1)[0].strip()
    return before_placeholder or None


def is_test_command(command: str, single_test_hint: str | None = None) -> bool:
    """Return True when command invokes a single unchained configured single_test hint or test runner."""
    cleaned = _strip_command_prefixes(command)
    if not cleaned or _has_unquoted_shell_operator(cleaned):
        return False
    hint = _hint_prefix(single_test_hint)
    if hint:
        try:
            hint_tokens = shlex.split(hint)
            cmd_tokens = shlex.split(cleaned)
        except ValueError:
            hint_tokens = hint.split()
            cmd_tokens = cleaned.split()
        if hint_tokens and len(cmd_tokens) >= len(hint_tokens) and cmd_tokens[: len(hint_tokens)] == hint_tokens:
            return True
    if _TEST_RUNNER_RE.search(cleaned):
        return True
    unwrapped = _RUNNER_WRAPPER_RE.sub("", cleaned, count=1).strip()
    if unwrapped != cleaned and _TEST_RUNNER_RE.search(unwrapped):
        return True
    return False


def parse_exit_code(text: str) -> int | None:
    """Parse `exit_code=N` from the first line of shell_in_workspace output."""
    m = _EXIT_CODE_RE.match(text)
    if not m:
        return None
    return int(m.group(1))


def _result_text(result: Any) -> str:
    if not isinstance(result, dict):
        return ""
    return "".join(
        b["text"]
        for b in (result.get("content") or [])
        if isinstance(b, dict) and isinstance(b.get("text"), str)
    )


def _edit_rel_path(tool_use: Any) -> str:
    inp = tool_use.get("input") if isinstance(tool_use, dict) else None
    raw = str((inp.get("path") if isinstance(inp, dict) else "") or "").strip()
    if not raw:
        return ""
    try:
        ws = workspace_root()
        return norm_path(rel(resolve_in_workspace(raw, ws), ws))
    except (PathEscape, OSError, ValueError, RuntimeError):
        return norm_path(raw)


class TddGuard(HookProvider):
    """Require builder/implement to edit a test file and observe a failing test run before editing production code."""

    def __init__(
        self,
        agent: str,
        phase: str,
        profile: TargetProfile,
        log: GuardLog,
        *,
        is_spike: bool = False,
        planned_files: Iterable[str] | None = None,
    ) -> None:
        self.log = log
        self.single_test_hint = (profile.toolchain.single_test or "").strip() or None
        has_test_toolchain = bool(profile.toolchain.checks or self.single_test_hint)
        planned = [norm_path(p) for p in (planned_files or []) if isinstance(p, str) and p.strip()]
        plan_has_tests = not planned or any(is_test_file(p) for p in planned)
        self.enabled = (
            agent == "builder"
            and phase == "implement"
            and not is_spike
            and has_test_toolchain
            and plan_has_tests
        )
        self.test_edited = False
        self.red_observed = False

    def register_hooks(self, registry: HookRegistry, **kwargs: Any) -> None:
        registry.add_callback(BeforeToolCallEvent, self.before_tool)
        registry.add_callback(AfterToolCallEvent, self.after_tool)

    def before_tool(self, event: BeforeToolCallEvent) -> None:
        if not self.enabled or self.red_observed:
            return
        if getattr(event, "cancel_tool", None):
            return
        if event.tool_use.get("name") != "edit_file":
            return
        rel_path = _edit_rel_path(event.tool_use)
        if not rel_path or not requires_red_test(rel_path):
            return
        if not self.test_edited:
            event.cancel_tool = (
                f"{BLOCKED_PREFIX} tdd_red_first: write a failing test before editing production file "
                f"'{rel_path}'. Edit a test file first, run it to observe it fail (red), then implement."
            )
            self.log.record("tdd_guard", "red_test_required", f"edit_file: {rel_path}")
        else:
            event.cancel_tool = (
                f"{BLOCKED_PREFIX} tdd_red_first: run the new/updated test and observe it fail (red) "
                f"before editing production file '{rel_path}' (use the single-test command via "
                "shell_in_workspace or run_checks)."
            )
            self.log.record("tdd_guard", "red_run_required", f"edit_file: {rel_path}")

    def after_tool(self, event: AfterToolCallEvent) -> None:
        if not self.enabled or self.red_observed:
            return
        try:
            name = event.tool_use.get("name", "")
            text = _result_text(event.result)
            cancel_msg = str(getattr(event, "cancel_message", None) or "")
            if text.startswith(BLOCKED_PREFIX) or cancel_msg.startswith(BLOCKED_PREFIX):
                return
            if name == "edit_file":
                if (
                    isinstance(event.result, dict)
                    and event.result.get("status") == "success"
                    and not text.startswith("error:")
                ):
                    rel_path = _edit_rel_path(event.tool_use)
                    if rel_path and is_test_file(rel_path) and not self.test_edited:
                        self.test_edited = True
                        self.log.record("tdd_guard", "test_edited", rel_path)
                return
            if not self.test_edited:
                return
            if name == "run_checks":
                if text.startswith("checks: FAIL") and not text.startswith("checks: FAIL\nformat: FAIL"):
                    self.red_observed = True
                    self.log.record("tdd_guard", "red_observed", "run_checks:fail")
                return
            if name == "shell_in_workspace":
                if text.startswith("error:"):
                    return
                inp = event.tool_use.get("input")
                command = str((inp.get("command") if isinstance(inp, dict) else "") or "")
                if not is_test_command(command, self.single_test_hint):
                    return
                code = parse_exit_code(text)
                if code is not None and 1 <= code <= 125 and code != 124:
                    self.red_observed = True
                    self.log.record("tdd_guard", "red_observed", f"shell_in_workspace:exit={code}")
        except Exception:  # noqa: BLE001 - a hook must never break a run
            return
