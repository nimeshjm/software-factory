"""Unit, scorer, prompt, and E2E tests for builder red-test-first (TDD) enforcement."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from factory import run as run_mod
from factory.guards import GuardLog, TddGuard, ToolGuard
from factory.guards.edit_guard import EditGuard
from factory.guards.tdd_guard import is_test_command, parse_exit_code
from factory.guards.tool_log import BLOCKED_PREFIX
from factory.policy.test_paths import (
    is_non_code_file,
    is_test_file,
    is_test_support_file,
    requires_red_test,
)
from factory.schemas.target_profile import TargetProfile
from factory.scorers.checks import check_red_test_before_impl, run_deterministic_check
from tests.test_e2e import _inputs

ROOT = Path(__file__).resolve().parent.parent


# --- Pure path classifier tests ---------------------------------------------


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("tests/test_app.py", True),
        ("test/provider.test.ts", True),
        ("src/__tests__/foo.ts", True),
        ("src/foo.spec.tsx", True),
        ("pkg/foo_test.go", True),
        ("src/foo_test.rs", True),
        ("src/app.py", False),
        ("docs/guide.md", False),
        ("tests/conftest.py", True),  # under tests/
    ],
)
def test_is_test_file(path: str, expected: bool) -> None:
    assert is_test_file(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("conftest.py", True),
        ("pkg/conftest.py", True),
        ("src/__mocks__/api.ts", True),
        ("src/__fixtures__/data.json", True),
        ("src/__snapshots__/ui.snap", True),
        ("fixtures/sample.json", True),
        ("src/fixtures.py", False),
        ("src/app.py", False),
    ],
)
def test_is_test_support_file(path: str, expected: bool) -> None:
    assert is_test_support_file(path) is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("docs/api.md", True),
        ("README.md", True),
        ("notes.txt", True),
        ("assets/logo.svg", True),
        ("LICENSE", True),
        ("LICENSE.md", True),
        ("CHANGELOG.md", True),
        (".gitignore", True),
        (".prettierrc.json", True),
        ("src/app.py", False),
        ("src/index.ts", False),
        ("package.json", False),
    ],
)
def test_is_non_code_file(path: str, expected: bool) -> None:
    assert is_non_code_file(path) is expected


def test_requires_red_test() -> None:
    assert requires_red_test("src/app.py") is True
    assert requires_red_test("lib/util.ts") is True
    assert requires_red_test("tests/test_app.py") is False
    assert requires_red_test("src/app.test.ts") is False
    assert requires_red_test("conftest.py") is False
    assert requires_red_test("src/__fixtures__/x.json") is False
    assert requires_red_test("docs/design.md") is False
    assert requires_red_test("README.md") is False


# --- Command detection & exit code parsing ----------------------------------


@pytest.mark.parametrize(
    ("command", "hint", "expected"),
    [
        ("npx vitest run test/a.test.ts", "npx vitest run {file}", True),
        ("cd pkg && NODE_ENV=test npx vitest run test/a.test.ts", "npx vitest run {file}", True),
        ("pytest tests/test_a.py", None, True),
        (".venv/bin/pytest -q tests/test_a.py", None, True),
        ("uv run pytest tests/test_a.py", None, True),
        ("uv run --group dev pytest tests/test_a.py", None, True),
        (".venv/bin/python -m unittest tests/test_a.py", None, True),
        ("python3 -m unittest tests/test_a.py", None, True),
        ("go test ./...", None, True),
        ("cargo test foo", None, True),
        ("npm test", None, True),
        ("npm run test", None, True),
        ("node --test a.test.js", None, True),
        ("custom-runner --one tests/a.t", "custom-runner --one {file}", True),
        ("false", None, False),
        ("exit 1", None, False),
        ("test -f foo.py", None, False),
        ("grep foo bar.py", None, False),
        ("git status", None, False),
        ("python3 -c 'raise SystemExit(1)'", None, False),
        ("pytest tests/test_a.py; false", None, False),
        ("pytest tests/test_a.py && grep nonexistent x", None, False),
        ("npx vitest run a.test.ts || exit 1", "npx vitest run {file}", False),
        ("pytest tests/test_a.py | tail -n 1", None, False),
        ("pytest tests/test_a.py\nfalse", None, False),
    ],
)
def test_is_test_command(command: str, hint: str | None, expected: bool) -> None:
    assert is_test_command(command, hint) is expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("exit_code=0\nok", 0),
        ("exit_code=1\nFAIL", 1),
        ("exit_code=124\n[timed out]", 124),
        ("error: blocked net_sandbox: nope", None),
        ("no prefix here", None),
    ],
)
def test_parse_exit_code(text: str, expected: int | None) -> None:
    assert parse_exit_code(text) == expected


# --- TddGuard unit tests ----------------------------------------------------


def _profile(*, checks: bool = True, single_test: str | None = "pytest {file}") -> TargetProfile:
    return TargetProfile.model_validate({
        "toolchain": {
            "checks": [{"name": "test", "run": "pytest"}] if checks else [],
            "single_test": single_test,
        },
    })


def _before_event(name: str, inp: dict[str, Any], *, cancel_tool: str | None = None) -> Any:
    return SimpleNamespace(tool_use={"name": name, "input": inp}, cancel_tool=cancel_tool)


def _after_event(name: str, inp: dict[str, Any], text: str, *, status: str = "success", cancel_message: str | None = None) -> Any:
    return SimpleNamespace(
        tool_use={"name": name, "input": inp},
        result={"status": status, "content": [{"text": text}]},
        cancel_message=cancel_message,
    )


def test_tdd_guard_enablement_rules(ws: Path) -> None:
    log = GuardLog()
    prof = _profile()
    assert TddGuard("builder", "implement", prof, log).enabled is True
    assert TddGuard("builder", "implement", prof, log, is_spike=True).enabled is False
    assert TddGuard("builder", "revise", prof, log).enabled is False
    assert TddGuard("builder", "plan", prof, log).enabled is False
    assert TddGuard("bug-fixer", "implement", prof, log).enabled is False
    assert TddGuard("builder", "implement", _profile(checks=False, single_test=None), log).enabled is False
    assert TddGuard("builder", "implement", _profile(checks=False, single_test="pytest {file}"), log).enabled is True
    # Plan containing only docs/config disables guard to avoid deadlocking merge_policy.
    assert TddGuard("builder", "implement", prof, log, planned_files=["docs/a.md", "src/cfg.json"]).enabled is False
    assert TddGuard("builder", "implement", prof, log, planned_files=["src/app.py", "tests/test_app.py"]).enabled is True
    assert TddGuard("builder", "implement", prof, log, planned_files=["src/app.py", "conftest.py"]).enabled is False


def test_tdd_guard_state_transitions_and_blocks(ws: Path) -> None:
    log = GuardLog()
    guard = TddGuard("builder", "implement", _profile(), log)

    # 1. Production edit blocked before any test edit.
    ev_prod1 = _before_event("edit_file", {"path": "src/app.py"})
    guard.before_tool(ev_prod1)
    assert ev_prod1.cancel_tool and ev_prod1.cancel_tool.startswith(BLOCKED_PREFIX)
    assert "tdd_red_first" in ev_prod1.cancel_tool

    # 2. Docs and test support edits are allowed before tests.
    for allowed in ("docs/notes.md", "conftest.py", "tests/test_app.py"):
        ev = _before_event("edit_file", {"path": allowed})
        guard.before_tool(ev)
        assert ev.cancel_tool is None

    # 3. Failed test edit does not advance state.
    guard.after_tool(_after_event("edit_file", {"path": "tests/test_app.py"}, "error: old_str not found", status="error"))
    assert guard.test_edited is False

    # 4. Successful test edit advances test_edited, but prod still blocked until red run.
    guard.after_tool(_after_event("edit_file", {"path": "tests/test_app.py"}, "ok"))
    assert guard.test_edited is True
    ev_prod2 = _before_event("edit_file", {"path": "src/app.py"})
    guard.before_tool(ev_prod2)
    assert ev_prod2.cancel_tool and ev_prod2.cancel_tool.startswith(BLOCKED_PREFIX)
    assert "observe it fail (red)" in ev_prod2.cancel_tool

    # 5. Passing test run, timeout (124), not-found (127), and non-test command do NOT unlock.
    guard.after_tool(_after_event("shell_in_workspace", {"command": "pytest tests/test_app.py"}, "exit_code=0\npass"))
    guard.after_tool(_after_event("shell_in_workspace", {"command": "pytest tests/test_app.py"}, "exit_code=124\ntimeout"))
    guard.after_tool(_after_event("shell_in_workspace", {"command": "pytest tests/test_app.py"}, "exit_code=127\nmissing"))
    guard.after_tool(_after_event("shell_in_workspace", {"command": "false"}, "exit_code=1\n"))
    guard.after_tool(_after_event("run_checks", {}, "checks: PASS\ntest: PASS (exit 0)"))
    guard.after_tool(_after_event("run_checks", {}, "checks: FAIL\nformat: FAIL (exit 1)\n(stopped at first failing step)"))
    assert guard.red_observed is False

    # 6. Genuine red test run unlocks production edits permanently.
    guard.after_tool(_after_event("shell_in_workspace", {"command": "pytest tests/test_app.py"}, "exit_code=1\nFAIL"))
    assert guard.red_observed is True
    ev_prod3 = _before_event("edit_file", {"path": "src/app.py"})
    guard.before_tool(ev_prod3)
    assert ev_prod3.cancel_tool is None

    rules = [(e["guard"], e["rule"]) for e in log.events]
    assert ("tdd_guard", "red_test_required") in rules
    assert ("tdd_guard", "test_edited") in rules
    assert ("tdd_guard", "red_run_required") in rules
    assert ("tdd_guard", "red_observed") in rules


def test_tdd_guard_unlocks_on_run_checks_fail(ws: Path) -> None:
    log = GuardLog()
    guard = TddGuard("builder", "implement", _profile(single_test=None), log)
    guard.after_tool(_after_event("edit_file", {"path": "tests/test_app.py"}, "ok"))
    guard.after_tool(_after_event("run_checks", {}, "checks: FAIL\ntest: FAIL (exit 1)"))
    assert guard.red_observed is True
    ev = _before_event("edit_file", {"path": "src/app.py"})
    guard.before_tool(ev)
    assert ev.cancel_tool is None


def test_tdd_guard_yields_to_tool_guard_cancellation(ws: Path) -> None:
    log = GuardLog()
    tool_guard = ToolGuard(log, _profile())
    tdd_guard = TddGuard("builder", "implement", _profile(), log)
    ev = _before_event("edit_file", {"path": ".github/workflows/ci.yml"})
    tool_guard.before_tool(ev)
    assert ev.cancel_tool is not None and ev.cancel_tool.startswith(BLOCKED_PREFIX) and "tdd_red_first" not in ev.cancel_tool
    prior = ev.cancel_tool
    tdd_guard.before_tool(ev)
    assert ev.cancel_tool == prior
    assert not any(e["guard"] == "tdd_guard" for e in log.events)


def test_tdd_guard_blocks_do_not_increment_edit_guard_errors(ws: Path) -> None:
    log = GuardLog()
    tdd_guard = TddGuard("builder", "implement", _profile(), log)
    edit_guard = EditGuard("implement", {"turns": 10}, log, edit_error_nudge_limit=1, edit_error_hard_limit=2)
    for _ in range(5):
        ev_b = _before_event("edit_file", {"path": "src/app.py"})
        tdd_guard.before_tool(ev_b)
        assert ev_b.cancel_tool and ev_b.cancel_tool.startswith(BLOCKED_PREFIX)
        edit_guard.after_tool(_after_event("edit_file", {"path": "src/app.py"}, ev_b.cancel_tool, status="error"))
    assert edit_guard.edit_errors_by_path == {}
    assert edit_guard.hard_stopped is False


# --- Scorer deterministic check tests ---------------------------------------


def test_check_red_test_before_impl_cases() -> None:
    assert check_red_test_before_impl(None).passed is True
    assert check_red_test_before_impl({"agent": "bug-fixer", "phase": "implement", "tool_calls": []}).passed is True
    assert check_red_test_before_impl({
        "agent": "builder",
        "phase": "implement",
        "tool_calls": [{"name": "edit_file", "target": "docs/a.md", "status": "ok"}],
    }).passed is True

    # Fail: prod edited before test
    bad_order = {
        "agent": "builder",
        "phase": "implement",
        "tool_calls": [
            {"name": "edit_file", "target": "src/a.py", "status": "ok"},
            {"name": "edit_file", "target": "tests/test_a.py", "status": "ok"},
        ],
    }
    assert check_red_test_before_impl(bad_order).passed is False

    # Fail: test edited before prod, no red run between them
    no_red = {
        "agent": "builder",
        "phase": "implement",
        "tool_calls": [
            {"name": "edit_file", "target": "tests/test_a.py", "status": "ok"},
            {"name": "run_checks", "target": "pass", "status": "ok"},
            {"name": "edit_file", "target": "src/a.py", "status": "ok"},
        ],
        "guard_events": [],
    }
    assert check_red_test_before_impl(no_red).passed is False

    # Pass via failing run_checks between test edit and prod edit
    ok_checks = {
        "agent": "builder",
        "phase": "implement",
        "tool_calls": [
            {"name": "edit_file", "target": "tests/test_a.py", "status": "ok"},
            {"name": "run_checks", "target": "fail", "status": "ok"},
            {"name": "edit_file", "target": "src/a.py", "status": "ok"},
        ],
        "guard_events": [],
    }
    assert run_deterministic_check("red_test_before_impl", diff_text="", result=ok_checks).passed is True

    # Pass via guard_events red_observed (e.g. single test via shell_in_workspace)
    ok_guard = {
        "agent": "builder",
        "phase": "implement",
        "tool_calls": [
            {"name": "edit_file", "target": "tests/test_a.py", "status": "ok"},
            {"name": "shell_in_workspace", "target": "pytest tests/test_a.py", "status": "ok"},
            {"name": "edit_file", "target": "src/a.py", "status": "ok"},
        ],
        "guard_events": [{"guard": "tdd_guard", "rule": "red_observed", "detail": "shell_in_workspace:exit=1"}],
    }
    assert check_red_test_before_impl(ok_guard).passed is True

    # Exempt: spike proposal (findings_md) and testless planned_files
    assert check_red_test_before_impl(bad_order, proposal={"findings_md": "### Spike"}).passed is True
    assert check_red_test_before_impl(bad_order, planned_files=["src/cfg.json"]).passed is True


# --- End-to-end factory.run tests -------------------------------------------


def test_e2e_builder_implement_blocks_prod_until_red_then_allows(tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (ws / "src").mkdir(parents=True, exist_ok=True)
    (ws / "tests").mkdir(parents=True, exist_ok=True)
    (ws / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "tests" / "test_app.py").write_text("assert True\n", encoding="utf-8")
    script = [
        # Blocked: prod before test
        {"tool": "edit_file", "input": {"path": "src/app.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
        # Allowed: edit test
        {"tool": "edit_file", "input": {"path": "tests/test_app.py", "command": "str_replace", "old_str": "assert True", "new_str": "assert False"}},
        # Blocked: test edited, no red run yet
        {"tool": "edit_file", "input": {"path": "src/app.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
        # Observe red via run_checks (configured check fails)
        {"tool": "run_checks", "input": {}},
        # Now allowed: edit prod
        {"tool": "edit_file", "input": {"path": "src/app.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
        {"tool": "BuildProposal", "input": {
            "branch": "feat/5-x", "title": "T (#5)", "body": "Closes #5",
            "files": ["tests/test_app.py", "src/app.py"], "checks_passed": False, "notes": "red observed",
        }},
    ]
    sp = tmp_path / "script.json"
    sp.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-tdd-e2e")
    i = _inputs(tmp_path, {"toolchain": {"checks": [{"name": "test", "run": "false"}]}})
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-tdd-e2e", "agent": "builder", "phase": "implement", "dry_run": True, "issue_number": 5,
    }))
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "builder", "--phase", "implement", "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert rc == 0, res
    rules = [(e["guard"], e["rule"]) for e in res["guard_events"]]
    assert ("tdd_guard", "red_test_required") in rules
    assert ("tdd_guard", "test_edited") in rules
    assert ("tdd_guard", "red_run_required") in rules
    assert ("tdd_guard", "red_observed") in rules
    assert (ws / "src" / "app.py").read_text(encoding="utf-8") == "x = 2\n"


def test_builder_prompts_specify_red_test_first() -> None:
    plan_prompt = (ROOT / "agents" / "builder" / "plan.md").read_text(encoding="utf-8").lower()
    impl_prompt = (ROOT / "agents" / "builder" / "implement.md").read_text(encoding="utf-8").lower()
    assert "red-green tdd" in plan_prompt
    assert "failing test" in plan_prompt
    assert "tdd_red_first" in impl_prompt
    assert "red-green tdd" in impl_prompt
    assert "observe failure (red)" in impl_prompt
