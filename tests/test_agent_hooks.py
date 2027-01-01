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
        "npx wrangler -c control-plane/wrangler.jsonc deploy",
        "npx wrangler --config control-plane/wrangler.jsonc versions upload",
        "npx wrangler -e prod deploy",
        "npx wrangler --cwd control-plane deploy",
        "npx wrangler --profile prod deploy",
        "npx wrangler --var FOO=bar deploy",
        "npx wrangler deploy --dry-run --no-dry-run",
        "npx wrangler deploy --dry-run --dry-run=false",
        "npx wrangler deploy --dry-run &",
        "npx wrangler@4 deploy",
        "npx -c \"wrangler deploy\"",
        "npx -c \"wrangler deploy --dry-run\"",
        "npx --call=\"wrangler deploy\"",
        "npx -c\"wrangler deploy\"",
        "npx -yc \"wrangler deploy\"",
        "npx -w control-plane wrangler deploy",
        "npx -C control-plane wrangler deploy",
        "npx -pc wrangler wrangler deploy",
        "npx --prefix control-plane wrangler deploy",
        "env -C control-plane npx wrangler deploy",
        "env -u FOO scripts/canary-rollout.sh",
        "env -S \"scripts/canary-rollout.sh\"",
        "env -S\"scripts/canary-rollout.sh\"",
        "env -S \"wrangler\" deploy",
        "env -iS \"npx wrangler deploy\"",
        "env --split-string=\"wrangler deploy\"",
        "npx wrangler versions upload",
        "npx --no-install wrangler versions upload",
        "npx wrangler versions upload --message 'not --dry-run'",
        "npx wrangler versions upload --message --dry-run",
        "npx wrangler versions upload -- --dry-run",
        "npx wrangler versions upload \"--dry-run\"",
        "npx wrangler versions deploy 11111111-1111-4111-8111-111111111111@10%",
        "npx --no-install wrangler versions deploy 11111111-1111-4111-8111-111111111111@10%",
        "npx wrangler versions deploy 11111111-1111-4111-8111-111111111111@100% && echo --dry-run",
        "scripts/canary-rollout.sh",
        "scripts/canary-rollout.sh>/dev/null",
        ">/dev/null scripts/canary-rollout.sh",
        "2>&1 npx wrangler deploy",
        "`scripts/canary-rollout.sh`",
        "echo `npx wrangler deploy`",
        "echo \"$(scripts/canary-rollout.sh)\"",
        "echo \"`npx wrangler deploy`\"",
        "CANARY_DRY_RUN=true scripts/canary-rollout.sh",
        "bash -x scripts/canary-rollout.sh",
        "bash -c -- \"wrangler deploy\"",
        "bash -c -x \"wrangler deploy\"",
        "bash -oc pipefail \"wrangler deploy\"",
        "bash +o pipefail -c \"wrangler deploy\"",
        "bash -eo pipefail -c \"wrangler deploy\"",
        "bash --rcfile /dev/null -c \"wrangler deploy\"",
        "bash -c \"scripts/canary-rollout.sh --dry-run\"",
        "bash -c \"bash -c 'bash -c \\\"bash -c \\\\\\\"bash -c wrangler deploy\\\\\\\"\\\"'\"",
        "sh -c \"scripts/canary-rollout.sh\"",
        "bash -c \"scripts/canary-rollout.sh --foo\"",
        "echo \\\" && scripts/canary-rollout.sh",
        "/abs/path/scripts/canary-rollout.sh",
        "git -c core.pager=scripts/canary-rollout.sh diff",
        "GIT_EXTERNAL_DIFF=scripts/canary-rollout.sh git diff",
        "GIT_PAGER=scripts/canary-rollout.sh git log",
        "PAGER=scripts/canary-rollout.sh git show",
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external GIT_CONFIG_VALUE_0=scripts/canary-rollout.sh git diff",
        "WRANGLER_BIN=/tmp/evil scripts/canary-rollout.sh --dry-run",
        "WRANGLER_BIN=scripts/apply-proposal.sh scripts/canary-rollout.sh --dry-run",
        "CONTROL_PLANE_DIR=/tmp/evil scripts/canary-rollout.sh --dry-run",
        "PATH=/tmp/evil npx wrangler deploy --dry-run",
        "BASH_ENV=/tmp/evil scripts/canary-rollout.sh --dry-run",
        "NODE_OPTIONS=--require=/tmp/evil.js npx wrangler deploy --dry-run",
        "FOO=scripts/canary-rollout.sh",
        "npx wrangler deploy -- --help",
        "npx wrangler versions upload -- --help",
        "npx wrangler deploy --env --help",
        "rg --pre=sh foo scripts/canary-rollout.sh",
        "rg --hostname-bin=scripts/canary-rollout.sh --hyperlink-format=file://{host}/{path} foo",
        "scripts/canary-rollout.sh --dry-run --extra",
        "scripts/honeycomb-board.sh --triggers",
        "scripts/honeycomb-board.sh --dry-run --extra",
        "npx wrangler versions deploy badspec --dry-run",
        "echo hi & scripts/canary-rollout.sh --dry-run",
        "scripts/canary-rollout.sh --dry-run &&& echo ok",
        "scripts/canary-rollout.sh && echo --dry-run",
        "scripts/honeycomb-board.sh",
        "scripts/honeycomb-board.sh && echo --dry-run",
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
        "cd control-plane && npm test && npx tsc --noEmit && XDG_CONFIG_HOME=/tmp npx wrangler deploy --dry-run",
        "npx wrangler -c control-plane/wrangler.jsonc deploy --dry-run",
        "npx wrangler --version",
        "npx wrangler versions upload --help",
        "npx wrangler versions upload --dry-run",
        "npx --no-install wrangler versions upload --dry-run",
        "npx wrangler versions deploy 11111111-1111-4111-8111-111111111111@10% --dry-run",
        "npx wrangler -c control-plane/wrangler.jsonc versions deploy 11111111-1111-4111-8111-111111111111@10% --dry-run",
        "scripts/canary-rollout.sh --dry-run",
        "scripts/canary-rollout.sh --help",
        "echo ok && scripts/canary-rollout.sh --dry-run",
        "XDG_CONFIG_HOME=/tmp scripts/canary-rollout.sh --dry-run",
        "scripts/honeycomb-board.sh --dry-run",
        "scripts/honeycomb-board.sh --dry-run --triggers",
        "shellcheck -x scripts/canary-rollout.sh",
        "git diff scripts/canary-rollout.sh",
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
