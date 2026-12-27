"""CLI entrypoint for `python -m factory.scorers`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import telemetry
from ..config import ROOT, load_config
from .runner import grade_all_phases, grade_run
from .schema import load_scorers


def _cmd_validate(args: argparse.Namespace) -> int:
    scorers_dir = Path(args.dir)
    try:
        specs = load_scorers(scorers_dir)
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"validated {len(specs)} scorer(s): {', '.join(s.slug for s in specs)}")
    return 0


def _cmd_grade(args: argparse.Namespace) -> int:
    cfg = load_config()
    scorer_cfg = cfg.get("scorers") or {}
    out_dir = Path(args.out)
    inputs_dir = Path(args.inputs) if args.inputs else None
    scorers_dir = Path(args.scorers_dir) if args.scorers_dir else (ROOT / str(scorer_cfg.get("dir") or "scorers"))
    slugs = None if args.all or not args.scorer else list(args.scorer)
    cap = args.budget_cap_usd if args.budget_cap_usd is not None else float(scorer_cfg.get("budget_cap_usd", 0.0))
    emit_otel = not args.no_telemetry
    otel_active = False
    try:
        if emit_otel:
            otel_active = telemetry.setup()
        kwargs = {
            "inputs_dir": inputs_dir,
            "scorers_dir": scorers_dir,
            "scorer_slugs": slugs,
            "config": cfg,
            "fake_model": bool(args.fake_model),
            "emit_telemetry": emit_otel,
            "budget_cap_usd": cap,
            "write_output": True,
        }
        if args.all_phases:
            reports = grade_all_phases(out_dir, **kwargs)
        else:
            reports = [grade_run(out_dir, **kwargs)]
        for rep in reports:
            if rep.skipped_reason:
                print(f"scorer: skipped {rep.agent}/{rep.phase} ({rep.skipped_reason})")
            else:
                summary = ", ".join(
                    f"{s.slug}={'skip:' + s.skipped_reason if s.skipped_reason else f'{s.label}({s.score})'}"
                    for s in rep.scores
                )
                print(f"scorer: {rep.agent}/{rep.phase}: {summary or 'no matching scorers'}")
        return 0
    except Exception as e:  # noqa: BLE001
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        if otel_active:
            telemetry.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="factory.scorers")
    sub = parser.add_subparsers(dest="command", required=True)

    p_val = sub.add_parser("validate", help="Validate */scorer.md definitions")
    p_val.add_argument("--dir", default=str(ROOT / "scorers"))
    p_val.set_defaults(func=_cmd_validate)

    p_grade = sub.add_parser("grade", help="Grade a completed run directory")
    p_grade.add_argument("--out", required=True)
    p_grade.add_argument("--inputs", default=None)
    p_grade.add_argument("--scorers-dir", default=None)
    g = p_grade.add_mutually_exclusive_group()
    g.add_argument("--scorer", action="append", default=[])
    g.add_argument("--all", action="store_true")
    p_grade.add_argument("--all-phases", action="store_true")
    p_grade.add_argument("--fake-model", action="store_true")
    p_grade.add_argument("--budget-cap-usd", type=float, default=None)
    p_grade.add_argument("--no-telemetry", action="store_true")
    p_grade.set_defaults(func=_cmd_grade)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
