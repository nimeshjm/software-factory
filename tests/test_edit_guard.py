"""EditGuard nudges an implement or revise run that keeps reading without editing."""
from types import SimpleNamespace

from factory.guards.edit_guard import EditGuard
from factory.guards.events import GuardLog


def _event(name, tokens=0, status="success", text="x"):
    inv = SimpleNamespace(usage={"totalTokens": tokens})
    agent = SimpleNamespace(event_loop_metrics=SimpleNamespace(latest_agent_invocation=inv))
    return SimpleNamespace(tool_use={"name": name}, result={"status": status, "content": [{"text": text}]}, agent=agent)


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
    assert g.hard_stopped and g.hard_stop_reason == "6 reads without edit"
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
    assert g.hard_stopped and g.hard_stop_reason == "6 turns without edit"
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
