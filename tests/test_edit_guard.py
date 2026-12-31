"""EditGuard nudges an implement or revise run that keeps reading without editing."""
from types import SimpleNamespace

from factory.guards.edit_guard import EditGuard
from factory.guards.events import GuardLog


def _event(name, tokens=0, status="success", text="x", path=None):
    inv = SimpleNamespace(usage={"totalTokens": tokens})
    agent = SimpleNamespace(event_loop_metrics=SimpleNamespace(latest_agent_invocation=inv))
    tool_use = {"name": name} if path is None else {"name": name, "input": {"path": path}}
    return SimpleNamespace(tool_use=tool_use, result={"status": status, "content": [{"text": text}]}, agent=agent)


def _texts(ev):
    return [c["text"] for c in ev.result["content"]]


def test_nudges_after_the_read_limit_and_again_at_twice_it():
    log = GuardLog()
    g = EditGuard("revise", {"total_tokens": 900_000}, log, read_limit=3)
    evs = [_event("read_file") for _ in range(7)]
    for ev in evs:
        g.after_tool(ev)
    nudged = [i for i, ev in enumerate(evs) if len(_texts(ev)) == 2]
    assert nudged == [2, 5]
    assert "what the review asks for" in _texts(evs[2])[1] and _texts(evs[2])[1].startswith("[edit_guard] 3 reads")
    assert [e["rule"] for e in log.events] == ["nudge", "nudge"]


def test_nudges_on_tokens_before_the_read_limit():
    g = EditGuard("implement", {"total_tokens": 1000}, GuardLog(), token_fraction=0.35, read_limit=50)
    ev = _event("search_files", tokens=400)
    g.after_tool(ev)
    assert "400 of the phase's tokens used" in _texts(ev)[1] and "the plan's steps" in _texts(ev)[1]


def test_a_successful_edit_stops_it():
    g = EditGuard("revise", {"total_tokens": 900_000}, GuardLog(), read_limit=2)
    g.after_tool(_event("read_file"))
    g.after_tool(_event("edit_file"))
    ev = _event("read_file")
    g.after_tool(ev)
    assert len(_texts(ev)) == 1


def test_a_failed_edit_does_not_count():
    g = EditGuard("revise", {"total_tokens": 900_000}, GuardLog(), read_limit=2)
    g.after_tool(_event("edit_file", status="error"))
    g.after_tool(_event("read_file"))
    ev = _event("read_file")
    g.after_tool(ev)
    assert len(_texts(ev)) == 2


def test_other_phases_and_tools_are_ignored():
    g = EditGuard("research", {"total_tokens": 10}, GuardLog(), read_limit=1)
    ev = _event("read_file", tokens=100)
    g.after_tool(ev)
    assert len(_texts(ev)) == 1
    g2 = EditGuard("revise", {"total_tokens": 10}, GuardLog(), read_limit=1)
    ev2 = _event("run_checks", tokens=100)
    g2.after_tool(ev2)
    assert len(_texts(ev2)) == 1


def test_edit_file_error_text_with_success_status_does_not_count():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 20}, log, read_limit=2)
    g.after_tool(_event("edit_file", status="success", text="error: old_str must match exactly once, matched 0 times"))
    assert not g.edited
    g.after_tool(_event("read_file"))
    ev = _event("read_file")
    g.after_tool(ev)
    assert len(_texts(ev)) == 2


def test_hard_stop_on_reads_multiplier():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 100}, log, read_limit=2, hard_read_multiplier=3)
    for _ in range(5):
        g.after_tool(_event("read_file"))
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
        assert not g.hard_stopped
    g.after_tool(_event("read_file"))  # 6th read == 3 * read_limit
    ev_stop = SimpleNamespace(end_turn=False)
    g.after_tools(ev_stop)
    assert g.hard_stopped and g.hard_stop_kind == "no_edits_stall" and g.hard_stop_reason == "6 reads without edit"
    assert isinstance(ev_stop.end_turn, str) and "[edit_guard] Hard stop: 6 reads without edit" in ev_stop.end_turn
    assert log.events[-1]["rule"] == "hard_stop"


def test_hard_stop_on_turn_fraction():
    log = GuardLog()
    g = EditGuard("revise", {"turns": 10}, log, read_limit=50, hard_turn_fraction=0.60)
    for _ in range(5):
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    ev_stop = SimpleNamespace(end_turn=False)
    g.after_tools(ev_stop)  # 6th turn == int(0.60 * 10)
    assert g.hard_stopped and g.hard_stop_kind == "no_edits_stall" and g.hard_stop_reason == "6 turns without edit"
    assert isinstance(ev_stop.end_turn, str) and "[edit_guard] Hard stop: 6 turns without edit" in ev_stop.end_turn
    assert [e["rule"] for e in log.events] == ["hard_stop"]


def test_spike_disables_nudges_and_hard_stop():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 5, "total_tokens": 100}, log, read_limit=1, is_spike=True)
    assert not g.enabled
    for _ in range(6):
        ev = _event("read_file", tokens=500)
        g.after_tool(ev)
        assert len(_texts(ev)) == 1
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    for _ in range(6):
        ev = _event("edit_file", status="error", text="error: no match", path="src/a.py")
        g.after_tool(ev)
        assert len(_texts(ev)) == 1
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    assert not g.hard_stopped and log.events == []


def test_successful_edit_prevents_hard_stop():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 5}, log, read_limit=2, hard_turn_fraction=0.60)
    for _ in range(2):
        g.after_tool(_event("read_file"))
        g.after_tools(SimpleNamespace(end_turn=False))
    g.after_tool(_event("edit_file", status="success", text="edited src/a.py"))
    assert g.edited
    for _ in range(5):
        g.after_tool(_event("read_file"))
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    assert not g.hard_stopped


def test_edit_error_nudge_at_3_and_hard_stop_at_6():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log)
    evs = []
    for i in range(5):
        ev = _event("edit_file", status="success", text="error: old_str matched 0 times", path="src/a.py")
        g.after_tool(ev)
        evs.append(ev)
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
        assert not g.hard_stopped
    # Nudge appended only once, on the 3rd failure (index 2)
    assert [i for i, ev in enumerate(evs) if len(_texts(ev)) == 2] == [2]
    assert "failed 3 times on src/a.py" in _texts(evs[2])[1]
    assert "Reaching 6 failures on one file will hard-stop this run." in _texts(evs[2])[1]

    ev6 = _event("edit_file", status="error", text="error: failed", path="src/a.py")
    g.after_tool(ev6)
    assert len(_texts(ev6)) == 1
    ev_stop = SimpleNamespace(end_turn=False)
    g.after_tools(ev_stop)
    assert g.hard_stopped
    assert g.hard_stop_kind == "edit_error_stall"
    assert g.hard_stop_reason == "6 consecutive edit_file errors on src/a.py"
    assert isinstance(ev_stop.end_turn, str)
    assert "[edit_guard] Hard stop: 6 consecutive edit_file errors on src/a.py. Ending run." == ev_stop.end_turn
    assert [(e["rule"], e["detail"]) for e in log.events] == [
        ("edit_error_nudge", "src/a.py:3"),
        ("edit_error_hard_stop", "6 consecutive edit_file errors on src/a.py"),
    ]


def test_interleaved_reads_and_run_checks_do_not_reset_edit_errors():
    log = GuardLog()
    g = EditGuard("revise", {"turns": 60}, log, read_limit=50)
    for i in range(5):
        ev = _event("edit_file", status="success", text="error: old_str mismatch", path="src/b.py")
        g.after_tool(ev)
        g.after_tool(_event("read_file", path="src/b.py"))
        g.after_tool(_event("run_checks"))
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
        assert g.edit_errors_by_path["src/b.py"] == i + 1
    g.after_tool(_event("edit_file", status="success", text="error: old_str mismatch", path="src/b.py"))
    ev_stop = SimpleNamespace(end_turn=False)
    g.after_tools(ev_stop)
    assert g.hard_stopped and g.hard_stop_kind == "edit_error_stall"


def test_edit_error_guard_runs_after_earlier_successful_edit():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log, read_limit=2)
    g.after_tool(_event("edit_file", status="success", text="edited src/ok.py", path="src/ok.py"))
    assert g.edited
    for _ in range(5):
        g.after_tool(_event("edit_file", status="success", text="error: no match", path="src/bad.py"))
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    g.after_tool(_event("edit_file", status="success", text="error: no match", path="src/bad.py"))
    ev_stop = SimpleNamespace(end_turn=False)
    g.after_tools(ev_stop)
    assert g.hard_stopped and g.hard_stop_kind == "edit_error_stall"
    assert g.hard_stop_reason == "6 consecutive edit_file errors on src/bad.py"
    assert [e["rule"] for e in log.events] == ["edit_error_nudge", "edit_error_hard_stop"]


def test_successful_edit_on_same_path_resets_counter_and_nudge_state():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log)
    for _ in range(4):
        g.after_tool(_event("edit_file", status="success", text="error: no match", path="src/a.py"))
    assert g.edit_errors_by_path["src/a.py"] == 4
    assert "src/a.py" in g.edit_error_nudged_paths

    # Success on src/a.py resets both error count and nudged state for src/a.py
    g.after_tool(_event("edit_file", status="success", text="edited src/a.py", path="src/a.py"))
    assert "src/a.py" not in g.edit_errors_by_path
    assert "src/a.py" not in g.edit_error_nudged_paths

    # Failing 3 more times nudges again cleanly, and does not hard stop at 6 total across the success
    evs = []
    for _ in range(3):
        ev = _event("edit_file", status="success", text="error: no match", path="src/a.py")
        g.after_tool(ev)
        evs.append(ev)
        ev_turn = SimpleNamespace(end_turn=False)
        g.after_tools(ev_turn)
        assert ev_turn.end_turn is False
    assert len(_texts(evs[2])) == 2
    assert not g.hard_stopped
    assert [e["rule"] for e in log.events] == ["edit_error_nudge", "edit_error_nudge"]


def test_edit_errors_are_isolated_per_path_and_handle_missing_path():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log)
    for _ in range(5):
        g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/a.py"))
    for _ in range(5):
        g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/b.py"))
    assert g.edit_errors_by_path == {"src/a.py": 5, "src/b.py": 5}
    ev_turn = SimpleNamespace(end_turn=False)
    g.after_tools(ev_turn)
    assert not g.hard_stopped and ev_turn.end_turn is False

    # Missing path normalizes to "<unknown>"
    g.after_tool(_event("edit_file", status="error", text="error: bad"))
    assert g.edit_errors_by_path["<unknown>"] == 1


def test_tool_guard_blocked_edit_file_is_ignored():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log, edit_error_nudge_limit=2, edit_error_hard_limit=3)
    for _ in range(2):
        g.after_tool(_event("edit_file", status="error", text="error: no match", path="src/a.py"))
    blocked_res = _event("edit_file", status="error", text="[tool_guard] Blocked finalize_only: only BuildProposal allowed", path="src/a.py")
    g.after_tool(blocked_res)
    blocked_cancel = _event("edit_file", status="error", text="cancelled", path="src/a.py")
    blocked_cancel.cancel_message = "[tool_guard] Blocked finalize_only: only BuildProposal allowed"
    g.after_tool(blocked_cancel)
    assert g.edit_errors_by_path["src/a.py"] == 2
    assert len(_texts(blocked_res)) == 1
    assert len(_texts(blocked_cancel)) == 1
    ev_turn = SimpleNamespace(end_turn=False)
    g.after_tools(ev_turn)
    assert not g.hard_stopped and ev_turn.end_turn is False
    assert [(e["rule"], e["detail"]) for e in log.events] == [("edit_error_nudge", "src/a.py:2")]


def test_edit_path_normalization_and_same_batch_recovery(tmp_path, monkeypatch):
    monkeypatch.setenv("WORKSPACE", str(tmp_path))
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log, edit_error_nudge_limit=3, edit_error_hard_limit=6)
    g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/a.py"))
    g.after_tool(_event("edit_file", status="error", text="error: bad", path="./src/a.py"))
    g.after_tool(_event("edit_file", status="error", text="error: bad", path="src//a.py"))
    assert g.edit_errors_by_path == {"src/a.py": 3}
    assert "src/a.py" in g.edit_error_nudged_paths

    # Reach hard limit then succeed on same path within the same parallel batch -> clears pending stop
    for _ in range(3):
        g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/a.py"))
    g.after_tool(_event("edit_file", status="success", text="edited", path="./src/a.py"))
    ev_turn = SimpleNamespace(end_turn=False)
    g.after_tools(ev_turn)
    assert not g.hard_stopped and ev_turn.end_turn is False
    assert g.edit_errors_by_path == {}


def test_edit_error_zero_limits_and_nudge_text():
    log = GuardLog()
    g = EditGuard("implement", {"turns": 60}, log, edit_error_nudge_limit=2, edit_error_hard_limit=0)
    g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/a.py"))
    ev2 = _event("edit_file", status="error", text="error: bad", path="src/a.py")
    g.after_tool(ev2)
    assert "hard-stop" not in _texts(ev2)[1]
    for _ in range(10):
        g.after_tool(_event("edit_file", status="error", text="error: bad", path="src/a.py"))
    ev_turn = SimpleNamespace(end_turn=False)
    g.after_tools(ev_turn)
    assert not g.hard_stopped and ev_turn.end_turn is False
