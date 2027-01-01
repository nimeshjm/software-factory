"""Unit tests for untested scripts/apply-proposal.sh handlers:
apply_security, apply_implement (spike path), apply_verify, apply_incident, and do_ci_fix.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

GH_STUB = """#!/usr/bin/env bash
printf '%s\\n' "$*" >>"$STUB_LOG"
case "$1 $2" in
  "issue create")
    n=$(cat "$STUB_NEXT")
    echo $((n + 1)) >"$STUB_NEXT"
    prev=""
    for a in "$@"; do
      if [ "$prev" = "--body-file" ]; then cp "$a" "$STUB_DIR/issue_${n}.md"; fi
      prev="$a"
    done
    printf 'https://github.com/o/r/issues/%s\\n' "$n"
    exit 0
    ;;
  "issue view")
    if [[ "$*" == *"--jq .state"* ]]; then
      printf '%s\\n' "${STUB_ISSUE_STATE:-OPEN}"
    else
      cat "${STUB_COMMENTS:-/dev/null}"
    fi
    exit 0
    ;;
  "api "*)
    if [[ "$*" == *"/comments" ]] && [[ "$*" != *"-X"* ]]; then
      printf '%s\\n' "${STUB_EXISTING_COMMENTS:-[]}"
      exit 0
    fi
    if [[ "$*" == *"-X POST"* ]] || [[ "$*" == *"-X PATCH"* ]]; then
      prev=""
      for a in "$@"; do
        if [ "$prev" = "-F" ] && [[ "$a" == body=@* ]]; then cp "${a#body=@}" "$STUB_LAST_COMMENT"; fi
        prev="$a"
      done
      printf '{"id": 1}\\n'
      exit 0
    fi
    printf '[]\\n'
    exit 0
    ;;
esac
exit 0
"""


def _setup(tmp_path: Path, profile: dict | None = None) -> tuple[Path, Path, Path, dict[str, str]]:
    inputs = tmp_path / "inputs"
    out = tmp_path / "out"
    work = tmp_path / "work"
    bindir = tmp_path / "bin"
    stub_dir = tmp_path / "stubs"
    for d in (inputs, out, work, bindir, stub_dir):
        d.mkdir()
    (bindir / "gh").write_text(GH_STUB, encoding="utf-8")
    (bindir / "gh").chmod(0o755)
    (tmp_path / "calls.log").touch()
    (tmp_path / "next_id").write_text("501\n", encoding="utf-8")
    (inputs / "factory.json").write_text(json.dumps(profile or {}), encoding="utf-8")
    cfg = json.loads((ROOT / "factory.config.json").read_text(encoding="utf-8"))
    cfg["target"]["default_branch"] = "main"
    (tmp_path / "factory.config.json").write_text(json.dumps(cfg), encoding="utf-8")
    env = {
        **os.environ,
        "TMPDIR": str(tmp_path),
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        "STUB_NEXT": str(tmp_path / "next_id"),
        "STUB_DIR": str(stub_dir),
        "STUB_LAST_COMMENT": str(tmp_path / "comment.md"),
        "STUB_EXISTING_COMMENTS": "[]",
        "GH_RETRY_BASE": "0",
        "GH_TOKEN": "x",
        "CONFIG": str(tmp_path / "factory.config.json"),
        "TARGET_REPO": "o/r",
        "OUT_DIR": str(out),
        "WORK_DIR": str(work),
        "INPUTS_DIR": str(inputs),
        "RUN_ID": "run-extra-1",
    }
    return inputs, out, work, env


def _sha12(sig: str) -> str:
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:12]


# --- apply_security ---------------------------------------------------------


def test_apply_security_creates_capped_issues_overrides_priority_and_closes_resolved(tmp_path: Path) -> None:
    profile = {"lit_dependencies": ["critical-pkg"]}
    inputs, out, _, env = _setup(tmp_path, profile)
    sec_sig = "secret_scanning:tok_type"
    dep_indirect = "dependabot:npm:lodash"
    dep_lit = "dependabot:npm:critical-pkg"
    dep_open_pr = "dependabot:npm:has-pr"
    cs_sigs = [f"code_scanning:rule-{i}:src/f{i}.ts" for i in range(6)]
    (inputs / "security.json").write_text(json.dumps({
        "feeds": {
            "code_scanning": {"available": True},
            "dependabot": {"available": True},
            "secret_scanning": {"available": True},
        },
        "code_scanning": [
            {"signature": s, "security_severity": "low"} for s in cs_sigs
        ],
        "dependabot": [
            {"signature": dep_indirect, "max_severity": "high", "relationship": "indirect", "package": "lodash", "open_pr": None},
            {"signature": dep_lit, "max_severity": "medium", "relationship": "direct", "package": "critical-pkg", "open_pr": None},
            {"signature": dep_open_pr, "max_severity": "critical", "relationship": "direct", "package": "has-pr", "open_pr": 99},
        ],
        "secret_scanning": {
            "count": 1,
            "types": [{"signature": sec_sig, "secret_type": "tok_type"}],
        },
        "tracked_issues": [
            {"number": 77, "title": "old", "labels": ["bug", "security"], "marker_hash": "000000000000", "signature": None},
            {"number": 88, "title": "still open", "labels": ["bug", "security"], "marker_hash": _sha12(cs_sigs[0]), "signature": cs_sigs[0]},
        ],
    }), encoding="utf-8")
    (out / "proposal.json").write_text(json.dumps({
        "summary": "sec",
        "findings": [
            {"source": "code_scanning", "signature": cs_sigs[0], "alert_numbers": [1], "title": "dup tracked", "body": "b", "priority": 1, "labels": [], "existing_issue": None},
            {"source": "dependabot", "signature": dep_open_pr, "alert_numbers": [2], "title": "has pr", "body": "b", "priority": 1, "labels": [], "existing_issue": None},
            {"source": "secret_scanning", "signature": sec_sig, "alert_numbers": [], "title": "secret", "body": "b", "priority": 3, "labels": [], "existing_issue": None},
            {"source": "dependabot", "signature": dep_indirect, "alert_numbers": [3], "title": "indirect", "body": "b", "priority": 3, "labels": [], "existing_issue": None},
            {"source": "dependabot", "signature": dep_lit, "alert_numbers": [4], "title": "lit", "body": "b", "priority": 3, "labels": [], "existing_issue": None},
            {"source": "code_scanning", "signature": cs_sigs[1], "alert_numbers": [5], "title": "cs1", "body": "b", "priority": 1, "labels": [], "existing_issue": None},
            {"source": "code_scanning", "signature": cs_sigs[2], "alert_numbers": [6], "title": "cs2", "body": "b", "priority": 1, "labels": [], "existing_issue": None},
            {"source": "code_scanning", "signature": cs_sigs[3], "alert_numbers": [7], "title": "cs3 capped", "body": "b", "priority": 1, "labels": [], "existing_issue": None},
        ],
        "resolved": [
            {"issue": 77, "signature": "old:sig", "note": "Alert resolved on main."},
            {"issue": 88, "signature": cs_sigs[0], "note": "Should be skipped."},
        ],
    }), encoding="utf-8")

    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "security-triage", "triage"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    creates = [c for c in calls if c.startswith("issue create")]
    # Exactly 5 new issues (cap), excluding tracked cs_sigs[0], open_pr, and 6th finding cs_sigs[3].
    assert len(creates) == 5, creates
    # secret_scanning forced priority:1 + needs-human + risk:high + factory:accepted
    assert "priority:1" in creates[0] and "needs-human" in creates[0] and "risk:high" in creates[0] and "factory:accepted" in creates[0]
    # indirect dependabot forced priority:1 + needs-human
    assert "priority:1" in creates[1] and "needs-human" in creates[1]
    # lit_dependencies forced priority:2 (medium) + needs-human
    assert "priority:2" in creates[2] and "needs-human" in creates[2]
    # low code_scanning overridden from priority:1 -> priority:3
    assert "priority:3" in creates[3] and "needs-human" not in creates[3]
    # Only #77 closed; #88 skipped because signature != null
    assert any("issue close 77" in c for c in calls)
    assert not any("issue close 88" in c for c in calls)
    assert "<!-- factory:security:resolved -->" in (tmp_path / "comment.md").read_text(encoding="utf-8")


# --- apply_implement (spike path) -------------------------------------------


def test_apply_implement_spike_posts_evidence_and_closes_issue(tmp_path: Path) -> None:
    inputs, out, _, env = _setup(tmp_path, {"web": {"allowed_hosts": ["example.com"]}})
    env["ISSUE"] = "42"
    (inputs / "issue.json").write_text(json.dumps({"number": 42, "labels": ["spike"]}), encoding="utf-8")
    (out / "phases" / "research").mkdir(parents=True)
    (out / "phases" / "research" / "result.json").write_text(json.dumps({
        "tool_calls": [
            {"name": "fetch_url", "target": "https://example.com/api", "status": "ok", "http_status": 200},
        ],
    }), encoding="utf-8")
    (out / "proposal.json").write_text(json.dumps({
        "branch": "feat/42-spike",
        "title": "Spike",
        "body": "Closes #42",
        "files": [],
        "checks_passed": True,
        "notes": "",
        "findings_md": "### Check\nFetched https://example.com/api and observed HTTP status 200.",
    }), encoding="utf-8")

    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "implement"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    comment = (tmp_path / "comment.md").read_text(encoding="utf-8")
    assert "<!-- factory:findings -->" in comment
    assert "## Evidence (recorded by the pipeline)" in comment
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert any("issue close 42" in c for c in calls)


def test_apply_implement_spike_rejects_fabricated_http_status(tmp_path: Path) -> None:
    inputs, out, _, env = _setup(tmp_path, {"web": {"allowed_hosts": ["example.com"]}})
    env["ISSUE"] = "42"
    (inputs / "issue.json").write_text(json.dumps({"number": 42, "labels": ["spike"]}), encoding="utf-8")
    (out / "phases" / "research").mkdir(parents=True)
    (out / "phases" / "research" / "result.json").write_text(json.dumps({
        "tool_calls": [
            {"name": "fetch_url", "target": "https://example.com/api", "status": "ok", "http_status": 200},
        ],
    }), encoding="utf-8")
    (out / "proposal.json").write_text(json.dumps({
        "branch": "feat/42-spike",
        "title": "Spike",
        "body": "Closes #42",
        "files": [],
        "checks_passed": True,
        "notes": "",
        "findings_md": "### Check\nFetched https://example.com/api and got HTTP status 404.",
    }), encoding="utf-8")

    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "builder", "implement"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode != 0
    assert "unfetched sources" in (out / "step-error.txt").read_text(encoding="utf-8")


# --- apply_verify -----------------------------------------------------------


def test_apply_verify_fail_opens_size_s_bug_and_pass_only_comments(tmp_path: Path) -> None:
    _, out, _, env = _setup(tmp_path)
    env["PR"] = "12"
    (out / "proposal.json").write_text(json.dumps({
        "outcome": "fail",
        "evidence_md": "smoke failed",
        "bug": {"title": "Home 500", "body": "boom", "labels": ["priority:1"]},
        "pr_comment": "Failed smoke",
    }), encoding="utf-8")
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "verifier", "verify"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    creates = [c for c in calls if c.startswith("issue create")]
    assert len(creates) == 1
    assert "size:S" in creates[0] and "factory:accepted" in creates[0] and "bug" in creates[0]
    assert "Filed #501" in (tmp_path / "comment.md").read_text(encoding="utf-8")

    # Pass outcome opens no bug.
    (tmp_path / "calls.log").write_text("", encoding="utf-8")
    (out / "proposal.json").write_text(json.dumps({
        "outcome": "pass",
        "evidence_md": "all good",
        "bug": None,
        "pr_comment": "Verified OK",
    }), encoding="utf-8")
    p2 = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "verifier", "verify"],
                        cwd=ROOT, env=env, capture_output=True, text=True)
    assert p2.returncode == 0, p2.stderr
    calls2 = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert not any(c.startswith("issue create") for c in calls2)
    assert "<!-- factory:verify -->" in (tmp_path / "comment.md").read_text(encoding="utf-8")


# --- apply_incident ---------------------------------------------------------


def test_apply_incident_caps_at_five_and_skips_existing(tmp_path: Path) -> None:
    _, out, _, env = _setup(tmp_path)
    incidents = [
        {"signature": f"err-{i}", "title": f"Err {i}", "body": "b", "priority": 2, "labels": [], "existing_issue": None}
        for i in range(7)
    ]
    incidents[0]["existing_issue"] = 19
    (out / "proposal.json").write_text(json.dumps({"summary": "inc", "incidents": incidents}), encoding="utf-8")
    p = subprocess.run([str(ROOT / "scripts/apply-proposal.sh"), "incident-responder", "respond"],
                       cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    creates = [c for c in calls if c.startswith("issue create")]
    # Count capped at 5 items, index 0 skipped (existing_issue=19) -> 4 issues created.
    assert len(creates) == 4, creates
    assert all("factory:accepted" in c and "priority:2" in c for c in creates)
    assert "<!-- factory:incident:" in (tmp_path / "stubs" / "issue_501.md").read_text(encoding="utf-8")


# --- do_ci_fix --------------------------------------------------------------


def test_do_ci_fix_without_format_labels_needs_human(tmp_path: Path) -> None:
    inputs, _, _, env = _setup(tmp_path, {"toolchain": {"format": None}})
    prop = tmp_path / "prop.json"
    fresh = tmp_path / "fresh.json"
    prop.write_text(json.dumps({"ci_fix": {"attempted": True, "commit_message": "fmt"}}), encoding="utf-8")
    fresh.write_text(json.dumps({"headRefName": "feat/10-abc"}), encoding="utf-8")
    snippet = f"""
set -euo pipefail
source scripts/lib.sh
TMP="{tmp_path}/tmp"; mkdir -p "$TMP"; PR=10
eval "$(sed -n '/^do_ci_fix() {{/,/^}}/p' scripts/apply-proposal.sh)"
do_ci_fix "{prop}" "{fresh}"
"""
    p = subprocess.run(["bash", "-c", snippet], cwd=ROOT, env=env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert any("pr edit 10" in c and "--add-label needs-human" in c for c in calls)


def test_do_ci_fix_commits_pushes_and_labels_when_format_changes_tree(tmp_path: Path) -> None:
    inputs, _, work, env = _setup(tmp_path, {"toolchain": {"format": "echo formatted > a.txt"}})
    git_env = {**env, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
    subprocess.run(["git", "init", "-b", "feat/10-abc", str(work)], check=True, env=git_env, capture_output=True)
    (work / "a.txt").write_text("raw\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(work), "add", "."], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "-C", str(work), "commit", "-m", "init"], check=True, env=git_env, capture_output=True)

    prop = tmp_path / "prop.json"
    fresh = tmp_path / "fresh.json"
    prop.write_text(json.dumps({"ci_fix": {"attempted": True, "commit_message": "apply prettier"}}), encoding="utf-8")
    fresh.write_text(json.dumps({"headRefName": "feat/10-abc"}), encoding="utf-8")
    snippet = f"""
set -euo pipefail
source scripts/lib.sh
TMP="{tmp_path}/tmp"; mkdir -p "$TMP"; PR=10; APP_SLUG=test-bot
guard_diff() {{ :; }}
git_auth() {{ printf 'git_auth %s\\n' "$*" >>"$STUB_LOG"; }}
eval "$(sed -n '/^do_ci_fix() {{/,/^}}/p' scripts/apply-proposal.sh)"
do_ci_fix "{prop}" "{fresh}"
"""
    p = subprocess.run(["bash", "-c", snippet], cwd=ROOT, env=git_env, capture_output=True, text=True)
    assert p.returncode == 0, p.stderr
    msg = subprocess.run(["git", "-C", str(work), "log", "-1", "--format=%s"], check=True, text=True, capture_output=True, env=git_env).stdout.strip()
    assert msg == "[ci-fix] apply prettier"
    calls = (tmp_path / "calls.log").read_text(encoding="utf-8").splitlines()
    assert any("git_auth" in c and "push origin HEAD:refs/heads/feat/10-abc" in c for c in calls)
    assert any("pr edit 10" in c and "--add-label ci-fix:attempted" in c for c in calls)
