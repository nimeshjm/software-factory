# Factory contracts

Shared shapes across `factory/`, `.github/` + `scripts/`, `control-plane/`, and `agents/`. Change here first, then everywhere.

## Index
- `L5` `## Index` — Section map
- `L33` `## Principles` — Trust boundary, output invariant, policy split
- `L38` `## Directories at run time (GitHub Actions job)` — Runner paths
- `L44` `## Harness CLI` — `factory.run`, guards, net sandbox, short-circuits
- `L55` `## inputs/*.json` — Input JSONs, prompt assembly & trims
- `L69` `## out/result.json` — Metrics, switches, companion artifacts
- `L75` `## out/proposal.json (per agent, Pydantic models in `factory/schemas/`)` — Proposal schemas
- `L87` `## Branch and title conventions` — Branches & comment markers
- `L92` `## Labels` — States, gates, epics, revise loop, retries
- `L101` `## Light/dark` — `classify_autonomy`
- `L104` `## Merge policy (`factory.policy.merge`)` — Merge gates, amigos, Dependabot
- `L110` `## Control plane HTTP (bearer `FACTORY_TOKEN` unless noted)` — Worker API, webhooks, `/dashboard`, cron
- `L125` `## Honeycomb events` — Datasets, events/spans, derived cols, board
- `L135` `## Workflow wrappers` — Inputs, `phases`/`extra_phases`, config sync
- `L140` `## Deploy & verify` — Canary rollout, gates, rollback, exit codes
- `L147` `## Harness CLIs used by the scripts (implemented in `factory/`)` — Script CLIs & exit codes
- `L172` `## Web research (`web_search`, `fetch_url`) and spikes` — Web tools & spikes
- `L180` `## Model routing, fallback & paid budget` — Routing, retries, tiers, paid budget, billing
- `L188` `## Stop reasons in result.json` — Values & precedence
- `L201` `## Post-step rules the scripts must honour` — Apply, push, review, reuse, salvage, Honeycomb
- `L213` `## Three amigos` — Human/agent boundary links
- `L216` `## Security triage (`security-triage` agent)` — Alert gather, apply, pickup
- `L222` `## Scorers` — Rubrics, deterministic checks, `grade_run`
- `L228` `## Benchmarks` — Replay suite, isolation, reports
- `L234` `## Runtime skills` — `SKILL.md` discovery & `load_skill`
- `L240` `## Target profile (`factory.yml` in the target repo → `inputs/factory.json`)` — Schema, baselines, config split

## Principles
- **Agents propose, pipelines act.** Harness env gets `GEMINI_API_KEY`, optional `GEMINI_FREE_API_KEY`, `HONEYCOMB_QUERY_KEY` (`incident-responder`, read-only `<KEY_ID>:<KEY_SECRET>`), and `TAVILY_API_KEY` (`builder`/`bug-fixer`, tool-only); never GitHub/Cloudflare/smoke tokens. Subprocesses run in loopback-only Linux netns (fail-closed under `FACTORY_REQUIRE_NET_SANDBOX=1`).
- Every run writes `out/result.json`; success = `stop_reason` in `("end_turn", "reused_review", "no_work")` + valid `out/proposal.json`.
- Deterministic policy: `factory/policy/` (Python) and `control-plane/src/preflight.ts` (TS), pure and unit-tested.

## Directories at run time (GitHub Actions job)
- `$GITHUB_WORKSPACE/` — factory checkout
- `$GITHUB_WORKSPACE/work/` — target repo checkout (`WORKSPACE`)
- `$GITHUB_WORKSPACE/inputs/` — gathered inputs (read-only for agent)
- `$GITHUB_WORKSPACE/out/` — agent outputs

## Harness CLI
`uv run python -m factory.run --agent <name> --phase <phase> --inputs inputs/ --out out/ [--dry-run] [--fake-model]` (exit `0` only on success; always writes `out/result.json`).
- **Env:** `GEMINI_API_KEY`, `GEMINI_FREE_API_KEY`, `PAID_ALLOWANCE_USD`, `WORKSPACE`, `FACTORY_RUN_ID`, `FACTORY_NETNS`, `FACTORY_REQUIRE_NET_SANDBOX`, `OTEL_*`, `HONEYCOMB_QUERY_KEY`, `TAVILY_API_KEY`.
- **Budget & recovery (`factory/guards/budget_guard.py`, `factory/run.py`):** soft nudge (`[budget_guard]`) before call cap (`factory.config.json#context`). Missing proposal triggers 1 finalize pass (`turns: 3`, `finalize_only`: output tool + `git_commit`). `MaxTokensReachedException` triggers 1 recovery (else `max_tokens`). Prompts name `[latency_guard]`/`[budget_guard]`.
- **Edit & TDD guards (`edit_guard.py`, `tdd_guard.py`):** non-`spike` `implement`/`revise` nudge ≤2× (`12` reads / `0.35` `total_tokens`) and hard-stop (`36` reads / `0.60` `turns`, 0 edits → `no_edits_stall`); per-file `edit_file` errors nudge at `3`, hard-stop at `6` (`edit_error_stall`). Hard stops skip finalize. Defaults live in `factory.config.json#context` / `factory/guards/edit_guard.py`. `builder` non-`spike` `implement` blocks production `edit_file` (`tdd_red_first`) until a test edit + non-format failing run occur.
- **Refinement (`factory/run.py`):** `PlanArtifact` (`oversize_plan`/`invalid_split`) or `TriageProposal` (`invalid_split`/`oversize`/`unsized`/`empty_epic`) at `depth < 3` gets 1 refinement (`turns: 4`).
- **Context & shell (`factory/guards/`):** `tool_result_max_chars=16000` (`fetch_url` 20k; `read_file` 16k line-boundary). `ToolGuard` blocks `toolchain.checks[].run` (`use_run_checks`) and history/branch-switching git (`git_history`). `run_checks` auto-formats dirty repos, caches passes, emits 1-line/check + last 60 failure lines.
- **Net sandbox (`factory/tools/net_sandbox.py`):** wraps `shell_in_workspace`, `run_checks`, `git_commit` in `FACTORY_NETNS`/`unshare -rn` (fail-closed `net_sandbox/sandbox_unavailable`). Non-empty `network_policy.allowed_hosts` uses a host CONNECT proxy (`denied_hosts` wins, pinned public IP) when `FACTORY_NETNS` is set (not under the `unshare -rn` fallback).
- **Anti-thrashing:** `ReadDedupeGuard` stubs unchanged untrimmed `read_file`/`load_skill` re-reads; `search_files` summarizes >`50` matches; `load_skill` attaches only if ≥1 skill applies.
- **Short-circuits (`factory/policy/short_circuit.py`):** pre-model `no_work` (`model_calls: 0`, exit `0`, valid `proposal.json`) for `security-triage`, `incident-responder` (no `webhook.json`, clean/disabled Honeycomb), and `verifier` (deploy matched/skipped, smoke pass, clean/disabled Honeycomb).

## inputs/*.json
- `run.json`: `{run_id, agent, phase, dry_run, trigger, target_repo, issue_number|null, pr_number|null, commit_sha}`
- `issue.json`: `{number, title, body, state, createdAt, author{login}, authorAssociation, labels[], comments[{author, authorAssociation, body, createdAt}]}` (via `issue_number` or `Closes|Fixes|Resolves #N`)
- `issues.json`: `[{number, title, labels[], state, authorAssociation, body_excerpt}]`
- `pr.json`: `{number, title, body, author, authorAssociation, labels[], headRefName, baseRefName, isDraft, mergeable, files[{path, additions, deletions, changeType}], diff (≤200k; prompt clipped at 120k), checks[{name, status, conclusion}], reviews[{author, state}], reviewThreads[{id, isResolved, path, body}], plan_comment (<!-- factory:plan -->|null), factory_review ({body, commit_id, submitted_at}|null)}`
- `prs.json`: `[{number, title, author, labels[], headRefName, createdAt}]`
- `factory.json`: normalised default-branch profile (`validate-profile --write`).
- `deploy.json`: `{expected_sha, observed_sha|null, matched, elapsed_s, version_url}` or `{skipped: true}`.
- `smoke.json`: `{passed, tests[{name, status, error|null}]}`.
- `honeycomb.json`: `{enabled, liveness{events, min_events, passed, window_minutes}|null, errors[{signature, count, first_seen, last_seen, sample{...}}], error?: string}` (`verifier`/`canary` write `error: "honeycomb query failed"` on query failure; `incident-responder` fails the step and always sets `liveness: null`; excludes `OTHER`/`TOTAL`, `count<=0`, calc cols from `sample`).
- `security.json`: see `## Security triage`. `context/`: default-branch `profile.context_files`. `skills/<slug>/SKILL.md`: see `## Runtime skills`.
- `webhook.json` (`incident-responder`): `GET /runs/:id/webhook-payload`, redacted ≤8,192 chars in `<untrusted source="webhook:<source>">`; fails closed for `TRIGGER=webhook:*` or `RUN_ID=incident-responder-*-webhook-*`.
- **Prompt trims (`factory/prompts.py`, `factory/guards/context_guard.py`):** (1) `revise` leads with untrusted `## What to fix`; (2) skip duplicate `<!-- factory:plan -->`; (3) `phase_context_files` (`revise`: `conventions.md`, `architecture.md`) else `inline_context_files` (`conventions.md`), rest via `read_context` (≤20k); (4) `issues.json` (`triage`, `incident-responder`), `prs.json` (`builder|bug-fixer` `research`), compact `factory.json` strips non-prompt sections; (5) `BatchTrimStrategy` plus sibling `Offload.truncate` / `Offload.summarize` (thresholds in `factory.config.json#context` / `context_guard.py`); (6) `implement` pre-inlines UTF-8 `plan.files` (16k/file, 32k total, `untrusted`); (7) `## Available skills` when ≥1 applies.

## out/result.json
`{run_id, agent, phase, dry_run, success, stop_reason, model_calls, usage{input_tokens, output_tokens, total_tokens}, cycles, duration_s, guard_events[{guard, rule, detail, ts}], tool_calls[{name, target, status, http_status|null, result_chars, ts}], throttles, model_ids_used[], model_switches[{from, to, reason}], key_tiers_used[], free_key, paid_cost_usd, paid_allowance_usd, error|null}`
- `usage` sums finished calls (preserved on failure); `model_switches.reason` ∈ `daily_quota|unresponsive:<detail>|<tier>_key:<reason>`.
- `tool_calls` (≤200): `target` redacted ≤200 chars (`run_checks`: `"pass"|"fail"|"none"`), `status` ∈ `ok|error|blocked`, `http_status|null`; emits `factory.tool_call`.
- **Artifacts:** scrubbed `out/transcript.json` (≤200k) and (`implement`/`revise`) `out/diff.patch` (≤200k) copied to `out/phases/<phase>/`; `out/scores.json` from `factory.scorers grade`.

## out/proposal.json (per agent, Pydantic models in `factory/schemas/`)
Validated by `factory.schemas validate` (exact field definitions live in `factory/schemas/models.py`):
- `triage` → `TriageProposal` (`issues[]`, `new_issues[]`, `summary`)
- `builder`/`bug-fixer` `research` → `ResearchArtifact` (`out/research.md`)
- `builder`/`bug-fixer` `plan` → `PlanArtifact` (`out/plan.md`, `files[]`, `steps[]`, `risk_notes[]`, `needs_human`, `split_issues[]`)
- `builder`/`bug-fixer` `implement` → `BuildProposal` (`files == []` + `findings_md` = spike; else `no commits ahead`)
- `builder`/`bug-fixer` `revise` → `BuildProposal` (`branch` = `inputs/branch.txt`, `<!-- factory:revise -->`, `findings_md: null`)
- `reviewer` → `ReviewProposal` (`verdict` ∈ `approve|request_changes|comment|needs_human`, `agent_checks[]`, `questions_for_human[]`, `inline_comments[]`, `summary_md`, `ci_fix`)
- `verifier` → `VerifyProposal` (`outcome` ∈ `pass|fail|skipped`, `evidence_md`, `bug|null`, `pr_comment|null`)
- `incident-responder` → `IncidentProposal` (`incidents[]` with `signature`, `priority: 1|2|3`, `existing_issue|null`, `summary`)
- `security-triage` → `SecurityProposal` (`findings[]` with `source` ∈ `code_scanning|dependabot|secret_scanning`, `signature`, `alert_numbers[]`, `resolved[]`, `summary`)

## Branch and title conventions
- Work branches: `feat/<N>-<slug>` (`builder`), `fix/<N>-<slug>` (`bug-fixer`); `[ci-fix]` commits by reviewer post-step; PR body requires `Closes #N`.
- Salvage: `backup/<N>-attempt<k>-<stop_reason>` or `backup/<N>-revise-attempt<k>-<stop_reason>`.
- Markers: `<!-- factory:triage -->`, `<!-- factory:run <RUN_ID> -->`, `<!-- factory:failure -->`, `<!-- factory:plan -->` (+ `<!-- factory:plan-files {...} -->`), `<!-- factory:split-depth <N> -->`, `<!-- factory:epic-closed -->`, `<!-- factory:review -->`, `<!-- factory:merge-blocked -->`, `<!-- factory:verify -->`, `<!-- factory:findings -->`, `<!-- factory:revise -->`, `<!-- factory:incident:<sha256(signature)[:12]> -->`, `<!-- factory:security:<sha256(signature)[:12]> -->`, `<!-- factory:security:resolved -->`.

## Labels
Canonical set in `factory.config.json#labels` (`scripts/preflight-labels.sh`).
- **States:** `status:backlog → status:plan-review → status:in-progress → status:in-review → status:done` (revise stays `status:in-review`). PR labels: `revise:requested`, `revise:attempted`, `ci-fix:attempted`, `merge:blocked`.
- **Plan hold (`plan_gate.py`):** `DEFAULT_MAX_PLAN_FILES=3`, `MAX_SPLIT_DEPTH=3`; holds on `needs_human`, splits (`invalid_split` `<2`, `split_depth_exceeded` `>=3`, else `split_to_small` ≤10 `size:S` children + `epic` parent), `protected:<path>`, `empty_plan`, `oversize_plan`, or `hold_on` (`label:<name>`, only lifted by `plan:approved`). Non-split holds set `status:plan-review` (+ `needs-human` except `label:*`) and strip `plan:approved`.
- **Triage size (`triage_gate.py`):** ≤10 `new_issues`; valid splits (trusted, `>=2`, `depth < 3`) enforce `status:backlog`+`size:S`+`factory:accepted`+`Part of #<parent>`+`split-depth <D+1>` and `epic` parent; invalid splits or empty `epic` strip `epic` + add `needs-human`. Existing issues: untrusted → `needs-human` only. Standalone non-`spike` `size:M`/`L`/unsized lose `status:backlog` (existing also gain `needs-human` + comment).
- **Resume & epics:** `status:plan-review`+`plan:approved` queues `implement`-only unless plan empty/oversized (non-`spike`). Missing `risk:*` → `awaiting-risk` (`builder` only, not `bug-fixer`). Epics (`Part of #N` children) auto-close at 0 open + ≥1 closed child (`<!-- factory:epic-closed -->`, `status:done`, ≤5/tick).
- **Revise (1/factory PR `app/<app_slug>`, `^(feat|fix)/(\d+)-`):** `request_changes` (`!ci_fix.attempted`) adds `revise:requested` (or `needs-human` if `revise:attempted`). `reviseCandidates` dispatches `phase="revise"`/`revise:N` first. `apply_revise` validates branch/HEAD/ff/commits/`guard_diff`, swaps → `revise:attempted` pre-push, runs `verify-checks`, posts `<!-- factory:revise -->`.
- **Retries (`scripts/lib.sh`):** `gh_retry` allows ≤4 total attempts (1 initial + 3 retries: `2,4,8s + jitter`) on 5xx/network/GraphQL; 4xx fails immediately.

## Light/dark
`autonomy:dark` iff all paths match `dark_paths` and no bump touches `lit_dependencies` (with `dark_dependency_bumps: true`, bumps in `toolchain.dependency_files` are `dark` unless `lit_dependencies`). Else `autonomy:lit`. `factory.yml`/`.github/**` always `lit`.

## Merge policy (`factory.policy.merge`)
Merge iff: `!isDraft`, `mergeable != "CONFLICTING"`, CI green, threads resolved, `Closes #N` (`feat`/`fix`), touched ⊆ plan files (factory PRs; deleted checked), diff ≤ `300` lines (excl. deleted & `LOCKFILES`) & ≤ `8` files (excl. deleted), and (`autonomy:dark` or qualifying `APPROVED`).
- **Amigos:** non-empty `amigos` requires listed-login non-author `APPROVED`; else any non-bot, non-author `APPROVED`.
- **Dependabot:** ≤1/tick, cron-only (oldest non-`needs-human`, cooldown in `control-plane/src/preflight.ts`); setup failure labels `needs-human`.
- **Merge blocked:** `!merge && approved` adds `merge:blocked` + `<!-- factory:merge-blocked -->`; else removes it.

## Control plane HTTP (bearer `FACTORY_TOKEN` unless noted)
- `POST /webhooks/github` (HMAC `GITHUB_WEBHOOK_SECRET`, no bearer).
- `POST /webhooks/:source` (`source != "github"`, no bearer; `webhook-registry.generated.ts`): `404` unknown/disabled, `413` oversized, fail-closed `401` (`hmac_sha256`|`bearer`|`header_token`), `400` bad JSON, `match` filters, dedupe `<source>:<id_or_sha256>`, pause/paid/quota/debounce gates; `subject="webhook:<source>:<alert_key>"`, `trigger="webhook:<source>"`; payload ≤8 KB in `webhook_payloads` (`0004_webhook_payloads.sql`, 7d prune); `dispatch_failed` rolls back `webhook_payloads` + `events` (`502`).
- `GET /runs/:id/webhook-payload` → `200 {run_id, source, subject, received_at, payload}` or `404`.
- `POST /runs/:id/started` `{agent, phase, workflow_run_url}` → `{ok: true, paid_allowance_usd}` (`0003_paid_budget.sql`; `ledger-post.sh started` writes `out/paid_allowance.txt`, `0` on fail).
- `POST /runs/:id/finished` `{status, stop_reason, model_calls, usage, pr_number|null, issue_number|null, phase?, error?, throttles?, dry_run?, verdict?, paid_cost_usd?, free_key?}` (`status` ∈ `success|failed|timeout|denied|lost`, `error` ≤300 from phase / `out/step-error.txt` + ≤2 `; blocked:`). `billing_blocked` pauses (`free_key` false) or sets `paid_blocked_month` (`free_key: true`); `/admin/resume` clears both.
- `GET /status` (no auth) → `{paused, today{model_calls, reserved, quota, paid_usd, paid_reserved_usd, paid_cap_usd, paid_blocked}, in_flight[], last_tick{at, decisions[]}}`.
- `GET /dashboard[?hours=48&format=json]` (no auth, `hours` `1..168`, `max-age=60`): JSON `DashboardDoc` or HTML ([`control-plane/README.md#dashboard`](control-plane/README.md#dashboard)).
- `POST /admin/pause`, `POST /admin/resume`.
- **Candidates (`control-plane/src/preflight.ts`):** `builder` (`feature`/`enhancement`), `bug-fixer` (`bug`), non-`epic`, `status:backlog` or `plan-review`+`plan:approved`, no `needs-human`, priority→number; `revise:N` first; `close_epic` ≤5/tick. `triageCandidates`: unlabeled, then trusted `needs-split`/`awaiting-size` (cooldown in `preflight.ts`).
- **Reviewer recovery (`preflight.ts`):** `runs.head_sha` (`0005_run_head_sha.sql`) recorded at dispatch. `pendingReviews` recovers non-draft PRs missing a non-`dispatch_failed` run for `headSha` after a grace window (changed `headSha` incl. `merge:blocked`, post-`revise`, post-implement, with bounded `dispatch_failed` backoff/cap). `overloadedReviews` retries `model_overloaded`. Ahead of Dependabot sweep (≤1 `reviewer`/tick).
- **Failure backoff (`preflight.ts`):** `issue:N`/`revise:N` tiered 24h backoff (`retry-after:<ISO>`) + 7d hard cap (excl. `model_overloaded`/`paid_budget`/`billing_blocked`, `failure-cap:<ISO>`).
- **Dispatch:** `workflow_dispatch` on `factory.config.json#factory` (`ref`, `<agent>.yml`), strings `{run_id, issue, pr, phase, dry_run}`.
- **Webhooks:** `[bot]` dropped except `check_suite`, `workflow_run`, `code_scanning_alert`, `dependabot_alert`; `pr.opened`/`pr.closed`/`issues closed` run pre-drop. Maps: `issues opened`→`triage`; `issues closed`→`closeEpicIfOpen`; `pull_request opened|synchronize` & `check_suite completed`→`reviewer`; `pull_request_review submitted` (`approved`)→`reviewer` (in-flight debounce only); `workflow_run completed` (deploy)→`verifier`; `code_scanning_alert`/`dependabot_alert`→`security-triage`; `pull_request closed`→`pr.closed`. `isDebounced` ignores `dispatch_failed`, checks in-flight `pr_number`, allows new `head_sha` past finished runs. Nonce: 8-hex suffix on `run_id`. Events: `issues, pull_request, pull_request_review, check_suite, workflow_run, code_scanning_alert, dependabot_alert`.

## Honeycomb events
EU datasets (`honeycomb.api_base`, 100% sampled, correlated by `run_id` == `gen_ai.conversation.id`/`factory.run_id`):
- **`factory`** (`HONEYCOMB_DATASET`): JSON (`service: "factory-control-plane"`).
- **`software-factory`** (`OTEL_SERVICE_NAME`): OTLP spans (`invoke_agent`, `execute_event_loop_cycle`, `chat`, `execute_tool`) + span events (`OTEL_SEMCONV_STABILITY_OPT_IN=gen_ai_latest_experimental`).
- **Control plane events:** `run.started {run_id, agent, subject, phase, trigger, workflow_run_url, queue_s}`; `run.finished {run_id, agent, subject, trigger, status, stop_reason, phase, error, model_calls, reserved_calls, throttles, "usage.input_tokens", "usage.output_tokens", "usage.total_tokens", duration_s, queue_s, issue_number, pr_number, workflow_run_url, dry_run, verdict, paid_cost_usd, free_key}` (`mark_lost`: `lost`/`timeout_no_report`, `verdict` ∈ `approve|request_changes|comment|needs_human|null`); `pr.closed {pr_number, issue_number, agent, merged, outcome, revised, needs_human, autonomy, author, merged_by, open_s}`; `pr.opened {pr_number, issue_number, agent, draft, author}`; `epic.closed {epic_number, trigger, trigger_issue?, closed_children?}`; `tick.decision {kind, agent?, subject?, run_id?, reserved?, reason?, epic?, closed_children?, ok?}`; `tick.error {error}`; `webhook.decision {event, source?, agent?, subject?, run_id?, skipped?, ...}` (`event` is the GitHub event name for GitHub webhooks, `"webhook:<source>"` for generic webhooks).
- **Harness spans & events:** model spans (`gen_ai.usage.*`, `factory.model_id`); `factory.tool_call {factory.tool.name, factory.tool.target, factory.tool.status, factory.tool.http_status?, factory.tool.result_chars, factory.tool.result_tokens}`; `tool_guard.blocked {rule, ...}`; `<guard>.event {guard, rule, detail}` (incl. `net_sandbox`); `factory.model_switch {factory.model.from, factory.model.to, factory.model.reason}`; `factory.model_retry {factory.model_id, factory.retry.reason, factory.retry.attempt}`; `factory.score {factory.run_id, factory.agent, factory.phase, factory.scorer.slug, factory.scorer.label, factory.scorer.score, factory.scorer.passed, factory.scorer.deterministic_flags}` (span `factory.scorer`).
- **Derived cols:** `docs/honeycomb/derived_columns.json` (validated by `scripts/honeycomb-board.sh --dry-run`).
- **PromptStats (`factory/guards/prompt_stats.py`):** per-request `factory.prompt` event (`factory.prompt.*` attrs) and request-1 `factory.task_section` events (`factory.task.*` attrs, ≤40 sections).
- **Board (`docs/honeycomb/`):** `derived_columns.json`, `board.json`, `prompts/board.json`, `triggers.json`; applied by `scripts/honeycomb-board.sh [--dry-run] [--triggers]` ([`docs/SETUP.md#honeycomb-board`](docs/SETUP.md#honeycomb-board)).

## Workflow wrappers
`triage.yml`, `builder.yml`, `bug-fixer.yml`, `reviewer.yml`, `verifier.yml`, `incident-responder.yml`, `security-triage.yml` pass `{run_id, issue, pr, phase, dry_run}` to `agent-run.yml`.
- Empty `phase` runs `agents.<agent>.phases`; `extra_phases` (`["revise"]`) runs only when named (`phase_overrides` required; budgets ≤ default sum via `check-config-sync.sh`).
- `proposal_model_for` maps `(builder|bug-fixer, revise)` → `BuildProposal`.

## Deploy & verify
- **Trigger & migrations (`.github/workflows/ci.yml`, `deploy-control-plane`):** `push` to `main` touching `control-plane/`, `.github/workflows/ci.yml`, `scripts/canary-rollout.sh`, `scripts/honeycomb-query.sh`, `factory/tools/honeycomb.py`, or `smoke/` (`needs: [python, control-plane, lint]`; requires `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `FACTORY_URL`, and `HONEYCOMB_QUERY_KEY` when enabled). Applies `wrangler d1 migrations apply factory --remote` before canary upload (backward-compatible migrations only).
- **Staged rollout (`scripts/canary-rollout.sh [--dry-run]`):** snapshots active version, uploads new version, and shifts traffic across `CANARY_STAGES` (default `10% → 50% → 100%`). Bootstrap deploys `new@100%` and verifies; identical version exits `0`; `--dry-run` validates upload only (see `scripts/README.md` for `CANARY_*` knobs).
- **Health gates (each stage):** after soak, runs (1) **Playwright smoke** (`smoke/http.spec.ts` on `/status`, `/dashboard` via `smoke/to-smoke-json.mjs`, requiring exit `0`, `.passed == true`, non-empty `.tests`), and (2) **Honeycomb SLO** (`scripts/honeycomb-query.sh`, `AGENT=canary`, `service="factory-control-plane"`, `name="tick.error"`), failing closed on query/parse errors or error-rate/liveness/count breach.
- **Rollback & exits:** post-shift deploy or gate failure rolls back to `<prev>@100%`. Exit codes: `0` promoted/`--dry-run`; `2` invalid config/missing env; `3` pre-rollout list/upload or pre-shift initial deploy failure; `4` rolled back; `5` rollback failed or no previous version.
- **Report & guard:** optional `CANARY_REPORT_FILE` writes rollout summary JSON. `.agents/hooks/guard-owner-actions.sh` (tested in `tests/test_agent_hooks.py`) gates all non-dry-run `wrangler`, `scripts/canary-rollout.sh`, and `scripts/honeycomb-board.sh` invocations.

## Harness CLIs used by the scripts (implemented in `factory/`)
Run via `uv run python -m ...`:
- `factory.schemas validate --agent A --phase P --file F` (`0`/`1`; `dump [dir]`)
- `factory.schemas validate-profile --file F [--write]` (`0`/`1`, YAML/JSON)
- `factory.schemas check-context --profile F --root <dir>` (`0`/`1`)
- `factory.guards.output_guard --file F [--file G] [--profile F]` → `{blocked, findings}` (`2` blocked)
- `factory.policy branch --agent builder|bug-fixer --issue F` → branch name
- `factory.policy classify-autonomy --pr F --factory F` → `dark|lit`
- `factory.policy merge-policy --pr F --factory F [--plan-files F] --trigger cron|webhook` → `{merge, reasons, approved}`
- `factory.policy plan-gate [--issue F] --factory F --plan F` → `{hold, reasons}`
- `factory.policy triage-normalize --proposal F --issues F [--issue F] --config F [--target-issue N]` → `{issues, new_issues, warnings, summary}`
- `factory.policy verify-checks --proposal F [--result R] --factory F` → `{passed, reason}` (`0`)
- `factory.policy check-findings --proposal F --results R [R ...]` (`0`/`1`, `{ok, violations}`)
- `factory.policy evidence-table --results R [R ...]` → markdown table
- `factory.policy reuse-review --pr F --head-sha <sha>` → `0` + `ReviewProposal`, else `3`
- `factory.policy amigos --factory F` → `{product, development, testing, two_hats, any}`
- `factory.tools.honeycomb --profile F --agent A --out F [--deploy F]` (`0`/`1`)
- `factory.scorers validate [--dir scorers/]` (`0`/`1`)
- `factory.scorers grade --out out/ [--inputs inputs/] [--scorers-dir scorers/] [--scorer S|--all] [--all-phases] [--fake-model] [--budget-cap-usd 0.0] [--no-telemetry]` → `out/scores.json`
- `factory.benchmarks validate --suite <dir>` (`0`/`1`)
- `factory.benchmarks run --suite <dir> [--config C...] [--task T...] [--repo P] [--out D] [--fake-model] [--baseline F]` → `report.json` + `report.md`
- `factory.skills validate [--root <dir>]` (`0`/`1`)
- `factory.webhooks validate [--dir webhooks/]` (`0`/`1`)
- `factory.webhooks sync [--dir webhooks/] [--out control-plane/src/webhook-registry.generated.ts] [--check]` (`0`/`1`; mirror: `scripts/sync-webhooks.py`)

## Web research (`web_search`, `fetch_url`) and spikes
Only in `builder`/`bug-fixer` `research` and `builder` `spike` `implement` when `web.allowed_hosts` non-empty; untrusted data.
- `web_search(query, max_results=5)`: Tavily POST (`TAVILY_API_KEY`, 1..400 chars, 1..8 results, 10s), `<untrusted source="web_search">` ≤8k, cap `10`/phase.
- `fetch_url(url)`: HTTPS GET, pinned public IP across ≤5 redirects (private/loopback DNS IPs rejected at connect time in `factory/tools/fetch.py`), 10s, 200 KB (2 MB JSON + key tree), ≤20k, cap `20`/phase.
- `url_allowed` (`factory/guards/tool_guard.py`): `https`, no userinfo/non-443, host allowlist, rejects all IP-literal hosts.
- **Spikes:** builder `spike` posts `<!-- factory:findings -->` + `evidence-table`, sets `status:done`, closes issue (no PR); requires ≥1 fetched `http_status` + `check-findings` `0`.
- **Spike models:** `research` → `models.spike_research`, `implement` → `models.spike` (`min(phase, model)` limits).

## Model routing, fallback & paid budget
- **Routing (`factory.config.json#models`):** `design`, `review`, `strong`, `cheap`, `spike_research`, `spike`. `gemini-helium` sits in free fallback chains. Thinking counts in `max_output_tokens`.
- **Fallback (`factory/gemini.py`):** pre-stream daily 429 switches `fallback_model_ids` (`factory.model_switch`, `model_calls++`). Unstreamed `throttled`/`server_error`/`transport_error`/`stall` (`>first_event_timeout_s`, default `150`s; `design`/`review` override `120`s in `factory.config.json`) switches after `2` (`unresponsive:<detail>`), capped by `deadline_monotonic`.
- **Waits:** `throttle_waits` and `overload_waits` (counts/backoff in `factory.config.json#models` / `factory/gemini.py`) emit `factory.model_retry`, `throttles++`.
- **Key tiers:** `free` (`GEMINI_FREE_API_KEY`) → `paid` (`GEMINI_API_KEY` if `billing.enabled`) else `default`. Daily quota enters `paid`; transient `unresponsive:*` **never** enters `paid` → `model_overloaded`.
- **Daily paid budget (`factory.config.json#billing`, synced to `control-plane/wrangler.jsonc`):** `started` returns `paidAllowance` (`0` if `paid_blocked_month`, else `floor_4dp(min(run_cap, max(0, daily_cap - spent - reserved)))`); `run-phases.sh` subtracts prior phase spend from `PAID_ALLOWANCE_USD`; overrun → `paid_budget`. `paidExhausted` blocks dispatch only when `< $0.005` remains **and** a run already stopped on `paid_budget` since `max(00:00, 07:00 UTC)`.
- **Billing block:** 402/spend-cap → `billing_blocked` (pauses factory or sets `paid_blocked_month`).

## Stop reasons in result.json
Success: `end_turn`, `reused_review`, `no_work`. Failures:
- `limit_turns`, `limit_total_tokens` (1 finalize pass via `factory/run.py:needs_finalize`)
- `limit_output_tokens` (no finalize pass)
- `max_tokens` (recovery failed/skipped)
- `quota_cap`, `timeout`, `exception`, `model_overloaded`, `paid_budget`, `billing_blocked` (plus `cancelled` pass-through only if emitted by Strands; `LatencyGuard` hard stop emits `timeout`)
  - Precedence: `billing_blocked` > `paid_budget` > `model_overloaded` > `timeout` > `quota_cap` > `max_tokens` > `exception`.
- `profile_invalid` (`inputs/factory.json` missing/invalid)
- `no_inputs` (`security-triage` no feeds)
- `no_changes` (`implement`/`revise` empty `files`, no `findings_md`)
- `no_edits_stall` / `edit_error_stall` (`EditGuard` hard stop; skips finalize; precedence after `timeout` and before generic non-`end_turn` stop reasons)
- `context_oversize` (`inputs/context/` > `max_context_chars`)

## Post-step rules the scripts must honour
- **Triage & derived:** `apply_triage` runs `triage-normalize`, creates `new_issues` first, substitutes `{child:K}`, sets `Part of #N` + `split-depth <D+1>`. Auto-split refuses `epic` unless ≥2 children created. Derived issues get `factory:accepted` (`apply_verify` stamps `size:S`).
- **Implement push (`scripts/apply-proposal.sh`):** orphaned remote `^(feat|fix)/<ISSUE>-` uses `--force-with-lease`.
- **CI fix:** `ci_fix.attempted` without `ci-fix:attempted` formats, commits `[ci-fix] <msg>`, pushes, adds `ci-fix:attempted`.
- **Review event:** `<!-- factory:review -->` + `**Verdict:** <verdict>`. `REQUEST_CHANGES` only on non-factory PRs (`COMMENT` on `app/<app_slug>`).
- **Reviewer on an unchanged head (`scripts/run-phases.sh`):** `reuse-review` exit `0` writes proposal + `result.json` (`reused_review`, `model_calls: 0`).
- **Shared `out/`:** `builder`/`bug-fixer` share `research.md`, `plan.md`.
- **Salvage (`scripts/salvage-run.sh`):** failed non-`dry_run` `builder`/`bug-fixer` (never fails job). Failed `implement` → `backup/<N>-attempt<k>-<stop_reason>`, `status:in-progress`→`status:backlog`, `<!-- factory:failure -->`. Failed `revise` → `backup/<N>-revise-attempt<k>-<stop_reason>`, `revise:requested`→`revise:attempted`+`needs-human` (except `billing_blocked`/`model_overloaded`); `revise-guard-ok` keeps labels untouched only on `apply_revise` failure (`phase == "apply"` with `PR` set).
- **Error markers:** `run-phases.sh` prints `::error::harness failed for phase <p>` + result summary.
- **Plan comment & Amigos:** `<!-- factory:plan -->`, `<!-- factory:plan-files {...} -->`, `### Plan at a glance`, `plan_md`, `_Factory run <id>_`; `amigos.any` adds role logins + `two hats:`.
- **Honeycomb (`factory/tools/honeycomb.py`):** filters verbatim to MCP `run_query`; `enabled: false` writes `{enabled: false, liveness: null, errors: []}`. Tool `honeycomb_query` wraps JSON (≤50 rows) in `<untrusted source="honeycomb_query">` (≤8k), cap `8`.

## Three amigos
Human/agent boundary: [`docs/three-amigos.md`](docs/three-amigos.md). Shapes: `amigos`/`plan_review`, `Plan hold`/`Resume`, amigo merge rule, `### Plan at a glance`/`Amigos footer`, `ReviewProposal`, `context_oversize`.

## Security triage (`security-triage` agent)
Read/list/search (model/calls/timeout in `factory.config.json`, synced by `check-config-sync.sh`); 06:00 UTC tick + `code_scanning_alert`/`dependabot_alert` webhooks (60m debounce, bot exempt); `security` label.
- **Signatures:** `code_scanning:<rule.id>:<path>`, `dependabot:<ecosystem>:<package>`, `secret_scanning:<secret_type>`; marker `<!-- factory:security:<sha256(sig)[:12]> -->`.
- **Gather (`inputs/security.json`):** `feeds{code_scanning, dependabot, secret_scanning}`, `code_scanning[]` (≤50), `dependabot[]` (≤50, `relationship`, `open_pr`, `alerts[]`), `secret_scanning{count, types[]}` (no values), `dependabot_prs[]`, `tracked_issues[]` (`signature: null` when resolved).
- **Apply (`apply_security`):** missing/all-false feeds → `no_inputs` (`1`). Caps ≤5 new/run; skips `existing_issue`, active signature, Dependabot `open_pr`; adds `bug`, `security`, `status:backlog`, `factory:accepted`, `priority:<P>`, `needs-human` (`secret_scanning`, non-`direct`, `lit_dependencies`), `risk:high` fallback; resolved → `<!-- factory:security:resolved -->`, `status:done`, closed.

## Scorers
Advisory grading (`factory/scorers/`, `scorers/<slug>/scorer.md`; excluded from `agents`/`AGENT_SPECS`/`daily_model_calls`).
- **Config (`factory.config.json#scorers`):** `{enabled, dir, default_model, budget_cap_usd}`; `agent-run.yml` runs `factory.scorers grade` (`continue-on-error: true`, no GitHub/CF/smoke tokens).
- **Format:** `ScorerSpec` (`extra="forbid"`, `factory/scorers/schema.py`) + rubric (`slug` == dir).
- **Checks & runner:** `no_net_test_deletion`, `plan_file_drift`, `red_test_before_impl` (fail → `deterministic_flags`, `passed: false`). Sampled by SHA-256 `f"{run_id}:{slug}"`; skips `no_work`/`reused_review`. `grade_run` uses `FactoryGeminiModel` (40k `<untrusted>` clips), writes `out/scores.json`.

## Benchmarks
SHA-pinned replay (`factory/benchmarks/`; excluded from `agents`/`AGENT_SPECS`/`daily_model_calls`).
- **Suite (`suite.yaml`, `tasks/*.yaml`):** `BenchmarkSuite` (incl. `name`, `schema_version: 1`, `budget_cap_usd`, `configurations`, `scorers[]`) + `BenchmarkTask` (incl. `slug`, `description`, `agent`, `phases[]`, 40-hex `starting_ref`, `inputs_dir`, `expected`); exact `extra="forbid"` schemas in `factory/benchmarks/schema.py`.
- **Isolation:** strips `GITHUB_*`, `GH_*`, `CLOUDFLARE_*`, `FACTORY_TOKEN`, `SMOKE_AUTH_TOKEN`, `HONEYCOMB_*`, `OTEL_*`, `TAVILY_API_KEY` (plus `GEMINI_*` if `fake_model`); runs in temp worktree/bundle (`dry_run: true`); cumulative `budget_cap_usd`.
- **Reports:** `report.json` + `report.md` (regressions vs `--baseline`: pass→fail, scorer, `>20%` tokens). Starter: `benchmarks/synthetic/` (`docs/BENCHMARKS.md`).

## Runtime skills
On-demand `SKILL.md` (`factory/skills.py`, `factory/tools/skills.py`; separate from `.agents/skills/`).
- **Format:** `SkillSpec` (`extra="forbid"`, `factory/skills.py`; description ≤200, body ≤16,000 chars).
- **Precedence:** `agents/<agent>/skills/<slug>/SKILL.md` overrides `skills/<slug>/SKILL.md`; target skills (`profile.skills.paths`, `max_skills_chars`) exposed as `target:<slug>` inside `<untrusted source="skill:<slug>">`.
- **Wiring:** `load_skill(name)` attached if ≥1 applies; deduped by `ReadDedupeGuard`; `agents/*/skills/*` exempt from prompt lint.

## Target profile (`factory.yml` in the target repo → `inputs/factory.json`)
Default branch only, `validate-profile --write` (missing/invalid fails run). Schema: [`factory/schemas/target_profile.py`](factory/schemas/target_profile.py), [`templates/target/factory.yml`](templates/target/factory.yml) (`extra="forbid"`).
- **Keys:** `dark_paths`, `lit_dependencies`, `dark_dependency_bumps`, `limits`, `amigos`, `plan_review.hold_on`, `toolchain`, `protected`, `secrets`, `context_files`, `risk`, `smoke`, `deploy`, `web.allowed_hosts`, `network_policy` (no `*`/IPs; additive with `factory.config.json`), `skills`, `honeycomb`.
- **Baselines:** `fetch_url` (`https`, public, 200 KB/2 MB JSON, 20/10s), shell/path/secret deny (`tool_guard.py`, `output_guard.py`, `WORKSPACE`, `.git/**`, `.github/**`, `factory.yml`), never-export env (`GEMINI`, `TAVILY`, `GITHUB_`, `GH_`, `OTEL_`, `HONEYCOMB`, `FACTORY_`, `ACTIONS_`, `RUNNER_`). `factory.yml`/`.github/**` always `autonomy:lit`.
- **Config split:** `factory.config.json` owns `target`, `factory`, `allowed_hosts`, `network_policy`, `billing`, `quota`, `scorers`, `models`, `context`, `agents`, `honeycomb{api_base, mcp_url}`, `labels`; target rules live in `factory.yml`. Every prompt has `{{target_profile}}` once. `SMOKE_AUTH_TOKEN` replaces `DASHBOARD_TOKEN`.
