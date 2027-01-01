"""scripts/apply-proposal.sh triage: normalises size:S, splits before marking epic, enforces unsplit guards."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_LOG"
if [ "$1 $2" = "issue list" ]; then echo '[]'; exit 0; fi
if [ "$1 $2" = "issue create" ]; then
  n=$(( $(cat "$STUB_NEXT") ))
  echo $((n + 1)) >"$STUB_NEXT"
  while [ $# -gt 0 ]; do
    if [ "$1" = "--body-file" ]; then cp "$2" "$STUB_DIR/child_$n.md"; fi
    shift
  done
  printf 'https://github.com/o/r/issues/%s\\n' "$n"
  exit 0
fi
if [ "$1" = "api" ]; then
  if [[ "$*" == *"/comments"* ]]; then echo '[]'; exit 0; fi
  echo '[]'
  exit 0
fi
if [ "$1 $2" = "issue comment" ]; then
  num="$3"
  while [ $# -gt 0 ]; do
    if [ "$1" = "--body-file" ]; then cp "$2" "$STUB_DIR/comment_${num}.md"; fi
    shift
  done
  exit 0
fi
exit 0
"""


def _run_triage(
    tmp_path: Path,
    proposal: dict,
    open_issues: list[dict],
    issue_obj: dict | None = None,
    *,
    stub: str = STUB,
    expect_ok: bool = True,
):
    inputs, out, bindir, stub_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin", tmp_path / "stubs"
    for d in (inputs, out, bindir, stub_dir):
        d.mkdir(parents=True, exist_ok=True)
    (bindir / "gh").write_text(stub)
    (bindir / "gh").chmod(0o755)
    (tmp_path / "next_id").write_text("301\n")
    (tmp_path / "calls.log").write_text("")

    (inputs / "factory.json").write_text(json.dumps({}))
    (inputs / "issues.json").write_text(json.dumps(open_issues))
    if issue_obj is not None:
        (inputs / "issue.json").write_text(json.dumps(issue_obj))
    (out / "proposal.json").write_text(json.dumps(proposal))

    env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir),
        "GH_RETRY_BASE": "0",
        "GH_TOKEN": "x",
        "TARGET_REPO": "o/r",
        "OUT_DIR": str(out),
        "INPUTS_DIR": str(inputs),
        "WORK_DIR": str(tmp_path / "work"),
        "RUN_ID": "run-triage-1",
        "ISSUE": str(issue_obj["number"]) if issue_obj else "",
    }
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "triage", "triage"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    if expect_ok:
        assert p.returncode == 0, p.stderr
    return p, (tmp_path / "calls.log").read_text().splitlines(), stub_dir, out


def test_apply_triage_creates_children_before_epic_and_stamps_split_depth(tmp_path):
    open_issues = [{
        "number": 50,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"],
        "body_excerpt": "Big feature",
    }]
    issue_obj = {
        "number": 50,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"],
        "body": "Big feature\n",
    }
    proposal = {
        "issues": [{"number": 50, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Split."}],
        "new_issues": [
            {"title": "Slice 1", "body": "Context 1\nDepends on: none", "labels": ["size:M"], "parent": 50},
            {"title": "Slice 2", "body": "Context 2\nDepends on {child:1}", "labels": ["size:L"], "parent": 50},
        ],
        "summary": "split #50",
    }
    _, calls, stub_dir, _ = _run_triage(tmp_path, proposal, open_issues, issue_obj)
    create_idxs = [i for i, c in enumerate(calls) if c.startswith("issue create")]
    edit_idxs = [i for i, c in enumerate(calls) if c.startswith("issue edit 50")]
    assert len(create_idxs) == 2 and len(edit_idxs) == 1
    assert max(create_idxs) < min(edit_idxs)
    for c in [calls[i] for i in create_idxs]:
        assert "size:S" in c and "size:M" not in c and "size:L" not in c and "factory:accepted" in c
    assert "Part of #50" in (stub_dir / "child_301.md").read_text()
    assert "<!-- factory:split-depth 1 -->" in (stub_dir / "child_301.md").read_text()
    assert "Depends on #301" in (stub_dir / "child_302.md").read_text()
    assert "--add-label epic" in calls[edit_idxs[0]]


def test_apply_triage_downsizes_and_blocks_unsplit_oversize(tmp_path):
    open_issues = [
        {"number": 10, "authorAssociation": "OWNER", "labels": ["bug", "size:M", "status:backlog"], "body_excerpt": ""},
        {"number": 11, "authorAssociation": "OWNER", "labels": ["feature", "size:L", "status:backlog"], "body_excerpt": ""},
    ]
    proposal = {
        "issues": [
            {"number": 10, "labels_add": ["size:S"], "labels_remove": [], "comment": "Small fix."},
            {"number": 11, "labels_add": ["risk:low"], "labels_remove": [], "comment": None},
        ],
        "new_issues": [],
        "summary": "refined 10, failed to split 11",
    }
    _, calls, stub_dir, _ = _run_triage(tmp_path, proposal, open_issues)
    e10 = next(c for c in calls if c.startswith("issue edit 10"))
    assert "--add-label size:S" in e10 and "--remove-label size:M" in e10
    e11 = next(c for c in calls if c.startswith("issue edit 11"))
    assert "needs-human" in e11 and "--remove-label status:backlog" in e11
    assert "Larger than size:S" in (stub_dir / "comment_11.md").read_text()


def test_apply_triage_strips_empty_epic_and_holds_with_needs_human(tmp_path):
    open_issues = [{
        "number": 102,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "status:backlog"],
        "body_excerpt": "References existing #10 and #11.",
    }]
    issue_obj = {
        "number": 102,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "status:backlog"],
        "body": "References existing #10 and #11.\n",
    }
    proposal = {
        "issues": [{"number": 102, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Tracking #10 and #11."}],
        "new_issues": [],
        "summary": "marked 102 epic",
    }
    _, calls, stub_dir, _ = _run_triage(tmp_path, proposal, open_issues, issue_obj)
    assert not any(c.startswith("issue create") for c in calls)
    e102 = next(c for c in calls if c.startswith("issue edit 102"))
    assert "--add-label needs-human" in e102
    assert "epic" not in e102
    assert "--remove-label status:backlog" in e102
    comment = (stub_dir / "comment_102.md").read_text()
    assert "Cannot apply epic without creating at least 2 new size:S child issues" in comment


def test_apply_triage_refuses_epic_when_child_creation_returns_empty_or_self_id(tmp_path):
    open_issues = [{
        "number": 50,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"],
        "body_excerpt": "Big feature",
    }]
    issue_obj = {
        "number": 50,
        "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"],
        "body": "Big feature\n",
    }
    proposal = {
        "issues": [{"number": 50, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Split."}],
        "new_issues": [
            {"title": "Slice 1", "body": "Context 1", "labels": ["size:S"], "parent": 50},
            {"title": "Slice 2", "body": "Context 2", "labels": ["size:S"], "parent": 50},
        ],
        "summary": "split #50",
    }

    # Case 1: gh issue create returns empty string
    empty_stub = STUB.replace(
        'printf \'https://github.com/o/r/issues/%s\\n\' "$n"',
        'true',
    )
    p1, calls1, _, out1 = _run_triage(
        tmp_path / "empty", proposal, open_issues, issue_obj, stub=empty_stub, expect_ok=False
    )
    assert p1.returncode != 0
    assert "refusing to apply epic to #50" in p1.stderr
    assert "refusing to apply epic to #50" in (out1 / "step-error.txt").read_text()
    assert not any(c.startswith("issue edit 50") for c in calls1)

    # Case 2: gh issue create returns self-issue ID (#50)
    self_stub = STUB.replace(
        'printf \'https://github.com/o/r/issues/%s\\n\' "$n"',
        'printf \'https://github.com/o/r/issues/50\\n\'',
    )
    p2, calls2, _, out2 = _run_triage(
        tmp_path / "self", proposal, open_issues, issue_obj, stub=self_stub, expect_ok=False
    )
    assert p2.returncode != 0
    assert "refusing to apply epic to #50" in p2.stderr
    assert "refusing to apply epic to #50" in (out2 / "step-error.txt").read_text()
    assert not any(c.startswith("issue edit 50") for c in calls2)


def test_apply_triage_refuses_epic_on_duplicate_child_ids_without_partial_edits(tmp_path):
    open_issues = [
        {"number": 49, "authorAssociation": "OWNER", "labels": ["bug"], "body_excerpt": "Other"},
        {"number": 50, "authorAssociation": "OWNER",
         "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"], "body_excerpt": "Big"},
    ]
    issue_obj = {
        "number": 50, "authorAssociation": "OWNER",
        "labels": ["feature", "priority:2", "risk:low", "size:L", "status:backlog"], "body": "Big\n",
    }
    proposal = {
        "issues": [
            {"number": 49, "labels_add": ["size:S"], "labels_remove": [], "comment": None},
            {"number": 50, "labels_add": ["epic"], "labels_remove": ["status:backlog"], "comment": "Split."},
        ],
        "new_issues": [
            {"title": "Same title", "body": "Context 1", "labels": ["size:S"], "parent": 50},
            {"title": "Same title", "body": "Context 2", "labels": ["size:S"], "parent": 50},
        ],
        "summary": "split #50",
    }
    dup_stub = STUB.replace(
        'printf \'https://github.com/o/r/issues/%s\\n\' "$n"',
        'printf \'https://github.com/o/r/issues/301\\n\'',
    )
    p, calls, _, out = _run_triage(tmp_path / "dup", proposal, open_issues, issue_obj, stub=dup_stub, expect_ok=False)
    assert p.returncode != 0
    assert "only 1 new child issue(s) created (need >= 2)" in (out / "step-error.txt").read_text()
    assert not any(c.startswith("issue edit 49") or c.startswith("issue edit 50") for c in calls)
