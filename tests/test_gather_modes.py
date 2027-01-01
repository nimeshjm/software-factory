"""Unit tests for scripts/gather-inputs.sh (context, security), scripts/run-phases.sh, and smoke/to-smoke-json.mjs."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha12(sig: str) -> str:
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]


def test_gather_context_extracts_default_branch_files_and_skills_respecting_caps(tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    git_env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "clone", str(origin), str(work)], check=True, env=git_env, capture_output=True)
    (work / "AGENTS.md").write_text("main agents\n", encoding="utf-8")
    (work / "skills" / "good-skill").mkdir(parents=True)
    (work / "skills" / "good-skill" / "SKILL.md").write_text("short skill\n", encoding="utf-8")
    (work / "skills" / "BAD_SLUG").mkdir(parents=True)
    (work / "skills" / "BAD_SLUG" / "SKILL.md").write_text("bad slug\n", encoding="utf-8")
    (work / "skills" / "too-big").mkdir(parents=True)
    (work / "skills" / "too-big" / "SKILL.md").write_text("x" * 200, encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "init"], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "push", "-u", "origin", "main"], check=True, env=git_env, capture_output=True)
    # Dirty working tree must NOT leak into context (must read origin/main).
    (work / "AGENTS.md").write_text("dirty pr head\n", encoding="utf-8")

    (inputs / "factory.json").write_text(json.dumps({
        "context_files": ["AGENTS.md"],
        "skills": {"paths": ["skills/*/SKILL.md"], "max_skills_chars": 50},
    }), encoding="utf-8")
    env = {
        **git_env,
        "AGENT": "builder",
        "WORK_DIR": str(work),
        "INPUTS_DIR": str(inputs),
        "DEFAULT_BRANCH": "main",
    }
    p = subprocess.run([str(ROOT / "scripts/gather-inputs.sh"), "context"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert (inputs / "context" / "AGENTS.md").read_text(encoding="utf-8") == "main agents\n"
    assert (inputs / "skills" / "good-skill" / "SKILL.md").read_text(encoding="utf-8") == "short skill\n"
    assert not (inputs / "skills" / "BAD_SLUG").exists()
    assert not (inputs / "skills" / "too-big").exists()


def test_gather_security_groups_dependabot_and_handles_unavailable_feed(tmp_path: Path) -> None:
    inputs = tmp_path / "inputs"
    bindir = tmp_path / "bin"
    inputs.mkdir()
    bindir.mkdir()
    gh_stub = """#!/usr/bin/env bash
if [[ "$*" == *"code-scanning/alerts"* ]]; then
  echo 'gh: Disabled (HTTP 403)' >&2
  exit 1
fi
if [[ "$*" == *"dependabot/alerts"* ]]; then
  cat "$STUB_DEP"
  exit 0
fi
if [[ "$*" == *"secret-scanning/alerts"* ]]; then
  echo '[]'
  exit 0
fi
if [[ "$*" == *"pr list"* ]]; then
  echo '[{"number":55,"headRefName":"dependabot/npm_and_yarn/foo-1.2.3","title":"bump foo"}]'
  exit 0
fi
if [[ "$*" == *"issues?state=open"* ]]; then
  cat "$STUB_ISSUES"
  exit 0
fi
echo '[]'
"""
    (bindir / "gh").write_text(gh_stub, encoding="utf-8")
    (bindir / "gh").chmod(0o755)
    dep = tmp_path / "dep.json"
    dep.write_text(json.dumps([
        {
            "number": 1,
            "dependency": {"package": {"name": "foo", "ecosystem": "npm"}, "manifest_path": "package.json", "relationship": "direct", "scope": "runtime"},
            "security_advisory": {"ghsa_id": "G1", "cve_id": "C1", "severity": "medium", "summary": "s1"},
            "security_vulnerability": {"vulnerable_version_range": "<1.2.3", "first_patched_version": {"identifier": "1.2.3"}},
            "html_url": "https://example.com/1",
            "created_at": "2026-01-01T00:00:00Z",
        },
        {
            "number": 2,
            "dependency": {"package": {"name": "foo", "ecosystem": "npm"}, "manifest_path": "package.json", "relationship": "indirect", "scope": "runtime"},
            "security_advisory": {"ghsa_id": "G2", "cve_id": "C2", "severity": "high", "summary": "s2"},
            "security_vulnerability": {"vulnerable_version_range": "<1.2.3", "first_patched_version": {"identifier": "1.2.3"}},
            "html_url": "https://example.com/2",
            "created_at": "2026-01-02T00:00:00Z",
        },
    ]), encoding="utf-8")
    issues = tmp_path / "issues.json"
    issues.write_text(json.dumps([
        {
            "number": 90,
            "title": "old cs alert",
            "labels": [{"name": "bug"}, {"name": "security"}],
            "body": f"<!-- factory:security:{_sha12('code_scanning:gone:a.ts')} -->",
        },
    ]), encoding="utf-8")
    env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "AGENT": "security-triage",
        "STUB_DEP": str(dep),
        "STUB_ISSUES": str(issues),
        "INPUTS_DIR": str(inputs),
        "TARGET_REPO": "o/r",
        "DEFAULT_BRANCH": "main",
    }
    p = subprocess.run([str(ROOT / "scripts/gather-inputs.sh"), "security"], cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    sec = json.loads((inputs / "security.json").read_text(encoding="utf-8"))
    assert sec["feeds"]["code_scanning"]["available"] is False
    assert sec["feeds"]["code_scanning"]["status"] == 403
    assert len(sec["dependabot"]) == 1
    grp = sec["dependabot"][0]
    assert grp["relationship"] == "indirect"
    assert grp["max_severity"] == "high"
    assert grp["open_pr"] == 55
    assert len(grp["alerts"]) == 2
    # Because code_scanning feed is unavailable, unmatched tracked issue #90 must NOT be marked resolved (signature: null).
    assert sec["tracked_issues"] == []


def test_run_phases_stops_after_plan_on_plan_gate_hold(tmp_path: Path) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "factory.json").write_text("{}", encoding="utf-8")
    (tmp_path / "inputs" / "issue.json").write_text("{}", encoding="utf-8")
    log = tmp_path / "calls.log"
    log.touch()
    uv_stub = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_LOG"
case "$*" in
  *"factory.run"*)
    mkdir -p out
    if [[ "$*" == *"--phase research"* ]]; then
      echo "research notes" >out/research.md
      echo '{"run_id":"r","stop_reason":"end_turn","paid_cost_usd":0}' >out/result.json
      echo '{}' >out/proposal.json
    elif [[ "$*" == *"--phase plan"* ]]; then
      echo "plan notes" >out/plan.md
      echo '{"run_id":"r","stop_reason":"end_turn","paid_cost_usd":0}' >out/result.json
      echo '{"needs_human":true}' >out/proposal.json
    fi
    exit 0
    ;;
  *"factory.policy plan-gate"*)
    echo '{"hold":true,"reasons":["needs_human"]}'
    exit 0
    ;;
esac
exit 0
"""
    (bindir / "uv").write_text(uv_stub, encoding="utf-8")
    (bindir / "uv").chmod(0o755)
    env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(log),
        "AGENT": "builder",
        "PHASES": "research plan implement",
    }
    p = subprocess.run([str(ROOT / "scripts/run-phases.sh")], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    assert (tmp_path / "out" / "phases_ok.txt").read_text(encoding="utf-8").strip() == "research plan"
    assert (tmp_path / "out" / "phases" / "research" / "research.md").is_file()
    assert (tmp_path / "out" / "phases" / "plan" / "plan.md").is_file()
    calls = log.read_text(encoding="utf-8")
    assert "--phase implement" not in calls


def test_smoke_to_smoke_json_handles_nested_suites_ansi_and_empty(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    report.write_text(json.dumps({
        "suites": [{
            "suites": [{
                "specs": [
                    {"title": "GET /", "tests": [{"results": [{"status": "passed"}]}]},
                    {"title": "GET /fail", "tests": [{"results": [{"status": "failed", "error": {"message": "\u001b[31mBoom\u001b[0m\nline2"}}]}]},
                    {"title": "GET /skip", "tests": [{"results": [{"status": "skipped"}]}]},
                ],
            }],
        }],
    }), encoding="utf-8")
    p = subprocess.run(["node", str(ROOT / "smoke/to-smoke-json.mjs"), str(report)], capture_output=True, text=True, check=True)
    out = json.loads(p.stdout)
    assert out["passed"] is False
    assert out["tests"][0] == {"name": "GET /", "status": "passed", "error": None}
    assert out["tests"][1]["status"] == "failed" and out["tests"][1]["error"] == "Boom line2"
    assert out["tests"][2] == {"name": "GET /skip", "status": "skipped", "error": None}

    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"suites": []}), encoding="utf-8")
    p2 = subprocess.run(["node", str(ROOT / "smoke/to-smoke-json.mjs"), str(empty)], capture_output=True, text=True, check=True)
    out2 = json.loads(p2.stdout)
    assert out2 == {"passed": False, "tests": []}
