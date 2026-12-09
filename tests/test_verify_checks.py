"""Unit and CLI tests for factory.policy.checks.verify_checks."""

import json

from factory.policy import verify_checks
from factory.policy.__main__ import main as policy_main

CFG_WITH_CHECKS = {"toolchain": {"checks": [{"name": "test", "run": "npm test"}]}}


def test_checks_passed_false_always_fails():
    v = verify_checks({"checks_passed": False}, {"tool_calls": [{"name": "run_checks", "status": "ok", "target": "pass"}]}, CFG_WITH_CHECKS)
    assert not v.passed and "checks_passed=false" in v.reason


def test_no_checks_configured_allows_when_checks_passed():
    v = verify_checks({"checks_passed": True}, {"tool_calls": []}, {"toolchain": {"checks": []}})
    assert v.passed and v.reason == "no checks configured"


def test_missing_run_checks_call_fails_closed():
    v = verify_checks({"checks_passed": True}, None, CFG_WITH_CHECKS)
    assert not v.passed and "not called" in v.reason
    v2 = verify_checks({"checks_passed": True}, {"tool_calls": [{"name": "edit_file", "status": "ok"}]}, CFG_WITH_CHECKS)
    assert not v2.passed and "not called" in v2.reason


def test_failed_run_checks_fails():
    v = verify_checks(
        {"checks_passed": True},
        {"tool_calls": [{"name": "run_checks", "status": "ok", "target": "fail"}]},
        CFG_WITH_CHECKS,
    )
    assert not v.passed and "did not pass" in v.reason


def test_edit_after_passing_run_checks_fails():
    v = verify_checks(
        {"checks_passed": True},
        {"tool_calls": [
            {"name": "run_checks", "status": "ok", "target": "pass"},
            {"name": "edit_file", "status": "ok", "target": "src/a.ts"},
        ]},
        CFG_WITH_CHECKS,
    )
    assert not v.passed and "edited after" in v.reason


def test_blocked_or_error_edit_after_passing_run_checks_still_passes():
    v = verify_checks(
        {"checks_passed": True},
        {"tool_calls": [
            {"name": "run_checks", "status": "ok", "target": "pass"},
            {"name": "edit_file", "status": "blocked", "target": "factory.yml"},
            {"name": "edit_file", "status": "error", "target": "src/missing.ts"},
        ]},
        CFG_WITH_CHECKS,
    )
    assert v.passed and v.reason == "verified"


def test_fail_then_edit_then_pass_then_commit_passes():
    v = verify_checks(
        {"checks_passed": True},
        {"tool_calls": [
            {"name": "run_checks", "status": "ok", "target": "fail"},
            {"name": "edit_file", "status": "ok", "target": "src/a.ts"},
            {"name": "run_checks", "status": "ok", "target": "pass"},
            {"name": "git_commit", "status": "ok", "target": ""},
        ]},
        CFG_WITH_CHECKS,
    )
    assert v.passed and v.reason == "verified"


def test_verify_checks_cli(tmp_path, capsys):
    factory = tmp_path / "factory.json"
    proposal = tmp_path / "proposal.json"
    result = tmp_path / "result.json"
    factory.write_text(json.dumps(CFG_WITH_CHECKS))
    proposal.write_text(json.dumps({"checks_passed": True}))

    # Missing result file fails closed
    assert policy_main(["verify-checks", "--proposal", str(proposal), "--result", str(result), "--factory", str(factory)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["passed"] is False and "not called" in out["reason"]

    # Present passing result passes
    result.write_text(json.dumps({"tool_calls": [{"name": "run_checks", "status": "ok", "target": "pass"}]}))
    assert policy_main(["verify-checks", "--proposal", str(proposal), "--result", str(result), "--factory", str(factory)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out == {"passed": True, "reason": "verified"}
