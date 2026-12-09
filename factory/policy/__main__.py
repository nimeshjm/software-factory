"""CLI for the pure policy functions.

  python -m factory.policy classify-autonomy --pr inputs/pr.json --factory inputs/factory.json
  python -m factory.policy merge-policy --pr inputs/pr.json --factory inputs/factory.json \
      [--plan-files out/plan_files.json] --trigger cron|webhook
  python -m factory.policy branch --agent builder|bug-fixer --issue inputs/issue.json
  python -m factory.policy plan-gate --issue inputs/issue.json --factory inputs/factory.json --plan out/proposal.json
  python -m factory.policy verify-checks --proposal out/proposal.json [--result out/result.json] --factory inputs/factory.json
  python -m factory.policy amigos --factory inputs/factory.json
  python -m factory.policy check-findings --proposal F --results R [R ...]
  python -m factory.policy evidence-table --results R [R ...]
  python -m factory.policy reuse-review --pr inputs/pr.json --head-sha SHA   (exit 0 + proposal, or exit 3)
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from .author import slug
from .autonomy import classify_autonomy
from .checks import verify_checks
from .findings import check_findings, evidence_table
from .merge import _bumped_deps, merge_policy
from .plan_gate import parse_split_depth, plan_gate
from .reuse_review import reuse_review
from .triage_gate import allowed_labels_from_config, normalize_triage


def _load(path: str):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _load_result(path: str) -> dict:
    """A missing result.json counts as no tool calls."""
    try:
        return _load(path)
    except FileNotFoundError:
        return {"tool_calls": []}


def _labels_of(path: str) -> list[str]:
    """Label names from an issue file (strings or {name} objects); empty when absent or unreadable."""
    try:
        raw = _load(path).get("labels") or []
    except (OSError, ValueError, AttributeError):
        return []
    return [str(x.get("name") if isinstance(x, dict) else x) for x in raw]


def _is_dependabot(pr: dict) -> bool:
    author = str(pr.get("author") or "")
    return author in {"app/dependabot", "dependabot[bot]", "dependabot"}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m factory.policy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("classify-autonomy")
    a.add_argument("--pr", required=True)
    a.add_argument("--factory", required=True)
    m = sub.add_parser("merge-policy")
    m.add_argument("--pr", required=True)
    m.add_argument("--factory", required=True)
    m.add_argument("--plan-files")
    m.add_argument("--trigger", default="webhook")
    b = sub.add_parser("branch", help="deterministic feat|fix/<N>-<slug> branch for an issue")
    b.add_argument("--agent", required=True, choices=["builder", "bug-fixer"])
    b.add_argument("--issue", required=True)
    cf = sub.add_parser("check-findings", help="verify HTTP statuses claimed in spike findings against tool_calls")
    cf.add_argument("--proposal", required=True)
    cf.add_argument("--results", nargs="+", required=True)
    et = sub.add_parser("evidence-table", help="markdown table of fetched URLs and searches from result.json files")
    et.add_argument("--results", nargs="+", required=True)
    pg = sub.add_parser("plan-gate", help="hold after the plan? (needs_human or a hold_on label without plan:approved)")
    pg.add_argument("--issue", help="inputs/issue.json; omitted or missing = no labels")
    pg.add_argument("--factory", required=True)
    pg.add_argument("--plan", required=True)
    am = sub.add_parser("amigos", help="the human three amigos named in the profile")
    am.add_argument("--factory", required=True)
    rr = sub.add_parser("reuse-review", help="the posted verdict for an unchanged Dependabot head (exit 3: run the model)")
    rr.add_argument("--pr", required=True)
    rr.add_argument("--head-sha", default="")
    vc = sub.add_parser("verify-checks", help="verify proposal.checks_passed against run_checks tool_calls")
    vc.add_argument("--proposal", required=True)
    vc.add_argument("--result")
    vc.add_argument("--factory", required=True)
    tn = sub.add_parser("triage-normalize", help="enforce size:S, split depth, and label rules on TriageProposal")
    tn.add_argument("--proposal", required=True)
    tn.add_argument("--issues", required=True)
    tn.add_argument("--issue", help="inputs/issue.json for full untruncated parent body")
    tn.add_argument("--config", required=True)
    tn.add_argument("--target-issue", type=int)
    ns = ap.parse_args(argv)

    if ns.cmd == "verify-checks":
        result = _load_result(ns.result) if ns.result else {"tool_calls": []}
        verdict = verify_checks(_load(ns.proposal), result, _load(ns.factory))
        json.dump(asdict(verdict), sys.stdout)
        sys.stdout.write("\n")
        return 0

    if ns.cmd == "reuse-review":
        proposal = reuse_review(_load(ns.pr), ns.head_sha)
        if proposal is None:
            return 3
        json.dump(proposal, sys.stdout)
        sys.stdout.write("\n")
        return 0

    if ns.cmd == "plan-gate":
        issue_obj: dict = {}
        if ns.issue:
            try:
                loaded = _load(ns.issue)
                if isinstance(loaded, dict):
                    issue_obj = loaded
            except (OSError, ValueError):
                issue_obj = {}
        labels = _labels_of(ns.issue) if ns.issue else []
        plan = _load(ns.plan)
        split_issues = plan.get("split_issues") or []
        split_depth = parse_split_depth(issue_obj.get("body"))
        decision = plan_gate(
            labels,
            _load(ns.factory),
            bool(plan.get("needs_human")),
            [str(f) for f in plan.get("files") or []],
            split_count=len(split_issues),
            split_depth=split_depth,
        )
        json.dump(asdict(decision), sys.stdout)
        sys.stdout.write("\n")
        return 0

    if ns.cmd == "triage-normalize":
        issue_obj: dict | None = None
        if ns.issue:
            try:
                loaded = _load(ns.issue)
                if isinstance(loaded, dict):
                    issue_obj = loaded
            except (OSError, ValueError):
                issue_obj = None
        issues_data = _load(ns.issues)
        open_issues = issues_data if isinstance(issues_data, list) else []
        out = normalize_triage(
            _load(ns.proposal),
            open_issues,
            allowed_labels_from_config(_load(ns.config)),
            issue_obj=issue_obj,
            target_issue=ns.target_issue,
        )
        json.dump(out, sys.stdout)
        sys.stdout.write("\n")
        return 0

    if ns.cmd == "amigos":
        from ..schemas.target_profile import Amigos

        section = _load(ns.factory).get("amigos") or {}
        a = Amigos.model_validate(section)
        json.dump({"product": a.product, "development": a.development, "testing": a.testing,
                   "two_hats": a.two_hats(), "any": bool(a.all())}, sys.stdout)
        sys.stdout.write("\n")
        return 0

    if ns.cmd in ("check-findings", "evidence-table"):
        results = [_load_result(p) for p in ns.results]
        if ns.cmd == "evidence-table":
            sys.stdout.write(evidence_table(results))
            return 0
        violations = check_findings(str(_load(ns.proposal).get("findings_md") or ""), results)
        json.dump({"ok": not violations, "violations": violations}, sys.stdout)
        sys.stdout.write("\n")
        return 1 if violations else 0

    if ns.cmd == "branch":
        issue = _load(ns.issue)
        prefix = "feat" if ns.agent == "builder" else "fix"
        sys.stdout.write(f"{prefix}/{issue['number']}-{slug(str(issue.get('title') or ''))}\n")
        return 0

    pr = _load(ns.pr)
    factory = _load(ns.factory)
    dependabot = _is_dependabot(pr)
    if ns.cmd == "classify-autonomy":
        deps = _bumped_deps(pr) if dependabot else []
        sys.stdout.write(classify_autonomy(pr.get("files") or [], factory, deps) + "\n")
        return 0
    plan_files = _load(ns.plan_files) if ns.plan_files else None
    decision = merge_policy(pr, factory, plan_files, dependabot, ns.trigger)
    json.dump(asdict(decision), sys.stdout)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
