from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from factory import telemetry
from factory.artifacts import build_diff_patch, build_transcript
from factory.run import main as run_main
from factory.schemas.target_profile import TargetProfile
from factory.scorers import (
    ScoreReport,
    check_no_net_test_deletion,
    check_plan_file_drift,
    grade_run,
    load_scorers,
    parse_scorer_file,
    should_sample,
)
from factory.scorers.__main__ import main as scorers_main

ROOT = Path(__file__).resolve().parent.parent
SCORERS_DIR = ROOT / "scorers"


def _write_scorer(base: Path, slug: str, frontmatter: str, body: str = "Check quality.") -> Path:
    d = base / slug
    d.mkdir(parents=True, exist_ok=True)
    p = d / "scorer.md"
    p.write_text(f"---\n{frontmatter}\n---\n{body}\n", encoding="utf-8")
    return p


def _init_git_repo(repo: Path) -> str:
    repo.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, env=env, capture_output=True)
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, env=env, capture_output=True)
    return subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, text=True, capture_output=True, env=env
    ).stdout.strip()


def test_starter_scorers_validate():
    specs = load_scorers(SCORERS_DIR)
    assert {s.slug for s in specs} == {"test-quality", "plan-adherence", "run-efficiency"}
    by_slug = {s.slug: s for s in specs}
    assert by_slug["test-quality"].deterministic_checks == ["no_net_test_deletion", "red_test_before_impl"]
    assert by_slug["plan-adherence"].deterministic_checks == ["plan_file_drift"]
    assert by_slug["run-efficiency"].sampling_rate == 0.5
    assert all(s.model == "cheap" for s in specs)


def test_scorer_schema_rejects_invalid_frontmatter(tmp_path):
    bad_sampling = _write_scorer(
        tmp_path,
        "bad-sampling",
        "slug: bad-sampling\ndescription: x\ntargets: {agents: [builder], phases: [implement]}\n"
        "sampling_rate: 1.5\nlabels: [{name: ok, score: 1.0}, {name: bad, score: 0.0}]",
    )
    with pytest.raises(ValueError):
        parse_scorer_file(bad_sampling)

    extra_key = _write_scorer(
        tmp_path,
        "extra-key",
        "slug: extra-key\ndescription: x\ntargets: {agents: [builder], phases: [implement]}\n"
        "unknown_field: 1\nlabels: [{name: ok, score: 1.0}, {name: bad, score: 0.0}]",
    )
    with pytest.raises(ValueError):
        parse_scorer_file(extra_key)

    dup_label = _write_scorer(
        tmp_path,
        "dup-label",
        "slug: dup-label\ndescription: x\ntargets: {agents: [builder], phases: [implement]}\n"
        "labels: [{name: Pass, score: 1.0}, {name: pass, score: 0.5}]",
    )
    with pytest.raises(ValueError):
        parse_scorer_file(dup_label)

    mismatch_dir = _write_scorer(
        tmp_path,
        "dir-name",
        "slug: other-name\ndescription: x\ntargets: {agents: [builder], phases: [implement]}\n"
        "labels: [{name: ok, score: 1.0}, {name: bad, score: 0.0}]",
    )
    with pytest.raises(ValueError, match="does not match directory name"):
        parse_scorer_file(mismatch_dir)


def test_transcript_and_diff_secret_scrubbing_and_bounds(tmp_path):
    profile = TargetProfile.model_validate({"secrets": {"patterns": [r"CUSTOM_SECRET_[A-Z0-9]+"]}})
    baseline_tok = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
    custom_tok = "CUSTOM_SECRET_XYZ99"
    messages = [
        {"role": "user", "content": [{"text": f"hello {baseline_tok}"}]},
        {
            "role": "assistant",
            "content": [
                {"reasoningContent": {"signature": "secret-sig-123", "text": "private thought"}},
                {"toolUse": {"toolUseId": "t1", "name": "read_file", "input": {"path": "a.py", "tok": custom_tok}}},
            ],
        },
        {
            "role": "user",
            "content": [
                {"toolResult": {"toolUseId": "t1", "status": "success", "content": [{"text": "X" * 5000 + f" {custom_tok}"}]}},
            ],
        },
    ]
    tr = build_transcript(messages, run_id="r1", agent="builder", phase="implement", profile=profile)
    blob = json.dumps(tr)
    assert baseline_tok not in blob
    assert custom_tok not in blob
    assert "secret-sig-123" not in blob
    assert "[REDACTED]" in blob

    # Bounds test
    big_msgs = [{"role": "user", "content": [{"text": "A" * 1000}]} for _ in range(30)]
    bounded = build_transcript(big_msgs, run_id="r2", agent="builder", phase="implement", max_chars=2500)
    bounded_blob = json.dumps(bounded, separators=(",", ":"))
    assert len(bounded_blob) <= 2500
    assert any(t["role"] == "system" and t["items"][0]["type"] == "truncated" for t in bounded["turns"])

    # Diff scrubbing and truncation
    repo = tmp_path / "repo"
    base_sha = _init_git_repo(repo)
    (repo / "src" / "app.py").write_text(f"x = '{baseline_tok}'\ny = '{custom_tok}'\n" + ("# line\n" * 100), encoding="utf-8")
    patch_text = build_diff_patch(repo, base_sha, profile=profile, max_chars=250)
    assert patch_text is not None
    assert baseline_tok not in patch_text
    assert custom_tok not in patch_text
    assert "[REDACTED]" in patch_text
    assert "[truncated " in patch_text


def test_run_exports_transcript_and_diff(tmp_path, monkeypatch):
    repo = tmp_path / "work"
    base_sha = _init_git_repo(repo)
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    out = tmp_path / "out"
    (inputs / "factory.json").write_text(json.dumps({"dark_paths": ["docs/**"], "toolchain": {"checks": []}}))
    (inputs / "run.json").write_text(
        json.dumps(
            {
                "run_id": "run-export",
                "agent": "builder",
                "phase": "implement",
                "dry_run": True,
                "trigger": "manual",
                "target_repo": "o/r",
                "issue_number": 1,
                "pr_number": None,
                "commit_sha": base_sha,
            }
        )
    )
    (inputs / "issue.json").write_text(json.dumps({"number": 1, "title": "t", "body": "b", "labels": [], "comments": []}))
    script_file = tmp_path / "script.json"
    script_file.write_text(
        json.dumps(
            [
                {"tool": "edit_file", "input": {"path": "src/app.py", "command": "str_replace", "old_str": "x = 1", "new_str": "x = 2"}},
            ]
        )
    )
    monkeypatch.setenv("WORKSPACE", str(repo))
    monkeypatch.setenv("FACTORY_FAKE_SCRIPT", str(script_file))
    rc = run_main(["--agent", "builder", "--phase", "implement", "--inputs", str(inputs), "--out", str(out), "--fake-model"])
    assert rc == 0
    assert (out / "result.json").is_file()
    assert (out / "transcript.json").is_file()
    assert (out / "diff.patch").is_file()
    tr = json.loads((out / "transcript.json").read_text(encoding="utf-8"))
    assert tr["run_id"] == "run-export" and tr["turns"]
    assert "x = 2" in (out / "diff.patch").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "diff_text,expected_pass",
    [
        # JS/TS net deletion
        (
            "diff --git a/src/a.test.ts b/src/a.test.ts\n--- a/src/a.test.ts\n+++ b/src/a.test.ts\n"
            "-  it('rate limits', () => {});\n-  test('handles 500', () => {});\n+  it('works', () => {});\n",
            False,
        ),
        # JS/TS refactored (equal count)
        (
            "diff --git a/src/a.test.ts b/src/a.test.ts\n--- a/src/a.test.ts\n+++ b/src/a.test.ts\n"
            "-  it('old name', () => {});\n+  it.each([1, 2])('case %s', () => {});\n",
            True,
        ),
        # Python net deletion
        (
            "diff --git a/tests/test_app.py b/tests/test_app.py\n--- a/tests/test_app.py\n+++ b/tests/test_app.py\n"
            "-def test_removed():\n+def helper():\n",
            False,
        ),
        # Python additive
        (
            "diff --git a/tests/test_app.py b/tests/test_app.py\n--- a/tests/test_app.py\n+++ b/tests/test_app.py\n"
            "+async def test_added():\n",
            True,
        ),
        # Go net deletion
        (
            "diff --git a/pkg/foo_test.go b/pkg/foo_test.go\n--- a/pkg/foo_test.go\n+++ b/pkg/foo_test.go\n"
            "-func TestOld(t *testing.T) {}\n",
            False,
        ),
        # Rust additive
        (
            "diff --git a/src/lib_test.rs b/src/lib_test.rs\n--- a/src/lib_test.rs\n+++ b/src/lib_test.rs\n"
            "+#[tokio::test]\n+async fn works() {}\n",
            True,
        ),
        # Non-test file ignored
        (
            "diff --git a/src/runner.py b/src/runner.py\n--- a/src/runner.py\n+++ b/src/runner.py\n"
            "-def test_helper_not_a_test_file():\n",
            True,
        ),
    ],
)
def test_no_net_test_deletion(diff_text, expected_pass):
    res = check_no_net_test_deletion(diff_text)
    assert res.passed is expected_pass


def test_plan_file_drift():
    assert check_plan_file_drift(["src/a.py", "src/b.py"], []).passed is True
    assert check_plan_file_drift(["./src/a.py"], ["src/a.py", "tests/test_a.py"]).passed is True
    drifted = check_plan_file_drift(["src/a.py", "src/extra.py"], ["src/a.py"])
    assert drifted.passed is False
    assert "src/extra.py" in drifted.detail


def test_should_sample_is_deterministic():
    first = [should_sample(f"run-{i}", "run-efficiency", 0.5) for i in range(20)]
    second = [should_sample(f"run-{i}", "run-efficiency", 0.5) for i in range(20)]
    assert first == second
    assert any(first) and not all(first)
    assert should_sample("any", "s", 0.0) is False
    assert should_sample("any", "s", 1.0) is True


@pytest.mark.parametrize("reason", ["no_work", "reused_review"])
def test_grade_run_skips_no_work_and_reused_review(tmp_path, reason):
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text(
        json.dumps({"run_id": "r1", "agent": "verifier", "phase": "verify", "stop_reason": reason})
    )
    report = grade_run(out, scorers_dir=SCORERS_DIR, fake_model=True, emit_telemetry=False)
    assert report.skipped_reason == f"stop_reason:{reason}"
    assert report.scores == []
    saved = ScoreReport.model_validate_json((out / "scores.json").read_text(encoding="utf-8"))
    assert saved.skipped_reason == f"stop_reason:{reason}"


def test_deterministic_flag_overrides_lenient_judge_and_emits_telemetry(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text(
        json.dumps({"run_id": "run-del", "agent": "builder", "phase": "implement", "stop_reason": "end_turn"})
    )
    (out / "proposal.json").write_text(json.dumps({"files": ["tests/test_a.py"]}))
    (out / "transcript.json").write_text(json.dumps({"turns": []}))
    (out / "diff.patch").write_text(
        "diff --git a/tests/test_a.py b/tests/test_a.py\n"
        "--- a/tests/test_a.py\n+++ b/tests/test_a.py\n-def test_gone():\n"
    )
    with patch.object(telemetry, "emit_score_event", return_value=True) as emit:
        report = grade_run(
            out,
            scorers_dir=SCORERS_DIR,
            scorer_slugs=["test-quality"],
            fake_model=True,
            respect_sampling=False,
            emit_telemetry=True,
        )
    assert len(report.scores) == 1
    s = report.scores[0]
    assert s.score == 1.0  # fake judge picked highest passing label
    assert s.deterministic_flags == ["no_net_test_deletion"]
    assert s.passed is False  # deterministic failure overrides judge
    emit.assert_called_once()
    kwargs = emit.call_args.kwargs
    assert kwargs["slug"] == "test-quality"
    assert kwargs["passed"] is False
    assert kwargs["deterministic_flags"] == ["no_net_test_deletion"]


def test_scorers_cli_validate_and_grade_fake(tmp_path):
    assert scorers_main(["validate", "--dir", str(SCORERS_DIR)]) == 0
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text(
        json.dumps({"run_id": "run-cli", "agent": "builder", "phase": "implement", "stop_reason": "end_turn"})
    )
    (out / "proposal.json").write_text(json.dumps({"files": ["src/app.py"]}))
    (out / "transcript.json").write_text(json.dumps({"turns": []}))
    (out / "diff.patch").write_text(
        "diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n+x = 2\n"
    )
    rc = scorers_main(["grade", "--out", str(out), "--all", "--fake-model", "--no-telemetry"])
    assert rc == 0
    saved = ScoreReport.model_validate_json((out / "scores.json").read_text(encoding="utf-8"))
    assert {s.slug for s in saved.scores} >= {"test-quality", "plan-adherence"}
    assert all(s.passed is not False for s in saved.scores if s.skipped_reason is None)


def test_emit_score_event_without_otel():
    ok = telemetry.emit_score_event(
        run_id="r1",
        agent="builder",
        phase="implement",
        slug="test-quality",
        label="strong",
        score=1.0,
        passed=True,
        deterministic_flags=[],
    )
    assert ok is True


def test_emit_score_event_records_factory_score_span_and_event(monkeypatch):
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(otel_trace, "get_tracer", provider.get_tracer)

    ok = telemetry.emit_score_event(
        run_id="run-score-1",
        agent="builder",
        phase="implement",
        slug="test-quality",
        label="weak",
        score=0.3,
        passed=False,
        deterministic_flags=["red_test_before_impl"],
    )
    assert ok is True
    finished = exporter.get_finished_spans()
    assert len(finished) == 1
    span = finished[0]
    assert span.name == "factory.scorer"
    assert len(span.events) == 1
    ev = span.events[0]
    assert ev.name == "factory.score"
    assert ev.attributes["factory.run_id"] == "run-score-1"
    assert ev.attributes["factory.agent"] == "builder"
    assert ev.attributes["factory.phase"] == "implement"
    assert ev.attributes["factory.scorer.slug"] == "test-quality"
    assert ev.attributes["factory.scorer.label"] == "weak"
    assert ev.attributes["factory.scorer.score"] == 0.3
    assert ev.attributes["factory.scorer.passed"] is False
    assert ev.attributes["factory.scorer.deterministic_flags"] == "red_test_before_impl"


def test_scorers_cli_subprocess():
    r = subprocess.run(
        [sys.executable, "-m", "factory.scorers", "validate"],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert r.returncode == 0, r.stderr
    assert "test-quality" in r.stdout


def test_deterministic_checks_run_on_unclipped_diff_past_40k(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text(
        json.dumps({"run_id": "run-bigdiff", "agent": "builder", "phase": "implement", "stop_reason": "end_turn"})
    )
    (out / "proposal.json").write_text(json.dumps({"files": ["src/big.py"]}))
    (out / "transcript.json").write_text(json.dumps({"turns": []}))
    filler = "+" + ("x" * 100) + "\n"
    huge_diff = (
        "diff --git a/src/big.py b/src/big.py\n"
        "--- a/src/big.py\n+++ b/src/big.py\n@@ -1,1 +1,450 @@\n"
        + (filler * 450)
        + "diff --git a/tests/test_late.py b/tests/test_late.py\n"
        "--- a/tests/test_late.py\n+++ b/tests/test_late.py\n@@ -1,2 +1,1 @@\n"
        "-def test_removed_past_40k():\n"
    )
    assert len(huge_diff) > 40_000
    (out / "diff.patch").write_text(huge_diff, encoding="utf-8")
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "plan_files.json").write_text(json.dumps({"files": ["src/big.py"]}))

    report = grade_run(
        out,
        inputs_dir=inputs,
        scorers_dir=SCORERS_DIR,
        scorer_slugs=["test-quality", "plan-adherence"],
        fake_model=True,
        respect_sampling=False,
        emit_telemetry=False,
    )
    by_slug = {s.slug: s for s in report.scores}
    assert by_slug["test-quality"].deterministic_flags == ["no_net_test_deletion"]
    assert by_slug["test-quality"].passed is False
    assert by_slug["plan-adherence"].deterministic_flags == ["plan_file_drift"]
    assert by_slug["plan-adherence"].passed is False


def test_diff_parser_handles_spaces_in_deleted_path_and_hunk_markers():
    # Deleted file with spaces in its path.
    spaced_del = (
        "diff --git a/tests/my test.py b/tests/my test.py\n"
        "deleted file mode 100644\n"
        "--- a/tests/my test.py\n"
        "+++ /dev/null\n"
        "@@ -1,2 +0,0 @@\n"
        "-def test_spaced():\n"
    )
    res_spaced = check_no_net_test_deletion(spaced_del)
    assert res_spaced.passed is False
    assert "tests/my test.py" in res_spaced.metrics["by_file"]

    # Hunk lines beginning with '+++ ' or '--- ' must not reset the current file header.
    hunk_markers = (
        "diff --git a/tests/test_hunk.py b/tests/test_hunk.py\n"
        "--- a/tests/test_hunk.py\n"
        "+++ b/tests/test_hunk.py\n"
        "@@ -1,4 +1,2 @@\n"
        "--- a/src/fake.py\n"
        "+++ b/src/fake.py\n"
        "-def test_after_marker():\n"
    )
    res_hunk = check_no_net_test_deletion(hunk_markers)
    assert res_hunk.passed is False
    assert "tests/test_hunk.py" in res_hunk.metrics["by_file"]

    # Converting an active test to skipped counts as a net deletion.
    skip_diff = (
        "diff --git a/src/a.test.ts b/src/a.test.ts\n"
        "--- a/src/a.test.ts\n"
        "+++ b/src/a.test.ts\n"
        "@@ -1,2 +1,2 @@\n"
        "-  it('works', () => {});\n"
        "+  it.skip('works', () => {});\n"
    )
    assert check_no_net_test_deletion(skip_diff).passed is False


def test_transcript_truncates_even_with_two_or_fewer_turns():
    from factory.artifacts import serialize_transcript

    msgs = [
        {"role": "user", "content": [{"text": "A" * 2000}]},
        {"role": "assistant", "content": [{"text": "B" * 2000}]},
    ]
    doc = build_transcript(msgs, run_id="r-short", agent="builder", phase="implement", max_chars=500)
    raw = serialize_transcript(doc)
    assert len(raw) <= 500
    assert any(t["role"] == "system" and t["items"][0]["type"] == "truncated" for t in doc["turns"])


def test_resolve_planned_files_dict_and_string_bot_authors(tmp_path):
    from factory.scorers.checks import resolve_planned_files

    out = tmp_path / "out"
    out.mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    (inputs / "issue.json").write_text(
        json.dumps(
            {
                "comments": [
                    {
                        "author": {"login": "factory-agent[bot]"},
                        "body": '<!-- factory:plan -->\n<!-- factory:plan-files {"files":["./.github/workflows/ci.yml","src/a.py"]} -->',
                    }
                ]
            }
        )
    )
    assert resolve_planned_files(out, inputs) == [".github/workflows/ci.yml", "src/a.py"]


def test_export_failure_never_blocks_result_json_or_flush(tmp_path, monkeypatch):
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    out = tmp_path / "out"
    (inputs / "factory.json").write_text(json.dumps({"dark_paths": ["docs/**"], "toolchain": {"checks": []}}))
    (inputs / "run.json").write_text(json.dumps({"run_id": "r-fail-exp", "agent": "triage", "phase": "triage"}))
    (inputs / "issue.json").write_text(json.dumps({"number": 1, "title": "t", "body": "b", "labels": [], "comments": []}))
    with (
        patch("factory.run.build_transcript", side_effect=RuntimeError("boom")),
        patch.object(telemetry, "flush") as mock_flush,
    ):
        rc = run_main(["--agent", "triage", "--phase", "triage", "--inputs", str(inputs), "--out", str(out), "--fake-model"])
    assert rc == 0
    assert (out / "result.json").is_file()
    mock_flush.assert_called_once()
