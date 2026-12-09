"""scripts/apply-proposal.sh builder implement: verify run_checks before opening ready vs draft PR."""
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_LOG"
if [ "$1 $2" = "pr list" ]; then exit 0; fi
if [ "$1 $2" = "pr create" ]; then
  while [ $# -gt 0 ]; do
    if [ "$1" = "--body-file" ]; then cp "$2" "$STUB_PR_BODY"; fi
    shift
  done
  echo 'https://github.com/o/r/pull/55'
  exit 0
fi
exit 0
"""


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@e", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def make_env(tmp_path, tool_calls):
    origin = tmp_path / "origin.git"
    git("init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    work = tmp_path / "work"
    git("clone", "-q", str(origin), str(work), cwd=tmp_path)
    git("checkout", "-q", "-b", "main", cwd=work)
    (work / "a.txt").write_text("a\n")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "init", cwd=work)
    git("push", "-q", "origin", "main", cwd=work)
    git("checkout", "-q", "-b", "feat/100-x", cwd=work)
    (work / "b.txt").write_text("b\n")
    git("add", "-A", cwd=work)
    git("commit", "-q", "-m", "impl", cwd=work)

    inputs, out, bindir = tmp_path / "inputs", tmp_path / "out", tmp_path / "bin"
    for d in (inputs, out, bindir):
        d.mkdir()
    (inputs / "factory.json").write_text(json.dumps({
        "dark_paths": ["docs/**"], "toolchain": {"checks": [{"name": "test", "run": "npm test"}]}}))
    (inputs / "branch.txt").write_text("feat/100-x")
    (out / "proposal.json").write_text(json.dumps({
        "branch": "feat/100-x", "title": "Add x (#100)", "body": "Summary\n\nCloses #100",
        "files": ["b.txt"], "checks_passed": True, "notes": "", "findings_md": None}))
    (out / "result.json").write_text(json.dumps({"tool_calls": tool_calls}))
    (bindir / "gh").write_text(STUB)
    (bindir / "gh").chmod(0o755)
    cfg = json.loads((ROOT / "factory.config.json").read_text())
    cfg["target"]["default_branch"] = "main"
    (tmp_path / "factory.config.json").write_text(json.dumps(cfg))
    (tmp_path / "calls.log").touch()
    return {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "STUB_PR_BODY": str(tmp_path / "pr_body.md"),
        "GH_RETRY_BASE": "0",
        "GH_TOKEN": "x",
        "CONFIG": str(tmp_path / "factory.config.json"),
        "TARGET_REPO": "o/r",
        "OUT_DIR": str(out),
        "WORK_DIR": str(work),
        "INPUTS_DIR": str(inputs),
        "RUN_ID": "run-impl-1",
        "ISSUE": "100",
    }


def test_implement_verified_checks_opens_ready_pr(tmp_path):
    env = make_env(tmp_path, [{"name": "run_checks", "status": "ok", "target": "pass"}])
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "implement"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    create = next(c for c in calls if c.startswith("pr create"))
    assert "--draft" not in create
    assert "opened as draft" not in (tmp_path / "pr_body.md").read_text()


def test_implement_unverified_checks_forces_draft_and_notes_why(tmp_path):
    env = make_env(tmp_path, [{"name": "read_file", "status": "ok", "target": "a.txt"}])
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "implement"], cwd=ROOT, env=env,
                       capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert "opening as draft" in p.stderr
    calls = (tmp_path / "calls.log").read_text().splitlines()
    create = next(c for c in calls if c.startswith("pr create"))
    assert "--draft" in create
    assert "opened as draft because checks were not verified (run_checks was not called)" in (
        tmp_path / "pr_body.md").read_text()
