---
name: honeycomb-investigate
description: Read-only runbook for querying EU Honeycomb via the honeycomb-eu MCP server to investigate failing factory runs, 503/429 model retries and switches, token/prompt bloat, paid spend, tool-guard denials, and tick skip reasons.
---

# Investigating the factory in Honeycomb

Query EU Honeycomb read-only through the `honeycomb-eu` MCP server (`https://mcp.eu1.honeycomb.io/mcp`, configured in `.agents/plugins/honeycomb-eu/mcp_config.json`).

- **Team:** `nimeshjm-personal`
- **Environment:** `software-factory`
- **Board-as-code:** `docs/honeycomb/` (`factory` ops board: `board.json`, `panels/*.json`; `factory-prompts` token/prompt board: `prompts/board.json`, `prompts/panels/*.json`; `derived_columns.json`; `triggers.json`)

## Datasets (non-joinable)

Queries cannot join across the two datasets; correlate a run across them by matching `factory` `run_id` with `software-factory` `gen_ai.conversation.id` (or `factory.run_id`).

1. **`factory`** — Control-plane JSON events (`service = "factory-control-plane"`):
   - Event `name` values: `run.started`, `run.finished`, `pr.opened`, `pr.closed`, `tick.decision`, `tick.error`, `webhook.decision`.
   - Derived columns (`docs/honeycomb/derived_columns.json`):
     - `agent_d` — `agent`, backfilled from `run_id` for older events.
     - `run_ok` — `1` when `status = "success"`, else `0` (`AVG(run_ok)` = success rate).
     - `calls_ratio` — `DIV($model_calls, $reserved_calls)` (`1.0` = full reservation used).
     - `pr_merged` — `0` when `outcome = "closed_unmerged"`, else `1`.
     - `pr_first_pass` — `1` when `outcome = "merged_first_pass"`, else `0`.
     - `reason_d` — `tick.decision` `reason` without per-issue detail, falling back to `kind`.
     - `event_ts` — `EVENT_TIMESTAMP()` (epoch seconds, for newest-first failure ordering).

2. **`software-factory`** — Harness OTLP traces and span events (`meta.annotation_type = span_event`):
   - Spans: `invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool`.
   - Span events: `factory.tool_call`, `factory.model_switch`, `factory.model_retry`, `factory.prompt`, `factory.task_section`, `tool_guard.blocked`, `<guard>.event`, `exception`.
   - Derived columns:
     - `model_d` (`factory.model_id` for `factory.model_retry`, else `gen_ai.request.model`).
     - `agent_d` (`$factory.agent`), `dry_run` (`$factory.dry_run`) — cross-dataset board preset filters.
     - `is_chat`, `is_retry`, `is_tool_call` (`1`/`0` indicators for single-row ratio tables).
     - `cache_hit_ratio` — `DIV(COALESCE($gen_ai.usage.cache_read.input_tokens, 0), $gen_ai.usage.input_tokens)`.
     - `task_section_d` — normalizes `Pull request #N` / `Issue #N` to `Pull request` / `Issue`.
   - **Important:** `factory.model_id` on spans is the run's primary model and is wrong after a fallback switch — always group spans by `model_d` or `gen_ai.request.model`, not `factory.model_id`.

## Investigation recipes

- **Failing runs & stop reasons** (`factory`):
  Filter `name = run.finished` AND `dry_run != true` AND `status in ["failed", "timeout", "lost", "denied"]`; break down by `run_id, agent_d, subject, phase, stop_reason, error, workflow_run_url` (`MAX(event_ts)`). For live `AVG(run_ok)` or `Review verdicts` without unchanged-head Dependabot cache hits, also filter `stop_reason != reused_review`. Check `calls_ratio` for cap exhaustion (`1.0`). Trace a specific run in `software-factory` using `gen_ai.conversation.id = "<run_id>"`.

- **Model retries, switches & 503 overload waits** (`software-factory`):
  - Retries: filter `name = factory.model_retry`, break down by `factory.agent, factory.retry.reason, model_d` (`COUNT`). Reasons `overload_wait`, `server_error`, `stall` point to Gemini provider overload; `throttled_wait`, `throttled`, `daily_quota` indicate rate/quota pressure.
  - Switches: filter `name = factory.model_switch`, break down by `factory.model.from, factory.model.to, factory.model.reason` (`COUNT`).
  - Reliability ratio: compare `chat` spans vs `factory.model_retry` events broken down by `model_d, name`.

- **Prompt & tool-result token makeup** (`software-factory`):
  - Fixed vs history split: filter `name = factory.prompt`, calculate `AVG` of `factory.prompt.system_tokens`, `factory.prompt.tools_tokens`, `factory.prompt.task_tokens`, `factory.prompt.tool_results_tokens`, `factory.prompt.assistant_text_tokens`, `factory.prompt.tool_args_tokens`, `factory.prompt.edit_args_tokens` by `factory.agent, factory.phase`. Also check `AVG(factory.prompt.total_tokens)` and `AVG(factory.prompt.history_tokens)` by `factory.agent, factory.prompt.request` (flat curve = fixed prompt bloat; steep curve = growing history).
  - Prompt sections: filter `name = factory.task_section`, `AVG(factory.task.section_tokens)` by `factory.agent, factory.phase, factory.task.part, factory.task.section` (a `#2` suffix marks a duplicate block).
  - Tool result bloat: filter `name = factory.tool_call`, `SUM(factory.tool.result_tokens)` and `COUNT` (or `P50`/`P95`/`MAX`) by `factory.tool.name, factory.agent`.
  - Span totals & cache hits: filter `gen_ai.usage.input_tokens` exists, `SUM(gen_ai.usage.input_tokens)`, `SUM(gen_ai.usage.output_tokens)`, `SUM(gen_ai.usage.cache_read.input_tokens)` by `factory.agent, factory.phase, model_d`.

- **Tool-guard blocks & re-reads** (`software-factory`):
  - Guard denials: filter `name = tool_guard.blocked`, `COUNT` by `factory.agent, rule`. For all guard interventions (context truncation, edit nudges, tool blocks), filter `name ends-with .event`, `COUNT` by `guard, rule`.
  - Re-reads (over-aggressive trimming): filter `name = factory.tool_call` AND `factory.tool.name in ["read_file", "read_context"]`, `COUNT` by `factory.run_id, factory.tool.target` with `HAVING COUNT > 1`.

- **Paid spend vs cap** (`factory`):
  Filter `name = run.finished`, `SUM(paid_cost_usd)` by `agent_d` (daily granularity) against `billing.daily_paid_cap_usd` (`0.50` USD in `factory.config.json`). Check `stop_reason in ["paid_budget", "billing_blocked"]` if dispatch stops.

- **Tick skip reasons** (`factory`):
  Filter `name = tick.decision`, `COUNT` by `agent, reason_d` (daily granularity) to spot sustained gates (`bugs_first`, `no_eligible_feature`, `no_eligible_bug`, `in_flight`, `paid_budget`, `mark_lost`). Also check `name = tick.error` for `error`.

## Caveats

- **Read-only investigation:** Never mutate Honeycomb boards, queries, or columns via MCP. Board changes go in `docs/honeycomb/` and are applied only by the owner via `scripts/honeycomb-board.sh`.
- **Token history cutoff:** `usage.total_tokens` on `run.finished` (`factory` dataset) is only populated from `2026-11-22`; use `software-factory` `chat` spans (`gen_ai.usage.input_tokens` / `output_tokens`) for earlier history.
- **No cross-dataset joins:** Run two queries (one per dataset) when linking control-plane outcomes (`run_id`) to harness traces (`gen_ai.conversation.id`).
