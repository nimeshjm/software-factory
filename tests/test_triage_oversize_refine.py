"""End-to-end tests for one-shot in-session triage oversize refinement in factory.run."""

from __future__ import annotations

import json
from pathlib import Path

from factory import run as run_mod


def _triage_inputs(
    tmp_path: Path,
    *,
    labels: list[str] | None = None,
    body: str = "Big multi-module issue",
    author_assoc: str = "OWNER",
    open_issues: list[dict] | None = None,
) -> Path:
    i = tmp_path / "inputs"
    i.mkdir(exist_ok=True)
    (i / "factory.json").write_text(json.dumps({
        "limits": {"max_plan_files": 3},
        "dark_paths": ["docs/**"],
        "toolchain": {"checks": [{"name": "test", "run": "true"}]},
    }))
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-triage", "agent": "triage", "phase": "triage", "dry_run": True, "issue_number": 102,
    }))
    issue = {
        "number": 102,
        "title": "Large story",
        "body": body,
        "labels": labels if labels is not None else ["feature", "risk:high", "size:L", "status:backlog"],
        "comments": [],
        "authorAssociation": author_assoc,
    }
    (i / "issue.json").write_text(json.dumps(issue))
    (i / "issues.json").write_text(json.dumps(open_issues if open_issues is not None else [issue]))
    return i


def _triage_proposal(issues: list[dict] | None = None, new_issues: list[dict] | None = None) -> dict:
    return {
        "issues": issues or [],
        "new_issues": new_issues or [],
        "summary": "triage",
    }


def _split_children() -> list[dict]:
    return [
        {
            "title": "Slice 1",
            "body": "Context 1\nDepends on: none",
            "labels": ["feature", "priority:2", "risk:high", "size:S", "status:backlog"],
            "parent": 102,
        },
        {
            "title": "Slice 2",
            "body": "Context 2\nDepends on {child:1}",
            "labels": ["feature", "priority:2", "risk:high", "size:S", "status:backlog"],
            "parent": 102,
        },
    ]


def test_unsplit_oversize_triage_triggers_refinement_and_writes_split(tmp_path, ws, monkeypatch):
    script = [
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["status:backlog", "priority:2", "feature", "risk:high", "size:L"],
                     "labels_remove": [], "comment": None}],
            new_issues=[],
        )},
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Split."}],
            new_issues=_split_children(),
        )},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-triage")

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_triage_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "triage_gate" and e["rule"] == "oversize_refine" and "#102:oversize" in e["detail"]
               for e in res["guard_events"])
    assert len(prop["new_issues"]) == 2
    assert prop["issues"][0]["labels_add"] == ["epic"]


def test_unsized_and_invalid_split_trigger_triage_refinement(tmp_path, ws, monkeypatch):
    # Case 1: unsized status:backlog
    sub1 = tmp_path / "unsized"
    sub1.mkdir()
    sp1 = sub1 / "s.json"
    sp1.write_text(json.dumps([
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["status:backlog", "feature", "risk:low"],
                     "labels_remove": [], "comment": None}],
        )},
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["status:backlog", "size:S"],
                     "labels_remove": [], "comment": "Fits size:S."}],
        )},
    ]))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp1))
    out1 = sub1 / "out"
    rc1 = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_triage_inputs(sub1, labels=["feature"])), "--out", str(out1), "--dry-run", "--fake-model",
    ])
    assert rc1 == 0
    res1 = json.loads((out1 / "result.json").read_text())
    assert any(e["guard"] == "triage_gate" and e["rule"] == "oversize_refine" and "#102:unsized" in e["detail"]
               for e in res1["guard_events"])
    assert "size:S" in json.loads((out1 / "proposal.json").read_text())["issues"][0]["labels_add"]

    # Case 2: invalid_split (1 child)
    sub2 = tmp_path / "one_child"
    sub2.mkdir()
    sp2 = sub2 / "s.json"
    sp2.write_text(json.dumps([
        {"tool": "TriageProposal", "input": _triage_proposal(new_issues=[_split_children()[0]])},
        {"tool": "TriageProposal", "input": _triage_proposal(new_issues=_split_children())},
    ]))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp2))
    out2 = sub2 / "out"
    rc2 = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_triage_inputs(sub2)), "--out", str(out2), "--dry-run", "--fake-model",
    ])
    assert rc2 == 0
    res2 = json.loads((out2 / "result.json").read_text())
    assert any(e["guard"] == "triage_gate" and e["rule"] == "oversize_refine" and "#102:invalid_split" in e["detail"]
               for e in res2["guard_events"])
    assert len(json.loads((out2 / "proposal.json").read_text())["new_issues"]) == 2


def test_triage_refine_skipped_on_needs_human_spike_depth_untrusted_or_valid(tmp_path, ws, monkeypatch):
    cases = (
        ("needs_human", "Story", ["feature", "size:L"], "OWNER",
         _triage_proposal(issues=[{"number": 102, "labels_add": ["needs-human"], "labels_remove": ["status:backlog"],
                                   "comment": "Unclear."}])),
        ("spike", "Story", ["enhancement", "spike", "status:backlog"], "OWNER",
         _triage_proposal(issues=[{"number": 102, "labels_add": ["status:backlog", "risk:low"],
                                   "labels_remove": [], "comment": None}])),
        ("depth_3", "Story\n<!-- factory:split-depth 3 -->", ["feature", "size:L", "status:backlog"], "OWNER",
         _triage_proposal(issues=[{"number": 102, "labels_add": ["size:L"], "labels_remove": [], "comment": None}])),
        ("untrusted", "Story", ["feature", "size:L"], "NONE",
         _triage_proposal(issues=[{"number": 102, "labels_add": ["needs-human"], "labels_remove": [],
                                   "comment": "Maintainer check."}])),
        ("valid_size_s", "Story", ["feature", "size:L", "status:backlog"], "OWNER",
         _triage_proposal(issues=[{"number": 102, "labels_add": ["size:S"], "labels_remove": [], "comment": "Small."}])),
        ("valid_split", "Story", ["feature", "size:L", "status:backlog"], "OWNER",
         _triage_proposal(new_issues=_split_children())),
    )
    for name, body, labels, assoc, payload in cases:
        sub = tmp_path / name
        sub.mkdir()
        inp = _triage_inputs(sub, labels=labels, body=body, author_assoc=assoc)
        sp = sub / "s.json"
        sp.write_text(json.dumps([{"tool": "TriageProposal", "input": payload}]))
        monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
        out = sub / "out"
        rc = run_mod.main([
            "--agent", "triage", "--phase", "triage",
            "--inputs", str(inp), "--out", str(out), "--dry-run", "--fake-model",
        ])
        assert rc == 0, name
        res = json.loads((out / "result.json").read_text())
        assert not any(e["guard"] == "triage_gate" for e in res["guard_events"]), name


def test_triage_refine_preserves_original_on_no_structured_output(tmp_path, ws, monkeypatch):
    orig = _triage_proposal(
        issues=[{"number": 102, "labels_add": ["size:L"], "labels_remove": [], "comment": "Initial"}],
        new_issues=[],
    )
    script = [
        {"tool": "TriageProposal", "input": orig},
        {"text": "thinking 1"},
        {"text": "thinking 2"},
        {"text": "thinking 3"},
        {"text": "thinking 4"},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_triage_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "triage_gate" and e["rule"] == "oversize_refine" for e in res["guard_events"])
    assert prop["issues"][0]["comment"] == "Initial"


def test_triage_refine_sweep_mode_and_nonfatal_exception_fallback(tmp_path, ws, monkeypatch):
    from factory.fake_model import FakeModel

    i = tmp_path / "inputs"
    i.mkdir()
    (i / "factory.json").write_text(json.dumps({
        "limits": {"max_plan_files": 3},
        "dark_paths": ["docs/**"],
        "toolchain": {"checks": [{"name": "test", "run": "true"}]},
    }))
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-sweep", "agent": "triage", "phase": "triage", "dry_run": True, "issue_number": None,
    }))
    (i / "issues.json").write_text(json.dumps([
        {"number": 77, "title": "Big sweep item", "labels": ["feature", "size:L", "status:backlog"],
         "authorAssociation": "OWNER", "body_excerpt": "multi-module"},
    ]))
    orig = _triage_proposal(
        issues=[{"number": 77, "labels_add": ["size:L"], "labels_remove": [], "comment": "Sweep initial"}],
    )
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps([{"tool": "TriageProposal", "input": orig}]))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))

    real_stream = FakeModel.stream

    async def boom_on_second(self, *a, **k):
        if self.calls >= 1:
            raise RuntimeError("transient refine error")
        async for ev in real_stream(self, *a, **k):
            yield ev

    monkeypatch.setattr(FakeModel, "stream", boom_on_second)
    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(i), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    rules = [(e["guard"], e["rule"], e["detail"]) for e in res["guard_events"]]
    assert ("triage_gate", "oversize_refine", "#77:oversize") in rules
    assert any(g == "triage_gate" and r == "oversize_refine_fallback" for g, r, _ in rules)
    assert prop["issues"][0]["comment"] == "Sweep initial"


def test_empty_epic_triage_triggers_refinement_and_mentions_empty_epic(tmp_path, ws, monkeypatch):
    from factory.fake_model import FakeModel

    captured_prompts: list[str] = []
    real_stream = FakeModel.stream

    async def capture_stream(self, messages, *a, **k):
        if messages:
            captured_prompts.append(str(messages[-1]))
        async for ev in real_stream(self, messages, *a, **k):
            yield ev

    monkeypatch.setattr(FakeModel, "stream", capture_stream)
    script = [
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["epic"], "labels_remove": ["status:backlog"],
                     "comment": "Splitting into existing #101, #102, #103"}],
            new_issues=[],
        )},
        {"tool": "TriageProposal", "input": _triage_proposal(
            issues=[{"number": 102, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Split."}],
            new_issues=_split_children(),
        )},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-empty-epic")

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "triage", "--phase", "triage",
        "--inputs", str(_triage_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "triage_gate" and e["rule"] == "oversize_refine" and "#102:empty_epic" in e["detail"]
               for e in res["guard_events"])
    assert any("empty_epic" in p for p in captured_prompts)
    assert len(prop["new_issues"]) == 2
