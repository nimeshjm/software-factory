"""Integration and unit tests for run.py token guards, short-circuits, and tool filtering."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from factory import run as run_mod
from factory.config import WEB_TOOLS, load_config
from factory.schemas import IncidentProposal, SecurityProposal, VerifyProposal
from tests.test_e2e import _inputs


def _spy_no_model(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    built: list[int] = []
    monkeypatch.setattr(run_mod, "_build_model", lambda *a, **k: built.append(1))
    return built


def _spy_fake_model(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    built: list[tuple[str, str]] = []
    real_build = run_mod._build_model

    def spy(spec, fake, cfg=None, deadline_monotonic=None):
        built.append((spec.agent, spec.phase))
        return real_build(spec, True, cfg, deadline_monotonic=deadline_monotonic)

    monkeypatch.setattr(run_mod, "_build_model", spy)
    return built


def _run_cli(
    tmp_path: Path,
    agent: str,
    phase: str,
    inputs: Path,
) -> tuple[int, Path, dict[str, Any]]:
    out = tmp_path / "out"
    rc = run_mod.main(
        ["--agent", agent, "--phase", phase, "--inputs", str(inputs), "--out", str(out), "--dry-run", "--fake-model"]
    )
    return rc, out, json.loads((out / "result.json").read_text(encoding="utf-8"))


def _clean_security_inputs(tmp_path: Path) -> Path:
    i = _inputs(tmp_path)
    (i / "run.json").write_text(
        json.dumps({"run_id": "r1", "agent": "security-triage", "phase": "triage", "dry_run": True})
    )
    (i / "security.json").write_text(
        json.dumps(
            {
                "feeds": {
                    "code_scanning": {"available": True, "status": 200, "message": None},
                    "dependabot": {"available": True, "status": 200, "message": None},
                    "secret_scanning": {"available": True, "status": 200, "message": None},
                },
                "code_scanning": [],
                "dependabot": [],
                "secret_scanning": {"count": 0, "types": []},
                "tracked_issues": [],
            }
        )
    )
    return i


def _incident_inputs(tmp_path: Path, honeycomb: dict[str, Any]) -> Path:
    i = _inputs(tmp_path)
    (i / "run.json").write_text(
        json.dumps({"run_id": "r1", "agent": "incident-responder", "phase": "respond", "dry_run": True})
    )
    (i / "honeycomb.json").write_text(json.dumps(honeycomb))
    return i


def _verifier_inputs(tmp_path: Path, *, smoke_passed: bool = True) -> Path:
    i = _inputs(tmp_path)
    (i / "run.json").write_text(
        json.dumps({"run_id": "r1", "agent": "verifier", "phase": "verify", "dry_run": True})
    )
    (i / "deploy.json").write_text(json.dumps({"expected_sha": "abcdef1234", "matched": True, "elapsed_s": 5}))
    (i / "smoke.json").write_text(
        json.dumps(
            {
                "passed": smoke_passed,
                "tests": [{"name": "home", "status": "passed" if smoke_passed else "failed"}],
            }
        )
    )
    (i / "honeycomb.json").write_text(
        json.dumps({"enabled": True, "liveness": {"passed": True, "events": 4}, "errors": []})
    )
    return i


# --- Zero-work short-circuits ------------------------------------------------


def test_short_circuit_security_triage_zero_work(tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built = _spy_no_model(monkeypatch)
    rc, out, res = _run_cli(tmp_path, "security-triage", "triage", _clean_security_inputs(tmp_path))
    assert rc == 0 and res["success"] is True
    assert res["stop_reason"] == "no_work"
    assert res["model_calls"] == 0 and not built
    assert any(e["guard"] == "short_circuit" and e["rule"] == "security-triage" for e in res["guard_events"])
    proposal = SecurityProposal.model_validate_json((out / "proposal.json").read_text(encoding="utf-8"))
    assert proposal.findings == [] and proposal.resolved == []


@pytest.mark.parametrize(
    "honeycomb",
    [
        {"enabled": False},
        {"enabled": True, "errors": []},
    ],
)
def test_short_circuit_incident_responder_zero_work(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch, honeycomb: dict[str, Any]
) -> None:
    built = _spy_no_model(monkeypatch)
    rc, out, res = _run_cli(tmp_path, "incident-responder", "respond", _incident_inputs(tmp_path, honeycomb))
    assert rc == 0 and res["success"] is True
    assert res["stop_reason"] == "no_work"
    assert res["model_calls"] == 0 and not built
    assert any(e["guard"] == "short_circuit" and e["rule"] == "incident-responder" for e in res["guard_events"])
    proposal = IncidentProposal.model_validate_json((out / "proposal.json").read_text(encoding="utf-8"))
    assert proposal.incidents == []


def test_short_circuit_verifier_zero_work(tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built = _spy_no_model(monkeypatch)
    rc, out, res = _run_cli(tmp_path, "verifier", "verify", _verifier_inputs(tmp_path, smoke_passed=True))
    assert rc == 0 and res["success"] is True
    assert res["stop_reason"] == "no_work"
    assert res["model_calls"] == 0 and not built
    assert any(e["guard"] == "short_circuit" and e["rule"] == "verifier" for e in res["guard_events"])
    proposal = VerifyProposal.model_validate_json((out / "proposal.json").read_text(encoding="utf-8"))
    assert proposal.outcome == "pass"


def test_short_circuit_not_triggered_on_security_alert(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _spy_fake_model(monkeypatch)
    i = _clean_security_inputs(tmp_path)
    sec = json.loads((i / "security.json").read_text(encoding="utf-8"))
    sec["code_scanning"] = [{"number": 1, "signature": "code_scanning:js/x:a.ts"}]
    (i / "security.json").write_text(json.dumps(sec))
    rc, _, res = _run_cli(tmp_path, "security-triage", "triage", i)
    assert rc == 0 and res["stop_reason"] == "end_turn"
    assert built == [("security-triage", "triage")] and res["model_calls"] >= 1


def test_short_circuit_not_triggered_on_incident_errors(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _spy_fake_model(monkeypatch)
    i = _incident_inputs(tmp_path, {"enabled": True, "errors": [{"signature": "TypeError: boom"}]})
    rc, _, res = _run_cli(tmp_path, "incident-responder", "respond", i)
    assert rc == 0 and res["stop_reason"] == "end_turn"
    assert built == [("incident-responder", "respond")] and res["model_calls"] >= 1


def test_short_circuit_not_triggered_on_verifier_failure(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _spy_fake_model(monkeypatch)
    rc, _, res = _run_cli(tmp_path, "verifier", "verify", _verifier_inputs(tmp_path, smoke_passed=False))
    assert rc == 0 and res["stop_reason"] == "end_turn"
    assert built == [("verifier", "verify")] and res["model_calls"] >= 1


def test_short_circuit_runs_output_guard_scan(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = _spy_no_model(monkeypatch)
    monkeypatch.setattr(
        run_mod,
        "short_circuit_proposal",
        lambda agent, phase, inputs: SecurityProposal(findings=[], resolved=[], summary="leaked ghp_secret1234567890"),
    )
    rc, out, res = _run_cli(tmp_path, "security-triage", "triage", _clean_security_inputs(tmp_path))
    assert rc == 1 and res["success"] is False
    assert res["stop_reason"] == "exception"
    assert not built
    assert "output_guard blocked secret patterns" in res["error"]
    assert "github_pat" in res["error"]
    assert any(e["guard"] == "output_guard" and e["rule"] == "secret_in_output" for e in res["guard_events"])
    assert not (out / "proposal.json").exists()


# --- EditGuard hard stop end-to-end ------------------------------------------


def _edit_stall_setup(
    tmp_path: Path,
    ws: Path,
    monkeypatch: pytest.MonkeyPatch,
    labels: list[str],
    agent: str = "builder",
    phase: str = "implement",
) -> tuple[Path, Path]:
    (ws / "src.py").write_text("x = 1\n", encoding="utf-8")
    script = [{"tool": "read_file", "input": {"path": "src.py", "start_line": 1, "max_lines": 10}} for _ in range(3)]
    sp = tmp_path / "script.json"
    sp.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-stall")

    base_cfg = load_config()

    def small_read_cfg(path=None):
        cfg = copy.deepcopy(base_cfg)
        cfg.setdefault("context", {})["edit_read_limit"] = 1
        return cfg

    monkeypatch.setattr(run_mod, "load_config", small_read_cfg)

    i = _inputs(tmp_path)
    run_meta: dict[str, Any] = {
        "run_id": "r-stall",
        "agent": agent,
        "phase": phase,
        "dry_run": True,
        "issue_number": 5,
    }
    if phase == "revise":
        run_meta["pr_number"] = 9
    (i / "run.json").write_text(json.dumps(run_meta))
    (i / "issue.json").write_text(
        json.dumps({"number": 5, "title": "t", "body": "b", "labels": labels, "comments": [], "authorAssociation": "OWNER"})
    )
    return i, tmp_path / "out"


@pytest.mark.parametrize(
    ("agent", "phase", "labels"),
    [
        ("builder", "implement", []),
        ("bug-fixer", "implement", ["spike"]),
        ("builder", "revise", ["spike"]),
    ],
)
def test_edit_guard_hard_stop_end_to_end(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch, agent: str, phase: str, labels: list[str]
) -> None:
    i, out = _edit_stall_setup(tmp_path, ws, monkeypatch, labels=labels, agent=agent, phase=phase)
    rc = run_mod.main(
        ["--agent", agent, "--phase", phase, "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model"]
    )
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert rc == 1 and res["success"] is False
    assert res["stop_reason"] == "no_edits_stall"
    assert "edit_guard hard stop" in res["error"]
    assert any(e["guard"] == "edit_guard" and e["rule"] == "hard_stop" for e in res["guard_events"])
    assert not any(e["guard"] == "budget_guard" and e["rule"] == "finalize" for e in res["guard_events"])


def test_edit_guard_exempts_spike_labelled_builder(tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    i, out = _edit_stall_setup(tmp_path, ws, monkeypatch, labels=["spike"], agent="builder", phase="implement")
    rc = run_mod.main(
        ["--agent", "builder", "--phase", "implement", "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model"]
    )
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert rc == 0 and res["success"] is True
    assert res["stop_reason"] == "end_turn"
    assert not any(e["guard"] == "edit_guard" for e in res["guard_events"])


def test_edit_guard_edit_error_stall_end_to_end(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (ws / "tests" / "test_src.py").parent.mkdir(parents=True, exist_ok=True)
    (ws / "tests" / "test_src.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "tests" / "test_bad.py").write_text("y = 2\n", encoding="utf-8")
    # Succeed on one edit first (self.edited=True), then hit 6 edit_file errors interleaved with read_file.
    script: list[dict[str, Any]] = [
        {"tool": "edit_file", "input": {"path": "tests/test_src.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
    ]
    for _ in range(6):
        script.append({"tool": "read_file", "input": {"path": "tests/test_bad.py", "start_line": 1, "max_lines": 10}})
        script.append({"tool": "edit_file", "input": {"path": "tests/test_bad.py", "command": "str_replace", "old_str": "NOPE", "new_str": "z = 3"}})
    sp = tmp_path / "script.json"
    sp.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-edit-err-stall")

    i = _inputs(tmp_path)
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-edit-err-stall", "agent": "builder", "phase": "implement", "dry_run": True, "issue_number": 5,
    }))
    (i / "issue.json").write_text(json.dumps({
        "number": 5, "title": "t", "body": "b", "labels": [], "comments": [], "authorAssociation": "OWNER",
    }))
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "builder", "--phase", "implement", "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert rc == 1 and res["success"] is False
    assert res["stop_reason"] == "edit_error_stall"
    assert "edit_guard hard stop" in res["error"]
    assert "tests/test_bad.py" in res["error"]
    rules = [(e["guard"], e["rule"]) for e in res["guard_events"]]
    assert ("edit_guard", "edit_error_nudge") in rules
    assert ("edit_guard", "edit_error_hard_stop") in rules
    assert ("budget_guard", "finalize") not in rules


def test_finalize_blocked_edit_file_does_not_trigger_edit_error_stall(
    tmp_path: Path, ws: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import dataclasses

    (ws / "tests" / "test_src.py").parent.mkdir(parents=True, exist_ok=True)
    (ws / "tests" / "test_src.py").write_text("x = 1\n", encoding="utf-8")
    (ws / "tests" / "test_bad.py").write_text("y = 2\n", encoding="utf-8")
    # Succeed on tests/test_src.py first (avoiding no_edits_stall), then 5 real edit_file errors on tests/test_bad.py -> hits
    # limit_turns (6) -> finalize tries edit_file (blocked by finalize_only) -> must NOT escalate to
    # edit_error_stall; should emit proposal and finish cleanly.
    script = [
        {"tool": "edit_file", "input": {"path": "tests/test_src.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
        *[
            {"tool": "edit_file", "input": {"path": "tests/test_bad.py", "command": "str_replace", "old_str": "NOPE", "new_str": "z"}}
            for _ in range(6)
        ],
    ]
    sp = tmp_path / "script.json"
    sp.write_text(json.dumps(script), encoding="utf-8")
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-fin-no-stall")

    real = run_mod.resolve_run_spec

    def tight(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(
            spec,
            limits={"turns": 6},
            context={**spec.context, "budget_soft_fraction": 5.0},
        )

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight)
    i = _inputs(tmp_path)
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-fin-no-stall", "agent": "builder", "phase": "implement", "dry_run": True, "issue_number": 5,
    }))
    (i / "issue.json").write_text(json.dumps({
        "number": 5, "title": "t", "body": "b", "labels": [], "comments": [], "authorAssociation": "OWNER",
    }))
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "builder", "--phase", "implement", "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    assert res["stop_reason"] != "edit_error_stall"
    rules = [(e["guard"], e["rule"]) for e in res["guard_events"]]
    assert ("edit_guard", "edit_error_hard_stop") not in rules
    assert ("tool_guard", "finalize_only") in rules
    assert rc == 0 and res["success"] is True and res["stop_reason"] == "end_turn"


# --- tools_for_run unit tests ------------------------------------------------


def test_tools_for_run_web_tools_and_read_context() -> None:
    base = ["read_file", "edit_file", *WEB_TOOLS]

    assert run_mod.tools_for_run("builder", "research", base, set(), False) == base
    assert run_mod.tools_for_run("bug-fixer", "research", base, set(), False) == base

    assert run_mod.tools_for_run("builder", "implement", base, set(), False) == ["read_file", "edit_file"]
    assert run_mod.tools_for_run("builder", "implement", base, {"spike"}, False) == base
    assert run_mod.tools_for_run("bug-fixer", "implement", base, {"spike"}, False) == ["read_file", "edit_file"]

    assert run_mod.tools_for_run("builder", "revise", base, {"spike"}, False) == ["read_file", "edit_file"]
    assert run_mod.tools_for_run("bug-fixer", "revise", base, set(), False) == ["read_file", "edit_file"]

    with_ctx = run_mod.tools_for_run("builder", "implement", base, set(), True)
    assert with_ctx == ["read_file", "edit_file", "read_context"]

    already = run_mod.tools_for_run("builder", "implement", [*base, "read_context"], set(), True)
    assert already == ["read_file", "edit_file", "read_context"]
