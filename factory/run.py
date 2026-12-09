"""Harness entrypoint: python -m factory.run --agent A --phase P --inputs inputs/ --out out/ [--dry-run]."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import telemetry
from .config import (ROOT, ProfileError, apply_spike_model, issue_labels, load_config, load_profile,
                     resolve_run_spec)
from .guards import ContextGuard, GuardLog, LatencyGuard, PromptStats, QuotaGuard, ToolCallLog, ToolGuard, build_context_kwargs
from .guards.budget_guard import BudgetGuard
from .guards.edit_guard import EditGuard
from .guards.output_guard import redact, scan_obj
from .policy.plan_gate import INVALID_SPLIT, MAX_SPLIT_DEPTH, OVERSIZE_PLAN, parse_split_depth, plan_gate
from .tools.context import set_context_dir
from .tools.profile import set_profile
from .prompts import build_task_message, load_system_prompt, split_context
from .schemas import GuardEvent, RunResult, ToolCall, proposal_model_for
from .schemas.models import ModelSwitch

FINALIZE_PROMPT = (
    "Your budget for this phase is spent. If you have uncommitted changes and the git_commit tool is available, "
    "call it once now. Then emit the final structured proposal based on what you have, marking in notes what is "
    "incomplete. Do not call any other tool.")


def _issue_body(inputs: Path) -> str:
    p = inputs / "issue.json"
    if not p.is_file():
        return ""
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return str(data.get("body") or "") if isinstance(data, dict) else ""
    except (OSError, ValueError):
        return ""


def plan_refinement_prompt(reasons: list[str], files: list[str], max_files: int) -> str:
    """Prompt for the one-shot in-session refinement when a plan exceeds size:S or proposes < 2 split children."""
    if INVALID_SPLIT in reasons:
        detail = "Your `split_issues` proposed fewer than 2 child issues."
    else:
        detail = (
            f"Your plan lists {len(files)} file(s) ({', '.join(files)}), which exceeds the size:S limit "
            f"of {max_files} file(s)."
        )
    return (
        f"{detail} Either narrow the plan to at most {max_files} files (~100 changed lines) for one vertical slice, "
        "OR split it into 2 to 10 `size:S` vertical-slice child issues in `split_issues` (ordered with prerequisites "
        "first, each with `title`, `labels` including `size:S`, and `body` with Context, Acceptance criteria, Out of "
        "scope, and `Depends on`), setting `files: []` and `steps: []`. Emit the revised `PlanArtifact` now."
    )


def _no_changes_error(log: GuardLog) -> str:
    """Contract error text; names up to two distinct tool_guard blocks, the usual cause."""
    details: list[str] = []
    for e in log.events:
        if e["guard"] == "tool_guard" and e["detail"] not in details:
            details.append(e["detail"])
    return "implement proposed no file changes and no findings" + "".join(f"; blocked: {d}" for d in details[:2])


def needs_finalize(stop_reason: str, has_proposal: bool, nudged: bool) -> bool:
    """One more short invocation when the first ended without a proposal after a nudge or on a token/turn limit."""
    if has_proposal:
        return False
    return (stop_reason == "end_turn" and nudged) or stop_reason in ("limit_turns", "limit_total_tokens")


def key_tiers_from_env(cfg: dict[str, Any], env: Mapping[str, str]):
    """Free key first (GEMINI_FREE_API_KEY, optional), then GEMINI_API_KEY: paid when billing.enabled, else "default"."""
    from .gemini import KeyTier

    main = env.get("GEMINI_API_KEY") or ""
    free = env.get("GEMINI_FREE_API_KEY") or ""
    paid = bool((cfg.get("billing") or {}).get("enabled"))
    tiers = [KeyTier("free", free, False)] if free else []
    if main:
        tiers.append(KeyTier("paid", main, True) if paid else KeyTier("default", main, False))
    return tiers


def paid_allowance_from_env(env: Mapping[str, str]) -> float:
    """PAID_ALLOWANCE_USD from run-phases.sh; missing or unparseable is 0 (no paid spend)."""
    try:
        return max(0.0, float(env.get("PAID_ALLOWANCE_USD") or 0))
    except ValueError:
        return 0.0


def inline_context_for(context: dict[str, Any], phase: str) -> list[str] | None:
    """Context files to inline: the phase's `phase_context_files`, else `inline_context_files`, else all (None)."""
    per_phase = (context.get("phase_context_files") or {}).get(phase)
    if per_phase is not None:
        return list(per_phase)
    default = context.get("inline_context_files")
    return list(default) if default is not None else None


def _build_model(spec, fake: bool, cfg: dict[str, Any] | None = None):
    if fake:
        from .fake_model import FakeModel

        script_path = os.environ.get("FACTORY_FAKE_SCRIPT")
        script = json.loads(Path(script_path).read_text()) if script_path else None
        return FakeModel(script=script)
    from .gemini import FactoryGeminiModel

    cfg = cfg or {}
    tiers = key_tiers_from_env(cfg, os.environ)
    if not tiers:
        raise RuntimeError("GEMINI_API_KEY is not set")
    return FactoryGeminiModel(key_tiers=tiers, model_id=spec.model_id, params=spec.params,
                              paid_allowance_usd=paid_allowance_from_env(os.environ),
                              prices=(cfg.get("billing") or {}).get("prices_usd_per_m") or {},
                              fallback_model_ids=spec.fallback_model_ids,
                              first_event_timeout_s=spec.first_event_timeout_s,
                              unresponsive_switch_after=spec.unresponsive_switch_after,
                              throttle_waits=spec.throttle_waits, throttle_wait_max_s=spec.throttle_wait_max_s,
                              overload_waits=spec.overload_waits, overload_wait_s=spec.overload_wait_s,
                              overload_wait_max_s=spec.overload_wait_max_s,
                              paid_model_ids=spec.paid_model_ids)


def _usage(res) -> dict[str, int]:
    return _metrics_usage(getattr(res, "metrics", None))


def _metrics_usage(metrics) -> dict[str, int]:
    """Token totals from strands' EventLoopMetrics, which adds each model call's usage as it finishes."""
    u = getattr(metrics, "accumulated_usage", None) or {}
    return {"input_tokens": int(u.get("inputTokens", 0)), "output_tokens": int(u.get("outputTokens", 0)),
            "total_tokens": int(u.get("totalTokens", 0))}


def _in_chain(e: BaseException, name: str) -> bool:
    """True when a `factory.gemini.<name>` error is anywhere in the chain (strands wraps it in EventLoopException)."""
    from . import gemini

    cls = getattr(gemini, name)
    seen: set[int] = set()
    while e is not None and id(e) not in seen:
        if isinstance(e, cls):
            return True
        seen.add(id(e))
        e = e.__cause__ or e.__context__
    return False


def _write(out: Path, name: str, text: str) -> None:
    (out / name).write_text(text, encoding="utf-8")


def _context_oversize(ctx: Path, limit: int) -> str | None:
    """One line per context file plus total and limit when inputs/context exceeds the budget, else None."""
    if not ctx.is_dir():
        return None
    sizes = [(f.relative_to(ctx).as_posix(), len(f.read_text(encoding="utf-8", errors="replace")))
             for f in sorted(ctx.rglob("*")) if f.is_file()]
    total = sum(n for _, n in sizes)
    if total <= limit:
        return None
    return "; ".join([*(f"{name} {n}" for name, n in sizes), f"total {total} > {limit}"])


def _security_no_inputs(inputs: Path) -> str | None:
    """Error text when no security feed is readable (file missing, unparseable or every feed unavailable), else None."""
    names = ("code_scanning", "dependabot", "secret_scanning")
    try:
        feeds = json.loads((inputs / "security.json").read_text(encoding="utf-8"))["feeds"]
        if not isinstance(feeds, dict):
            raise ValueError("feeds is not an object")
    except (OSError, ValueError, KeyError, TypeError) as e:
        return f"inputs/security.json missing or unreadable: {type(e).__name__}"
    if any(isinstance(feeds.get(n), dict) and feeds[n].get("available") is True for n in names):
        return None
    parts = []
    for n in names:
        f = feeds.get(n) if isinstance(feeds.get(n), dict) else {}
        parts.append(f"{n}: {f.get('status')} {f.get('message') or 'unavailable'}")
    return "; ".join(parts)


def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    inputs = Path(args.inputs)
    run_json: dict[str, Any] = {}
    if (inputs / "run.json").is_file():
        run_json = json.loads((inputs / "run.json").read_text())
    run_id = os.environ.get("FACTORY_RUN_ID") or run_json.get("run_id") or uuid.uuid4().hex[:12]
    log = GuardLog()
    quota: QuotaGuard | None = None
    latency: LatencyGuard | None = None
    tool_log: ToolCallLog | None = None
    agent: Any = None
    model: Any = None
    result = RunResult(run_id=str(run_id), agent=args.agent, phase=args.phase, success=False,
                       stop_reason="not_started", dry_run=bool(args.dry_run))
    try:
        cfg = load_config()
        try:
            profile = load_profile(inputs)
        except ProfileError as e:
            result.stop_reason = "profile_invalid"
            result.error = redact(str(e))[:1000]
            return 1
        if args.agent == "security-triage":
            no_inputs = _security_no_inputs(inputs)
            if no_inputs:
                result.stop_reason = "no_inputs"
                result.error = redact(no_inputs)[:1000]
                return 1
        oversize = _context_oversize(inputs / "context", profile.limits.max_context_chars)
        if oversize:
            result.stop_reason = "context_oversize"
            result.error = redact(oversize)[:1000]
            return 1
        set_profile(profile)
        set_context_dir(inputs / "context")
        spec = apply_spike_model(cfg, resolve_run_spec(cfg, args.agent, args.phase), issue_labels(inputs))
        model_cls = proposal_model_for(args.agent, args.phase)
        telemetry.setup(str(run_id), args.agent, args.phase, run_json.get("issue_number"))

        from strands import Agent

        from .tools import build_tools

        quota = QuotaGuard(spec.max_model_calls, log)
        latency = LatencyGuard(spec.timeout_seconds, log)
        budget = BudgetGuard(spec.limits, spec.max_model_calls, quota, log,
                             soft_fraction=float(spec.context.get("budget_soft_fraction", 0.85)))
        tool_log = ToolCallLog()
        hooks = [ToolGuard(log, profile), tool_log, quota, latency, budget, PromptStats(),
                 ContextGuard(int(spec.context.get("tool_result_max_chars", 20000)), log)]
        if args.agent in ("builder", "bug-fixer"):
            hooks.append(EditGuard(args.phase, spec.limits, log,
                                   token_fraction=float(spec.context.get("edit_nudge_fraction", 0.35)),
                                   read_limit=int(spec.context.get("edit_read_limit", 12))))
        trace_attrs: dict[str, Any] = {"gen_ai.conversation.id": str(run_id), "factory.run_id": str(run_id), "factory.agent": args.agent,
                                       "factory.phase": args.phase, "factory.model": spec.model_key, "factory.model_id": spec.model_id,
                                       "factory.dry_run": bool(args.dry_run)}
        if run_json.get("issue_number") is not None:
            trace_attrs["work_tracker.issue_id"] = str(run_json["issue_number"])
        inline_ctx = inline_context_for(spec.context, args.phase)
        tool_names = list(spec.tools)
        if split_context(inputs, profile, inline_ctx)[1] and "read_context" not in tool_names:
            tool_names.append("read_context")  # some context files are listed, not inlined: let the agent read them
        model = _build_model(spec, args.fake_model, cfg)
        model_ids_used = getattr(model, "model_ids_used", None)
        if model_ids_used is not None:
            result.model_ids_used = model_ids_used
            result.model_switches = model.model_switches
            model.on_switch = lambda old, new: quota.extra_call()
            model.on_throttle_wait = quota.throttle_wait
        agent = Agent(
            name=telemetry.agent_name(args.agent, args.phase),
            model=model,
            system_prompt=load_system_prompt(args.agent, args.phase, Path(os.environ.get("FACTORY_ROOT") or ROOT), profile),
            tools=build_tools(tool_names),
            hooks=hooks,
            callback_handler=None,
            load_tools_from_directory=False,
            trace_attributes=trace_attrs,
            **build_context_kwargs(spec.context),
        )
        task = build_task_message(inputs, args.agent, args.phase, [out], profile, context_globs=inline_ctx)
        res = agent(task, limits=spec.limits, structured_output_model=model_cls)
        if needs_finalize(res.stop_reason, res.structured_output is not None, latency.nudged or budget.nudged):
            first_stop = res.stop_reason
            log.record("budget_guard", "finalize", first_stop)
            res = agent(FINALIZE_PROMPT, limits={"turns": 3}, structured_output_model=model_cls)
            if res.structured_output is None and res.stop_reason == "end_turn":
                res.stop_reason = first_stop  # keep the original limit value in result.json

        if (args.agent in ("builder", "bug-fixer") and args.phase == "plan" and not latency.hard_fired
                and res.stop_reason in ("end_turn", "tool_use") and isinstance(res.structured_output, model_cls)):
            dumped = res.structured_output.model_dump(mode="json")
            depth = parse_split_depth(_issue_body(inputs))
            gate = plan_gate(
                issue_labels(inputs),
                profile,
                bool(dumped.get("needs_human")),
                [str(f) for f in dumped.get("files") or []],
                split_count=len(dumped.get("split_issues") or []),
                split_depth=depth,
            )
            if (not dumped.get("needs_human") and depth < MAX_SPLIT_DEPTH
                    and (OVERSIZE_PLAN in gate.reasons or INVALID_SPLIT in gate.reasons)
                    and quota.calls < quota.max_model_calls and not quota.capped):
                refine_reasons = [r for r in gate.reasons if r in (OVERSIZE_PLAN, INVALID_SPLIT)]
                log.record("plan_gate", "oversize_refine", ",".join(refine_reasons))
                try:
                    refined = agent(
                        plan_refinement_prompt(
                            refine_reasons,
                            [str(f) for f in dumped.get("files") or []],
                            profile.limits.max_plan_files,
                        ),
                        limits={"turns": 4},
                        structured_output_model=model_cls,
                    )
                except Exception as refine_err:  # noqa: BLE001 - keep valid original proposal unless fatal guard/billing
                    if (latency.hard_fired or _in_chain(refine_err, "ModelBillingError")
                            or _in_chain(refine_err, "ModelPaidBudgetError")
                            or _in_chain(refine_err, "ModelOverloadedError")):
                        raise
                    log.record("plan_gate", "oversize_refine_fallback", type(refine_err).__name__)
                else:
                    if (not latency.hard_fired and refined.stop_reason in ("end_turn", "tool_use")
                            and isinstance(refined.structured_output, model_cls)):
                        res = refined

        result.stop_reason = res.stop_reason
        result.cycles = int(res.metrics.cycle_count)
        usage = _usage(res)
        result.usage = type(result.usage)(**usage)
        so = res.structured_output
        if latency.hard_fired:
            result.stop_reason = "timeout"
            result.error = "latency_guard hard timeout"
        elif res.stop_reason not in ("end_turn", "tool_use"):
            result.error = f"stop_reason={res.stop_reason}"
        elif not isinstance(so, model_cls):
            result.error = "no valid structured proposal"
        else:
            clean, findings = scan_obj(so.model_dump(mode="json"), profile)
            if (args.agent in ("builder", "bug-fixer") and args.phase in ("implement", "revise")
                    and not clean.get("files") and not (clean.get("findings_md") or "").strip()):
                result.error = _no_changes_error(log)
                result.stop_reason = "no_changes"
                _write(out, "proposal.json", json.dumps(clean, indent=2))
            elif findings:
                result.error = f"output_guard blocked secret patterns: {', '.join(findings)}"
                log.record("output_guard", "secret_in_output", ", ".join(findings))
            else:
                result.success = True
                # Strands reports the model's raw stop reason ("tool_use") when the structured-output
                # tool ends the loop; normalise it so consumers see the contract value.
                result.stop_reason = "end_turn"
                _write(out, "proposal.json", json.dumps(clean, indent=2))
                if args.phase == "research":
                    _write(out, "research.md", clean["research_md"])
                elif args.phase == "plan":
                    _write(out, "plan.md", clean["plan_md"])
    except BaseException as e:  # noqa: BLE001 - result.json must always be written
        result.success = False
        if latency is not None and latency.hard_fired:
            result.stop_reason = "timeout"
        elif quota is not None and quota.capped:
            result.stop_reason = "quota_cap"
        elif _in_chain(e, "ModelBillingError"):
            result.stop_reason = "billing_blocked"
        elif _in_chain(e, "ModelPaidBudgetError"):
            result.stop_reason = "paid_budget"
        elif _in_chain(e, "ModelOverloadedError"):
            result.stop_reason = "model_overloaded"
        else:
            result.stop_reason = "exception"
        result.error = redact(f"{type(e).__name__}: {e}")[:1000]
        if agent is not None:  # the calls that finished before the exception still spent tokens
            result.usage = type(result.usage)(**_metrics_usage(getattr(agent, "event_loop_metrics", None)))
        if isinstance(e, (KeyboardInterrupt, SystemExit)):
            raise
    finally:
        if latency is not None:
            latency.stop()
        result.model_calls = quota.calls if quota else 0
        result.throttles = quota.throttles if quota else 0
        if model is not None and getattr(model, "key_tiers", None):
            result.paid_cost_usd = round(model.paid_cost_usd, 6)
            result.paid_allowance_usd = model.paid_allowance_usd
            result.key_tiers_used = list(model.tiers_used)
            result.free_key = any(t.name == "free" for t in model.key_tiers)
        result.duration_s = round(time.monotonic() - started, 2)
        result.model_switches = [ModelSwitch.model_validate(s) for s in result.model_switches]  # live dicts from the model
        result.guard_events = [GuardEvent(**e) for e in log.events]
        result.tool_calls = [ToolCall(**c) for c in tool_log.calls] if tool_log else []
        _write(out, "result.json", result.model_dump_json(indent=2))
        telemetry.flush()
    return 0 if result.success else 1


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="factory.run")
    p.add_argument("--agent", required=True)
    p.add_argument("--phase", required=True)
    p.add_argument("--inputs", default="inputs/")
    p.add_argument("--out", default="out/")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--fake-model", action="store_true")
    return run(p.parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())
