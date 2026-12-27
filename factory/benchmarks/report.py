"""Benchmark report models, baseline regression checks, and Markdown rendering."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TaskRunReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: str
    task: str
    starting_ref: str
    status: str  # "passed" | "failed" | "budget_exceeded" | "error"
    stop_reason: str | None = None
    model_calls: int = 0
    total_tokens: int = 0
    duration_s: float = 0.0
    paid_cost_usd: float = 0.0
    diff_files: int = 0
    diff_lines: int = 0
    failures: list[str] = Field(default_factory=list)
    scores: list[dict[str, Any]] = Field(default_factory=list)
    scorers_passed: bool | None = None
    error: str | None = None


class ConfigSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: str
    tasks_total: int = 0
    passed: int = 0
    failed: int = 0
    budget_exceeded: int = 0
    error: int = 0
    total_tokens: int = 0
    total_model_calls: int = 0
    paid_cost_usd: float = 0.0


class RegressionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: str
    task: str
    kind: str  # "task_failed" | "scorer_failed" | "token_bloat"
    detail: str


class BenchmarkReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    suite: str
    target_repo: str
    budget_cap_usd: float
    total_paid_cost_usd: float = 0.0
    budget_exceeded: bool = False
    summaries: list[ConfigSummary] = Field(default_factory=list)
    results: list[TaskRunReport] = Field(default_factory=list)
    regressions: list[RegressionItem] = Field(default_factory=list)


def summarize_results(results: list[TaskRunReport]) -> list[ConfigSummary]:
    by_cfg: dict[str, ConfigSummary] = {}
    for r in results:
        s = by_cfg.setdefault(r.config, ConfigSummary(config=r.config))
        s.tasks_total += 1
        if r.status == "passed":
            s.passed += 1
        elif r.status == "failed":
            s.failed += 1
        elif r.status == "budget_exceeded":
            s.budget_exceeded += 1
        else:
            s.error += 1
        s.total_tokens += r.total_tokens
        s.total_model_calls += r.model_calls
        s.paid_cost_usd = round(s.paid_cost_usd + r.paid_cost_usd, 6)
    return list(by_cfg.values())


def compare_baseline(
    report: BenchmarkReport,
    baseline: BenchmarkReport,
    *,
    token_regression_ratio: float = 0.20,
) -> list[RegressionItem]:
    """Compare report against baseline for pass->fail, scorer pass->fail, and >20% token bloat."""
    base_map = {(r.config, r.task): r for r in baseline.results}
    regs: list[RegressionItem] = []
    for cur in report.results:
        prev = base_map.get((cur.config, cur.task))
        if prev is None:
            continue
        if prev.status == "passed" and cur.status != "passed":
            regs.append(
                RegressionItem(
                    config=cur.config,
                    task=cur.task,
                    kind="task_failed",
                    detail=f"status regressed: passed -> {cur.status}",
                )
            )
        prev_scores = {str(s.get("slug")): s for s in prev.scores if s.get("slug")}
        for sc in cur.scores:
            slug = str(sc.get("slug") or "")
            psc = prev_scores.get(slug)
            if psc and psc.get("passed") is True and sc.get("passed") is False:
                regs.append(
                    RegressionItem(
                        config=cur.config,
                        task=cur.task,
                        kind="scorer_failed",
                        detail=f"scorer '{slug}' regressed: pass -> fail ({sc.get('label')})",
                    )
                )
        if prev.total_tokens > 0 and cur.total_tokens > prev.total_tokens * (1.0 + token_regression_ratio):
            pct = ((cur.total_tokens - prev.total_tokens) / prev.total_tokens) * 100.0
            regs.append(
                RegressionItem(
                    config=cur.config,
                    task=cur.task,
                    kind="token_bloat",
                    detail=f"total_tokens increased {pct:.1f}% ({prev.total_tokens} -> {cur.total_tokens})",
                )
            )
    return regs


def render_markdown(report: BenchmarkReport) -> str:
    lines: list[str] = [
        f"# Benchmark report: {report.suite}",
        "",
        f"- **Target repo:** `{report.target_repo}`",
        f"- **Budget cap:** `${report.budget_cap_usd:.4f}` (spent: `${report.total_paid_cost_usd:.4f}`)",
        "",
        "## Summary by configuration",
        "",
        "| Config | Passed | Failed | Budget Exceeded | Error | Calls | Tokens | Paid USD |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for s in report.summaries:
        lines.append(
            f"| `{s.config}` | {s.passed}/{s.tasks_total} | {s.failed} | {s.budget_exceeded} | {s.error} "
            f"| {s.total_model_calls} | {s.total_tokens} | ${s.paid_cost_usd:.4f} |"
        )
    lines.extend(
        [
            "",
            "## Task results",
            "",
            "| Config | Task | Ref | Status | Stop | Calls | Tokens | Diff (files/lines) | Scores | Failures |",
            "|---|---|---|---|---|---:|---:|---|---|---|",
        ]
    )
    for r in report.results:
        score_str = ", ".join(
            f"{sc.get('slug')}={sc.get('label') or sc.get('skipped_reason')}"
            for sc in r.scores
        ) or "-"
        fail_str = "; ".join(r.failures) or (r.error or "-")
        lines.append(
            f"| `{r.config}` | `{r.task}` | `{r.starting_ref[:7]}` | **{r.status}** | `{r.stop_reason or '-'}` "
            f"| {r.model_calls} | {r.total_tokens} | {r.diff_files}/{r.diff_lines} | {score_str} | {fail_str} |"
        )
    lines.extend(["", "## Regressions", ""])
    if report.regressions:
        for reg in report.regressions:
            lines.append(f"- **{reg.config} / {reg.task}** (`{reg.kind}`): {reg.detail}")
    else:
        lines.append("None.")
    lines.append("")
    return "\n".join(lines)


def write_reports(report: BenchmarkReport, out_dir: Path) -> None:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
