"""CLI entrypoint for `python -m factory.benchmarks`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .report import BenchmarkReport, render_markdown, write_reports
from .runner import run_suite
from .schema import load_suite


def _cmd_validate(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite)
    try:
        suite, tasks = load_suite(suite_dir)
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(
        f"validated suite '{suite.name}': {len(suite.configurations)} config(s), "
        f"{len(tasks)} task(s) ({', '.join(t.slug for t in tasks)})"
    )
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    suite_dir = Path(args.suite)
    baseline = None
    if args.baseline:
        try:
            baseline = BenchmarkReport.model_validate_json(Path(args.baseline).read_text(encoding="utf-8"))
        except Exception as e:  # noqa: BLE001
            print(f"error reading baseline: {e}", file=sys.stderr)
            return 1
    try:
        report = run_suite(
            suite_dir,
            config_names=list(args.config) if args.config else None,
            task_slugs=list(args.task) if args.task else None,
            repo_override=Path(args.repo) if args.repo else None,
            fake_model=bool(args.fake_model),
            baseline=baseline,
        )
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1

    if args.out:
        write_reports(report, Path(args.out))
    print(render_markdown(report))
    all_passed = all(r.status == "passed" for r in report.results)
    return 0 if (all_passed and not report.regressions) else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory.benchmarks")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate a benchmark suite directory")
    p_val.add_argument("--suite", required=True)
    p_val.set_defaults(func=_cmd_validate)

    p_run = sub.add_parser("run", help="Run a SHA-pinned benchmark suite")
    p_run.add_argument("--suite", required=True)
    p_run.add_argument("--config", action="append", default=[])
    p_run.add_argument("--task", action="append", default=[])
    p_run.add_argument("--repo", default=None)
    p_run.add_argument("--out", default=None)
    p_run.add_argument("--fake-model", action="store_true")
    p_run.add_argument("--baseline", default=None)
    p_run.set_defaults(func=_cmd_run)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
