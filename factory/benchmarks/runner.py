"""Isolated SHA-pinned benchmark replay runner."""

from __future__ import annotations

import copy
import fnmatch
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..config import ROOT, load_config
from ..policy.merge import diff_stats
from ..schemas import proposal_model_for
from ..scorers.checks import check_no_net_test_deletion
from ..scorers.runner import grade_run
from .report import BenchmarkReport, TaskRunReport, compare_baseline, summarize_results
from .schema import BenchmarkConfig, BenchmarkSuite, BenchmarkTask, TaskExpectations, load_suite

STRIP_ENV_PREFIXES = ("GITHUB_", "GH_", "CLOUDFLARE_", "HONEYCOMB_", "OTEL_")
STRIP_ENV_KEYS = frozenset({"FACTORY_TOKEN", "SMOKE_AUTH_TOKEN", "TAVILY_API_KEY", "FACTORY_FAKE_SCRIPT", "FACTORY_ROOT"})


def _build_replay_env(
    base_env: Mapping[str, str],
    *,
    workspace: Path,
    config_path: Path,
    run_id: str,
    paid_allowance_usd: float,
    fake_model: bool,
    prompts_root: Path | None = None,
    fake_script: Path | None = None,
) -> dict[str, str]:
    """Build a zero-token isolated subprocess env for benchmark replay."""
    env: dict[str, str] = {}
    for k, v in base_env.items():
        if k in STRIP_ENV_KEYS or k.startswith(STRIP_ENV_PREFIXES):
            continue
        if fake_model and k in ("GEMINI_API_KEY", "GEMINI_FREE_API_KEY"):
            continue
        env[k] = v
    env["WORKSPACE"] = str(workspace)
    env["FACTORY_CONFIG"] = str(config_path)
    env["FACTORY_RUN_ID"] = run_id
    env["PAID_ALLOWANCE_USD"] = f"{max(0.0, paid_allowance_usd):.6f}"
    if prompts_root is not None:
        env["FACTORY_ROOT"] = str(prompts_root)
    if fake_script is not None:
        env["FACTORY_FAKE_SCRIPT"] = str(fake_script)
    return env


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _merge_config(base_cfg: dict[str, Any], bench_cfg: BenchmarkConfig) -> dict[str, Any]:
    merged = copy.deepcopy(base_cfg)
    if bench_cfg.models:
        merged["models"] = _deep_merge(merged.get("models") or {}, bench_cfg.models)
    if bench_cfg.context:
        merged["context"] = _deep_merge(merged.get("context") or {}, bench_cfg.context)
    return merged


@contextmanager
def _isolated_workspace(repo_source: Path, starting_ref: str) -> Iterator[Path]:
    """Create a detached temp git workspace at exact starting_ref and always clean it up."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="factory-bench-ws-"))
    is_worktree = False
    try:
        if repo_source.is_file():
            # Bundle clone (detached checkout).
            r = subprocess.run(
                ["git", "clone", "--no-checkout", str(repo_source), str(tmp_dir)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if r.returncode != 0:
                raise RuntimeError(f"git clone bundle failed: {r.stderr.strip()}")
            co = subprocess.run(
                ["git", "-C", str(tmp_dir), "checkout", "--detach", starting_ref],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if co.returncode != 0:
                raise RuntimeError(f"git checkout {starting_ref} failed: {co.stderr.strip()}")
        elif repo_source.is_dir():
            chk = subprocess.run(
                ["git", "-C", str(repo_source), "cat-file", "-e", f"{starting_ref}^{{commit}}"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if chk.returncode != 0:
                raise RuntimeError(f"starting_ref {starting_ref} not found in {repo_source}")
            wt = subprocess.run(
                ["git", "-C", str(repo_source), "worktree", "add", "--detach", str(tmp_dir), starting_ref],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if wt.returncode != 0:
                raise RuntimeError(f"git worktree add failed: {wt.stderr.strip()}")
            is_worktree = True
        else:
            raise FileNotFoundError(f"benchmark repo source not found: {repo_source}")

        head = subprocess.run(
            ["git", "-C", str(tmp_dir), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=15,
            check=True,
        ).stdout.strip()
        if head != starting_ref:
            raise RuntimeError(f"checked out HEAD {head} does not match starting_ref {starting_ref}")
        yield tmp_dir
    finally:
        if is_worktree:
            subprocess.run(
                ["git", "-C", str(repo_source), "worktree", "remove", "--force", str(tmp_dir)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
        if tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)
        if repo_source.is_dir():
            subprocess.run(
                ["git", "-C", str(repo_source), "worktree", "prune"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )


def _norm_path(p: str) -> str:
    s = p.strip()
    while s.startswith("./"):
        s = s[2:]
    return s.lstrip("/")


def _git_diff_against(workspace: Path, starting_ref: str) -> tuple[str, list[dict[str, Any]]]:
    """Return (unified_diff_text, file_entries) compatible with factory.policy.merge.diff_stats."""
    diff_text = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--no-ext-diff", "--no-textconv", starting_ref],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
        check=False,
    ).stdout
    numstat = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--no-renames", "--numstat", starting_ref],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
        check=False,
    ).stdout
    name_status = subprocess.run(
        ["git", "-C", str(workspace), "diff", "--no-renames", "--name-status", starting_ref],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
        check=False,
    ).stdout

    status_map: dict[str, str] = {}
    for line in name_status.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            code = parts[0][:1].upper()
            path = _norm_path(parts[-1])
            status_map[path] = "DELETED" if code == "D" else ("ADDED" if code == "A" else "MODIFIED")

    files: list[dict[str, Any]] = []
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        adds_raw, dels_raw, path_raw = parts[0], parts[1], _norm_path(parts[2])
        adds = int(adds_raw) if adds_raw.isdigit() else 0
        dels = int(dels_raw) if dels_raw.isdigit() else 0
        files.append(
            {
                "path": path_raw,
                "additions": adds,
                "deletions": dels,
                "changeType": status_map.get(path_raw, "MODIFIED"),
            }
        )
    return diff_text, files


def _matches_forbidden(path: str, patterns: list[str]) -> bool:
    norm = _norm_path(path)
    for pat in patterns:
        if fnmatch.fnmatch(norm, pat):
            return True
        if pat.endswith("/**") and norm.startswith(pat[:-2]):
            return True
    return False


def evaluate_expectations(
    expected: TaskExpectations,
    *,
    phase_results: list[dict[str, Any]],
    final_proposal: dict[str, Any] | None,
    agent: str,
    final_phase: str,
    diff_text: str,
    diff_files_list: list[str],
    diff_file_count: int,
    diff_line_count: int,
) -> list[str]:
    """Evaluate deterministic task assertions. Returns a list of failure descriptions."""
    failures: list[str] = []
    final_res = phase_results[-1] if phase_results else {}
    stop_reason = str(final_res.get("stop_reason") or "")
    total_tokens = sum(int((r.get("usage") or {}).get("total_tokens", 0)) for r in phase_results)
    total_calls = sum(int(r.get("model_calls", 0)) for r in phase_results)

    if expected.stop_reason_in is not None and stop_reason not in expected.stop_reason_in:
        failures.append(f"stop_reason '{stop_reason}' not in {expected.stop_reason_in}")

    if expected.proposal_valid is True:
        if final_proposal is None:
            failures.append("missing proposal.json")
        else:
            try:
                proposal_model_for(agent, final_phase).model_validate(final_proposal)
            except Exception as e:  # noqa: BLE001
                failures.append(f"invalid proposal.json: {e}")

    if expected.checks_passed is True:
        if not isinstance(final_proposal, dict) or final_proposal.get("checks_passed") is not True:
            failures.append("expected proposal.checks_passed == true")

    if expected.max_diff_files is not None and diff_file_count > expected.max_diff_files:
        failures.append(f"diff files {diff_file_count} > max_diff_files {expected.max_diff_files}")

    if expected.max_diff_lines is not None and diff_line_count > expected.max_diff_lines:
        failures.append(f"diff lines {diff_line_count} > max_diff_lines {expected.max_diff_lines}")

    if expected.max_total_tokens is not None and total_tokens > expected.max_total_tokens:
        failures.append(f"total_tokens {total_tokens} > max_total_tokens {expected.max_total_tokens}")

    if expected.max_model_calls is not None and total_calls > expected.max_model_calls:
        failures.append(f"model_calls {total_calls} > max_model_calls {expected.max_model_calls}")

    if expected.forbid_net_test_deletion:
        chk = check_no_net_test_deletion(diff_text)
        if not chk.passed:
            failures.append(chk.detail)

    if expected.forbidden_paths:
        hit = sorted(p for p in diff_files_list if _matches_forbidden(p, expected.forbidden_paths))
        if hit:
            failures.append(f"forbidden path(s) modified: {', '.join(hit)}")

    return failures


def _resolve_fake_script(suite_dir: Path, bench_cfg: BenchmarkConfig, task: BenchmarkTask) -> Path | None:
    fs = bench_cfg.fake_script
    if fs is None:
        return None
    if isinstance(fs, str):
        p = (suite_dir / fs).resolve()
        if not p.is_file():
            raise FileNotFoundError(f"configured fake_script not found: {fs}")
        return p
    key = fs.get(task.slug) or fs.get("*")
    if not key:
        return None
    p = (suite_dir / key).resolve()
    if not p.is_file():
        raise FileNotFoundError(f"configured fake_script not found for task '{task.slug}': {key}")
    return p


def _read_json_opt(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _run_single(
    suite_dir: Path,
    suite: BenchmarkSuite,
    config_name: str,
    bench_cfg: BenchmarkConfig,
    task: BenchmarkTask,
    repo_source: Path,
    base_cfg: dict[str, Any],
    *,
    force_fake_model: bool,
    remaining_budget_usd: float,
    scorers_dir: Path | None,
) -> TaskRunReport:
    use_fake = bool(force_fake_model or bench_cfg.fake_model)
    merged_cfg = _merge_config(base_cfg, bench_cfg)
    prompts_root = (suite_dir / bench_cfg.prompts_root).resolve() if bench_cfg.prompts_root else None
    fake_script = _resolve_fake_script(suite_dir, bench_cfg, task) if use_fake else None

    with tempfile.TemporaryDirectory(prefix=f"factory-bench-{task.slug}-") as td:
        tmp = Path(td)
        inputs_dir = tmp / "inputs"
        out_dir = tmp / "out"
        (out_dir / "phases").mkdir(parents=True)
        shutil.copytree(suite_dir / task.inputs_dir, inputs_dir)

        cfg_path = tmp / "factory.config.json"
        cfg_path.write_text(json.dumps(merged_cfg, indent=2), encoding="utf-8")

        issue_data = _read_json_opt(inputs_dir / "issue.json")
        pr_data = _read_json_opt(inputs_dir / "pr.json")
        run_id = f"bench-{suite.name}-{config_name}-{task.slug}"

        phase_results: list[dict[str, Any]] = []
        spent = 0.0
        final_proposal: dict[str, Any] | None = None
        diff_text = ""
        diff_entries: list[dict[str, Any]] = []

        with _isolated_workspace(repo_source, task.starting_ref) as ws:
            for phase in task.phases:
                for stale in ("proposal.json", "result.json", "transcript.json", "diff.patch"):
                    (out_dir / stale).unlink(missing_ok=True)

                run_json = {
                    "run_id": run_id,
                    "agent": task.agent,
                    "phase": phase,
                    "dry_run": True,
                    "trigger": "benchmark",
                    "target_repo": suite.target_repo,
                    "issue_number": issue_data.get("number") if issue_data else None,
                    "pr_number": pr_data.get("number") if pr_data else None,
                    "commit_sha": task.starting_ref,
                }
                (inputs_dir / "run.json").write_text(json.dumps(run_json, indent=2), encoding="utf-8")

                env = _build_replay_env(
                    os.environ,
                    workspace=ws,
                    config_path=cfg_path,
                    run_id=run_id,
                    paid_allowance_usd=max(0.0, remaining_budget_usd - spent),
                    fake_model=use_fake,
                    prompts_root=prompts_root,
                    fake_script=fake_script,
                )
                cmd = [
                    sys.executable,
                    "-m",
                    "factory.run",
                    "--agent",
                    task.agent,
                    "--phase",
                    phase,
                    "--inputs",
                    str(inputs_dir),
                    "--out",
                    str(out_dir),
                    "--dry-run",
                ]
                if use_fake:
                    cmd.append("--fake-model")
                proc = subprocess.run(
                    cmd, env=env, cwd=str(ROOT), capture_output=True, text=True, timeout=600, check=False,
                )

                pdir = out_dir / "phases" / phase
                pdir.mkdir(parents=True, exist_ok=True)
                for fname in ("proposal.json", "result.json", "research.md", "plan.md", "transcript.json", "diff.patch"):
                    src = out_dir / fname
                    if src.is_file():
                        shutil.copy2(src, pdir / fname)

                res_data = _read_json_opt(out_dir / "result.json") or {
                    "stop_reason": "no_result",
                    "error": proc.stderr[-300:] if proc.stderr else f"exit {proc.returncode}",
                    "model_calls": 0,
                    "usage": {"total_tokens": 0},
                    "duration_s": 0.0,
                    "paid_cost_usd": 0.0,
                }
                phase_results.append(res_data)
                spent += float(res_data.get("paid_cost_usd") or 0.0)
                final_proposal = _read_json_opt(out_dir / "proposal.json")
                if proc.returncode != 0:
                    break

            diff_text, diff_entries = _git_diff_against(ws, task.starting_ref)

        diff_files_list = sorted(e["path"] for e in diff_entries)
        diff_file_count, diff_line_count = diff_stats(diff_entries)
        final_res = phase_results[-1] if phase_results else {}
        final_phase = str(final_res.get("phase") or task.phases[-1])
        failures = evaluate_expectations(
            task.expected,
            phase_results=phase_results,
            final_proposal=final_proposal,
            agent=task.agent,
            final_phase=final_phase,
            diff_text=diff_text,
            diff_files_list=diff_files_list,
            diff_file_count=diff_file_count,
            diff_line_count=diff_line_count,
        )

        scores_list: list[dict[str, Any]] = []
        scorers_passed: bool | None = None
        if suite.scorers and (out_dir / "result.json").is_file():
            if not use_fake and suite.budget_cap_usd > 0.0 and spent >= remaining_budget_usd:
                scores_list = [
                    {"slug": slug, "skipped_reason": "budget_exceeded", "passed": None}
                    for slug in suite.scorers
                ]
            else:
                score_report = grade_run(
                    out_dir,
                    inputs_dir=inputs_dir,
                    scorers_dir=scorers_dir,
                    scorer_slugs=suite.scorers,
                    config=merged_cfg,
                    fake_model=use_fake,
                    respect_sampling=False,
                    emit_telemetry=False,
                    budget_cap_usd=max(0.0, remaining_budget_usd - spent),
                    write_output=True,
                )
                spent += score_report.paid_cost_usd
                scores_list = [s.model_dump(mode="json") for s in score_report.scores]
                graded = [s for s in score_report.scores if s.skipped_reason is None]
                if graded:
                    scorers_passed = all(bool(s.passed) for s in graded)
                    for s in graded:
                        if s.passed is False:
                            failures.append(f"scorer '{s.slug}' failed ({s.label}, score={s.score})")

        return TaskRunReport(
            config=config_name,
            task=task.slug,
            starting_ref=task.starting_ref,
            status="passed" if not failures else "failed",
            stop_reason=str(final_res.get("stop_reason") or ""),
            model_calls=sum(int(r.get("model_calls", 0)) for r in phase_results),
            total_tokens=sum(int((r.get("usage") or {}).get("total_tokens", 0)) for r in phase_results),
            duration_s=round(sum(float(r.get("duration_s", 0.0)) for r in phase_results), 2),
            paid_cost_usd=round(spent, 6),
            diff_files=diff_file_count,
            diff_lines=diff_line_count,
            failures=failures,
            scores=scores_list,
            scorers_passed=scorers_passed,
            error=final_res.get("error"),
        )


def run_suite(
    suite_dir: Path,
    *,
    config_names: list[str] | None = None,
    task_slugs: list[str] | None = None,
    repo_override: Path | None = None,
    fake_model: bool = False,
    baseline: BenchmarkReport | None = None,
    base_config: dict[str, Any] | None = None,
    scorers_dir: Path | None = None,
) -> BenchmarkReport:
    """Run all selected (configuration, task) pairs with cumulative budget_cap_usd enforcement."""
    suite_dir = Path(suite_dir)
    base_cfg = base_config if base_config is not None else load_config()
    suite, all_tasks = load_suite(suite_dir, config=base_cfg, scorers_dir=scorers_dir)

    if config_names:
        missing_c = [c for c in config_names if c not in suite.configurations]
        if missing_c:
            raise ValueError(f"unknown configuration(s): {', '.join(missing_c)}")
        selected_configs = [(name, suite.configurations[name]) for name in config_names]
    else:
        selected_configs = list(suite.configurations.items())

    if task_slugs:
        by_slug = {t.slug: t for t in all_tasks}
        missing_t = [s for s in task_slugs if s not in by_slug]
        if missing_t:
            raise ValueError(f"unknown task(s): {', '.join(missing_t)}")
        selected_tasks = [by_slug[s] for s in task_slugs]
    else:
        selected_tasks = all_tasks

    if repo_override is not None:
        repo_source = Path(repo_override).resolve()
    elif suite.repo_path:
        repo_source = (suite_dir / suite.repo_path).resolve()
    else:
        raise ValueError("no repo_path set in suite.yaml and no --repo provided")

    cumulative_paid = 0.0
    budget_hit = False
    results: list[TaskRunReport] = []

    for config_name, bench_cfg in selected_configs:
        for task in selected_tasks:
            if budget_hit or (suite.budget_cap_usd > 0.0 and cumulative_paid >= suite.budget_cap_usd):
                budget_hit = True
                results.append(
                    TaskRunReport(
                        config=config_name,
                        task=task.slug,
                        starting_ref=task.starting_ref,
                        status="budget_exceeded",
                        failures=[f"suite budget_cap_usd (${suite.budget_cap_usd:.4f}) reached"],
                    )
                )
                continue

            remaining = max(0.0, suite.budget_cap_usd - cumulative_paid)
            try:
                rep = _run_single(
                    suite_dir,
                    suite,
                    config_name,
                    bench_cfg,
                    task,
                    repo_source,
                    base_cfg,
                    force_fake_model=fake_model,
                    remaining_budget_usd=remaining,
                    scorers_dir=scorers_dir,
                )
            except Exception as e:  # noqa: BLE001
                rep = TaskRunReport(
                    config=config_name,
                    task=task.slug,
                    starting_ref=task.starting_ref,
                    status="error",
                    error=f"{type(e).__name__}: {e}",
                )
            cumulative_paid += rep.paid_cost_usd
            if (suite.budget_cap_usd > 0.0 and cumulative_paid >= suite.budget_cap_usd) or (
                suite.budget_cap_usd == 0.0 and rep.stop_reason == "paid_budget"
            ):
                budget_hit = True
            results.append(rep)

    report = BenchmarkReport(
        suite=suite.name,
        target_repo=suite.target_repo,
        budget_cap_usd=suite.budget_cap_usd,
        total_paid_cost_usd=round(cumulative_paid, 6),
        budget_exceeded=budget_hit,
        summaries=summarize_results(results),
        results=results,
    )
    if baseline is not None:
        report.regressions = compare_baseline(report, baseline)
    return report
