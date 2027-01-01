"""Deterministic pass/fail unit tests for .agents/hooks/guard-owner-actions.sh and post-edit-check.sh."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUARD_HOOK = ROOT / ".agents" / "hooks" / "guard-owner-actions.sh"
POST_EDIT_HOOK = ROOT / ".agents" / "hooks" / "post-edit-check.sh"


def _run_hook(hook: Path, payload: str | dict, *, cwd: Path | None = None) -> dict:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    p = subprocess.run(
        [str(hook)],
        input=raw,
        capture_output=True,
        text=True,
        cwd=str(cwd or ROOT),
        env={**os.environ},
    )
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)


def _cmd_payload(cmd: str, *, bypass: bool = False, cwd: str | None = None) -> dict:
    return {
        "cwd": cwd if cwd is not None else str(ROOT),
        "toolCall": {
            "name": "run_command",
            "args": {"CommandLine": cmd, "BypassSandbox": bypass},
        },
    }


def _read_payload(path: str) -> dict:
    return {
        "cwd": str(ROOT),
        "toolCall": {"name": "read_file", "args": {"Path": path}},
    }


# --- guard-owner-actions.sh -------------------------------------------------


def test_guard_invalid_or_empty_payload_asks() -> None:
    assert _run_hook(GUARD_HOOK, "")["decision"] == "ask"
    assert _run_hook(GUARD_HOOK, "not-json")["decision"] == "ask"


@pytest.mark.parametrize("path", [".env", "/tmp/.env.local", "keys/server.pem", ".env.prod"])
def test_guard_denies_secret_file_reads(path: str) -> None:
    res = _run_hook(GUARD_HOOK, _read_payload(path))
    assert res["decision"] == "deny"


def test_guard_allows_regular_file_read() -> None:
    assert _run_hook(GUARD_HOOK, _read_payload("README.md"))["decision"] == "allow"


@pytest.mark.parametrize(
    "cmd",
    [
        "cat .env",
        "grep KEY .env.local",
        "source .env",
        "cat certs/prod.pem",
        "head -n 5 /app/.env",
    ],
)
def test_guard_denies_secret_commands(cmd: str) -> None:
    assert _run_hook(GUARD_HOOK, _cmd_payload(cmd))["decision"] == "deny"


@pytest.mark.parametrize(
    "cmd",
    [
        "gh secret set GEMINI_API_KEY",
        "scripts/apply-proposal.sh builder implement",
        "bash ./scripts/apply-proposal.sh",
        "npx wrangler deploy",
        "scripts/honeycomb-board.sh",
        "curl -X POST https://example.com/admin/pause",
        "curl -X POST https://example.com/admin/resume",
        "git push --force origin main",
        "git push -f origin main",
        "git push --force-with-lease origin feat",
        "gh pr merge 10 -R other/repo",
        "git status && git push origin main",
    ],
)
def test_guard_force_asks_owner_only_actions(cmd: str) -> None:
    assert _run_hook(GUARD_HOOK, _cmd_payload(cmd))["decision"] == "force_ask"


@pytest.mark.parametrize(
    "cmd",
    [
        "npx wrangler deploy --dry-run",
        "scripts/honeycomb-board.sh --dry-run",
        "git status",
        "git commit -m 'fix'",
        "git push origin main",
        "gh issue list",
        "gh pr view 10 -R nimeshjm/software-factory",
        "gh issue list -R other/target-repo",
        "gh pr view 5 --repo other/target-repo",
    ],
)
def test_guard_allows_safe_and_scoped_commands(cmd: str) -> None:
    assert _run_hook(GUARD_HOOK, _cmd_payload(cmd))["decision"] == "allow"


def test_guard_asks_on_bypass_sandbox_for_non_allowlisted_command() -> None:
    assert _run_hook(GUARD_HOOK, _cmd_payload("python3 -c 'print(1)'", bypass=True))["decision"] == "ask"
    assert _run_hook(GUARD_HOOK, _cmd_payload("git status", cwd="/tmp"))["decision"] == "allow"
    assert _run_hook(GUARD_HOOK, _cmd_payload("git commit -m x", cwd="/tmp"))["decision"] == "force_ask"


# --- post-edit-check.sh -----------------------------------------------------


def test_post_edit_invalid_error_and_unwatched_are_noop() -> None:
    assert _run_hook(POST_EDIT_HOOK, "") == {}
    assert _run_hook(POST_EDIT_HOOK, "bad-json") == {}
    assert _run_hook(POST_EDIT_HOOK, {"error": "failed", "toolCall": {"args": {"Path": str(ROOT / "README.md")}}}) == {}
    assert _run_hook(POST_EDIT_HOOK, {"toolCall": {"args": {"Path": str(ROOT / "README.md")}}}) == {}


def test_post_edit_validates_hooks_json_pass_and_fail(tmp_path: Path) -> None:
    ok_res = _run_hook(POST_EDIT_HOOK, {"toolCall": {"args": {"Path": str(ROOT / ".agents" / "hooks.json")}}})
    assert ok_res == {}

    # Copy post-edit-check.sh into a minimal fake repo to test the failure path without modifying real files.
    fake_repo = tmp_path / "repo"
    (fake_repo / ".agents" / "hooks").mkdir(parents=True)
    hook_copy = fake_repo / ".agents" / "hooks" / "post-edit-check.sh"
    hook_copy.write_text(POST_EDIT_HOOK.read_text(encoding="utf-8"), encoding="utf-8")
    hook_copy.chmod(0o755)
    bad_json = fake_repo / ".agents" / "hooks.json"
    bad_json.write_text("{broken json", encoding="utf-8")
    res = _run_hook(hook_copy, {"toolCall": {"args": {"Path": str(bad_json)}}}, cwd=fake_repo)
    assert "overwriteResult" in res
    assert ".agents/hooks.json" in res["overwriteResult"]
