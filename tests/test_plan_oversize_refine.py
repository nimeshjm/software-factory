"""End-to-end tests for one-shot in-session plan oversize refinement in factory.run."""

from __future__ import annotations

import json
from pathlib import Path

from factory import run as run_mod


def _plan_inputs(tmp_path: Path, *, labels: list[str] | None = None, body: str = "Big story", max_plan_files: int = 3) -> Path:
    i = tmp_path / "inputs"
    i.mkdir(exist_ok=True)
    (i / "factory.json").write_text(json.dumps({
        "limits": {"max_plan_files": max_plan_files},
        "plan_review": {"hold_on": ["risk:high"]},
    }))
    (i / "run.json").write_text(json.dumps({
        "run_id": "r-plan", "agent": "builder", "phase": "plan", "dry_run": True, "issue_number": 42,
    }))
    (i / "issue.json").write_text(json.dumps({
        "number": 42,
        "title": "Plan test",
        "body": body,
        "labels": labels if labels is not None else ["feature", "risk:low", "size:S", "status:backlog"],
        "comments": [],
        "authorAssociation": "OWNER",
    }))
    return i


def _plan_artifact(files: list[str], *, needs_human: bool = False, split_issues: list[dict] | None = None) -> dict:
    return {
        "plan_md": "# Plan\nDetails",
        "files": files,
        "steps": ["step 1"] if files else [],
        "risk_notes": [],
        "needs_human": needs_human,
        "split_issues": split_issues or [],
    }


def _split_children() -> list[dict]:
    return [
        {"title": "Slice 1", "body": "Context 1\nDepends on: none", "labels": ["feature", "size:S"]},
        {"title": "Slice 2", "body": "Context 2\nDepends on {child:1}", "labels": ["feature", "size:S"]},
    ]


def test_oversize_plan_triggers_refinement_and_writes_split(tmp_path, ws, monkeypatch):
    script = [
        {"tool": "PlanArtifact", "input": _plan_artifact(["a.py", "b.py", "c.py", "d.py"])},
        {"tool": "PlanArtifact", "input": _plan_artifact([], split_issues=_split_children())},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
    monkeypatch.setenv("FACTORY_RUN_ID", "r-plan")

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "builder", "--phase", "plan",
        "--inputs", str(_plan_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "plan_gate" and e["rule"] == "oversize_refine" and e["detail"] == "oversize_plan"
               for e in res["guard_events"])
    assert len(prop["split_issues"]) == 2 and prop["files"] == []


def test_invalid_split_triggers_refinement(tmp_path, ws, monkeypatch):
    script = [
        {"tool": "PlanArtifact", "input": _plan_artifact([], split_issues=[_split_children()[0]])},
        {"tool": "PlanArtifact", "input": _plan_artifact([], split_issues=_split_children())},
    ]
    sp = tmp_path / "s.json"
    sp.write_text(json.dumps(script))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))

    out = tmp_path / "out"
    rc = run_mod.main([
        "--agent", "bug-fixer", "--phase", "plan",
        "--inputs", str(_plan_inputs(tmp_path, labels=["bug", "risk:low", "size:S"])),
        "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert any(e["guard"] == "plan_gate" and e["rule"] == "oversize_refine" and e["detail"] == "invalid_split"
               for e in res["guard_events"])
    assert len(prop["split_issues"]) == 2


def test_oversize_refine_skipped_on_needs_human_depth_cap_or_spike(tmp_path, ws, monkeypatch):
    for label, body, labels in (
        ("needs_human", "Story", ["feature", "risk:low", "size:S"]),
        ("depth_3", "Story\n<!-- factory:split-depth 3 -->", ["feature", "risk:low", "size:S"]),
        ("spike", "Story", ["feature", "spike", "risk:low"]),
    ):
        sub = tmp_path / label
        sub.mkdir()
        inp = _plan_inputs(sub, labels=labels, body=body)
        if label == "needs_human":
            payload = _plan_artifact(["a.py", "b.py", "c.py", "d.py"], needs_human=True)
        else:
            payload = _plan_artifact(["a.py", "b.py", "c.py", "d.py"])
        sp = sub / "s.json"
        sp.write_text(json.dumps([{"tool": "PlanArtifact", "input": payload}]))
        monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(sp))
        out = sub / "out"
        rc = run_mod.main([
            "--agent", "builder", "--phase", "plan",
            "--inputs", str(inp), "--out", str(out), "--dry-run", "--fake-model",
        ])
        assert rc == 0
        res = json.loads((out / "result.json").read_text())
        assert not any(e["guard"] == "plan_gate" for e in res["guard_events"]), label


def test_oversize_refine_preserves_original_when_refinement_returns_no_structured_output(tmp_path, ws, monkeypatch):
    # First call produces valid oversize PlanArtifact; refinement call emits plain text (no tool) and exhausts turns=4
    # Wait: FakeModel auto-emits CANNED when script is empty, so give 4 text steps to hit turns=4 without structured_output!
    script = [
        {"tool": "PlanArtifact", "input": _plan_artifact(["a.py", "b.py", "c.py", "d.py"])},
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
        "--agent", "builder", "--phase", "plan",
        "--inputs", str(_plan_inputs(tmp_path)), "--out", str(out), "--dry-run", "--fake-model",
    ])
    assert rc == 0
    res = json.loads((out / "result.json").read_text())
    prop = json.loads((out / "proposal.json").read_text())
    assert res["success"] and res["stop_reason"] == "end_turn"
    assert any(e["guard"] == "plan_gate" and e["rule"] == "oversize_refine" for e in res["guard_events"])
    assert prop["files"] == ["a.py", "b.py", "c.py", "d.py"]
