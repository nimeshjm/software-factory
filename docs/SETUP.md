# Setup and operations

Deploying, configuring, and operating the factory. Overview: [`../README.md`](../README.md) · Contracts: [`../CONTRACTS.md`](../CONTRACTS.md) · Control plane: [`../control-plane/README.md`](../control-plane/README.md) · Scripts: [`../scripts/README.md`](../scripts/README.md).

- [Onboarding a target](#onboarding-a-target)
- [Secrets and variables](#secrets-and-variables)
- [GitHub App](#github-app)
- [Running wrappers manually](#running-wrappers-manually)
- [Graduation order](#graduation-order)
- [Pause, resume and status](#pause-resume-and-status)
- [Honeycomb board](#honeycomb-board)

## Onboarding a target

Copy `templates/target/` into the target repo (`factory.yml`, `.agents/*.md`, `docs/product-spec.md`, issue/PR templates) and follow its `ONBOARDING.md` (worked example: `examples/`). The profile is read strictly from the default branch; a missing or invalid `factory.yml` fails before any model call. `web.allowed_hosts` (empty by default; `["*"]` = any public host) enables `fetch_url` and spike delivery (`web_search` also requires `TAVILY_API_KEY`).

## Secrets and variables

- **This repo (Actions secrets):** `GEMINI_API_KEY` (billing-linked when `billing.enabled`, capped by daily paid budget), `GEMINI_FREE_API_KEY` (optional, billing off, tried first), `FACTORY_APP_ID`, `FACTORY_APP_PRIVATE_KEY` (PKCS#1 PEM), `HONEYCOMB_API_KEY` (ingest), `HONEYCOMB_QUERY_KEY` (read-only Management key `<KEY_ID>:<KEY_SECRET>` with `Model Context Protocol: Read` + `Environments: Read`), `SMOKE_AUTH_TOKEN` (optional, for `smoke.version.auth_header`), `FACTORY_TOKEN`, `TAVILY_API_KEY` (optional, ~1,000 free searches/month).
- **This repo (Actions variables):** `FACTORY_URL`, `TARGET_BASE_URL` (no trailing slash).
- **Control plane (`wrangler secret put`):** App id, App private key as **PKCS#8**, `GITHUB_WEBHOOK_SECRET`, `FACTORY_TOKEN`, `HONEYCOMB_API_KEY`, `ALERT_WEBHOOK_URL`.

Keep Gemini on a dedicated Google Cloud project so AI Studio shows factory quota cleanly.

## GitHub App

1. Create GitHub App named `factory.config.json#factory.app_slug` (currently `software-factory-agent-bot`), webhook off (the Worker receives repo webhooks separately).
2. Repository permissions: Contents RW, Issues RW, Pull requests RW, Actions RW, Checks R, Metadata R (no Workflows permission).
3. Generate a private key, install the App on both repos, and store secrets above.
4. Convert key for the Worker (WebCrypto needs PKCS#8):
   `openssl pkcs8 -topk8 -nocrypt -in software-factory-agent-bot.<date>.private-key.pem -out factory-bot.pkcs8.pem`
5. Run `GH_TOKEN=<token> scripts/preflight-labels.sh` once to create target labels.

## Running wrappers manually

```sh
gh workflow run triage.yml -f issue=35 -f dry_run=true
gh workflow run builder.yml -f issue=12 -f dry_run=true          # research, plan, implement
gh workflow run builder.yml -f issue=12 -f phase=plan -f dry_run=true
gh workflow run bug-fixer.yml -f issue=14 -f dry_run=true
gh workflow run reviewer.yml -f pr=40 -f dry_run=true
gh workflow run verifier.yml -f pr=40 -f dry_run=true
gh workflow run incident-responder.yml -f dry_run=true
gh workflow run security-triage.yml -f dry_run=true
```
`dry_run=true` runs the model and prints the proposal without applying. Artifacts (`out/**`) are kept for 1 day.

## Graduation order

Run each wrapper with `dry_run=true`, then `dry_run=false`, then enable control-plane dispatch: triage → reviewer (Dependabot) → verifier → builder (`risk:low size:S`) → bug-fixer → incident-responder (once product telemetry exists) → security-triage (needs App read access to code/Dependabot/secret-scanning alerts). Keep dark merges confined to `dark_paths`; widen only after 5 clean lit merges per path group.

## Pause, resume and status

`curl -X POST -H "Authorization: Bearer $FACTORY_TOKEN" $FACTORY_URL/admin/pause` stops dispatch within one tick; `/admin/resume` restarts it (and clears `paid_blocked_month`). `GET /status` shows quota, in-flight runs, and last-tick decisions (fields in [`../control-plane/README.md`](../control-plane/README.md)).

## Honeycomb board

Boards (EU environment): [`factory`](https://ui.eu1.honeycomb.io/nimeshjm-personal/environments/software-factory/board/yb-Lgtn8QgrJ) (`docs/honeycomb/board.json`, dataset `factory`) and [`factory-prompts`](https://ui.eu1.honeycomb.io/nimeshjm-personal/environments/software-factory/board/di-zkaisjBYm) (`docs/honeycomb/prompts/board.json`, dataset `software-factory`), with shared `agent` (`agent_d`) and `dry_run` preset filters. Definitions live in `docs/honeycomb/` (`derived_columns.json`, `panels/*.json`, `prompts/panels/*.json`, opt-in `triggers.json`); event schemas are in [`../CONTRACTS.md`](../CONTRACTS.md#honeycomb-events).

- **Apply (owner only):** `HONEYCOMB_CONFIG_KEY=<key> scripts/honeycomb-board.sh [--triggers]` (scopes: `Manage Queries and Columns`, `Manage Public Boards`, plus `Manage Triggers` for `--triggers`; keep out of repo/Actions).
- **Dry run:** `scripts/honeycomb-board.sh --dry-run [--triggers]` prints every request with no key or API calls.
- **Behavior:** Checks each dataset's columns first and warns/skips items referencing columns that have not appeared yet (re-run later to fill them in). Upserts derived columns by alias, recreates queries/boards in place, removes stale annotations, and with `--triggers` upserts `triggers.json` (disabled unless `HONEYCOMB_RECIPIENT_ID` is set). Commit `board.json` after first creation.

### `factory` ops board (`docs/honeycomb/panels/`)

| Panel file | Shows | Reads |
|---|---|---|
| `00-header` | scope banner & links to dashboard, `factory-prompts`, runbook | nothing |
| `01-sec-health` | divider: `## Health & triage` | nothing |
| `02-success-rate` | AVG `run_ok` by `agent_d` (live, non-`reused_review`), red line <80% | `run.finished`: `agent_d`, `run_ok`, `dry_run`, `stop_reason` |
| `03-retry-loops` | live subjects with >1 failed/timeout/lost run in 24h | `run.finished`: `subject`, `agent_d`, `status`, `dry_run` |
| `04-run-outcomes` | live model-backed runs/UTC day by `agent_d` & `status` | `run.finished`: `agent_d`, `status`, `dry_run`, `stop_reason` |
| `05-failure-modes` | non-success live runs by `agent_d`, `phase`, `stop_reason` | `run.finished`: `agent_d`, `phase`, `stop_reason`, `status`, `dry_run` |
| `06-where-runs-die` | newest-first non-success live runs with `error` & run URL | `run.finished`: `run_id`, `agent_d`, `subject`, `phase`, `stop_reason`, `error`, `workflow_run_url`, `event_ts` |
| `07-sec-budget` | divider: `## Budget, spend & latency` | nothing |
| `08-quota-burn` | daily live `model_calls` by `status`, red line at 400 | `run.finished`: `model_calls`, `status`, `dry_run` |
| `09-paid-spend` | daily estimated paid USD spend by `agent_d` vs $0.50 cap | `run.finished`: `paid_cost_usd`, `agent_d`, `dry_run` |
| `10-run-time` | daily P50/P95 run time & P95 queue time (live, non-`reused_review`) | `run.finished`: `duration_s`, `queue_s`, `dry_run`, `stop_reason` |
| `11-llm-latency` | LLM P50/P95 latency, median TTFT, catalog shadow cost | `chat`: `duration_ms`, `gen_ai.server.time_to_first_token`, `io.honeycomb.gen_ai.cost.estimated_total_cost` |
| `12-model-calls-vs-cap` | heatmap of calls & daily max `calls_ratio`, red line at 1.0 | `run.finished`: `model_calls`, `calls_ratio`, `dry_run`, `stop_reason` |
| `13-sec-delivery` | divider: `## Delivery & scheduling` | nothing |
| `14-pr-acceptance` | 30d closed factory PRs: merge & first-pass rates, median `open_s` | `pr.closed`: `agent`, `open_s`, `pr_merged`, `pr_first_pass` |
| `15-pr-outcomes` | PRs by `outcome`, `autonomy`, `agent`, `needs_human`, median `open_s` | `pr.closed`: `outcome`, `autonomy`, `agent`, `needs_human`, `open_s` |
| `16-prs-opened` | factory PRs opened/UTC day by `agent` | `pr.opened`: `agent` |
| `17-merges-per-day` | factory PRs merged/UTC day by `autonomy` | `pr.closed`: `merged`, `autonomy` |
| `18-review-verdicts` | model-backed reviewer verdicts/UTC day | `run.finished`: `agent_d`, `status`, `dry_run`, `stop_reason`, `verdict` |
| `19-tick-skips` | scheduler tick skips/UTC day by `agent` & `reason_d` | `tick.decision`: `kind`, `agent`, `reason_d` |
| `20-dispatches-webhooks` | non-skip dispatches, webhook decisions, tick errors | `tick.decision`, `webhook.decision`, `tick.error`: `name`, `agent`, `event`, `kind`, `skipped`, `error` |
| `21-sec-models` | divider: `## Model reliability & guardrails` | nothing |
| `22-model-reliability` | `chat` calls, retries & retry share per model | `software-factory`: `name`, `model_d`, `is_chat`, `is_retry` |
| `23-model-switches` | fallbacks by from/to/reason | `factory.model_switch`: `factory.model.from`, `.to`, `.reason` |
| `24-model-retries` | failed model requests/UTC day by `factory.retry.reason` | `factory.model_retry`: `factory.retry.reason` |
| `25-throttles` | daily throttles per agent (live) | `run.finished`: `throttles`, `agent_d`, `dry_run` |
| `26-guard-activity` | guard denials & interventions (30d) | `software-factory`: `factory.agent`, `guard`, `rule` |
| `27-tool-span-errors` | tool errors & span exceptions | `software-factory`: `factory.agent`, `name`, `factory.tool.name`, `exception.type` |
| `28-scorer-quality` | post-run rubric scores, pass rate & counts (30d) | `factory.score`: `factory.scorer.score`, `score_passed`, `factory.scorer.slug`, `factory.agent`, `factory.phase` |
| `29-runbook` | red-panel triage commands | nothing |

### `factory-prompts` board (`docs/honeycomb/prompts/panels/`)

| Panel file | Shows | Reads |
|---|---|---|
| `00-header` | scope banner & link to `factory` ops board | nothing |
| `01-tokens` | input, cached, output tokens, shadow cost & call counts | `chat`: `gen_ai.usage.*`, `io.honeycomb.gen_ai.cost.estimated_total_cost`, `model_d` |
| `02-cached-input` | daily `AVG(cache_hit_ratio)`, input & cached tokens/agent | `chat`: `cache_hit_ratio`, `gen_ai.usage.input_tokens`, `gen_ai.usage.cache_read.input_tokens` |
| `03-prompt-size` | daily median & max input tokens/call by agent & phase | `chat`: `gen_ai.usage.input_tokens`, `factory.agent`, `factory.phase` |
| `04-prompt-makeup` | avg token breakdown per request (`system`, `tools`, `task`, history) | `factory.prompt`: `factory.prompt.*_tokens` |
| `05-input-by-request` | prompt size & history growth by request number | `factory.prompt`: `factory.agent`, `factory.phase`, `factory.prompt.request`, `total_tokens`, `history_tokens` |
| `06-prompt-sections` | largest fixed prompt sections (`task_section_d`) | `factory.task_section`: `factory.agent`, `factory.phase`, `factory.task.part`, `task_section_d`, `section_tokens` |
| `07-tool-result-tokens` | total tool result tokens into context by tool | `factory.tool_call`: `factory.tool.name`, `factory.tool.result_tokens` |
| `08-tool-result-size` | P50/P95/MAX tool result tokens per call by tool & agent | `factory.tool_call`: `factory.tool.name`, `factory.agent`, `factory.tool.result_tokens` |
| `09-tool-batching` | tool calls, model calls & tool share | `software-factory`: `factory.agent`, `factory.phase`, `is_tool_call`, `is_chat` |
| `10-re-reads` | files read ≥2× in one run (`read_file`, `read_context`) | `factory.tool_call`: `factory.run_id`, `factory.tool.target` |

Derived columns: `factory` defines `agent_d`, `calls_ratio`, `run_ok`, `pr_merged`, `pr_first_pass`, `reason_d`, `event_ts`; `software-factory` defines `model_d`, `agent_d`, `dry_run`, `is_chat`, `is_retry`, `is_tool_call`, `cache_hit_ratio`, `task_section_d`, `score_passed`.
