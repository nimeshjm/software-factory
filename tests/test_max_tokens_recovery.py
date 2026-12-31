"""End-to-end tests for MaxTokensReachedException recovery and stop_reason handling in factory.run."""

from __future__ import annotations

import dataclasses
import json

from factory import run as run_mod
from tests.test_e2e import _inputs


def test_max_tokens_single_turn_recovery_succeeds(tmp_path, ws, monkeypatch):
    script = [
        {"tool": "read_file", "input": {"path": "nothing.txt"}, "stop_reason": "max_tokens"},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-mt-ok")

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text())
    assert rc == 0, res
    assert res["success"] is True and res["stop_reason"] == "end_turn"
    assert res["model_calls"] == 2
    assert res["usage"] == {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}
    assert any(e["guard"] == "budget_guard" and e["rule"] == "max_tokens_recover" for e in res["guard_events"])
    assert not any(e["rule"] == "max_tokens_exhausted" for e in res["guard_events"])
    assert (out / "proposal.json").is_file()


def test_max_tokens_exhausted_retry_records_max_tokens_stop_reason(tmp_path, ws, monkeypatch):
    script = [
        {"text": "partial 1", "stop_reason": "max_tokens"},
        {"text": "partial 2", "stop_reason": "max_tokens"},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-mt-fail")

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text())
    assert rc == 1
    assert res["success"] is False and res["stop_reason"] == "max_tokens"
    assert "MaxTokensReachedException" in (res["error"] or "")
    assert res["usage"] == {"input_tokens": 20, "output_tokens": 10, "total_tokens": 30}
    rules = [e["rule"] for e in res["guard_events"] if e["guard"] == "budget_guard"]
    assert "max_tokens_recover" in rules and "max_tokens_exhausted" in rules


def test_max_tokens_recovery_skipped_when_call_budget_exhausted(tmp_path, ws, monkeypatch):
    script = [
        {"text": "partial 1", "stop_reason": "max_tokens"},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-mt-cap")

    real = run_mod.resolve_run_spec

    def one_call(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(spec, max_model_calls=1)

    monkeypatch.setattr(run_mod, "resolve_run_spec", one_call)
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text())
    assert rc == 1
    assert res["model_calls"] == 1
    assert res["stop_reason"] == "max_tokens"
    rules = [e["rule"] for e in res["guard_events"] if e["guard"] == "budget_guard"]
    assert "max_tokens_exhausted" in rules and "max_tokens_recover" not in rules


def test_max_tokens_near_token_budget_uses_finalize_limits(tmp_path, ws, monkeypatch):
    # First call uses 15 total tokens against total_tokens cap of 10 -> remaining <= 0 triggers finalize mode (turns=3)
    script = [
        {"text": "partial 1", "stop_reason": "max_tokens"},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-mt-fin")

    real = run_mod.resolve_run_spec

    def tight_tokens(cfg, agent, phase):
        spec = real(cfg, agent, phase)
        return dataclasses.replace(
            spec,
            limits={"turns": 10, "total_tokens": 10, "output_tokens": 10},
            context={**spec.context, "budget_soft_fraction": 5.0},
        )

    monkeypatch.setattr(run_mod, "resolve_run_spec", tight_tokens)
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text())
    assert rc == 0, res
    assert res["success"] is True and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "budget_guard" and e["rule"] == "max_tokens_recover" for e in res["guard_events"])


def test_remaining_limits_and_finalize_mode_triggers():
    from types import SimpleNamespace

    metrics = SimpleNamespace(cycle_count=4, accumulated_usage={"inputTokens": 100, "outputTokens": 250, "totalTokens": 350})
    rem, near = run_mod._remaining_limits({"turns": 10, "total_tokens": 1000, "output_tokens": 500}, metrics)
    assert rem == {"turns": 6, "total_tokens": 650, "output_tokens": 250} and near is False

    rem_turns, near_turns = run_mod._remaining_limits({"turns": 7, "total_tokens": 1000}, metrics)
    assert rem_turns == {"turns": 3, "total_tokens": 650} and near_turns is True

    rem_tok, near_tok = run_mod._remaining_limits({"turns": 10, "total_tokens": 300, "output_tokens": 250}, metrics)
    assert rem_tok == {"turns": 6, "total_tokens": 1, "output_tokens": 1} and near_tok is True


def test_max_tokens_recovery_uses_finalize_prompt_and_turns_3_when_nudged(tmp_path, ws, monkeypatch):
    from strands.types.exceptions import MaxTokensReachedException

    calls: list[tuple[str, dict]] = []

    class FakeAgent:
        event_loop_metrics = None

        def __call__(self, prompt, limits=None, structured_output_model=None):
            calls.append((prompt, dict(limits or {})))
            if len(calls) == 1:
                raise MaxTokensReachedException("hit max_tokens")
            return type("R", (), {"stop_reason": "end_turn", "structured_output": object()})()

    class Stub:
        hard_fired = False
        nudged = True
        capped = False
        calls = 1
        max_model_calls = 10

    log = run_mod.GuardLog()
    run_mod._invoke_with_max_tokens_recovery(
        FakeAgent(), "task", {"turns": 20, "total_tokens": 1000}, object, Stub(), Stub(), Stub(), log,
    )
    assert calls[1][0] == run_mod.MAX_TOKENS_FINALIZE_PROMPT
    assert calls[1][1] == {"turns": 3}


def test_max_tokens_non_finalize_recovery_passes_remaining_limits_and_respects_hard_timeout():
    from strands.types.exceptions import MaxTokensReachedException
    from types import SimpleNamespace

    calls: list[tuple[str, dict]] = []

    class FakeAgent:
        event_loop_metrics = SimpleNamespace(
            cycle_count=2, accumulated_usage={"inputTokens": 40, "outputTokens": 10, "totalTokens": 50},
        )

        def __call__(self, prompt, limits=None, structured_output_model=None):
            calls.append((prompt, dict(limits or {})))
            if len(calls) == 1:
                raise MaxTokensReachedException("hit max_tokens")
            return type("R", (), {"stop_reason": "end_turn", "structured_output": object()})()

    class Stub:
        hard_fired = False
        nudged = False
        capped = False
        calls = 2
        max_model_calls = 10

    log = run_mod.GuardLog()
    run_mod._invoke_with_max_tokens_recovery(
        FakeAgent(), "task", {"turns": 10, "total_tokens": 500, "output_tokens": 100}, object, Stub(), Stub(), Stub(), log,
    )
    assert calls[1][0] == run_mod.MAX_TOKENS_RECOVER_PROMPT
    assert calls[1][1] == {"turns": 8, "total_tokens": 450, "output_tokens": 90}

    # When latency.hard_fired is True, recovery is skipped
    calls.clear()
    lat = Stub()
    lat.hard_fired = True
    log2 = run_mod.GuardLog()
    try:
        run_mod._invoke_with_max_tokens_recovery(
            FakeAgent(), "task", {"turns": 10}, object, Stub(), lat, Stub(), log2,
        )
        raise AssertionError("expected MaxTokensReachedException")
    except MaxTokensReachedException:
        pass
    assert len(calls) == 1
    assert any(e["rule"] == "max_tokens_exhausted" for e in log2.events)


def test_is_max_tokens_error_unwraps_cause_and_precedence_with_timeout(tmp_path, ws, monkeypatch):
    from strands.types.exceptions import MaxTokensReachedException
    from factory.guards.latency_guard import LatencyGuard

    wrapped = RuntimeError("outer")
    wrapped.__cause__ = MaxTokensReachedException("inner")
    assert run_mod._is_max_tokens_error(wrapped)

    orig_start = LatencyGuard.start

    def mark_hard(self, agent):
        orig_start(self, agent)
        self.hard_fired = True

    monkeypatch.setattr(LatencyGuard, "start", mark_hard)
    script = [{"text": "partial", "stop_reason": "max_tokens"}]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-mt-to")
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    res = json.loads((out / "result.json").read_text())
    assert rc == 1 and res["stop_reason"] == "timeout"


def test_max_tokens_finalize_mode_enables_and_resets_tool_guard_even_on_error():
    from strands.types.exceptions import MaxTokensReachedException

    states: list[frozenset[str] | None] = []

    class RecordingToolGuard:
        def __init__(self) -> None:
            self.current: frozenset[str] | None = None

        def set_finalize_tools(self, allowed) -> None:
            self.current = frozenset(allowed) if allowed is not None else None
            states.append(self.current)

    class FailingAgent:
        event_loop_metrics = None

        def __init__(self, tg: RecordingToolGuard) -> None:
            self.tg = tg
            self.calls = 0

        def __call__(self, prompt, limits=None, structured_output_model=None):
            self.calls += 1
            if self.calls == 1:
                assert self.tg.current is None
                raise MaxTokensReachedException("first")
            assert self.tg.current == frozenset({"BuildProposal", "git_commit"})
            raise MaxTokensReachedException("second")

    class Stub:
        hard_fired = False
        nudged = True
        capped = False
        calls = 1
        max_model_calls = 10

    tg = RecordingToolGuard()
    log = run_mod.GuardLog()
    try:
        run_mod._invoke_with_max_tokens_recovery(
            FailingAgent(tg), "task", {"turns": 20}, object, Stub(), Stub(), Stub(), log,
            tool_guard=tg, finalize_tools=frozenset({"BuildProposal", "git_commit"}),
        )
        raise AssertionError("expected MaxTokensReachedException")
    except MaxTokensReachedException:
        pass
    assert tg.current is None
    assert states == [frozenset({"BuildProposal", "git_commit"}), None]


def test_max_tokens_non_finalize_mode_does_not_enable_tool_guard():
    from strands.types.exceptions import MaxTokensReachedException

    calls: list[frozenset[str] | None] = []

    class RecordingToolGuard:
        def set_finalize_tools(self, allowed) -> None:
            calls.append(frozenset(allowed) if allowed is not None else None)

    class OkAgent:
        event_loop_metrics = None

        def __init__(self) -> None:
            self.n = 0

        def __call__(self, prompt, limits=None, structured_output_model=None):
            self.n += 1
            if self.n == 1:
                raise MaxTokensReachedException("first")
            return type("R", (), {"stop_reason": "end_turn", "structured_output": object()})()

    class Stub:
        hard_fired = False
        nudged = False
        capped = False
        calls = 1
        max_model_calls = 10

    run_mod._invoke_with_max_tokens_recovery(
        OkAgent(), "task", {"turns": 20}, object, Stub(), Stub(), Stub(), run_mod.GuardLog(),
        tool_guard=RecordingToolGuard(), finalize_tools=frozenset({"BuildProposal"}),
    )
    assert calls == []
