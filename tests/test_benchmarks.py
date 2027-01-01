from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from factory.benchmarks import (
    BenchmarkReport,
    BenchmarkSuite,
    BenchmarkTask,
    TaskExpectations,
    compare_baseline,
    evaluate_expectations,
    load_suite,
    render_markdown,
    run_suite,
)
from factory.benchmarks.__main__ import main as benchmarks_main
from factory.benchmarks.report import TaskRunReport
from factory.benchmarks.runner import _build_replay_env, _isolated_workspace
from factory.policy.merge import diff_stats

ROOT = Path(__file__).resolve().parent.parent
SYNTH_SUITE = ROOT / "benchmarks" / "synthetic"
SHA40 = "a" * 40


def _write_minimal_suite(base: Path, *, budget_cap_usd: float = 0.0, starting_ref: str = SHA40) -> Path:
    (base / "tasks").mkdir(parents=True)
    (base / "inputs" / "t1").mkdir(parents=True)
    (base / "inputs" / "t1" / "factory.json").write_text("{}")
    (base / "suite.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "name": "test-suite",
                "target_repo": "o/r",
                "budget_cap_usd": budget_cap_usd,
                "configurations": {
                    "c1": {"fake_model": True},
                    "c2": {"fake_model": True},
                },
            }
        )
    )
    (base / "tasks" / "t1.yaml").write_text(
        yaml.safe_dump(
            {
                "slug": "t1",
                "description": "sample",
                "agent": "builder",
                "phases": ["implement"],
                "starting_ref": starting_ref,
                "inputs_dir": "inputs/t1",
            }
        )
    )
    return base


def test_schema_rejects_short_sha_and_extra_keys(tmp_path):
    bad_sha = _write_minimal_suite(tmp_path / "s1", starting_ref="abc123")
    with pytest.raises(ValueError, match="40-char lowercase hex SHA"):
        load_suite(bad_sha)

    upper_sha = _write_minimal_suite(tmp_path / "s2", starting_ref="A" * 40)
    with pytest.raises(ValueError, match="40-char lowercase hex SHA"):
        load_suite(upper_sha)

    with pytest.raises(ValueError):
        BenchmarkSuite.model_validate(
            {
                "schema_version": 1,
                "name": "x",
                "target_repo": "o/r",
                "configurations": {"c": {}},
                "extra_bogus": True,
            }
        )

    with pytest.raises(ValueError):
        BenchmarkTask.model_validate(
            {
                "slug": "t1",
                "description": "d",
                "agent": "builder",
                "phases": ["implement"],
                "starting_ref": SHA40,
                "inputs_dir": "inputs/t1",
                "extra_bogus": True,
            }
        )


def test_synthetic_suite_validates():
    suite, tasks = load_suite(SYNTH_SUITE)
    assert suite.name == "synthetic"
    assert suite.budget_cap_usd == 0.0
    assert [t.slug for t in tasks] == ["fix-clamp"]
    assert benchmarks_main(["validate", "--suite", str(SYNTH_SUITE)]) == 0


def test_evaluate_expectations_catches_all_failures():
    expected = TaskExpectations(
        stop_reason_in=["end_turn"],
        proposal_valid=True,
        checks_passed=True,
        max_diff_files=1,
        max_diff_lines=10,
        max_total_tokens=100,
        max_model_calls=2,
        forbid_net_test_deletion=True,
        forbidden_paths=["factory.yml", ".github/**"],
    )
    diff_text = (
        "diff --git a/tests/test_a.py b/tests/test_a.py\n"
        "--- a/tests/test_a.py\n+++ b/tests/test_a.py\n"
        "-def test_removed():\n"
    )
    # Lockfile + deleted file excluded from line count by merge.diff_stats.
    files = [
        {"path": "src/a.py", "additions": 8, "deletions": 4, "changeType": "MODIFIED"},
        {"path": "package-lock.json", "additions": 500, "deletions": 0, "changeType": "MODIFIED"},
        {"path": "old.py", "additions": 0, "deletions": 100, "changeType": "DELETED"},
    ]
    file_count, line_count = diff_stats(files)
    assert file_count == 2 and line_count == 12

    failures = evaluate_expectations(
        expected,
        phase_results=[{"stop_reason": "no_edits_stall", "usage": {"total_tokens": 250}, "model_calls": 5}],
        final_proposal={"branch": "feat/1-x", "title": "t", "body": "Closes #1", "files": ["src/a.py"], "checks_passed": False, "notes": ""},
        agent="builder",
        final_phase="implement",
        diff_text=diff_text,
        diff_files_list=["src/a.py", ".github/workflows/ci.yml", "factory.yml"],
        diff_file_count=file_count,
        diff_line_count=line_count,
    )
    joined = "\n".join(failures)
    assert "no_edits_stall" in joined
    assert "checks_passed" in joined
    assert "diff files 2 > max_diff_files 1" in joined
    assert "diff lines 12 > max_diff_lines 10" in joined
    assert "total_tokens 250 > max_total_tokens 100" in joined
    assert "model_calls 5 > max_model_calls 2" in joined
    assert "net test deletion" in joined
    assert ".github/workflows/ci.yml" in joined
    assert "factory.yml" in joined


def test_replay_env_strips_tokens():
    base = {
        "PATH": "/usr/bin",
        "GITHUB_TOKEN": "ghs_secret",
        "GH_TOKEN": "ghp_secret",
        "CLOUDFLARE_API_TOKEN": "cf_secret",
        "FACTORY_TOKEN": "ft_secret",
        "SMOKE_AUTH_TOKEN": "smoke_secret",
        "HONEYCOMB_API_KEY": "hc_secret",
        "OTEL_EXPORTER_OTLP_HEADERS": "x=y",
        "TAVILY_API_KEY": "tvly_secret",
        "GEMINI_API_KEY": "gem_paid",
        "GEMINI_FREE_API_KEY": "gem_free",
    }
    env = _build_replay_env(
        base,
        workspace=Path("/tmp/ws"),
        config_path=Path("/tmp/cfg.json"),
        run_id="r1",
        paid_allowance_usd=0.0,
        fake_model=True,
    )
    assert env["PATH"] == "/usr/bin"
    for leaked in (
        "GITHUB_TOKEN",
        "GH_TOKEN",
        "CLOUDFLARE_API_TOKEN",
        "FACTORY_TOKEN",
        "SMOKE_AUTH_TOKEN",
        "HONEYCOMB_API_KEY",
        "OTEL_EXPORTER_OTLP_HEADERS",
        "TAVILY_API_KEY",
        "GEMINI_API_KEY",
        "GEMINI_FREE_API_KEY",
    ):
        assert leaked not in env


def test_worktree_cleanup_on_exception(tmp_path):
    repo = tmp_path / "repo"
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, env=env, capture_output=True)
    (repo / "a.txt").write_text("hi\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, env=env, capture_output=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, text=True, capture_output=True, env=env).stdout.strip()

    ws_path: Path | None = None
    with pytest.raises(RuntimeError, match="boom"):
        with _isolated_workspace(repo, sha) as ws:
            ws_path = ws
            assert ws.is_dir()
            raise RuntimeError("boom")
    assert ws_path is not None and not ws_path.exists()
    wts = subprocess.run(["git", "-C", str(repo), "worktree", "list"], check=True, text=True, capture_output=True, env=env).stdout
    assert str(ws_path) not in wts


def test_cumulative_budget_cap_stops_remaining_runs(tmp_path):
    suite_dir = _write_minimal_suite(tmp_path / "suite", budget_cap_usd=0.05)
    calls = 0

    def fake_single(*args, **kwargs):
        nonlocal calls
        calls += 1
        return TaskRunReport(
            config=args[2],
            task=args[4].slug,
            starting_ref=SHA40,
            status="passed",
            stop_reason="end_turn",
            paid_cost_usd=0.06,
        )

    with patch("factory.benchmarks.runner._run_single", side_effect=fake_single):
        report = run_suite(suite_dir, repo_override=tmp_path)
    assert calls == 1
    assert report.budget_exceeded is True
    assert report.results[0].status == "passed"
    assert report.results[1].status == "budget_exceeded"


def test_budget_cap_accumulates_real_run_single_result_cost(tmp_path):
    import os
    repo = tmp_path / "repo"
    repo.mkdir()
    git_env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, env=git_env, capture_output=True)
    (repo / "README.md").write_text("hi\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=git_env, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, env=git_env, capture_output=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, text=True, capture_output=True, env=git_env).stdout.strip()
    suite_dir = _write_minimal_suite(tmp_path / "suite", budget_cap_usd=0.05, starting_ref=sha)

    invocations = 0

    def fake_subprocess_run(cmd, *args, **kwargs):
        nonlocal invocations
        if isinstance(cmd, list) and "factory.run" in cmd:
            invocations += 1
            out_dir = Path(cmd[cmd.index("--out") + 1])
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "result.json").write_text(
                json.dumps({
                    "run_id": f"bench-{invocations}",
                    "agent": "builder",
                    "phase": "implement",
                    "success": True,
                    "stop_reason": "end_turn",
                    "model_calls": 1,
                    "usage": {"input_tokens": 100, "output_tokens": 50, "total_tokens": 150},
                    "paid_cost_usd": 0.06,
                }),
                encoding="utf-8",
            )
            (out_dir / "proposal.json").write_text(
                json.dumps({
                    "branch": "feat/1-t",
                    "title": "t",
                    "body": "Closes #1",
                    "files": [],
                    "checks_passed": True,
                    "notes": "",
                    "findings_md": None,
                }),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return real_run(cmd, *args, **kwargs)

    real_run = subprocess.run
    with patch("factory.benchmarks.runner.subprocess.run", side_effect=fake_subprocess_run):
        report = run_suite(suite_dir, repo_override=repo)
    assert invocations == 1
    assert report.budget_exceeded is True
    assert report.results[0].paid_cost_usd == pytest.approx(0.06)
    assert report.results[1].status == "budget_exceeded"


def test_baseline_regression_detection():
    base = BenchmarkReport(
        suite="s",
        target_repo="o/r",
        budget_cap_usd=0.0,
        results=[
            TaskRunReport(
                config="c1",
                task="t1",
                starting_ref=SHA40,
                status="passed",
                total_tokens=100,
                scores=[{"slug": "test-quality", "label": "strong", "passed": True}],
            )
        ],
    )
    cand = BenchmarkReport(
        suite="s",
        target_repo="o/r",
        budget_cap_usd=0.0,
        results=[
            TaskRunReport(
                config="c1",
                task="t1",
                starting_ref=SHA40,
                status="failed",
                total_tokens=150,
                scores=[{"slug": "test-quality", "label": "regressed", "passed": False}],
            )
        ],
    )
    regs = compare_baseline(cand, base)
    assert {r.kind for r in regs} == {"task_failed", "scorer_failed", "token_bloat"}
    cand.regressions = regs
    md = render_markdown(cand)
    assert "## Regressions" in md and "token_bloat" in md


def test_end_to_end_synthetic_replay(tmp_path):
    out = tmp_path / "bench-out"
    rc = benchmarks_main(["run", "--suite", str(SYNTH_SUITE), "--fake-model", "--out", str(out)])
    assert rc == 0
    assert (out / "report.json").is_file()
    assert (out / "report.md").is_file()
    report = BenchmarkReport.model_validate_json((out / "report.json").read_text(encoding="utf-8"))
    assert len(report.results) == 2
    assert all(r.status == "passed" for r in report.results)
    assert all(r.scorers_passed is True for r in report.results)
    assert all(r.diff_files == 2 and r.diff_lines > 0 for r in report.results)
    md = (out / "report.md").read_text(encoding="utf-8")
    assert "# Benchmark report: synthetic" in md
    assert "fix-clamp" in md


def test_benchmarks_cli_subprocess():
    r = subprocess.run(
        [sys.executable, "-m", "factory.benchmarks", "validate", "--suite", str(SYNTH_SUITE)],
        capture_output=True,
        text=True,
        cwd=str(ROOT),
    )
    assert r.returncode == 0, r.stderr
    assert "synthetic" in r.stdout


def test_git_mv_into_forbidden_path_is_caught(tmp_path):
    from factory.benchmarks.runner import _git_diff_against

    repo = tmp_path / "mv-repo"
    env = {
        "PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True, env=env, capture_output=True)
    (repo / "src").mkdir()
    (repo / "src" / "a.yml").write_text("name: x\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, env=env, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, env=env, capture_output=True)
    sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], check=True, text=True, capture_output=True, env=env).stdout.strip()

    (repo / ".github" / "workflows").mkdir(parents=True)
    subprocess.run(["git", "-C", str(repo), "mv", "src/a.yml", ".github/workflows/ci.yml"], check=True, env=env, capture_output=True)
    diff_text, entries = _git_diff_against(repo, sha)
    diff_files_list = sorted(e["path"] for e in entries)
    assert ".github/workflows/ci.yml" in diff_files_list
    failures = evaluate_expectations(
        TaskExpectations(forbidden_paths=[".github/**"]),
        phase_results=[{"stop_reason": "end_turn", "usage": {"total_tokens": 0}, "model_calls": 0}],
        final_proposal=None,
        agent="builder",
        final_phase="implement",
        diff_text=diff_text,
        diff_files_list=diff_files_list,
        diff_file_count=1,
        diff_line_count=1,
    )
    assert any(".github/workflows/ci.yml" in f for f in failures)


def test_missing_fake_script_fails_loudly(tmp_path):
    from factory.benchmarks.runner import _resolve_fake_script
    from factory.benchmarks.schema import BenchmarkConfig

    suite, tasks = load_suite(SYNTH_SUITE)
    with pytest.raises(FileNotFoundError, match="fake_script not found"):
        _resolve_fake_script(tmp_path, BenchmarkConfig(fake_model=True, fake_script="missing.json"), tasks[0])


def test_benchmark_inputs_not_gitignored():
    if not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")

    _, tasks = load_suite(SYNTH_SUITE)
    bench_paths: list[str] = []
    for task in tasks:
        inputs_root = SYNTH_SUITE / task.inputs_dir
        files = sorted(p for p in inputs_root.rglob("*") if p.is_file())
        assert files, f"no fixture files found under {inputs_root}"
        bench_paths.extend(str(p.relative_to(ROOT)) for p in files)
    bench_paths.append("examples/sample/benchmarks/inputs/t1/issue.json")

    skip_parts = {"__pycache__", ".pytest_cache", "node_modules", ".venv"}
    skip_suffixes = {".pyc"}
    for rel_dir in ("benchmarks", "scorers", "tests", "examples", "templates"):
        base = ROOT / rel_dir
        if not base.is_dir():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and not (set(p.parts) & skip_parts) and p.suffix not in skip_suffixes and p.name != ".DS_Store":
                bench_paths.append(str(p.relative_to(ROOT)))
    bench_paths = sorted(set(bench_paths))

    bench_check = subprocess.run(
        ["git", "check-ignore", "--no-index", *bench_paths],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert bench_check.returncode == 1, bench_check.stdout or bench_check.stderr
    assert bench_check.stdout.strip() == ""

    runtime_paths = ["inputs/issue.json", "work/file.txt", "out/result.json"]
    runtime_check = subprocess.run(
        ["git", "check-ignore", "--no-index", *runtime_paths],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert runtime_check.returncode == 0, runtime_check.stderr
    assert set(runtime_check.stdout.splitlines()) == set(runtime_paths)
