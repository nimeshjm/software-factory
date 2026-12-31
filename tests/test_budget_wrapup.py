import dataclasses
import json

from factory import run as run_mod
from factory.run import needs_finalize
from tests.test_e2e import _inputs


def test_needs_finalize():
    assert needs_finalize("end_turn", False, True)
    assert not needs_finalize("end_turn", False, False)
    assert needs_finalize("limit_total_tokens", False, False)
    assert needs_finalize("limit_turns", False, False)
    assert not needs_finalize("end_turn", True, True)
    assert not needs_finalize("limit_turns", True, False)
    assert not needs_finalize("quota_cap", False, True)


def test_limit_turns_gets_finalize(tmp_path, ws, monkeypatch):
    script = [{"tool": "read_file", "input": {"path": "nothing.txt"}}] * 2
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r1")
    real = run_mod.resolve_run_spec

    def tight(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(spec, limits={"turns": 2},
                                   context={**spec.context, "budget_soft_fraction": 5.0})  # no nudge: hit the limit

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight)
    out = tmp_path / "out"
    rc = run_mod.main(["--agent", "triage", "--phase", "triage", "--inputs", str(_inputs(tmp_path)),
                       "--out", str(out), "--dry-run", "--fake-model"])
    res = json.loads((out / "result.json").read_text())
    assert rc == 0, (res["stop_reason"], res["error"], res["guard_events"])
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "budget_guard" and e["rule"] == "finalize" and e["detail"] == "limit_turns"
               for e in res["guard_events"])


def test_finalize_blocks_non_finalize_tools_and_still_emits_proposal(tmp_path, ws, monkeypatch):
    # Hit limit_turns (2 read_file calls), then during finalize try a read_file before FakeModel emits proposal.
    script = [
        {"tool": "read_file", "input": {"path": "nothing.txt"}},
        {"tool": "read_file", "input": {"path": "nothing.txt"}},
        {"tool": "read_file", "input": {"path": "nothing.txt"}},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-fin-guard")
    real = run_mod.resolve_run_spec

    def tight(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(spec, limits={"turns": 2},
                                   context={**spec.context, "budget_soft_fraction": 5.0})

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight)
    out = tmp_path / "out"
    rc = run_mod.main(["--agent", "triage", "--phase", "triage", "--inputs", str(_inputs(tmp_path)),
                       "--out", str(out), "--dry-run", "--fake-model"])
    res = json.loads((out / "result.json").read_text())
    assert rc == 0, (res["stop_reason"], res["error"], res["guard_events"])
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "budget_guard" and e["rule"] == "finalize" for e in res["guard_events"])
    assert any(e["guard"] == "tool_guard" and e["rule"] == "finalize_only" and e["detail"].startswith("read_file:")
               for e in res["guard_events"])
    blocked_calls = [c for c in res["tool_calls"] if c["name"] == "read_file" and c["status"] == "blocked"]
    assert len(blocked_calls) == 1


def test_finalize_exhaustion_preserves_original_limit_total_tokens(tmp_path, ws, monkeypatch):
    # Primary hits limit_total_tokens (10 tokens/call vs limit 10), then finalize burns all 3 turns on read_file
    # (blocked by finalize_only) without emitting a proposal -> stop_reason stays limit_total_tokens, not limit_turns.
    script = [{"tool": "read_file", "input": {"path": "nothing.txt"}}] * 5
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-fin-preserve")
    real = run_mod.resolve_run_spec

    def tight(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(spec, limits={"turns": 20, "total_tokens": 10},
                                   context={**spec.context, "budget_soft_fraction": 5.0})

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight)
    out = tmp_path / "out"
    rc = run_mod.main(["--agent", "triage", "--phase", "triage", "--inputs", str(_inputs(tmp_path)),
                       "--out", str(out), "--dry-run", "--fake-model"])
    res = json.loads((out / "result.json").read_text())
    assert rc == 1 and res["success"] is False
    assert res["stop_reason"] == "limit_total_tokens"
    assert any(e["guard"] == "budget_guard" and e["rule"] == "finalize" and e["detail"] == "limit_total_tokens"
               for e in res["guard_events"])
    assert any(e["guard"] == "tool_guard" and e["rule"] == "finalize_only" for e in res["guard_events"])


def test_soft_nudge_then_finalize_limit_turns_keeps_limit_turns(tmp_path, ws, monkeypatch):
    # Primary triggers BudgetGuard soft_nudge (first_stop="end_turn"), then finalize burns 3 turns on read_file
    # -> stop_reason stays "limit_turns" (not overwritten to "end_turn").
    script = [{"tool": "read_file", "input": {"path": "nothing.txt"}}] * 5
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-soft-fin-turns")
    real = run_mod.resolve_run_spec

    def tight(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(spec, limits={"turns": 20, "total_tokens": 1000}, max_model_calls=4,
                                   context={**spec.context, "budget_soft_fraction": 0.5})

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight)
    out = tmp_path / "out"
    rc = run_mod.main(["--agent", "triage", "--phase", "triage", "--inputs", str(_inputs(tmp_path)),
                       "--out", str(out), "--dry-run", "--fake-model"])
    res = json.loads((out / "result.json").read_text())
    assert rc == 1 and res["success"] is False
    assert res["stop_reason"] == "limit_turns"
    assert any(e["guard"] == "budget_guard" and e["rule"] == "soft_nudge" for e in res["guard_events"])
    assert any(e["guard"] == "budget_guard" and e["rule"] == "finalize" and e["detail"] == "end_turn"
               for e in res["guard_events"])
