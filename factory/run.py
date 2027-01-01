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
from .artifacts import build_diff_patch, build_transcript, capture_git_head, serialize_transcript
from .config import (ROOT, WEB_TOOLS, ProfileError, apply_spike_model, issue_labels, load_config, load_profile,
                     resolve_run_spec)
from .guards import ContextGuard, GuardLog, LatencyGuard, PromptStats, QuotaGuard, TddGuard, ToolCallLog, ToolGuard, build_context_kwargs
from .guards.budget_guard import BudgetGuard
from .guards.edit_guard import EditGuard
from .guards.output_guard import redact, scan_obj
from .guards.read_dedupe import ReadDedupeGuard
from .policy.plan_gate import INVALID_SPLIT, MAX_SPLIT_DEPTH, OVERSIZE_PLAN, parse_split_depth, plan_gate
from .policy.short_circuit import short_circuit_proposal
from .policy.triage_gate import allowed_labels_from_config, find_triage_refinement_targets
from .tools.context import set_context_dir
from .tools.net_sandbox import merge_network_policy, reset_sandbox_state, set_guard_log, set_network_policy
from .tools.profile import set_profile
from .tools.skills import set_skills
from .tools.workspace import workspace_root
from .prompts import build_task_message, extract_planned_files, load_system_prompt, split_context
from .schemas import GuardEvent, RunResult, ToolCall, proposal_model_for
from .schemas.models import ModelSwitch
from .schemas.target_profile import NetworkPolicy
from .skills import discover_skills

FINALIZE_PROMPT = (
    "Your budget for this phase is spent. If you have uncommitted changes and the git_commit tool is available, "
    "call it once now. Then emit the final structured proposal based on what you have, marking in notes what is "
    "incomplete. Do not call any other tool.")

MAX_TOKENS_RECOVER_PROMPT = (
    "Your previous response was truncated at the per-response output token limit (MaxTokensReachedException), "
    "so any incomplete tool call from that message was discarded. Continue from your partial progress in smaller "
    "incremental edits or shorter responses, or if your edits are ready (or budget is nearly spent), call git_commit "
    "if needed and emit the final structured proposal now.")

MAX_TOKENS_FINALIZE_PROMPT = (
    "Your previous response hit the per-response output token limit and your phase budget is nearly spent. "
    "If you have uncommitted changes and git_commit is available, call it once now, then emit a concise final "
    "structured proposal marking in notes what is incomplete. Do not call any other tool.")


def _load_json_dict(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def _optional_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool) or val == "":
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _issue_body(inputs: Path) -> str:
    data = _load_json_dict(inputs / "issue.json")
    return str(data.get("body") or "") if data else ""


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


def triage_refinement_prompt(targets: list[dict[str, Any]], max_files: int) -> str:
    """Prompt for the one-shot in-session refinement when triage leaves a trusted issue oversize or unsized."""
    lines: list[str] = []
    for t in targets:
        num = t["number"]
        reason = t["reason"]
        if reason == "empty_epic":
            lines.append(
                f"- #{num}: added `epic` without proposing at least 2 new child issues in `new_issues` "
                "(`empty_epic`). Referencing existing issues in a comment does not count."
            )
        elif reason == "invalid_split":
            lines.append(f"- #{num}: proposed fewer than 2 child issues (`invalid_split`).")
        elif reason == "oversize":
            lbls = ", ".join(t.get("labels") or []) or "size:M/size:L"
            lines.append(f"- #{num}: still carries {lbls} without a valid split (`oversize`).")
        else:
            lines.append(f"- #{num}: sets `status:backlog` without `size:S` (`unsized`).")
    summary = "\n".join(lines)
    return (
        "The following trusted issue(s) cannot enter `status:backlog` as proposed and would be rejected to "
        "`needs-human`:\n"
        f"{summary}\n"
        f"For each listed issue, either: (a) split it into 2 to 10 `size:S` vertical-slice child issues in "
        f"`new_issues` (with `parent` set to the issue number, labels including `size:S` and `status:backlog`, and "
        f"Context / Acceptance criteria / Out of scope / `Depends on`), adding `epic` and removing `status:backlog` on "
        f"the parent; OR (b) if it genuinely fits `size:S` (at most {max_files} files, ~100 changed lines, one "
        "vertical slice), add `size:S` (removing `size:M`/`size:L`) and state why in `comment`; OR (c) if intent is "
        "genuinely ambiguous, add `needs-human` and remove `status:backlog`. Emit the revised `TriageProposal` now."
    )


def _remaining_limits(spec_limits: dict[str, int], metrics: Any) -> tuple[dict[str, int], bool]:
    """Compute remaining phase limits after a partial invocation and whether budget is already near/exhausted."""
    rem = dict(spec_limits)
    near_or_exhausted = False
    cycles = int(getattr(metrics, "cycle_count", 0) or 0)
    used = _metrics_usage(metrics)
    if "turns" in spec_limits:
        left_turns = int(spec_limits["turns"]) - cycles
        if left_turns <= 3:
            near_or_exhausted = True
        rem["turns"] = max(1, left_turns)
    for limit_key, usage_key in (("total_tokens", "total_tokens"), ("output_tokens", "output_tokens")):
        if limit_key in spec_limits:
            left = int(spec_limits[limit_key]) - used[usage_key]
            if left <= 0:
                near_or_exhausted = True
            rem[limit_key] = max(1, left)
    return rem, near_or_exhausted


def _is_max_tokens_error(e: BaseException) -> bool:
    """True when a `strands.types.exceptions.MaxTokensReachedException` is anywhere in the exception chain."""
    from strands.types.exceptions import MaxTokensReachedException

    seen: set[int] = set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        if isinstance(cur, MaxTokensReachedException):
            return True
        seen.add(id(cur))
        cur = cur.__cause__ or cur.__context__
    return False


def _finalize_allowed_tools(model_cls: type[Any], tool_names: list[str]) -> frozenset[str]:
    """Tools allowed during a finalize pass: structured output tool, plus git_commit when available."""
    allowed = {model_cls.__name__}
    if "git_commit" in tool_names:
        allowed.add("git_commit")
    return frozenset(allowed)


def _invoke_with_max_tokens_recovery(agent: Any, task: str, spec_limits: dict[str, int], model_cls: type[Any],
                                     quota: QuotaGuard, latency: LatencyGuard, budget: BudgetGuard,
                                     log: GuardLog, *, tool_guard: ToolGuard | None = None,
                                     finalize_tools: frozenset[str] | None = None) -> Any:
    """Run primary agent invocation, allowing one bounded recovery turn on MaxTokensReachedException."""
    from strands.types.exceptions import MaxTokensReachedException

    try:
        return agent(task, limits=spec_limits, structured_output_model=model_cls)
    except MaxTokensReachedException:
        if latency.hard_fired or quota.capped or quota.calls >= quota.max_model_calls:
            log.record("budget_guard", "max_tokens_exhausted", f"calls={quota.calls}")
            raise
        rem, near_or_exhausted = _remaining_limits(spec_limits, getattr(agent, "event_loop_metrics", None))
        finalize_mode = latency.nudged or budget.nudged or near_or_exhausted
        prompt = MAX_TOKENS_FINALIZE_PROMPT if finalize_mode else MAX_TOKENS_RECOVER_PROMPT
        limits = {"turns": 3} if finalize_mode else rem
        log.record("budget_guard", "max_tokens_recover", f"attempt=1;calls={quota.calls}")
        use_finalize_guard = finalize_mode and tool_guard is not None and finalize_tools is not None
        if use_finalize_guard:
            tool_guard.set_finalize_tools(finalize_tools)
        try:
            return agent(prompt, limits=limits, structured_output_model=model_cls)
        except MaxTokensReachedException:
            log.record("budget_guard", "max_tokens_exhausted", f"attempt=1;calls={quota.calls}")
            raise
        finally:
            if use_finalize_guard:
                tool_guard.set_finalize_tools(None)


def _no_changes_error(log: GuardLog) -> str:
    """Contract error text; names up to two distinct tool_guard blocks, the usual cause."""
    details: list[str] = []
    for e in log.events:
        if e["guard"] == "tool_guard" and e["detail"] not in details:
            details.append(e["detail"])
    return "implement proposed no file changes and no findings" + "".join(f"; blocked: {d}" for d in details[:2])


def tools_for_run(agent: str, phase: str, spec_tools: list[str], labels: set[str], has_extra_context: bool,
                  has_skills: bool = False) -> list[str]:
    """Effective tool list for this run: drop web tools in implement/revise (except builder spike implement) and add read_context/load_skill if needed."""
    tools = list(spec_tools)
    if phase in ("implement", "revise") and not (agent == "builder" and phase == "implement" and "spike" in labels):
        tools = [t for t in tools if t not in WEB_TOOLS]
    if has_extra_context and "read_context" not in tools:
        tools.append("read_context")  # some context files are listed, not inlined: let the agent read them
    if has_skills and "load_skill" not in tools:
        tools.append("load_skill")
    return tools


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


def _build_model(spec, fake: bool, cfg: dict[str, Any] | None = None,
                 deadline_monotonic: float | None = None):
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
                              paid_model_ids=spec.paid_model_ids,
                              deadline_monotonic=deadline_monotonic)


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
    profile: Any = None
    ws_path: Path | None = None
    start_head: str | None = None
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
        ws_path = workspace_root() if os.environ.get("WORKSPACE") else None
        if args.phase in ("implement", "revise"):
            start_head = capture_git_head(ws_path)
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
        factory_net_policy = NetworkPolicy.model_validate(cfg.get("network_policy") or {})
        effective_net_policy = merge_network_policy(factory_net_policy, profile.network_policy)
        set_network_policy(effective_net_policy)
        set_guard_log(log)
        labels = set(issue_labels(inputs))
        factory_root = Path(os.environ.get("FACTORY_ROOT") or ROOT)
        skills = discover_skills(
            args.agent,
            args.phase,
            labels,
            factory_root=factory_root,
            inputs_dir=inputs,
            max_target_chars=profile.skills.max_skills_chars,
        )
        set_skills(skills)
        spec = apply_spike_model(cfg, resolve_run_spec(cfg, args.agent, args.phase), sorted(labels))
        model_cls = proposal_model_for(args.agent, args.phase)
        sc = short_circuit_proposal(args.agent, args.phase, inputs)
        if sc is not None:
            clean, findings = scan_obj(sc.model_dump(mode="json"), profile)
            if findings:
                result.stop_reason = "exception"
                result.error = f"output_guard blocked secret patterns: {', '.join(findings)}"
                log.record("output_guard", "secret_in_output", ", ".join(findings))
                return 1
            _write(out, "proposal.json", json.dumps(clean, indent=2))
            log.record("short_circuit", args.agent, "zero_work")
            result.success = True
            result.stop_reason = "no_work"
            return 0
        telemetry.setup(str(run_id), args.agent, args.phase, run_json.get("issue_number"))

        from strands import Agent

        from .tools import build_tools

        quota = QuotaGuard(spec.max_model_calls, log)
        latency = LatencyGuard(spec.timeout_seconds, log)
        budget = BudgetGuard(spec.limits, spec.max_model_calls, quota, log,
                             soft_fraction=float(spec.context.get("budget_soft_fraction", 0.85)))
        tool_guard = ToolGuard(log, profile)
        tool_log = ToolCallLog()
        hooks: list[Any] = [tool_guard]
        if args.agent == "builder" and args.phase == "implement":
            planned_files = extract_planned_files(inputs, [out], _load_json_dict(inputs / "issue.json"))
            tdd_guard = TddGuard(
                args.agent,
                args.phase,
                profile,
                log,
                is_spike=("spike" in labels),
                planned_files=planned_files,
            )
            hooks.append(tdd_guard)
        hooks.extend([ReadDedupeGuard(log), tool_log, quota, latency, budget, PromptStats(),
                      ContextGuard(int(spec.context.get("tool_result_max_chars", 20000)), log)])
        edit_guard: EditGuard | None = None
        if args.agent in ("builder", "bug-fixer"):
            edit_guard = EditGuard(
                args.phase,
                spec.limits,
                log,
                token_fraction=float(spec.context.get("edit_nudge_fraction", 0.35)),
                read_limit=int(spec.context.get("edit_read_limit", 12)),
                is_spike=(args.agent == "builder" and args.phase == "implement" and "spike" in labels),
                hard_turn_fraction=float(spec.context.get("edit_hard_turn_fraction", 0.6)),
                edit_error_nudge_limit=int(spec.context.get("edit_error_nudge_limit", 3)),
                edit_error_hard_limit=int(spec.context.get("edit_error_hard_limit", 6)),
            )
            hooks.append(edit_guard)
        trace_attrs: dict[str, Any] = {"gen_ai.conversation.id": str(run_id), "factory.run_id": str(run_id), "factory.agent": args.agent,
                                       "factory.phase": args.phase, "factory.model": spec.model_key, "factory.model_id": spec.model_id,
                                       "factory.dry_run": bool(args.dry_run)}
        if run_json.get("issue_number") is not None:
            trace_attrs["work_tracker.issue_id"] = str(run_json["issue_number"])
        inline_ctx = inline_context_for(spec.context, args.phase)
        tool_names = tools_for_run(args.agent, args.phase, spec.tools, labels,
                                   bool(split_context(inputs, profile, inline_ctx)[1]),
                                   has_skills=bool(skills))
        deadline_monotonic = started + max(0.0, spec.timeout_seconds - min(15.0, spec.timeout_seconds * 0.05))
        model = _build_model(spec, args.fake_model, cfg, deadline_monotonic=deadline_monotonic)
        model_ids_used = getattr(model, "model_ids_used", None)
        if model_ids_used is not None:
            result.model_ids_used = model_ids_used
            result.model_switches = model.model_switches
            model.on_switch = lambda old, new: quota.extra_call()
            model.on_throttle_wait = quota.throttle_wait
        agent = Agent(
            name=telemetry.agent_name(args.agent, args.phase),
            model=model,
            system_prompt=load_system_prompt(args.agent, args.phase, factory_root, profile),
            tools=build_tools(tool_names),
            hooks=hooks,
            callback_handler=None,
            load_tools_from_directory=False,
            trace_attributes=trace_attrs,
            **build_context_kwargs(spec.context),
        )
        task = build_task_message(
            inputs,
            args.agent,
            args.phase,
            [out],
            profile,
            context_globs=inline_ctx,
            workspace=workspace_root() if os.environ.get("WORKSPACE") else None,
            skills=skills,
        )
        finalize_tools = _finalize_allowed_tools(model_cls, tool_names)
        res = _invoke_with_max_tokens_recovery(
            agent, task, spec.limits, model_cls, quota, latency, budget, log,
            tool_guard=tool_guard, finalize_tools=finalize_tools,
        )
        if (not (edit_guard is not None and edit_guard.hard_stopped)
                and needs_finalize(res.stop_reason, res.structured_output is not None, latency.nudged or budget.nudged)):
            first_stop = res.stop_reason
            log.record("budget_guard", "finalize", first_stop)
            tool_guard.set_finalize_tools(finalize_tools)
            try:
                res = agent(FINALIZE_PROMPT, limits={"turns": 3}, structured_output_model=model_cls)
            finally:
                tool_guard.set_finalize_tools(None)
            if res.structured_output is None and first_stop != "end_turn":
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

        if (args.agent == "triage" and args.phase == "triage" and not latency.hard_fired
                and res.stop_reason in ("end_turn", "tool_use") and isinstance(res.structured_output, model_cls)):
            issue_obj = _load_json_dict(inputs / "issue.json")
            open_issues = _load_json_list(inputs / "issues.json")
            target_issue = _optional_int(run_json.get("issue_number"))
            if target_issue is None and issue_obj is not None:
                target_issue = _optional_int(issue_obj.get("number"))
            targets = find_triage_refinement_targets(
                res.structured_output.model_dump(mode="json"),
                open_issues,
                allowed_labels_from_config(cfg),
                issue_obj=issue_obj,
                target_issue=target_issue,
            )
            if targets and quota.calls < quota.max_model_calls and not quota.capped:
                detail = ",".join(f"#{t['number']}:{t['reason']}" for t in targets)
                log.record("triage_gate", "oversize_refine", detail)
                try:
                    refined = agent(
                        triage_refinement_prompt(targets, profile.limits.max_plan_files),
                        limits={"turns": 4},
                        structured_output_model=model_cls,
                    )
                except Exception as refine_err:  # noqa: BLE001 - keep valid original proposal unless fatal guard/billing
                    if (latency.hard_fired or _in_chain(refine_err, "ModelBillingError")
                            or _in_chain(refine_err, "ModelPaidBudgetError")
                            or _in_chain(refine_err, "ModelOverloadedError")):
                        raise
                    log.record("triage_gate", "oversize_refine_fallback", type(refine_err).__name__)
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
        elif edit_guard is not None and edit_guard.hard_stopped:
            result.stop_reason = edit_guard.hard_stop_kind or "no_edits_stall"
            result.error = f"edit_guard hard stop: {edit_guard.hard_stop_reason}"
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
        if _in_chain(e, "ModelBillingError"):
            result.stop_reason = "billing_blocked"
        elif _in_chain(e, "ModelPaidBudgetError"):
            result.stop_reason = "paid_budget"
        elif _in_chain(e, "ModelOverloadedError"):
            result.stop_reason = "model_overloaded"
        elif latency is not None and latency.hard_fired:
            result.stop_reason = "timeout"
        elif quota is not None and quota.capped:
            result.stop_reason = "quota_cap"
        elif _is_max_tokens_error(e):
            result.stop_reason = "max_tokens"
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
        try:
            messages = getattr(agent, "messages", []) if agent is not None else []
            transcript = build_transcript(
                messages, run_id=result.run_id, agent=args.agent, phase=args.phase, profile=profile,
            )
            _write(out, "transcript.json", serialize_transcript(transcript))
            if args.phase in ("implement", "revise"):
                base_ref = start_head or (run_json.get("commit_sha") or None)
                patch = build_diff_patch(ws_path, base_ref, profile=profile)
                if patch is not None:
                    _write(out, "diff.patch", patch)
        except Exception:  # noqa: BLE001 - companion exports must never block result.json
            pass
        _write(out, "result.json", result.model_dump_json(indent=2))
        telemetry.flush()
        set_skills(None)
        reset_sandbox_state()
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
