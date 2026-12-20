# Factory contracts

Shared shapes across `factory/`, `.github/` + `scripts/`, `control-plane/`, and `agents/`. Change here first, then everywhere.

## Index
- `L5` `## Index` — Section map & line numbers
- `L29` `## Principles` — Trust boundary, output invariant, policy split
- `L34` `## Directories at run time (GitHub Actions job)` — Runner paths
- `L40` `## Harness CLI` — `factory.run`, guards, oversize refinement
- `L50` `## inputs/*.json` — Input JSONs, `pr.json`, prompt inlining & trims
- `L69` `## out/result.json` — Metrics, model switches, `ToolCallLog`
- `L75` `## out/proposal.json (per agent, Pydantic models in factory/schemas/)` — Proposal schemas
- `L86` `## Branch and title conventions` — Branch patterns & comment markers
- `L91` `## Labels` — State machine, `Plan hold`, `Triage size enforcement`, `Resume`, `Epics`, `Revise loop`, `GitHub writes`
- `L101` `## Light/dark` — `classify_autonomy` (`dark` vs `lit`)
- `L104` `## Merge policy (`factory.policy.merge_policy`)` — Merge gates, Dependabot, `Merge blocked after approval`
- `L110` `## Control plane HTTP (bearer `FACTORY_TOKEN` unless noted)` — Worker API, `/dashboard`, `Tick candidates`, backoff, webhooks
- `L124` `## Honeycomb events` — Datasets, OTLP/JSON events, `PromptStats`, `Board as code`
- `L134` `## Workflow wrappers` — Wrapper inputs, `phases` vs `extra_phases`, config sync
- `L139` `## Harness CLIs used by the scripts (implemented in `factory/`)` — Policy/schema/guard CLIs
- `L154` `## Web research (`web_search`, `fetch_url`) and spikes` — Web tools, spikes, `Findings checks`
- `L163` `## Model routing, fallback & paid budget` — `Model fallback`, `Model routing`, `Key tiers`, `Daily paid budget`, `Billing block`
- `L172` `## Stop reasons in result.json` — `stop_reason` values & precedence
- `L182` `## Post-step rules the scripts must honour` — Apply, `Review event`, `Reviewer on an unchanged head`, `Salvage`, `Plan comment`, `Amigos footer`
- `L193` `## Three amigos` — Human/agent boundary contract links
- `L196` `## Security triage (`security-triage` agent)` — Alert gather, guard, prompt/apply, pickup
- `L203` `## Target profile (`factory.yml` in the target repo → `inputs/factory.json`)` — Schema, baseline, validation, prompt rendering

## Principles
- **Agents propose, pipelines act.** Process env gets `GEMINI_API_KEY`, optional `GEMINI_FREE_API_KEY`, `HONEYCOMB_QUERY_KEY` (`incident-responder` only, read-only `<KEY_ID>:<KEY_SECRET>` → `Authorization: Bearer` to `factory.config.json#honeycomb.mcp_url`), and `TAVILY_API_KEY` (`builder`/`bug-fixer` tool-only, never exported); never GitHub/Cloudflare/smoke tokens.
- Every run writes `out/result.json`; success = `stop_reason == "end_turn"` + schema-valid `out/proposal.json`.
- Deterministic policy: `factory/policy/` (Python) and `control-plane/src/preflight.ts` (TS), both pure and unit-tested.

## Directories at run time (GitHub Actions job)
- `$GITHUB_WORKSPACE/` — factory checkout
- `$GITHUB_WORKSPACE/work/` — target repo checkout (`WORKSPACE`)
- `$GITHUB_WORKSPACE/inputs/` — gathered inputs (read-only for agent)
- `$GITHUB_WORKSPACE/out/` — agent outputs

## Harness CLI
`uv run python -m factory.run --agent <name> --phase <phase> --inputs inputs/ --out out/ [--dry-run]` (exit `0` only on success; always writes `out/result.json`).
- **Env:** `GEMINI_API_KEY`, `GEMINI_FREE_API_KEY`, `PAID_ALLOWANCE_USD` (`run-phases.sh`), `WORKSPACE`, `FACTORY_RUN_ID`, `OTEL_*`, `HONEYCOMB_QUERY_KEY` (incident in harness; pre-step for `verifier`/`incident-responder`), `TAVILY_API_KEY` (builder/bug-fixer only).
- **Budget wrap-up (`factory/guards/budget_guard.py`, `BudgetGuard`):** triggers once at `soft_fraction` (`0.85`) of `limits.total_tokens`/`turns` or `min(floor(0.85 * max_model_calls), max_model_calls - finalize_reserve)` (`finalize_reserve=3`), emitting `budget_guard/soft_nudge` + `end_turn="[budget_guard] ..."`. On nudge or `limit_turns`/`limit_total_tokens` without proposal, `factory.run` runs 1 finalize pass (`limits={"turns": 3}`): commit + emit proposal (valid → `end_turn`, else first `stop_reason`). Prompts name `[latency_guard]` and `[budget_guard]`.
- **Max-tokens recovery (`factory/run.py`):** on `MaxTokensReachedException` (when not `latency.hard_fired`/`quota.capped` and calls remain), emits `budget_guard/max_tokens_recover` + runs 1 bounded recovery (remaining `limits`, or `turns: 3` if nudged/low turns/cap hit); failure emits `budget_guard/max_tokens_exhausted` → `stop_reason: "max_tokens"`.
- **Edit nudge (`factory/guards/edit_guard.py`, `EditGuard`):** builder/bug-fixer `implement`/`revise`; appends `[edit_guard] ...` ≤2× at `edit_read_limit` (`12`) / `2×` or `edit_nudge_fraction` (`0.35`) without `edit_file` (`edit_guard/nudge`).
- **Plan oversize refinement (`factory/run.py`):** valid `PlanArtifact` (`needs_human: false`) hitting `oversize_plan`/`invalid_split` at `split_depth < MAX_SPLIT_DEPTH` (`3`) emits `plan_gate/oversize_refine` + 1 refinement (`turns: 4`) for 2..10 `size:S` children.
- **Triage oversize refinement (`factory/run.py`, `factory/policy/triage_gate.py`):** `find_triage_refinement_targets` flags unsplit/oversized/unsized (`invalid_split`/`oversize`/`unsized`) trusted non-`epic`/`spike`/`needs-human` issues (`depth < 3`) → `triage_gate/oversize_refine` + 1 refinement (`turns: 4`; exception → `triage_gate/oversize_refine_fallback`, keeps original).
- **Context & shell guards (`factory/guards/`):** `tool_result_max_chars = 8000` (`[... N chars truncated by context_guard ...]`; `fetch_url` in `SELF_CLIPPING_TOOLS` at 20k). `ToolGuard` blocks `profile.toolchain.checks[].run` in `shell_in_workspace` (`use_run_checks`) and history/branch-switching git (`git_history` in `factory/guards/tool_guard.py`). Full test output comes only from `run_checks` (1-line/check + last 60 failure lines).

## inputs/*.json
- `run.json`: `{run_id, agent, phase, dry_run, trigger, target_repo, issue_number|null, pr_number|null, commit_sha}`
- `issue.json` (`issue_number`, or linked `Closes|Fixes|Resolves #N`): `{number, title, body, state, createdAt, author{login}, authorAssociation, labels[], comments[{author, authorAssociation, body, createdAt}]}`
- `issues.json`: `[{number, title, labels[], state, authorAssociation, body_excerpt}]`
- `pr.json`: `{number, title, body, author, authorAssociation, labels[], headRefName, baseRefName, isDraft, mergeable, files[{path, additions, deletions, changeType}], diff (≤200k chars), checks[{name, status, conclusion}], reviews[{author, state}], reviewThreads[{id, isResolved, path, body}], plan_comment (<!-- factory:plan -->|null), factory_review ({body, commit_id, submitted_at}|null)}`
- `prs.json`: `[{number, title, author, labels[], headRefName, createdAt}]`
- `factory.json`: normalised profile from default branch (`validate-profile --write`).
- `deploy.json` (verifier): `{expected_sha, observed_sha|null, matched, elapsed_s, version_url}` or `{skipped: true}`.
- `smoke.json` (verifier): `{passed, tests[{name, status, error|null}]}`
- `honeycomb.json` (verifier, incident): `{enabled, liveness{events, min_events, passed, window_minutes}|null, errors[{signature, count, first_seen, last_seen, sample{...}}], error?: string}` (`verifier` window `min(errors.window_minutes * 60, max(300, elapsed_s + 120))`, or `min(errors*60, liveness*60, 900)` when skipped; query failure → `{enabled: true, liveness: null, errors: [], error: "honeycomb query failed"}`; error queries use `EVENT_TIMESTAMP()` `MIN`/`MAX` → UTC `first_seen`/`last_seen`, exclude `OTHER`/`TOTAL` & `count <= 0`, omit calc cols from `sample`).
- `security.json` (`security-triage`): see `Security triage`; `context/`: `profile.context_files` from default branch.
- **Prompt assembly (`factory/prompts.py`, `build_task_message`):** inlines `run.json`, issue + comments, PR + threads + `factory_review` + plan + diff, lists, `factory.json`, verifier/incident/security feeds, context files, `research.md`/`plan.md`. `read_file` stays in `work/`.
- **Task message trims:**
  1. `revise` opens with untrusted `## What to fix` (`review_todo`: review `fail` rows, verdict line, failing CI checks).
  2. Skips `<!-- factory:plan -->` comment when `pr.json.plan_comment` or `plan.md` exists.
  3. `context.phase_context_files` (`revise`: `["conventions.md", "architecture.md"]`) else `inline_context_files` (`["conventions.md"]`); remaining files listed for `read_context` (`inputs/context/` basenames, ≤20k chars).
  4. *Lean phases (`NO_WORK_LISTS`):* `plan`/`implement`/`revise`/`review` omit `open issues`/`open pull requests` and strip `PROFILE_KEYS` (`protected`, `secrets`, `risk`, `context_files`, `web`, `honeycomb`, `smoke`, `deploy`) from compact `factory.json`.
  5. *Old tool results (`context.trim_old_results`):* `preserve_recent: 6`, `threshold_tokens: 400`, `preview_tokens: 120`, `exempt_tools: ["fetch_url", "web_search"]` (`Offload.truncate`).

## out/result.json
`{run_id, agent, phase, success, stop_reason, model_calls, usage{input_tokens, output_tokens, total_tokens}, cycles, duration_s, guard_events[{guard, rule, detail, ts}], tool_calls[{name, target, status, http_status|null, result_chars, ts}], throttles, model_ids_used[], model_switches[{from, to, reason}], key_tiers_used[], free_key, paid_cost_usd, paid_allowance_usd, error|null}`
- `usage` sums finished calls (preserved on `exception`/`quota_cap`/`timeout`).
- `model_ids_used`: ordered distinct ids (`[]` for fake model); `model_switches`: `reason` ∈ `daily_quota|unresponsive:<detail>|<tier>_key:<reason>`.
- `tool_calls` (≤200): `target` (URL, query, path, command, or `run_checks` `"pass"|"fail"|"none"`, redacted ≤200 chars), `status` (`ok|error|blocked`), `http_status|null`, `result_chars`. `ToolCallLog` logs `[tool] ...` to stderr and emits `factory.tool_call` on Strands cycle span.

## out/proposal.json (per agent, Pydantic models in factory/schemas/)
- `triage` `TriageProposal`: `{issues[{number, labels_add[], labels_remove[], comment|null}], new_issues[{title, body, labels[], parent|null}], summary}`
- `builder`/`bug-fixer` `research` `ResearchArtifact`: `{research_md}` (`out/research.md`)
- `builder`/`bug-fixer` `plan` `PlanArtifact`: `{plan_md, files[], steps[], risk_notes[], needs_human: bool, split_issues[{title, body, labels[]}]}` (`out/plan.md`)
- `builder`/`bug-fixer` `implement` `BuildProposal`: `{branch, title, body, files[], checks_passed: bool, notes, findings_md: string|null}` (`files == []` + `findings_md` = spike; else `no commits ahead`)
- `builder`/`bug-fixer` `revise` `BuildProposal`: `branch` = `inputs/branch.txt`, `files`, `body` (`<!-- factory:revise -->`), `checks_passed`, `findings_md: null`
- `reviewer` `ReviewProposal`: `{verdict: "approve"|"request_changes"|"comment"|"needs_human", agent_checks[{name, status: "pass"|"fail"|"na", detail}], questions_for_human[], inline_comments[{path, line, body}], summary_md, ci_fix{attempted: bool, commit_message|null}}`
- `verifier` `VerifyProposal`: `{outcome: "pass"|"fail"|"skipped", evidence_md, bug{title, body, labels[]}|null, pr_comment|null}`
- `incident-responder` `IncidentProposal`: `{incidents[{signature, title, body, priority: 1|2|3, labels[], existing_issue|null}], summary}`
- `security-triage` `SecurityProposal`: `{findings[{source: "code_scanning"|"dependabot"|"secret_scanning", signature, alert_numbers[int], title, body, priority: 1|2|3, labels[], existing_issue|null}], resolved[{issue: int, signature, note}], summary}`

## Branch and title conventions
- Work branches: `feat/<N>-<slug>` (builder), `fix/<N>-<slug>` (bug-fixer); `[ci-fix]` commits by reviewer post-step only; PR body requires `Closes #N`.
- Salvage branches (post-step only): `backup/<N>-attempt<k>-<stop_reason>` or `backup/<N>-revise-attempt<k>-<stop_reason>` (`k` = existing + 1, `<stop_reason>` `[a-z0-9_]`).
- Comment markers: `<!-- factory:failure -->`, `<!-- factory:plan -->` (+ `<!-- factory:plan-files {...} -->`), `<!-- factory:split-depth <N> -->`, `<!-- factory:epic-closed -->`, `<!-- factory:review -->`, `<!-- factory:merge-blocked -->`, `<!-- factory:verify -->`, `<!-- factory:findings -->`, `<!-- factory:revise -->`, `<!-- factory:security:<sha256(signature)[:12]> -->`, `<!-- factory:security:resolved -->`.

## Labels
Canonical set in `factory.config.json#labels` (synced via `scripts/preflight-labels.sh`).
- **States:** `status:backlog → status:plan-review (held) → status:in-progress → status:in-review → status:done` (stays `status:in-review` during PR revise). PR labels: `revise:requested`, `revise:attempted`, `merge:blocked`.
- **Plan hold (`factory/policy/plan_gate.py`):** `plan_gate(...) -> {hold, reasons}` (`DEFAULT_MAX_PLAN_FILES=3`, `MAX_SPLIT_DEPTH=3`, `<!-- factory:split-depth <N> -->`). Holds on: `needs_human`; `split_count > 0` (`<2` → `invalid_split`, `depth >= 3` → `split_depth_exceeded`, else `split_to_small`); `split_count == 0` (`protected:<path>`, `empty_plan`, `oversize_plan`, or `hold_on` label without `plan:approved` → `label:<name>`; `plan:approved` lifts `label:*` only). `apply_plan` on `split_to_small` creates ≤10 `size:S` children (`status:backlog`, `size:S`, inherited metadata + `factory:accepted` if trusted, `{child:K}`, `Part of #$ISSUE`, `split-depth <D+1>`), posts `<!-- factory:plan -->`, and converts parent to `epic` (stripping active status/`plan:approved`); other holds set `status:plan-review` (+ `needs-human` except `label:*`), strip `plan:approved`.
- **Triage size enforcement (`factory/policy/triage_gate.py`):** `normalize_triage` (`triage-normalize`) caps `new_issues` at 10; valid splits (trusted parent, `>=2` children, `depth < 3`) force children `status:backlog` + `size:S` + inherited metadata + `factory:accepted` + `Part of #<parent>` + `split-depth <D+1>`, remap `{child:K}`, and convert parent to `epic`; invalid splits drop children + add `needs-human`. Standalone non-`spike` `new_issues` missing `size:S` (or `size:M`/`L`) lose `status:backlog`. Existing issues: untrusted → `needs-human` only; `size:S` strips `size:M`/`L`; resulting non-`epic`/`spike`/`needs-human` with `size:M`/`L` or `status:backlog` without `size:S` loses `status:backlog` + gains `needs-human` + comment.
- **Resume:** `status:plan-review` + `plan:approved` (no `needs-human`/`epic`) enters candidate queue; `gather-inputs.sh phases` runs `implement` only unless `plan_lists_no_files`/`plan_exceeds_max_files` without `spike` (strips `plan:approved` in `inputs/issue.json`). Re-plan: remove `plan:approved`, set `status:backlog`. Missing `risk:*` → `awaiting-risk`.
- **Epics (`epic`):** excluded from `candidateQueue`, `urgentBugs`, dashboard `plan-review`. Children link via `Part of #N` (`parseParentEpics`). Open `epic` with 0 open + ≥1 closed child auto-closes (`<!-- factory:epic-closed -->`, `status:done`, `completed`) via `issues closed` webhook (pre-drop) or cron (`MAX_EPIC_CLOSES_PER_TICK=5`).
- **Revise loop (1 attempt/factory PR `app/<app_slug>`, `^(feat|fix)/(\d+)-`):** (1) `apply_review` on `request_changes` (if `!ci_fix.attempted`) adds `revise:requested` (or `needs-human` if `revise:attempted`); (2) `preflight.reviseCandidates` dispatches ahead of `candidateQueue` (`phase="revise"`, `revise:N`, ignores `backpressure`/`bugs_first`, gated by `failureBackoff("revise:N")`); (3) `apply_revise` validates branch/HEAD/fast-forward/`≥1` commit/`guard_diff` (`revise-guard-ok`), swaps `revise:requested` → `revise:attempted` pre-push (failure adds `needs-human`), pushes, runs `verify-checks` (`gh pr ready` if draft & passed; `apply_implement` also holds `--draft` if unverified), comments `<!-- factory:revise -->` (`scripts/README.md`).
- **GitHub writes (`scripts/lib.sh`):** `gh_retry` retries transient errors ≤ `GH_RETRY_MAX` (`4`) times (`2, 4, 8s + ≤1s` jitter); 4xx fails immediately.

## Light/dark
`autonomy:dark` iff all paths match `factory.json.dark_paths` and no dependency bump touches `lit_dependencies` (with `dark_dependency_bumps: true`, bumps confined to `toolchain.dependency_files` are `dark` unless `lit_dependencies`). Else `autonomy:lit`. `factory.yml`/`.github/**` always `lit` (`factory.policy.classify_autonomy`).

## Merge policy (`factory.policy.merge_policy`)
Merge iff: CI green, threads resolved, `Closes #N` (`feat`/`fix`), touched ⊆ plan files (factory PRs; deleted checked), diff ≤ `limits.max_diff_lines` (300, excl. deleted files & `LOCKFILES` in `factory/policy/merge.py`) & ≤ `limits.max_diff_files` (8, excl. deleted; lockfiles counted), and (`autonomy:dark` or qualifying `APPROVED`; deleted files still checked by `classify_autonomy`).
- **Amigos rule:** non-empty `amigos` requires `APPROVED` from listed login (case-insensitive, non-author); else any non-bot, non-author `APPROVED`.
- **Dependabot:** ≤1 merge/run, cron-only (oldest open without `needs-human`); failed setup labels `needs-human` without model call.
- **Merge blocked after approval:** `merge-policy` → `{merge, reasons, approved}`. In `apply_review`, `!merge && approved` adds `merge:blocked` + `<!-- factory:merge-blocked -->` (`PATCH` if changed); `merge || !approved` removes `merge:blocked`.

## Control plane HTTP (bearer `FACTORY_TOKEN` unless noted)
- `POST /webhooks/github` (HMAC `GITHUB_WEBHOOK_SECRET`, no bearer)
- `POST /runs/:id/started` `{agent, phase, workflow_run_url}` → `{ok: true, paid_allowance_usd}` (`runs.paid_reserved_usd`, `0003_paid_budget.sql`; `ledger-post.sh started` writes `out/paid_allowance.txt`, `0` on fail).
- `POST /runs/:id/finished` `{status: "success"|"failed"|"timeout"|"denied"|"lost", stop_reason, model_calls, usage, pr_number|null, issue_number|null, phase?, error?, throttles?, dry_run?, verdict?, paid_cost_usd?, free_key?}` (`runs.error` ≤300; `ledger-post.sh finished` sets `error` from phase / `out/step-error.txt` + ≤2 `; blocked:`, plus `paid_cost_usd` & `free_key`). `stop_reason: "billing_blocked"` sets `config.paused = 1` + alert (`free_key` false) or `config.paid_blocked_month` (`YYYY-MM` UTC, `paid_allowance_usd = 0`) + alert (`free_key: true`); `POST /admin/resume` clears both.
- `GET /status` (no auth) → `{paused, today{model_calls, reserved, quota, paid_usd, paid_reserved_usd, paid_cap_usd, paid_blocked}, in_flight[], last_tick{at, decisions[]}}`
- `GET /dashboard[?hours=48&format=json]` (no auth; `Accept: text/html` unless `?format=json`; `Cache-Control: public, max-age=60`; `hours` `1..168`; no `?ui=` toggle): JSON `DashboardDoc` (`control-plane/src/dashboard.ts`: `today`, `in_flight`, `blocked` [20 kinds, severity-ordered, `blocks_factory`, `linked_issue`, `linked_pr`, `priority`, `also_lit`, `run`], `open_prs` [`needs-human|merge-blocked|awaiting-approval|revise-queued|in-review`], `next`, `happened`, `costs` [4dp, `computePaidBudget`, `paidExhausted`], `github_error`). HTML renders 4-col flow + `System & background` (`Review & Merge` gets PR-linked runs/flights) + `AUTO_REFRESH_SECONDS=60` ([`control-plane/README.md#dashboard`](control-plane/README.md#dashboard), `dashboard-html.ts`).
- `POST /admin/pause`, `POST /admin/resume`
- **Tick candidates (`control-plane/src/preflight.ts`):** `builder` picks `feature`/`enhancement` and `bug-fixer` picks `bug` (`chore`/`performance` excluded): open non-`epic` with `status:backlog` or `status:plan-review`+`plan:approved` (no `needs-human`), priority then number (`needs-split` [non-`spike` `size:M`/`L`] → `awaiting-risk` [`builder` only] → `awaiting-size` [non-`spike` missing `size:S`] → `failureBackoff`). `phase=""`; `gather-inputs.sh phases` runs `implement` only when `plan:approved` + plan exist unless `plan_lists_no_files`/`plan_exceeds_max_files` (`scripts/lib.sh`, strips `plan:approved` in `inputs/issue.json`). Revise runs first (`revise:N`); open `epic` with 0 open + ≥1 closed child emits `close_epic` (≤5/tick).
- **Triage candidates (`triageCandidates`):** dispatches `triage` (`issue:<N>`) for unlabeled issues, then trusted `needs-split` (`size:M`/`L`) or `awaiting-size` (backlog/approved work item missing `size:*`), gated by `failureBackoff` + `TRIAGE_REFINEMENT_COOLDOWN_MIN=60` (`triage-cooldown`).
- **Reviewer retry (`overloadedReviews`):** open non-`needs-human` PRs whose latest `reviewer` (`pr:N`) failed `model_overloaded` ≥ `OVERLOAD_RETRY_MIN=60`m ago, `< OVERLOAD_RETRY_CAP=3` in 26h → `reviewer`/`pr:N`/`review`.
- **Failure backoff (`failureBackoff`):** `issue:N`/`revise:N` failures in 24h post-`success`: 1 → +60m, 2 → +180m, ≥3 (`FAILURE_CAP`) → +24h (`retry-after:<ISO>` / `failure-cap:<ISO>`).
- **Dispatch:** `workflow_dispatch` on `factory.config.json#factory` (`ref`, `<agent>.yml`), string inputs `{run_id, issue, pr, phase, dry_run}`.
- **Webhook mapping** (`[bot]` dropped except `check_suite`, `workflow_run`, `code_scanning_alert`, `dependabot_alert`; `pr.opened`/`pr.closed` and `issues closed` epic auto-close run pre-drop): `issues opened`→`triage`; `issues closed` (`Part of #N`)→`closeEpicIfOpen`; `pull_request opened|synchronize` & `check_suite completed` (first PR)→`reviewer` (`pr:N`); `pull_request_review submitted` (`approved`)→`reviewer` (debounced vs in-flight only); `workflow_run completed` (deploy on default branch, `success`)→`verifier` (`deploy:<sha>`); `code_scanning_alert created|appeared_in_branch` & `dependabot_alert created`→`security-triage`; `pull_request closed`→`pr.closed`. Events: `issues, pull_request, pull_request_review, check_suite, workflow_run, code_scanning_alert, dependabot_alert`.

## Honeycomb events
Two EU datasets (`factory.config.json#honeycomb.api_base`, 100% sampled, no joins, correlated via `run_id` == `gen_ai.conversation.id`/`factory.run_id`, absent fields `null`):
- **`factory`** (`HONEYCOMB_DATASET`): plain JSON (`service: "factory-control-plane"`, `honeycomb.ts`).
- **`software-factory`** (`OTEL_SERVICE_NAME`): OTLP spans (`invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool`) + span events (`meta.annotation_type=span_event`), attrs `factory.run_id`, `factory.agent`, `factory.phase`, `gen_ai.conversation.id`, `gen_ai.agent.name`, `OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`.
- **Control plane events:** `run.started {run_id, agent, subject, phase, trigger, workflow_run_url, queue_s}`; `run.finished {run_id, agent, subject, trigger, status, stop_reason, phase, error, model_calls, reserved_calls, throttles, usage.{input_tokens,output_tokens,total_tokens}, duration_s, queue_s, issue_number, pr_number, workflow_run_url, dry_run, verdict, paid_cost_usd, free_key}` (`mark_lost`: `lost`/`timeout_no_report`, `error` ≤300, `verdict` ∈ `approve|request_changes|comment|needs_human|null`); `pr.closed {pr_number, issue_number, agent, merged, outcome, revised, needs_human, autonomy, author, merged_by, open_s}` (`outcome` ∈ `merged_first_pass|merged_after_revise|closed_unmerged`, `autonomy` ∈ `lit|dark|null`); `pr.opened {pr_number, issue_number, agent, draft, author}`; `epic.closed {epic_number, trigger, trigger_issue?, closed_children?}`; `tick.decision {kind, agent?, subject?, run_id?, reserved?, reason?, epic?, closed_children?, ok?}` (`dispatch|mark_lost|close_epic|skip`); `tick.error {error}`; `webhook.decision {event, ...}`.
- **Harness spans & events:** model spans (`gen_ai.usage.*`, `factory.model_id`); `factory.tool_call {factory.tool.name, factory.tool.target, factory.tool.status, factory.tool.http_status?, factory.tool.result_chars, factory.tool.result_tokens}`; `tool_guard.blocked {rule, ...}`; `<guard>.event {guard, rule, detail}`; `factory.model_switch {factory.model.from, factory.model.to, factory.model.reason}`; `factory.model_retry {factory.model_id, factory.retry.reason, factory.retry.attempt}` (`throttled_wait|overload_wait|throttled|stall|server_error|transport_error|daily_quota`).
- **Derived columns (`docs/honeycomb/derived_columns.json`):** `factory` (`agent_d`, `calls_ratio`, `run_ok`, `pr_merged`, `pr_first_pass`, `reason_d`, `event_ts`) and `software-factory` (`model_d`, `agent_d`, `dry_run`, `is_chat`, `is_retry`, `is_tool_call`, `cache_hit_ratio`, `task_section_d`); `agent_d` & `dry_run` span both for preset filters.
- **PromptStats (`factory/guards/prompt_stats.py`):** every `BeforeModelCallEvent` emits `factory.prompt {request, messages, tools, total_chars, total_tokens, history_tokens, system_tokens, tools_tokens, task_tokens, tool_results_tokens, assistant_text_tokens, tool_args_tokens, edit_args_tokens, other_tokens, projected_tokens}` (`factory.prompt.*`); request 1 emits `factory.task_section` (≤40; `(preamble)`, ` #2`): `{factory.task.part, factory.task.section, factory.task.section_order, factory.task.section_chars, factory.task.section_tokens}` (`ceil(chars/4)`).
- **Board as code (`docs/honeycomb/`):** `derived_columns.json`, `board.json` + `panels/` (`factory`), `prompts/board.json` + `prompts/panels/` (`factory-prompts`), `triggers.json`; applied by `scripts/honeycomb-board.sh [--dry-run] [--triggers]` (`HONEYCOMB_CONFIG_KEY`, `HONEYCOMB_RECIPIENT_ID`; [`docs/SETUP.md#honeycomb-board`](docs/SETUP.md#honeycomb-board)).

## Workflow wrappers
`triage.yml`, `builder.yml`, `bug-fixer.yml`, `reviewer.yml`, `verifier.yml`, `incident-responder.yml`, `security-triage.yml` take string inputs `{run_id, issue, pr, phase, dry_run}` and invoke `agent-run.yml`.
- Empty `phase` runs `agents.<agent>.phases`; `extra_phases` (`["revise"]`) runs only when named.
- `resolve_run_spec` & `gather-inputs.sh phases` accept `phases ∪ extra_phases` (`phase_overrides` required); `check-config-sync.sh` enforces `extra_phases` budgets ≤ default sum; `proposal_model_for` maps `(builder|bug-fixer, revise)` → `BuildProposal`.

## Harness CLIs used by the scripts (implemented in `factory/`)
Run via `uv run python -m ...`:
- `factory.schemas validate --agent A --phase P --file out/proposal.json` (exit `0`/`1`; `dump [dir]`)
- `factory.guards.output_guard --file F [--file G] [--profile inputs/factory.json]` → `{"blocked", "findings"}` (exit `2` if blocked; baseline in `factory/guards/output_guard.py` + `profile.secrets.patterns`)
- `factory.schemas validate-profile --file inputs/factory.json [--write]` (exit `0`/`1`, YAML/JSON)
- `factory.policy classify-autonomy --pr inputs/pr.json --factory inputs/factory.json` → `dark|lit`
- `factory.policy merge-policy --pr inputs/pr.json --factory inputs/factory.json [--plan-files out/plan_files.json] --trigger cron|webhook` → `{"merge", "reasons", "approved"}`
- `factory.policy plan-gate --issue inputs/issue.json --factory inputs/factory.json --plan out/proposal.json` → `{"hold", "reasons"}`
- `factory.policy triage-normalize --proposal out/proposal.json --issues inputs/issues.json [--issue inputs/issue.json] --config factory.config.json [--target-issue N]` → `{issues, new_issues, warnings, summary}`
- `factory.policy verify-checks --proposal F [--result R] --factory inputs/factory.json` → `{"passed", "reason"}` (exit `0`)
- `factory.policy reuse-review --pr inputs/pr.json --head-sha <sha>` → exit `0` + `ReviewProposal` if Dependabot & `factory_review` matches `<sha>` with `**Verdict:**`; else exit `3`
- `factory.policy amigos --factory inputs/factory.json` → `{"product", "development", "testing", "two_hats", "any"}`
- `factory.schemas check-context --profile inputs/factory.json --root <dir>` → exit `0` if ≤ `limits.max_context_chars`, else `1`
- `factory.tools.honeycomb --profile inputs/factory.json --agent <agent> --out inputs/honeycomb.json [--deploy inputs/deploy.json]` → Honeycomb MCP `run_query` (`$HONEYCOMB_QUERY_KEY`), exit `0`/`1`

## Web research (`web_search`, `fetch_url`) and spikes
Available in builder/bug-fixer `research`/`implement` only (never `plan`) when `profile.web.allowed_hosts` non-empty; output is untrusted literal data.
- `web_search(query, max_results=5)` (`factory/tools/web_search.py`): Tavily POST (`TAVILY_API_KEY` tool-only, `1..400` chars, `1..8` results, `trust_env=False`, 10s), `<untrusted source="web_search">` ≤8k chars, cap `10`/phase (`search_cap`, `search_query`).
- `fetch_url(url)` (`factory/tools/fetch.py`): GET, `trust_env=False`, manual redirects re-checked, 10s, 200 KB (2 MB JSON + key tree), `<untrusted source="<url>">` ≤20k chars, cap `20`/phase (`fetch_cap`).
- `url_allowed` (`factory/guards/tool_guard.py`): `https` only (`fetch_scheme`), no userinfo/non-443 (`fetch_url_shape`), host in `allowed_hosts` (`fetch_host`, `fetch_disabled`), no private/loopback DNS/IP (`fetch_private_address`).
- **Spikes:** builder `spike` issue posts comment (no PR). `apply_implement` checks `builder` + `web.allowed_hosts`, ≥1 fetched `http_status` in `research`/`implement` `result.json`, `check-findings` exit `0`, posts `<!-- factory:findings -->` + `## Evidence (recorded by the pipeline)` (`evidence-table`), adds `status:done`, and closes issue.
- **Findings checks (`factory/policy/findings.py`):** `check-findings` verifies every 3-digit `"HTTP status"` per heading section against `fetch_url` on a URL in that section (exit `0`/`1`); `evidence-table` formats fetches + searches.
- **Spike models:** `spike` issues route `research` → `models.spike_research`, `implement` → `models.spike` (`apply_spike_model` takes `min(phase, model)` for `max_model_calls` & `total_tokens`; `factory.config.json#models`).

## Model routing, fallback & paid budget
- **Model routing (`factory.config.json#models`):** `design`, `review`, `strong`, `cheap`, `spike_research`, `spike`. `gemini-helium` (free-tier eligible; succeeds `gemini-4-hydrogen`, drops the `4` prefix, supports `minimal`–`xhigh` thinking, `$1.50/$7.50` per 1M tokens and `$0.075` implicit cached input) sits last in non-`cheap` free fallback chains (and second after `gemini-3.8-flash` on `design`/`review`). `gemini-4-argon` is deprecated (effective 2026-12-15, auto-routes to `gemini-4-carbon`), and `gemini-4-carbon`/`gemini-4-neon` remain unrouted. Element models count thinking in `max_output_tokens` (Gemini 4 also rejects `minimal` thinking and ignores `temperature`; `gemini-helium` reintroduces `minimal`), and cross-gen thought signatures remain undocumented.
- **Model fallback (`factory/gemini.py`):** buffers `messageStart` until content arrives; pre-stream daily 429 (`QuotaFailure` `PerDay` / `"per day limit exceeded"`) switches `fallback_model_ids` (`factory.model_switch`, `factory.model_id`, `model_calls++`, immediate resend).
- **Unresponsive model fallback:** unstreamed `throttled`, `server_error` (503/`UNAVAILABLE`), `transport_error`, or `stall` (`> first_event_timeout_s`, default `150`s) switches at `unresponsive_switch_after` (`2`, `unresponsive:<detail>`), else raises `ModelThrottledException`. `factory/run.py` passes `deadline_monotonic` (`started + timeout - min(15s, 5%)`) to cap waits and raise `ModelOverloadedError` at deadline on unpaid tiers when a paid tier exists.
- **Per-minute throttle wait & Overload wait:** pre-unresponsive on same model: `throttle_waits` (`3`: `retryDelay+1s`, else `15s` doubling, max `65s`) and `overload_waits` (`3`, `2` on `design`/`review`: `20/40/60s`) emit `factory.model_retry`, call `QuotaGuard.throttle_wait()` (`throttles++`), and resend.
- **Key tiers:** `free` (`GEMINI_FREE_API_KEY`) then `paid` (`GEMINI_API_KEY` if `billing.enabled`) else `default`. Daily quota enters `paid` (`<tier>_key:<reason>`); transient failures (`unresponsive:*`) **never** enter `paid` when `paid` exists → `ModelOverloadedError` (`stop_reason: "model_overloaded"`). `result.json` logs `key_tiers_used`, `free_key`, `paid_cost_usd`, `paid_allowance_usd`.
- **Daily paid budget (`factory.config.json#billing`):** `daily_paid_cap_usd: 0.5`, `run_paid_cap_usd: 0.3`, `prices_usd_per_m` (`cached_input` default `0.1 × input`), mirrored in `DAILY_PAID_CAP_USD`/`RUN_PAID_CAP_USD`. `started` computes `paidAllowance` (`0` if `paid_blocked_month` matches UTC month, else `floor_4dp(min(run_cap, max(0, daily_cap - spent - reserved)))`); `run-phases.sh` passes `PAID_ALLOWANCE_USD` minus prior phase spend; pre-request `paid_cost_usd >= allowance` raises `ModelPaidBudgetError` → `paid_budget`. `paidExhausted` (`paid_budget` since `max(00:00, 07:00 UTC)` with `< $0.005` left) blocks ticks/webhooks (`paid_budget`); `/status` `today` exposes `paid_*`.
- **Billing block:** `is_billing_error` (402 or prepayment/spend-cap messages, even post-stream) raises `ModelBillingError` → `stop_reason: "billing_blocked"`. Control plane pauses factory or blocks paid key for UTC month; salvage preserves revise labels.

## Stop reasons in result.json
`end_turn` (`success: true` if proposal valid; `reused_review` written by `run-phases.sh`). Failure reasons:
- `limit_turns`, `limit_total_tokens`, `limit_output_tokens` (one finalize pass attempted)
- `max_tokens` (single response `max_output_tokens` + failed/skipped recovery)
- `quota_cap`, `timeout`, `cancelled`, `exception`, `model_overloaded`, `paid_budget`, `billing_blocked`
  - Precedence: `billing_blocked` > `paid_budget` > `model_overloaded` > `timeout` (`latency.hard_fired`) > `quota_cap` (`quota.capped`) > `max_tokens` > `exception`.
- `no_inputs` (`security-triage` missing/all-false `security.json`, pre-model)
- `no_changes` (`implement`/`revise` emitted `files == []` & no `findings_md`; `success: false`, `error` includes ≤2 `; blocked:`)
- `context_oversize` (`inputs/context/` > `profile.limits.max_context_chars`, pre-model)

## Post-step rules the scripts must honour
- **Triage & derived issues:** `apply_triage` normalises via `triage-normalize`, creates `new_issues` before updating `issues`, substitutes `{child:K}`, writes `Part of #N` + `<!-- factory:split-depth <D+1> -->`. Verifier, incident-responder, security-triage, and trusted-target/trusted-parent triage `new_issues` get `factory:accepted` (`apply_verify` stamps `size:S` on bugs).
- **CI fix (`reviewer`):** `ci_fix.attempted == true` without `ci-fix:attempted`: run `toolchain.format` (`null` → `needs-human`), commit `[ci-fix] <msg>`, push, add `ci-fix:attempted`.
- **Review event (`post_review`):** `<!-- factory:review -->` then `**Verdict:** <verdict>`. `request_changes` posts `REQUEST_CHANGES` only on non-factory PRs (`COMMENT` on `app/<app_slug>`), 3-attempt fallback; triggers revise rule post-`merge-policy` only if `!ci_fix.attempted`.
- **Reviewer on an unchanged head (`scripts/run-phases.sh`):** for `reviewer` (`review`) + `HEAD_SHA`, if `reuse-review` exits `0`, writes proposal + `result.json` (`success: true`, `stop_reason: "reused_review"`, `model_calls: 0`) and applies normally.
- **Shared `out/`:** builder/bug-fixer phases share `out/` (`research.md`, `plan.md`).
- **Salvage (`scripts/salvage-run.sh`):** runs post-apply (`phases_ok.txt` only) when `harness` or `apply` failed, `builder`/`bug-fixer`, `ISSUE` set, not `dry_run` (never fails job). Reads first failing `result.json`, else `apply` / `apply_failed` (`out/step-error.txt` or `APPLY_OUTCOME=failure`). Failed `implement` commits dirty `work/` → `backup/<N>-attempt<k>-<stop_reason>` (`out/salvage.txt`), resets `status:in-progress` → `status:backlog`, posts `<!-- factory:failure -->` (non-revise `apply` failure skips git). Failed `revise` (`PR` set) saves vs PR head → `backup/<N>-revise-attempt<k>-<stop_reason>` (never PR branch), swaps `revise:requested` → `revise:attempted` + `needs-human` (unless `billing_blocked`/`model_overloaded`), posts PR comment; on revise `apply_failed` with `$OUT_DIR/revise-guard-ok`, saves `committed_only` `HEAD` leaving labels untouched.
- **Error markers (`run-phases.sh`):** on non-zero harness exit, prints `::error::harness failed for phase <p>` + `::error::phase <p> result: stop_reason=… model_calls=… total_tokens=… models=… switches=… error=…`.
- **Plan comment & Amigos footer (`apply_plan`):** posts `<!-- factory:plan -->`, `<!-- factory:plan-files {...} -->`, `### Plan at a glance`, `plan_md`, `_Factory run <id>_` (Gate copy in `scripts/apply-proposal.sh`). When `amigos` `any: true`, plan `Amigos` row + review footer list role logins + `two hats:`.
- **Honeycomb pre-step & tool:** filters pass verbatim to MCP `run_query`; `enabled: false` writes `{enabled: false, liveness: null, errors: []}`. `honeycomb_query` (`factory/tools/honeycomb.py`) needs `HONEYCOMB_QUERY_KEY`, `enabled` (or `FACTORY_HONEYCOMB_FORCE=1`), `dataset`, `environment`; wraps JSON (`row_count`, `rows[:50]`, `truncated`) in `<untrusted source="honeycomb_query">` (≤8k); `HONEYCOMB_CAP = 8` (`honeycomb_cap`).

## Three amigos
Human/agent trio boundary in [`docs/three-amigos.md`](docs/three-amigos.md); contract shapes: `amigos` & `plan_review` in Target profile, `Plan hold` & `Resume` in Labels, amigo rule in Merge policy, `### Plan at a glance` & `Amigos footer` in Post-step rules, `ReviewProposal` (`agent_checks`, `questions_for_human`), `context_oversize`.

## Security triage (`security-triage` agent)
Turns target alerts into `bug` issues and closes resolved ones (`triage`, read/list/search, `cheap`, 15 calls, `agents/security-triage/PROMPT.md`).
- **Signatures & marker:** `code_scanning:<rule.id>:<path>`, `dependabot:<ecosystem>:<package>`, `secret_scanning:<secret_type>`; `<!-- factory:security:<sha256(signature)[:12]> -->`.
- **Gather (`scripts/gather-inputs.sh security` → `inputs/security.json`):** `feeds{code_scanning, dependabot, secret_scanning}`, `code_scanning[]` (default branch, ≤50), `dependabot[]` (per `ecosystem:package`, ≤50, `relationship`, `open_pr`, `alerts[]`), `secret_scanning{count, types[]}` (secret values never read), `dependabot_prs[]`, `tracked_issues[]` (`signature: null` when resolved). Full inner fields in `scripts/gather-inputs.sh` (`security`).
- **Harness & Apply (`apply_security`):** missing/all-false feeds → `stop_reason: "no_inputs"`, exit `1`; partial proceeds in `<untrusted source="security.json">`. Apply caps ≤5 new issues/run; skips `existing_issue`, non-null tracked signature, or Dependabot `open_pr`; adds `bug`, `security`, `status:backlog`, `factory:accepted`, recomputed `priority:<P>`, `needs-human` (`secret_scanning`, non-`direct` Dependabot, `lit_dependencies`), `risk:high` fallback; `resolved` (`signature: null`) gets `<!-- factory:security:resolved -->`, `status:done`, closed.
- **Control plane & labels:** `security` in `labels.other`; `AGENT_SPECS["security-triage"] = {maxModelCalls: 15, timeoutMinutes: 10}`; 06:00 UTC tick + `code_scanning_alert` (`created`, `appeared_in_branch`) / `dependabot_alert` (`created`) webhooks (60m debounce, bot exempt).

## Target profile (`factory.yml` in the target repo → `inputs/factory.json`)
Read from default branch only; normalised pre-model via `validate-profile --write` (missing/invalid fails run). Canonical schema/defaults in [`factory/schemas/target_profile.py`](factory/schemas/target_profile.py) and [`templates/target/factory.yml`](templates/target/factory.yml) (`TargetProfile`, `extra="forbid"`, strings ≤400, lists ≤50).
- **Keys (`factory/schemas/target_profile.py`, `templates/target/factory.yml`):** `dark_paths`, `lit_dependencies`, `dark_dependency_bumps`, `limits` (`300/8/3/60000`), `amigos` (≤10/role), `plan_review.hold_on` (`["risk:high"]`), `toolchain`, `protected`, `secrets`, `context_files`, `risk`, `smoke` (`version`, `paths`, `expect`; legacy `version_path` → `version.path` + `x-dashboard-token`), `deploy`, `web.allowed_hosts`, `honeycomb` (`enabled`, `dataset`, `environment`, `liveness`, `errors`).
- **Additive baselines:** `fetch_url` (`https`, public hosts, 200 KB/2 MB JSON, 20/10/10s), shell deny (`factory/guards/tool_guard.py`), path deny (`WORKSPACE`, `.git/**`, `.github/**`, `factory.yml`), secret scan (`factory/guards/output_guard.py`), never-export env (`GEMINI`, `TAVILY`, `GITHUB_`, `GH_`, `OTEL_`, `HONEYCOMB`, `FACTORY_`, `ACTIONS_`, `RUNNER_`). `classify_autonomy` forces `autonomy:lit` on `factory.yml`/`.github/**`.
- **Validation, prompts & config split:** `amigos` match GitHub lowercase username regex (never in prompts); `hold_on` rejects `plan:approved`/`needs-human`/`status:*` (≤20); `honeycomb.enabled` requires `dataset` + `environment`; `SMOKE_AUTH_TOKEN` replaces `DASHBOARD_TOKEN`. Every prompt includes `{{target_profile}}` → `## Target profile`. `factory.config.json` owns `target`, `factory`, `allowed_hosts`, `billing`, `quota`, `models`, `context`, `agents`, `honeycomb{api_base, mcp_url}`, `labels`; target-specific rules live in `factory.yml`.
