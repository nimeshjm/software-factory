"""scripts/apply-proposal.sh builder plan: automatic recursive split into size:S child issues."""
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Stub gh: logs calls, records created issue bodies/labels, answers issue list/comments as empty.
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
  if [[ "$*" == *" -F body=@"* ]]; then
    for a in "$@"; do
      case "$a" in body=@*) cp "${a#body=@}" "$STUB_COMMENT" ;; esac
    done
    echo '{}'
    exit 0
  fi
  echo '[]'
  exit 0
fi
exit 0
"""


def test_apply_plan_split_creates_size_s_children_and_marks_parent_epic(tmp_path):
    inputs, out, bindir, stub_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin", tmp_path / "stubs"
    for d in (inputs, out, bindir, stub_dir):
        d.mkdir()
    (bindir / "gh").write_text(STUB)
    (bindir / "gh").chmod(0o755)
    (tmp_path / "next_id").write_text("201\n")
    (tmp_path / "calls.log").touch()

    (inputs / "factory.json").write_text(json.dumps({"plan_review": {"hold_on": ["risk:high"]}}))
    (inputs / "issue.json").write_text(json.dumps({
        "number": 100,
        "authorAssociation": "OWNER",
        "labels": ["enhancement", "priority:2", "risk:high", "size:M", "plan:approved", "status:plan-review"],
        "body": "Parent story.\n",
    }))
    (out / "proposal.json").write_text(json.dumps({
        "plan_md": "Split #100 into two size:S vertical slices.",
        "files": [],
        "steps": [],
        "risk_notes": [],
        "needs_human": False,
        "split_issues": [
            {
                "title": "Slice 1: cost units",
                "body": "Context: part 1.\nDepends on: none",
                "labels": ["enhancement", "size:M", "factory:accepted"],
            },
            {
                "title": "Slice 2: schema emitters",
                "body": "Context: part 2.\nDepends on {child:1}",
                "labels": ["enhancement", "size:L", "needs-human"],
            },
        ],
    }))

    env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir),
        "STUB_COMMENT": str(tmp_path / "plan_comment.md"),
        "GH_RETRY_BASE": "0",
        "GH_TOKEN": "x",
        "TARGET_REPO": "o/r",
        "OUT_DIR": str(out),
        "INPUTS_DIR": str(inputs),
        "WORK_DIR": str(tmp_path / "work"),
        "RUN_ID": "run-split-1",
        "ISSUE": "100",
    }
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "plan"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()

    creates = [c for c in calls if c.startswith("issue create")]
    assert len(creates) == 2
    for c in creates:
        assert "size:S" in c
        assert "size:M" not in c and "size:L" not in c and "needs-human" not in c
        assert "status:backlog" in c
        assert "priority:2" in c and "risk:high" in c and "enhancement" in c
        assert "factory:accepted" in c

    c1 = (stub_dir / "child_201.md").read_text()
    c2 = (stub_dir / "child_202.md").read_text()
    assert "Part of #100" in c1 and "<!-- factory:split-depth 1 -->" in c1
    assert "Depends on #201" in c2 and "Part of #100" in c2 and "<!-- factory:split-depth 1 -->" in c2

    edits = [c for c in calls if c.startswith("issue edit 100")]
    assert any("--add-label epic" in c and "--remove-label status:backlog,status:plan-review,status:in-progress,plan:approved" in c for c in edits)

    comment = (tmp_path / "plan_comment.md").read_text()
    assert "| Gate | split into 2 size:S child issues: #201, #202 |" in comment
    assert '<!-- factory:plan-files {"files":[]} -->' in comment


def test_apply_plan_split_needs_human_creates_no_children_and_keeps_off_epic(tmp_path):
    inputs, out, bindir, stub_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin", tmp_path / "stubs"
    for d in (inputs, out, bindir, stub_dir):
        d.mkdir()
    (bindir / "gh").write_text(STUB)
    (bindir / "gh").chmod(0o755)
    (tmp_path / "next_id").write_text("201\n")
    (tmp_path / "calls.log").touch()
    (inputs / "factory.json").write_text(json.dumps({"plan_review": {"hold_on": ["risk:high"]}}))
    (inputs / "issue.json").write_text(json.dumps({
        "number": 100, "authorAssociation": "OWNER", "labels": ["enhancement", "risk:high"], "body": "Parent",
    }))
    (out / "proposal.json").write_text(json.dumps({
        "plan_md": "Needs human clarification before splitting.",
        "files": [], "steps": [], "risk_notes": ["unclear scope"], "needs_human": True,
        "split_issues": [
            {"title": "Slice 1", "body": "a", "labels": ["size:S"]},
            {"title": "Slice 2", "body": "b", "labels": ["size:S"]},
        ],
    }))
    env = {
        **os.environ, "TMPDIR": str(tmp_path), "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"), "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir), "STUB_COMMENT": str(tmp_path / "plan_comment.md"),
        "GH_RETRY_BASE": "0", "GH_TOKEN": "x", "TARGET_REPO": "o/r",
        "OUT_DIR": str(out), "INPUTS_DIR": str(inputs), "WORK_DIR": str(tmp_path / "work"),
        "RUN_ID": "run-split-nh", "ISSUE": "100",
    }
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "plan"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert not any(c.startswith("issue create") for c in calls)
    assert any("issue edit 100" in c and "--add-label status:plan-review,needs-human" in c and "epic" not in c for c in calls)


def test_apply_plan_split_untrusted_parent_and_unresolved_child_ref(tmp_path):
    inputs, out, bindir, stub_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin", tmp_path / "stubs"
    for d in (inputs, out, bindir, stub_dir):
        d.mkdir()
    (bindir / "gh").write_text(STUB)
    (bindir / "gh").chmod(0o755)
    (tmp_path / "next_id").write_text("301\n")
    (tmp_path / "calls.log").touch()
    (inputs / "factory.json").write_text(json.dumps({}))
    (inputs / "issue.json").write_text(json.dumps({
        "number": 100, "authorAssociation": "NONE", "labels": ["feature", "priority:3"], "body": "",
    }))
    (out / "proposal.json").write_text(json.dumps({
        "plan_md": "Split", "files": [], "steps": [], "risk_notes": [], "needs_human": False,
        "split_issues": [
            {"title": "Slice 1", "body": "Depends on {child:9}", "labels": ["size:S"]},
            {"title": "Slice 2", "body": "Depends on {child:1}", "labels": ["size:S"]},
        ],
    }))
    env = {
        **os.environ, "TMPDIR": str(tmp_path), "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"), "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir), "STUB_COMMENT": str(tmp_path / "plan_comment.md"),
        "GH_RETRY_BASE": "0", "GH_TOKEN": "x", "TARGET_REPO": "o/r",
        "OUT_DIR": str(out), "INPUTS_DIR": str(inputs), "WORK_DIR": str(tmp_path / "work"),
        "RUN_ID": "run-split-untrusted", "ISSUE": "100",
    }
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "plan"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    creates = [c for c in calls if c.startswith("issue create")]
    assert len(creates) == 2 and all("factory:accepted" not in c for c in creates)
    assert "Depends on (unresolved)" in (stub_dir / "child_301.md").read_text()
    assert "Depends on #301" in (stub_dir / "child_302.md").read_text()


def test_apply_plan_split_refuses_epic_when_duplicate_child_id_created(tmp_path):
    inputs, out, bindir, stub_dir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin", tmp_path / "stubs"
    for d in (inputs, out, bindir, stub_dir):
        d.mkdir()
    dup_stub = STUB.replace(
        'printf \'https://github.com/o/r/issues/%s\\n\' "$n"',
        'printf \'https://github.com/o/r/issues/301\\n\'',
    )
    (bindir / "gh").write_text(dup_stub)
    (bindir / "gh").chmod(0o755)
    (tmp_path / "next_id").write_text("301\n")
    (tmp_path / "calls.log").touch()
    (inputs / "factory.json").write_text(json.dumps({}))
    (inputs / "issue.json").write_text(json.dumps({
        "number": 100, "authorAssociation": "OWNER", "labels": ["feature", "priority:2"], "body": "",
    }))
    (out / "proposal.json").write_text(json.dumps({
        "plan_md": "Split", "files": [], "steps": [], "risk_notes": [], "needs_human": False,
        "split_issues": [
            {"title": "Slice 1", "body": "a", "labels": ["size:S"]},
            {"title": "Slice 1", "body": "b", "labels": ["size:S"]},
        ],
    }))
    env = {
        **os.environ, "TMPDIR": str(tmp_path), "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"), "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir), "STUB_COMMENT": str(tmp_path / "plan_comment.md"),
        "GH_RETRY_BASE": "0", "GH_TOKEN": "x", "TARGET_REPO": "o/r",
        "OUT_DIR": str(out), "INPUTS_DIR": str(inputs), "WORK_DIR": str(tmp_path / "work"),
        "RUN_ID": "run-split-dup", "ISSUE": "100",
    }
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "plan"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode != 0
    assert "only 1 new child issue(s) created (need >= 2)" in (out / "step-error.txt").read_text()
    calls = (tmp_path / "calls.log").read_text().splitlines()
    assert not any(c.startswith("issue edit 100") for c in calls)
