"""Tests for ReadDedupeGuard and search_files summary mode."""

from __future__ import annotations

from strands import Agent

from factory.fake_model import FakeModel
from factory.guards.context_guard import TRIM_MARKER
from factory.guards.events import GuardLog
from factory.guards.read_dedupe import ReadDedupeGuard
from factory.tools import files
from factory.tools.files import (
    SEARCH_MAX_SCAN_MATCHES,
    SEARCH_SUMMARY_MAX_FILES,
    SEARCH_SUMMARY_THRESHOLD,
    edit_file,
    read_file,
)


def _tool_results(messages):
    out = []
    for m in messages:
        for b in m.get("content") or []:
            if "toolResult" in b:
                tr = b["toolResult"]
                text = "".join(c.get("text", "") for c in tr.get("content") or [])
                out.append((tr["status"], text))
    return out


def test_read_dedupe_stubs_unchanged_reread_in_live_agent(ws):
    (ws / "src.py").write_text("alpha\nbeta\ngamma\n")
    log = GuardLog()
    guard = ReadDedupeGuard(log)
    model = FakeModel(
        script=[
            {"tool": "read_file", "input": {"path": "src.py"}},
            {"tool": "read_file", "input": {"path": "./src.py"}},
            {"text": "done"},
        ]
    )
    agent = Agent(model=model, tools=[read_file, edit_file], hooks=[guard], callback_handler=None)
    agent("read src.py twice")

    results = _tool_results(agent.messages)
    assert len(results) == 2
    assert results[0][0] == "success" and "1\talpha" in results[0][1]
    assert results[1][0] == "success"
    assert results[1][1].startswith("[read_dedupe] src.py (start_line=1, max_lines=800)")
    assert [(e["guard"], e["rule"], e["detail"]) for e in log.events] == [
        ("read_dedupe", "duplicate_read", "src.py:1:800")
    ]


def test_read_dedupe_invalidates_on_edit_file_and_external_change(ws):
    (ws / "a.py").write_text("line1\nline2\n")
    (ws / "b.py").write_text("hello\n")
    log = GuardLog()
    guard = ReadDedupeGuard(log)
    model = FakeModel(
        script=[
            {"tool": "read_file", "input": {"path": "a.py"}},
            {"tool": "edit_file", "input": {"path": "a.py", "command": "str_replace", "old_str": "line2", "new_str": "LINE2"}},
            {"tool": "read_file", "input": {"path": "a.py"}},
            {"tool": "read_file", "input": {"path": "b.py"}},
            {"text": "paused"},
        ]
    )
    agent = Agent(model=model, tools=[read_file, edit_file], hooks=[guard], callback_handler=None)
    agent("first pass")

    results = _tool_results(agent.messages)
    assert results[2][0] == "success" and "2\tLINE2" in results[2][1]
    assert results[3][0] == "success" and "1\thello" in results[3][1]
    assert log.events == []

    # External modification of b.py invalidates the next read of b.py without needing edit_file
    (ws / "b.py").write_text("hello world\n")
    model2 = FakeModel(
        script=[
            {"tool": "read_file", "input": {"path": "b.py"}},
            {"text": "done"},
        ]
    )
    agent.model = model2
    agent("second pass")
    results2 = _tool_results(agent.messages)
    assert results2[-1][0] == "success" and "1\thello world" in results2[-1][1]
    assert log.events == []


def test_read_dedupe_invalidates_when_trimmed_and_keeps_distinct_ranges(ws):
    (ws / "long.py").write_text("\n".join(f"line {i}" for i in range(1, 20)))
    log = GuardLog()
    guard = ReadDedupeGuard(log)
    model = FakeModel(
        script=[
            {"tool": "read_file", "input": {"path": "long.py", "start_line": 1, "max_lines": 5}},
            {"tool": "read_file", "input": {"path": "long.py", "start_line": 6, "max_lines": 5}},
            {"text": "mid"},
        ]
    )
    agent = Agent(model=model, tools=[read_file], hooks=[guard], callback_handler=None)
    agent("read two ranges")

    # Different ranges did not dedupe
    results = _tool_results(agent.messages)
    assert len(results) == 2
    assert "1\tline 1" in results[0][1]
    assert "6\tline 6" in results[1][1]
    assert log.events == []

    # Simulate BatchTrimStrategy trimming the first toolResult
    for m in agent.messages:
        for b in m.get("content") or []:
            if "toolResult" in b and "1\tline 1" in "".join(c.get("text", "") for c in b["toolResult"]["content"]):
                b["toolResult"]["content"] = [{"text": f"1\tline 1\n[... 50 chars {TRIM_MARKER} ...]\n5\tline 5"}]

    agent.model = FakeModel(
        script=[
            {"tool": "read_file", "input": {"path": "long.py", "start_line": 1, "max_lines": 5}},
            {"tool": "read_file", "input": {"path": "long.py", "start_line": 6, "max_lines": 5}},
            {"text": "done"},
        ]
    )
    agent("re-read both ranges")
    results_after = _tool_results(agent.messages)
    # First range was trimmed -> re-read returns real content
    assert results_after[2][0] == "success" and "2\tline 2" in results_after[2][1]
    # Second range is still untrimmed -> stubbed
    assert results_after[3][0] == "success" and results_after[3][1].startswith("[read_dedupe] long.py (start_line=6, max_lines=5)")
    assert len(log.events) == 1


def test_read_dedupe_invalidates_on_offload_truncated_marker(ws):
    (ws / "offload.py").write_text("row1\nrow2\n")
    log = GuardLog()
    guard = ReadDedupeGuard(log)
    agent = Agent(
        model=FakeModel(script=[{"tool": "read_file", "input": {"path": "offload.py"}}, {"text": "mid"}]),
        tools=[read_file],
        hooks=[guard],
        callback_handler=None,
    )
    agent("first read")

    for m in agent.messages:
        for b in m.get("content") or []:
            if "toolResult" in b:
                b["toolResult"]["content"] = [{"text": "[Truncated: stored at /tmp/offload.txt]"}]

    agent.model = FakeModel(script=[{"tool": "read_file", "input": {"path": "offload.py"}}, {"text": "done"}])
    agent("second read")
    results = _tool_results(agent.messages)
    assert results[-1][0] == "success" and "1\trow1" in results[-1][1]
    assert log.events == []


def test_search_files_full_lines_at_or_below_threshold_and_summary_above(ws):
    # Exactly SEARCH_SUMMARY_THRESHOLD (50) matches -> full lines
    lines = "\n".join(f"needle {i}" for i in range(SEARCH_SUMMARY_THRESHOLD))
    (ws / "exact.txt").write_text(lines + "\n")
    out_exact = files.search_files("needle")
    assert len(out_exact.splitlines()) == SEARCH_SUMMARY_THRESHOLD
    assert out_exact.splitlines()[0] == "exact.txt:1:needle 0"
    assert "[search_files summary:" not in out_exact

    # Above threshold across multiple files -> summary sorted by (-count, path) with singular/plural nouns
    (ws / "b.txt").write_text("needle\n" * 3)
    (ws / "a.txt").write_text("needle\n" * 3)
    (ws / "single.txt").write_text("needle\n")
    out_summary = files.search_files("needle")
    summary_lines = out_summary.splitlines()
    assert summary_lines[0] == (
        f"[search_files summary: {SEARCH_SUMMARY_THRESHOLD + 7} matches across 4 files "
        f"(threshold {SEARCH_SUMMARY_THRESHOLD}); narrow pattern or path_glob for matching lines]"
    )
    assert summary_lines[1:] == [
        f"exact.txt: {SEARCH_SUMMARY_THRESHOLD} matches",
        "a.txt: 3 matches",
        "b.txt: 3 matches",
        "single.txt: 1 match",
    ]


def test_search_files_caps_scan_and_summary_file_count(ws):
    for i in range(SEARCH_SUMMARY_MAX_FILES + 5):
        (ws / f"f_{i:03d}.txt").write_text("hit\n" * 2)
    out = files.search_files("hit")
    lines = out.splitlines()
    assert f"across {SEARCH_SUMMARY_MAX_FILES + 5} files (showing top {SEARCH_SUMMARY_MAX_FILES})" in lines[0]
    assert len(lines) == 1 + SEARCH_SUMMARY_MAX_FILES
    assert lines[1].endswith(": 2 matches")

    # Separate scan cap check (> SEARCH_MAX_SCAN_MATCHES)
    for i in range(10):
        (ws / f"big_{i:02d}.txt").write_text("hit\n" * 250)
    out_cap = files.search_files("hit", "big_*.txt")
    cap_lines = out_cap.splitlines()
    assert cap_lines[0].startswith(f"[search_files summary: {SEARCH_MAX_SCAN_MATCHES}+ matches across ")
