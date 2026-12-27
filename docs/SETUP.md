# Setup and operations

Deploying, configuring and operating the factory. For what it is and why it is built this way, see [`../README.md`](../README.md); for the schemas, policy rules, telemetry fields and control-plane HTTP API, see [`../CONTRACTS.md`](../CONTRACTS.md). Control-plane deployment and the `GET /status` fields are in [`../control-plane/README.md`](../control-plane/README.md); the post-step scripts are in [`../scripts/README.md`](../scripts/README.md).

- [Onboarding a target](#onboarding-a-target)
- [Secrets and variables](#secrets-and-variables)
- [GitHub App](#github-app)
- [Running wrappers manually](#running-wrappers-manually)
- [Graduation order](#graduation-order)
- [Pause, resume and status](#pause-resume-and-status)
- [Honeycomb board](#honeycomb-board)

## Onboarding a target

Copy `templates/target/` into the target repo (`factory.yml`, `.agents/*.md`, `docs/product-spec.md`, issue and PR templates) and follow its `ONBOARDING.md`. `examples/` has a filled-in profile (see `examples/README.md`) for a Cloudflare Worker app. The profile is read from the default branch only; a missing or invalid `factory.yml` fails the run before any model call. Its `web.allowed_hosts` list (empty by default; `["*"]` = any public host) turns on web research for the builder and bug-fixer: it names the hosts `fetch_url` may read and enables spike delivery, and `web_search` also needs `TAVILY_API_KEY`.

## Secrets and variables

This repo, Actions secrets: `GEMINI_API_KEY` (billing-linked project when `billing.enabled`; capped by the daily paid budget), `GEMINI_FREE_API_KEY` (optional: a key from a second Google Cloud project with billing off, used before the paid key), `FACTORY_APP_ID`, `FACTORY_APP_PRIVATE_KEY` (the original PKCS#1 PEM), `HONEYCOMB_API_KEY` (ingest), `HONEYCOMB_QUERY_KEY` (read-only Honeycomb Management API key `<KEY_ID>:<KEY_SECRET>`, scopes `Model Context Protocol: Read` and `Environments: Read`, created under Team Settings > API Keys, used with `factory.config.json#honeycomb.mcp_url`), `SMOKE_AUTH_TOKEN` (value for the header named by `smoke.version.auth_header`; optional), `FACTORY_TOKEN`, `TAVILY_API_KEY` (optional; Tavily free tier, 1,000 searches/month, no card; powers `web_search` for builder and bug-fixer).
This repo, Actions variables: `FACTORY_URL` (control plane URL), `TARGET_BASE_URL` (deployed target, no trailing slash).
Control plane (`wrangler secret put`): App id, App private key as **PKCS#8**, `GITHUB_WEBHOOK_SECRET`, `FACTORY_TOKEN`, `HONEYCOMB_API_KEY`, `ALERT_WEBHOOK_URL`.
Keep Gemini on a dedicated Google Cloud project so AI Studio shows the factory's quota alone.

## GitHub App

1. Settings, Developer settings, GitHub Apps, New: name `factory.config.json#factory.app_slug` (currently `software-factory-agent-bot`), webhook off (the Worker receives repo webhooks separately).
2. Repository permissions: Contents RW, Issues RW, Pull requests RW, Actions RW, Checks R, Metadata R. No Workflows permission.
3. Generate a private key, install the App on the target repo and this repo, store the App id and key as secrets above.
4. Worker key conversion (WebCrypto needs PKCS#8):
   `openssl pkcs8 -topk8 -nocrypt -in software-factory-agent-bot.<date>.private-key.pem -out factory-bot.pkcs8.pem`
5. Run `GH_TOKEN=<token> scripts/preflight-labels.sh` once to create the label set on the target.

## Running wrappers manually

```
gh workflow run triage.yml -f issue=35 -f dry_run=true
gh workflow run builder.yml -f issue=12 -f dry_run=true          # research, plan, implement
gh workflow run builder.yml -f issue=12 -f phase=plan -f dry_run=true
gh workflow run bug-fixer.yml -f issue=14 -f dry_run=true
gh workflow run reviewer.yml -f pr=40 -f dry_run=true
gh workflow run verifier.yml -f pr=40 -f dry_run=true
gh workflow run incident-responder.yml -f dry_run=true
gh workflow run security-triage.yml -f dry_run=true
```
`dry_run=true` runs the model and prints the proposal; nothing is applied. Artifacts (`out/**`) are kept for one day.

## Graduation order

All wrappers with `dry_run=true`, then `dry_run=false`, then control-plane dispatch. Order: triage, reviewer on Dependabot PRs, verifier, builder on a `risk:low size:S` issue, bug-fixer, incident responder (once product telemetry exists), security triage (needs the App's code scanning, Dependabot and secret scanning alerts read permissions). Dark merging stays limited to the profile's `dark_paths`; widen `factory.yml` only after five clean lit merges per path group.

## Pause, resume and status

`curl -X POST -H "Authorization: Bearer $FACTORY_TOKEN" $FACTORY_URL/admin/pause` stops dispatch within one tick; `/admin/resume` restarts it. `GET /status` shows quota, in-flight runs and every decision of the last tick, including why each backlog issue was skipped; the fields and skip reasons are documented in `control-plane/README.md`.

## Honeycomb board

Board link: [factory](https://ui.eu1.honeycomb.io/nimeshjm-personal/environments/software-factory/board/yb-Lgtn8QgrJ) (id in `docs/honeycomb/board.json`), plus the companion [factory-prompts](https://ui.eu1.honeycomb.io/nimeshjm-personal/environments/software-factory/board/di-zkaisjBYm) board (`docs/honeycomb/prompts/board.json`) for token, prompt, cache and tool-context analysis. Re-running `scripts/honeycomb-board.sh` updates both boards in place and fills in any panels whose columns have appeared since.

The boards answer "are the agents' runs healthy?" and "where do tokens go?" from two Honeycomb datasets in the EU environment: `factory` (control-plane events) and `software-factory` (the harness's OTLP spans and span events; the two cannot be joined), with `agent` (`agent_d`) and `dry_run` preset filters applying across both datasets. Everything is code: `docs/honeycomb/derived_columns.json`, `docs/honeycomb/panels/*.json`, `docs/honeycomb/board.json`, `docs/honeycomb/prompts/panels/*.json`, `docs/honeycomb/prompts/board.json`, and opt-in `docs/honeycomb/triggers.json`; the event fields are in `CONTRACTS.md` under "Honeycomb events".

Apply it (owner only, never from Actions): `HONEYCOMB_CONFIG_KEY=<key> scripts/honeycomb-board.sh [--triggers]`, with a Honeycomb configuration key that has "Manage Queries and Columns" and "Manage Public Boards" (add "Manage Triggers" when using `--triggers`; keep it out of the repo and out of Actions secrets). It first lists each dataset's columns and skips, with a warning naming the missing columns, every derived column, panel and board filter that needs a column that does not exist yet (Honeycomb only knows a column once an event has carried it). So the first run after a deploy gives a partial board, and `applied N of M panels` says which are missing; re-run later to fill it in (with no applicable panel it leaves the board alone). It then upserts the derived columns by alias, creates fresh queries and annotations, creates each board (first run: commit the id it writes to `board.json`) or replaces it and deletes the previous annotations. Passing `--triggers` also upserts the 2 Free-plan triggers in `docs/honeycomb/triggers.json` (disabled by default, or enabled and wired to `$HONEYCOMB_RECIPIENT_ID` when set). `scripts/honeycomb-board.sh --dry-run [--triggers]` prints every request without a key and without calling the API.

### `factory` ops board (`docs/honeycomb/panels/`)

| Panel file | Shows | Reads |
|---|---|---|
| `00-header` | text: scope banner and links to control-plane dashboard, `factory-prompts`, and runbook | nothing |
| `01-sec-health` | text: `## Health & triage` section divider | nothing |
| `02-success-rate` | AVG `run_ok` by `agent_d` (live, non-`reused_review`), red line below 80% | `run.finished`: `agent_d`, `run_ok`, `dry_run`, `stop_reason` |
| `03-retry-loops` | live subjects with more than one failed, timeout or lost run in 24 h | `run.finished`: `subject`, `agent_d`, `status`, `dry_run` |
| `04-run-outcomes` | live model-backed runs per UTC day by `agent_d`, stacked by `status` | `run.finished`: `agent_d`, `status`, `dry_run`, `stop_reason` |
| `05-failure-modes` | non-success live runs grouped by `agent_d`, `phase`, `stop_reason` | `run.finished`: `agent_d`, `phase`, `stop_reason`, `status`, `dry_run` |
| `06-where-runs-die` | non-success live runs sorted newest-first (`event_ts`) with `error` and `workflow_run_url` | `run.finished`: `run_id`, `agent_d`, `subject`, `phase`, `stop_reason`, `error`, `workflow_run_url`, `event_ts` |
| `07-sec-budget` | text: `## Budget, spend & latency` section divider | nothing |
| `08-quota-burn` | daily live `model_calls` by `status`, red line at the daily quota of 400 | `run.finished`: `model_calls`, `status`, `dry_run` |
| `09-paid-spend` | daily estimated paid-key USD spend by `agent_d` vs $0.50 daily cap | `run.finished`: `paid_cost_usd`, `agent_d`, `dry_run` |
| `10-run-time` | daily P50/P95 run time, P95 queue time (live, non-`reused_review`) | `run.finished`: `duration_s`, `queue_s`, `dry_run`, `stop_reason` |
| `11-llm-latency` | per-call LLM P50/P95 latency, median TTFT and Honeycomb catalog shadow cost | `chat`: `duration_ms`, `gen_ai.server.time_to_first_token`, `io.honeycomb.gen_ai.cost.estimated_total_cost` |
| `12-model-calls-vs-cap` | heatmap of model calls, daily max of calls/reservation, red line at 1.0 | `run.finished`: `model_calls`, `calls_ratio`, `dry_run`, `stop_reason` |
| `13-sec-delivery` | text: `## Delivery & scheduling` section divider | nothing |
| `14-pr-acceptance` | factory PRs closed in 30 days: merge rate, first-pass rate, median `open_s` per agent | `pr.closed`: `agent`, `open_s`, `pr_merged`, `pr_first_pass` |
| `15-pr-outcomes` | PRs by `outcome`, `autonomy`, `agent`, `needs_human` with median `open_s` | `pr.closed`: `outcome`, `autonomy`, `agent`, `needs_human`, `open_s` |
| `16-prs-opened` | factory PRs opened per UTC day by `agent` | `pr.opened`: `agent` |
| `17-merges-per-day` | factory PRs merged per UTC day by `autonomy` | `pr.closed`: `merged`, `autonomy` |
| `18-review-verdicts` | real model-backed reviewer verdicts per UTC day | `run.finished`: `agent_d`, `status`, `dry_run`, `stop_reason`, `verdict` |
| `19-tick-skips` | scheduler tick skips per UTC day by `agent` and `reason_d` | `tick.decision`: `kind`, `agent`, `reason_d` |
| `20-dispatches-webhooks` | non-skip tick dispatches, webhook decisions (incl. debounced) and tick errors | `tick.decision`, `webhook.decision`, `tick.error`: `name`, `agent`, `event`, `kind`, `skipped`, `error` |
| `21-sec-models` | text: `## Model reliability & guardrails` section divider | nothing |
| `22-model-reliability` | `chat` calls (`SUM is_chat`), retries (`SUM is_retry`) and retry share (`AVG is_retry`) per model | `software-factory`: `name`, `model_d`, `is_chat`, `is_retry` |
| `23-model-switches` | fallbacks by from, to, reason | span event `factory.model_switch`: `factory.model.from`, `.to`, `.reason` |
| `24-model-retries` | failed model requests per UTC day by `factory.retry.reason` | span event `factory.model_retry`: `factory.retry.reason` |
| `25-throttles` | daily throttles per agent (live runs) | `run.finished`: `throttles`, `agent_d`, `dry_run` |
| `26-guard-activity` | all guard denials (`tool_guard.blocked`) and interventions (`*.event`) over 30 days | `software-factory`: `factory.agent`, `guard`, `rule` |
| `27-tool-span-errors` | tool errors (`factory.tool.status=error`) and span `exception` events | `software-factory`: `factory.agent`, `name`, `factory.tool.name`, `exception.type` |
| `28-scorer-quality` | post-run rubric scores, pass rate and counts over 30 days by scorer, agent and phase | span event `factory.score`: `factory.scorer.score`, `score_passed`, `factory.scorer.slug`, `factory.agent`, `factory.phase` |
| `29-runbook` | text: what to do when a panel is red, with the commands | nothing |

### `factory-prompts` board (`docs/honeycomb/prompts/panels/`)

| Panel file | Shows | Reads |
|---|---|---|
| `00-header` | text: board scope and link back to `factory` ops board | nothing |
| `01-tokens` | input, cached, output tokens, shadow cost & call counts (`name=chat` only, grouped by `model_d`) | `chat`: `gen_ai.usage.*`, `io.honeycomb.gen_ai.cost.estimated_total_cost`, `model_d` |
| `02-cached-input` | daily `AVG(cache_hit_ratio)`, input tokens and cached input tokens per agent | `chat`: `cache_hit_ratio`, `gen_ai.usage.input_tokens`, `gen_ai.usage.cache_read.input_tokens` |
| `03-prompt-size` | daily median & max input tokens per `chat` call by agent and phase | `chat`: `gen_ai.usage.input_tokens`, `factory.agent`, `factory.phase` |
| `04-prompt-makeup` | average token breakdown per model request (`system`, `tools`, `task`, history parts) | `factory.prompt`: `factory.prompt.*_tokens` |
| `05-input-by-request` | prompt size and history growth by request number per agent and phase | `factory.prompt`: `factory.agent`, `factory.phase`, `factory.prompt.request`, `total_tokens`, `history_tokens` |
| `06-prompt-sections` | largest fixed prompt sections normalized via `task_section_d` | `factory.task_section`: `factory.agent`, `factory.phase`, `factory.task.part`, `task_section_d`, `section_tokens` |
| `07-tool-result-tokens` | total tool result tokens put into context by tool | `factory.tool_call`: `factory.tool.name`, `factory.tool.result_tokens` |
| `08-tool-result-size` | P50, P95 and MAX tool result tokens per call by tool and agent | `factory.tool_call`: `factory.tool.name`, `factory.agent`, `factory.tool.result_tokens` |
| `09-tool-batching` | tool calls (`SUM is_tool_call`), model calls (`SUM is_chat`) and tool share (`AVG is_tool_call`) | `software-factory`: `factory.agent`, `factory.phase`, `is_tool_call`, `is_chat` |
| `10-re-reads` | files read twice or more in one run (`read_file`, `read_context`) | `factory.tool_call`: `factory.run_id`, `factory.tool.target` |

Derived columns: `factory` defines `agent_d`, `calls_ratio`, `run_ok`, `pr_merged`, `pr_first_pass`, `reason_d`, and `event_ts`; `software-factory` defines `model_d`, `agent_d`, `dry_run`, `is_chat`, `is_retry`, `is_tool_call`, `cache_hit_ratio`, and `task_section_d` (so the `agent` and `dry_run` board filters work across both datasets).
