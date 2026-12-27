# Handoff: software factory

Updated 2026-12-20 (rewritten 2026-11-25). The history before that is in `git log` (the 2026-11-23 and 11-24 entries this replaces are in commits `79a15ec` to `2143439`). `CONTRACTS.md` is the reference for every interface named here.

## Do next (checked 2026-12-20 20:11 UTC; everything is committed and on `origin/main`, the Worker is deployed)

**Owner decisions open**
1. **Next — Investigate `#102` empty-epic triage bug:** `triage-202612161745-issue-102` marked target `#102` as `epic` and removed `status:backlog` while commenting `"Splitting into child issues #101, #102, #103"` (existing issues, including itself) without creating new children, leaving `#102` orphaned and permanently blocking `#103`. Fix `triage_gate` / `apply_triage` so `epic` is never applied unless `>= 2` new child issues were actually created; unblock `#102` on target via `gh issue edit 102 -R nimeshjm/fantasy-football --remove-label epic --add-label status:backlog`.
2. **Target `#161` under 7-day `failure-cap:2026-12-24T16:00Z` (blocking `#162`–`#166`, `#100`, `#101`):** 9 pre-`4ed107c` failures on orphan branch `feat/161-add-costunits-unit-thinkingtokens-to` (`8cf1d50`). Unblock now with `gh workflow run builder.yml -R nimeshjm/software-factory -f issue=161 -f phase=implement -f dry_run=false` (tests `4ed107c` `--force-with-lease` + `ba1f28b` `#19`/`#20`/`#22`/`#23` live).
3. **Target `#167` (`status:plan-review`, `risk:high`, `size:S`):** Plan posted `2026-12-16T19:18Z`; approve with `gh issue edit 167 -R nimeshjm/fantasy-football --add-label plan:approved`.
4. **Target PR `#168` (`#109`, `status:in-review`, `autonomy:lit`, `needs-human`, `revise:attempted`):** Green CI/CodeQL, mergeable, post-revise review passed all checks (`needs_human`). Review and merge (`gh pr merge 168 -R nimeshjm/fantasy-football --squash` or approve).
5. **Target `#110` (`#106` part 4, `size:M`, `needs-human`, no `status:*`):** Rescope/split + remove `needs-human` & add `status:backlog`, or close (`gh issue close 110 -R nimeshjm/fantasy-football`).
6. **Open Dependabot PR `#169` (`vitest` group, `needs-human`):** Replaces `#140`/`#155`/`#157`/`#158`; failing `build-and-test` — fix/rebase or close manually.
7. **Factory issues `#19`–`#23` (`ba1f28b`, pushed & CI green):** Close GitHub issues `#19`–`#23`, re-run `scripts/honeycomb-board.sh` (ops panels `00`/`02`/`04`/`10`/`12` updated for `no_work`), and verify `ba1f28b` live on tomorrow's `06:00Z` runs (`stop_reason: no_work`) and next `builder` run.
8. **Optional live-API follow-ups (from 2026-12-20 Honeycomb token audit):** (a) verify whether Gemini thinking models accept compacted `edit_file` `toolUse.input` args alongside `reasoningSignature` (`thought_signature`) before adding `toolUse` arg compaction (~1.2K–2.9K tokens/call on late `implement` turns); (b) decide whether `PromptStats` should run post-compaction so Honeycomb `factory.prompt.*` reflects post-`BatchTrimStrategy` sizes rather than pre-compaction sizes.
9. **Factory refactoring & dev-tooling issues (`nimeshjm/software-factory` `#6`–`#9`, `#15`–`#18`):** `#6` Python harness/prompts, `#7` control plane, `#8` scripts/workflows, `#9` test suites, `#15`–`#18` dev tooling — none started.
10. **Open Factory Spec gap issues (`nimeshjm/software-factory` `#24`–`#28`, filed 2026-12-26; see `## Planned work` and `docs/open-factory-spec-gap.md`):** **Phase 1 (`#24` Benchmarks + `#25` Scorers) implemented locally (uncommitted, 2026-12-27)** — owner follow-ups: commit/push, run `HONEYCOMB_CONFIG_KEY=... scripts/honeycomb-board.sh` (adds `score_passed` + `28-scorer-quality` panel, shifts runbook to `29-runbook`), close `#24`–`#25`, and flip `factory.config.json#scorers.enabled` to `true` when ready to grade live runs. **Phase 2 (independent, parallelizable):** `#26` Network egress sandboxing + `fetch_url` DNS rebinding fix, `#27` Runtime `SKILL.md` support, `#28` Generic inbound webhooks.
11. **Honeycomb board polish (optional):** Re-run `HONEYCOMB_CONFIG_KEY=... scripts/honeycomb-board.sh` (and optionally `--triggers` with a `Manage Triggers` key + `HONEYCOMB_RECIPIENT_ID`) if the clickable `factory-prompts` link or Free-plan triggers from `6bed088` have not yet been applied; compare `paid_cost_usd` with AI Studio Spend once any paid overflow occurs (last 14d was `$0.00`).

**Live proofs verified (2026-12-02 to 2026-12-16, EU Honeycomb `factory` & `software-factory` datasets)**
- 267 live runs with `$0.00` paid spend; `overload_wait` (90), `throttled_wait` (18), `server_error` (21), `stall` (10), and `model_overloaded` (1) stayed on the free key.
- Prompt cuts verified: `builder / implement` first request averaged `8,370` total tokens and `2,990` `task_tokens` (down from `14.8k` total).
- `edit_guard` nudges (`10`), `read_context` calls (`26`), and `honeycomb_query` calls (`7`, with 14 `incident-responder` and 9 `verifier` live runs) all proven live.

**Built since 2026-11-25**
- **2026-12-27 (uncommitted, Phase 1 `#24` Benchmarks + `#25` Scorers):**
  - `#25` Scorers: added bounded, recursively secret-scrubbed companion exports (`factory/artifacts.py`, `factory/run.py`: `out/transcript.json` via compact `serialize_transcript` and `out/diff.patch` on `implement`/`revise`, copied into `out/phases/<phase>/` by `scripts/run-phases.sh`; export failures never block `result.json`/`telemetry.flush()`); `factory.config.json#scorers` (`enabled: false`, `default_model: "cheap"`, `budget_cap_usd: 0.0`, never in `agents`); `factory/scorers/{schema,checks,runner,__main__}.py` (`ScorerSpec`, `no_net_test_deletion` excluding `.skip`/`.todo` with hunk-aware diff parser and `_norm_path` dotfile safety, `plan_file_drift` on unclipped diff, `run_id`-seeded sampling, `no_work`/`reused_review` skips, `strands.Agent` + `FactoryGeminiModel` judge with `limits={"turns": 2}` and `<untrusted>` wrapping, reusable `grade_run`, `out/scores.json`); starter rubrics `scorers/{test-quality,plan-adherence,run-efficiency}/scorer.md`; `factory.score` OTel event (`factory/telemetry.py`), `score_passed` derived column + `28-scorer-quality` panel (`28-runbook` → `29-runbook`, `docs/SETUP.md`); gated `continue-on-error: true` post-step in `agent-run.yml`.
  - `#24` Benchmarks: extracted `factory/policy/merge.py#diff_stats`; added standalone `factory/benchmarks/{schema,report,runner,__main__}.py` (strict 40-char lowercase hex `starting_ref`, `extra="forbid"`, zero-token subprocess env stripping `GITHUB_*`/`GH_*`/`CLOUDFLARE_*`/`HONEYCOMB_*`/`OTEL_*`/`FACTORY_TOKEN`/`SMOKE_AUTH_TOKEN`/`TAVILY_API_KEY`/`FACTORY_FAKE_SCRIPT`/`FACTORY_ROOT`, detached temp git worktree/bundle clone cleaned in `finally`, `--no-renames` diff stats preventing `git mv` bypasses, cumulative `budget_cap_usd`, direct `factory.scorers.runner.grade_run` + `check_no_net_test_deletion` reuse, `report.json` + `report.md` with `--baseline` regression checks); deterministic target-agnostic `benchmarks/synthetic/` (`repo.bundle` at `120c346783df36033cdb0861a35445bc8522e78a`) + `docs/BENCHMARKS.md`; CI steps in `.github/workflows/ci.yml`; `tests/test_no_target_leaks.py` extended to `scorers/` and `benchmarks/synthetic/`.
  - **Verification:** `.venv/bin/pytest -q` **753 passed** (47 warnings); `factory.scorers validate` (3 scorers), `factory.benchmarks validate --suite benchmarks/synthetic`, `factory.benchmarks run --suite benchmarks/synthetic --fake-model`, and `scripts/honeycomb-board.sh --dry-run` (24 ops / 10 prompts panels) all exit `0`; `control-plane` **153 passed**, `tsc --noEmit` & `wrangler deploy --dry-run` clean; `actionlint`, `scripts/check-config-sync.sh`, `shellcheck -x scripts/run-phases.sh` (full `shellcheck -x scripts/*.sh` only shows the 2 pre-existing warnings in untouched `scripts/ledger-post.sh:98` and `scripts/salvage-run.sh:86`), profiles, prompt lint, and `.agents/` checks clean. Fresh-context `factory-reviewer` pass 1 returned `request_changes` (4 blocking bugs: unclipped diff >40k, diff hunk/spaces parser, `--no-renames` on `git mv`, unconditional `<= 2`-turn transcript bound — all fixed with regression tests); pass 2 returned **`approve`**.
- **2026-12-20 (`ba1f28b`, deterministic token-saving `#19`–`#23`):**
  - `#19`: pre-inline `plan.files` (`phases/plan/proposal.json`, `plan_files.json`, or latest bot `<!-- factory:plan -->` comment `<!-- factory:plan-files {...} -->`) into `builder`/`bug-fixer` `implement` turn 1 (`factory/prompts.py`, line-numbered `<untrusted>`, `16k`/file & `32k` total, skipping protected/missing/binary/`>1MB`/escaping/aliased paths) + `implement`/`revise` prompt updates.
  - `#20`: `run_checks` auto-runs `profile.toolchain.format` on dirty git trees (skipping clean/null, failing fast on formatter error, ephemeral `auto-formatted` banner) and caches passing results keyed by fail-closed git fingerprint including `--no-ext-diff --no-textconv --binary` (`factory/tools/shell.py`).
  - `#21`: deterministic pre-model zero-work short-circuits (`factory/policy/short_circuit.py`, `factory/run.py`) for `security-triage`, `incident-responder`, and `verifier` (`stop_reason: "no_work"`, `model_calls: 0`, `scan_obj`-checked valid `proposal.json`) + Honeycomb ops panels `00`/`02`/`04`/`10`/`12` excluding `["reused_review", "no_work"]`.
  - `#22`: `ReadDedupeGuard` hook (`factory/guards/read_dedupe.py`, `selected_tool` stub with `status: "success"`, invalidated on edit/hash change/`TRIM_MARKER`/`[Truncated`), `search_files` per-file summary mode above `50` matches (`factory/tools/files.py`), and `EditGuard` hard stop at `3× edit_read_limit` or `edit_hard_turn_fraction` (`0.60`) of `limits.turns` with `stop_reason: "no_edits_stall"` (ignoring `"error:"` `edit_file` results, exempt only on `builder` `implement` `spike`).
  - `#23`: web tools (`fetch_url`, `web_search`) removed from default `builder`/`bug-fixer` tools and restored only on `research` and `builder` `spike` `implement` (`factory/config.py`, `factory.config.json`, `factory/run.py#tools_for_run`; `-340` `tools_tokens`/call on `builder/implement`: `1,249 → 909`), plus CI prompt token budget test (`tests/test_prompt_budgets.py`) using `PromptStats.measure_fixed_prompt` across all 13 `(agent, phase)` pairs + `builder/implement` spike.
  - **Verification:** `.venv/bin/pytest -q` **715 passed**; `control-plane` **153 passed**, `tsc --noEmit` & `wrangler deploy --dry-run` clean; `actionlint`, `check-config-sync.sh`, prompt lint, profile & context checks clean (`shellcheck` had 2 pre-existing warnings in untouched `scripts/ledger-post.sh:98` and `scripts/salvage-run.sh:86`); fresh-context `factory-reviewer` pass 2 returned `approve`.
- **2026-12-20 (`4ed107c`, token-waste fixes):** Fixed all 3 drivers found in the EU Honeycomb audit: (1) post-step retry/loop hardening — GraphQL server error retry in `scripts/lib.sh` (`transient_gh_error`), orphaned remote branch `--force-with-lease` overwrite + `die` on `ls-remote`/push errors in `scripts/apply-proposal.sh` (`apply_implement`), 7-day non-transient 5-failure hard cap (`HARD_FAILURE_WINDOW_MS`/`HARD_FAILURE_CAP`) in `control-plane/src/preflight.ts` (with `scheduler.ts`/`dashboard.ts` widening to 7d, `overloadedReviews` explicitly bounded to 26h, and updated `backoff`/`failure-cap` card wording); (2) prefix-cache-friendly `BatchTrimStrategy` (`preserve_recent: 12`, `batch_size: 8`, `threshold_tokens: 400`, `preview_tokens: 150`, bracketed regex marker, `offload_threshold_tokens: 6000` excluding `exempt_tools`) in `factory/guards/context_guard.py` + `factory.config.json`, plus `read_file` added to `SELF_CLIPPING_TOOLS` with line-boundary clipping at `MAX_READ_CHARS = 16_000` in `factory/tools/files.py`; (3) prompt cuts — replaced `NO_WORK_LISTS` with `INCLUDE_OPEN_ISSUES` (`triage/triage`, `incident-responder/respond`) and `INCLUDE_OPEN_PRS` (`builder/research`, `bug-fixer/research`), added `amigos` to `PROFILE_KEYS` and stripped `PROFILE_KEYS` from compact `factory.json` for every agent/phase (`factory/prompts.py`), and aligned `Read order` across prompts.
- **2026-12-20:** Migrated runtime fallback chains and pricing from `gemini-4-hydrogen` to `gemini-helium` (`$1.50/$7.50` per 1M tokens, `$0.075` implicit cached input) in `factory.config.json`, `CONTRACTS.md`, and unit tests; refreshed Antigravity developer tooling (`GEMINI.md`, `.agents/skills/`) to adopt **Helium** / **Orchestrator** and remove deprecated **Argon**.
- **2026-12-16 (`#12`, `#13`, `#14`):** Added bounded single-turn `MaxTokensReachedException` recovery (and `stop_reason: "max_tokens"` fallback) in `factory/run.py`; upgraded `triage` to `models.strong` (`low` thinking), tightened `agents/triage/PROMPT.md`, and added `triage_gate/oversize_refine` (`find_triage_refinement_targets` in `factory/policy/triage_gate.py` + 1-shot refinement in `factory/run.py`) so unsplit `size:M`/`size:L` or unsized items refine instead of bouncing to `needs-human`; reordered `factory/run.py` exception classification so `ModelBillingError`/`ModelPaidBudgetError`/`ModelOverloadedError` win over `latency.hard_fired`, tightened `design`/`review` retry caps (`first_event_timeout_s: 120`, `overload_waits: 2`), and added phase `deadline_monotonic` awareness in `FactoryGeminiModel` (`factory/gemini.py`).
- **2026-12-16:** Filtered Honeycomb MCP synthetic `OTHER`/`TOTAL` and zero-count rows and added `EVENT_TIMESTAMP()` `MIN`/`MAX` per-signature `first_seen`/`last_seen` timestamps in `factory/tools/honeycomb.py` + `agents/incident-responder/PROMPT.md`; tightened `agents/builder/plan.md` and `agents/bug-fixer/plan.md` so `risk:high` issues don't set `needs_human: true` purely for risk paths/keywords.
- **2026-12-09 (`CONTRACTS.md` Triage size enforcement, Plan oversize refinement, Tick candidates):** End-to-end `size:S` enforcement. Every non-spike work item must be `size:S` before builder/bug-fixer dispatch (`candidateQueue` holds `needs-split` and `awaiting-size`), and `triageCandidates` automatically dispatches `triage` (60m refinement cooldown) to refine and split oversized (`size:M`/`size:L`) or unsized items. `factory.policy.triage_gate` (`triage-normalize`) enforces `size:S` splits (depth cap 3), label inheritance, `{child:K}` remapping, and blocks unsplit oversized/unsized items from entering `status:backlog`. `factory/run.py` adds a 1-shot `plan_gate/oversize_refine` pass when `plan` exceeds `max_plan_files` or proposes `<2` split children, `render_target_profile` includes `limits`, and `apply_verify` stamps `size:S` on verification bugs.
- **2026-11-25 to 2026-12-09 (`fb14a3c`–`d039104`):** Honeycomb MCP runtime queries (`#4`), epic auto-close when all children are done (`53ebe43`), left-to-right flow-board `/dashboard` (`4e47b1e`, `f27d5cc`), split Honeycomb ops and prompt boards with triggers (`6bed088`), apply-failure salvage and tightened builder spike prompts (`349f788`), ignoring deleted files in merge policy counts (`dd70193`), safety/hygiene fixes PR `#10` (`6d8be2d`), sandbox-friendly verification PR `#11` (`6c86b77`), plus empty-plan hold (`empty_plan` + `needs-human`, removing `plan:approved`) and 60m overloaded-review retry (cap 3 in 26h).

**Gaps known and not built**
- **`#102` empty-epic triage bug:** `triage_gate` / `apply_triage` can mark an issue `epic` (removing `status:backlog`) without actually creating `>= 2` new child issues — `triage-202612161745-issue-102` commented `"Splitting into child issues #101, #102, #103"` (existing issues, including itself), stalling `#102` and `#103`.
- `model_overloaded` failures count toward the failure cap (3 in 24 h) like any failure.
- Unverified: a mid-phase switch between Gemini 3 and Gemini 4 models (thought signatures) on design and review; 3.8 Flash's real free requests per day (20 per the spike notes).

## What changed on 2026-11-24 (one line each; details in `CONTRACTS.md`)

- **Two keys, daily paid budget.** `GEMINI_FREE_API_KEY` (a project with billing off) is walked through the whole model chain first, then `GEMINI_API_KEY` (billing-linked, prepay, GBP 6 monthly spend cap set in Google) on its own cheaper `paid_model_ids` chain. The control plane hands each run a paid allowance (`DAILY_PAID_CAP_USD` 0.5, `RUN_PAID_CAP_USD` 0.3) and stops dispatch once it is spent (`paid_budget`). CONTRACTS Key tiers, Daily paid budget.
- **Only a daily-quota 429 moves a run onto the paid key.** Overload, per-minute throttles, stalls and dropped connections walk the free chain only, then stop `model_overloaded` (retried after the 60/180 min backoff; a revise keeps its labels). Why: on 11-24 at 12:32 and 12:44 Google answered the free key with 503 "high demand" on every model and two runs went paid within 70 s ($0.16).
- **Waits before switching models.** Per-minute 429: the 429's `retryDelay` + 1 s, up to 3 times, capped at 65 s. 503: 20, 40, 60 s. Only then does a failure count toward `unresponsive_switch_after` (2).
- **Billing block.** A 402 or a spend-cap 429 stops the run `billing_blocked`; with a free key the control plane blocks the paid key for the month (`paid_blocked_month`), otherwise it pauses the factory. `/admin/resume` clears both.
- **Model routing.** Split design/review (`high` thinking) and build (`low` thinking) chains, with paid chains pinned to the flash-lite pair (migrated to `gemini-helium` on 2026-12-20; see `CONTRACTS.md`).
- **Revise edits early.** `EditGuard` nudges after 12 reads or 35% of the token budget without an edit; revise opens with a `## What to fix` checklist built from the previous review's fail rows and failing CI. A failed revise is backed up to `backup/<N>-revise-attempt<k>-<stop_reason>`; the PR branch is never pushed.
- **Fewer input tokens.** Reads batched into one turn (all 13 prompts); only `conventions.md` inlined (revise adds `architecture.md`), other context files listed and read with `read_context`; tool results older than the last 6 shrink to a 120-token head and tail; lean phases (builder and bug-fixer plan, implement, revise; reviewer) drop the open issue and PR lists and the profile-covered `factory.json` keys; the plan is inlined once.
- **Cost on the dashboard and in Honeycomb.** Dashboard: `Paid spend today` tile, costs panel, paid column per run. Board panels 21 to 30: tool result sizes, prompt size, batching, re-reads, paid spend, prompt makeup (`PromptStats` hook: `factory.prompt` per request, `factory.task_section` once per phase), input by request number, largest prompt sections, cached input.

**What a call costs, measured 11-24 (#108 builder implement):** the first call was 14.8k input tokens and grew only to about 25k by call 27, so the fixed prompt dominated: about 7k system prompt plus tool definitions (`agents/builder/implement.md` alone is 12.1k chars) and about 7.5k task message, of which the open issue list was 39%, raw `factory.json` 11% and a duplicated plan 12% (all three now cut). Gemini's implicit cache served 80 to 90% of most calls' input. Next candidates if calls are still large: trim `implement.md` and the other system prompts, and per-phase `phase_context_files` for implement and review.

**Honeycomb MCP for Claude Code:** server `honeycomb-eu` (`https://mcp.eu1.honeycomb.io/mcp`, OAuth, local config for this project) is connected; team `nimeshjm-personal`, environment `software-factory`, datasets `factory` and `software-factory`. The Honeycomb plugin's built-in server points at the US region and is disabled for this project. Antigravity configures the same `honeycomb-eu` MCP endpoint via `.agents/plugins/honeycomb-eu/mcp_config.json`. `usage.total_tokens` on `run.finished` is only populated from 2026-11-22; use panel `12-tokens` (spans) for token history.

## What this is

An autonomous software factory: background agents that triage issues, plan and build features, fix bugs, review and merge PRs, verify deploys, and turn production errors into bug issues. It targets one repository per deployment, configured in `factory.config.json` (currently `nimeshjm/fantasy-football`). The design follows the Horthy/Osmani factory model and the constraints in the author's blog series (deterministic guards, plan before code, small diffs, agent-plus-human review split, lights-off autonomy earned per loop).

Stack, decided by the owner: Strands Agents (Python) on the Gemini API (a free-tier key first, then a billing-linked key under a daily budget); GitHub Actions as orchestration and sandbox; a free-tier Cloudflare Worker as control plane; Honeycomb via OpenTelemetry. Not Claude Code.

## Where things are

| Location | What |
|---|---|
| `/Users/admin/repos/software-factory` | this repo, the factory, public at `nimeshjm/software-factory` |
| `docs/three-amigos.md` | the human/agent boundary: roles, gates, where each rule lives in code |
| `/Users/admin/repos/fantasy-football` | the target, local clone, on `main` |
| `CONTRACTS.md` | the shared shapes every part must honour; change it first |
| `docs/history.md` | the build and graduation log, setup steps and the Plan A design, trimmed from this file on 2026-10-29 |
| `README.md`, `scripts/README.md`, `control-plane/README.md`, `agents/README.md` | runbooks per area |
| `.env` (git-ignored) | local copies of every secret and known value |
| `https://factory-control-plane.nimeshjm.workers.dev/status` | control plane health: quota, in-flight runs, last tick's decisions (no token) |
| `~/.claude/plans/i-want-to-build-moonlit-beacon.md`, `~/.claude/plans/make-the-fantasy-application-keen-puddle.md` | original build and target-agnostic refactor plans |

## Repo layout

- `factory/` Python harness:
  - `run.py` is the entrypoint.
  - `gemini.py` is the Gemini model. It retries 503s and falls back to the next model on a daily-quota 429.
  - `guards/` holds the tool, quota, latency, context and output guards, plus `tool_log.py`, which records every tool call.
  - `tools/` holds the workspace-scoped file, shell, checks and git tools, plus Honeycomb, `fetch.py` and `web_search.py`.
  - `policy/` covers autonomy, merge, slugs, plan gating, review reuse and `findings.py` (the spike checks).
  - `schemas/` holds the proposal models and the `TargetProfile`.
  - `prompts.py` renders `{{target_profile}}`.
- `agents/` system prompts per agent and phase, plus the split review template.
- `scripts/` the only code that mutates GitHub (`apply-proposal.sh`), plus input gathering, deploy polling, Honeycomb queries, label sync (run by CI) and the config-sync check.
- `.github/workflows/` `agent-run.yml` (reusable harness), six `workflow_dispatch` wrappers, `ci.yml`.
- `control-plane/` Cloudflare Worker: webhooks, cron pre-flight, ledger, kill switch, GitHub App auth.
- `smoke/` Playwright HTTP smoke test driven by the profile.
- `examples/fantasy-football/` the onboarding overlay for the current target. `templates/target/` the generic starter for a new target (`ONBOARDING.md` has the steps).

## Core rules (enforced in code, not prose)

1. **Agents propose, pipelines act.** No agent process holds a GitHub, Cloudflare or smoke token. Each agent emits a schema-validated `proposal.json`; `scripts/apply-proposal.sh` applies it with a freshly minted App token.
2. **The target profile can only add.** The profile is `factory.yml` in the target, read from its default branch only. It can only add to the compiled-in baseline deny-list, secret patterns and never-export env list. `factory.yml` and `.github/**` are always lit, and agents cannot edit them.
3. **Default lit.** Only PRs confined to `dark_paths`, or dependency-only Dependabot bumps when `dark_dependency_bumps` is on, merge without a human. Everything else waits for a human `APPROVED` review; the reviewer agent never merges those itself.
4. **Every guard emits a signal.** `result.json` always exists with a `stop_reason`; the control plane marks runs that never report as `lost` and alerts.
5. **Quota is the budget.** Each run has turn and token limits and a model-call cap, and the control plane reserves calls against a daily factory-wide ceiling.

## State of the work

**Running live.** The control plane ticks every 15 minutes. Each tick dispatches:
- triage for unlabelled issues;
- the reviewer, hourly, for the oldest open Dependabot PR;
- the builder for `status:backlog` features and enhancements;
- the bug-fixer for backlog bugs;
- the incident responder once a day at 06:00 UTC.

`POST /admin/pause` stops all of it. The control plane alerts to Discord (`ALERT_WEBHOOK_URL`) on failed, timed-out or lost runs and on tick or dispatch failures. CI runs tests and lint and syncs labels to the target on every push to `main`. It deploys the Worker only when the push changes `control-plane/**` or `ci.yml`.

**Graduation** (each agent dry-run first, then live):

| Agent | State |
|---|---|
| triage | live: issue 35 (children 100 to 103), epic 106 (107 to 110), epic 115 (116, 117) |
| reviewer | live: Dependabot PR 96 (lit, no merge); builder PR 105 (dark, squash-merged) |
| verifier | live: deploy identity plus smoke after PR 105 |
| builder (code) | live: issue 104 went to PR 105, auto-merged dark, verified and closed with no human |
| builder (spikes) | in progress: see below |
| bug-fixer | live: fixed #118 (PR 126), #130 (PR 131), investigated #159 |
| incident responder | live: daily at 06:00 UTC via Honeycomb MCP; filed #159 |
| security-triage | live: daily at 06:00 UTC since 2026-10-31; created issues 118 to 121, all closed |

**Web research and spikes** (details in `CONTRACTS.md`, `## Web research (web_search, fetch_url) and spikes`):
- **Tools:** the builder and the bug-fixer have `web_search` (Tavily free tier) and `fetch_url` in research and implement. fantasy-football's `web.allowed_hosts: ["*"]` allows any public https host.
- **`fetch_url` output:** JSON is read up to 2 MB and starts with an indented key tree of the whole body. Every cut is marked `[clipped: ...]`, and the result fits the context guard's 20,000 chars.
- **Spike delivery:** a builder issue labelled `spike` delivers `findings_md` as a `<!-- factory:findings -->` issue comment, then sets `status:done` and closes the issue, with no PR. Apply posts only if:
  1. at least one fetch got an HTTP response;
  2. `check-findings` matches every "HTTP status" claimed in a section to a fetch of that section's URL.

  It then appends the pipeline's `## Evidence` list of every fetch and search.
- **Spike models** (updated 2026-12-20):
  - research uses `models.spike_research`: `gemini-3.5-flash-lite`, then `gemini-3.1-flash-lite`, then `gemini-helium`, capped at 25 calls. It fetches every source and records per-criterion evidence (URL, status, key paths, samples) in `research_md`.
  - implement uses `models.spike`: `gemini-3.5-flash-lite`, then `gemini-3.1-flash-lite`, then `gemini-helium`, capped at 15 calls and 300k tokens. It writes the findings from that evidence and fetches only gaps.
- **Model fallback:** each `models.<key>` may list `fallback_model_ids`. A 429 whose quota is per day switches the run to the next model at once; per-minute 429s keep the backoff. Each switch shows as `[model] ...` in the log, the `factory.model_switch` span event, and `result.json` `model_ids_used`. Strands yields `messageStart` before reading the stream, and the 429 only surfaces on that read, so the wrapper holds `messageStart` back. Verified in CI on 2026-10-29: 3.8 → 3.6 → 3 Flash.
- **Tool-call evidence:** `result.json` `tool_calls`, a `[tool] ...` line per call in the step log, and `factory.tool_call` span events in Honeycomb.

**Issue 107 (first spike, part of epic 106 "player awards") history.** What failed, and the fix each failure produced:

| Run | Outcome | Fix that followed |
|---|---|---|
| 40904690257 | findings written from memory | at least one fetch required |
| 40908969502 | claimed statuses it never got | `check-findings` |
| 40912644032 | missed `in_dreamteam` | the tool had cut the 1.1 MB body; JSON key tree added |
| 40916924033 | flash-lite ignored fields the tool showed it | a stronger spike model |
| 40951538447 | good dry run (implement on flash, 27 calls, 533k tokens) | none needed |
| 40958393669 (live) | implement re-fetched research's sources, called `retrieve_context` 8 times, wandered off target, stopped at 918k tokens | the `cb52a4f` model swap |
| 41053297498 (dry, 2026-10-30) | good: 3.8-flash research 22 calls, flash-lite implement 9 calls, findings verified by hand | none needed; live run held for Monday |
| 43044016537 (bug-fixer, live, 2026-11-11, issue 118) | planned, fixed and pushed `fix/118-js-stack-trace-exposure-information` (two files, as planned); `gh pr create` got a 504 and the run failed, leaving 118 `status:in-progress` with no PR | `gh_retry` / `create_pr` in `scripts/lib.sh` (retries 5xx, reuses a PR the 5xx may have created); branch kept as `backup/118-attempt1-504` |
| 43051531921 (bug-fixer, live, 2026-11-11, rerun) | **good**: first live bug-fixer run end to end; PR 126 opened, 118 `status:in-review` | none needed |
| 43225593828, 43227971800, 43237920290, 43243138668, 43245862580 (live, 2026-11-12, 13:15 to 15:15) | all died in research on `gemini-3.8-flash` before any tool call: hard timeout, `ReadError`, `Deadline expired`, `high demand`; zero tokens; 107 stayed `status:backlog` and the tick retried every 15 minutes | unresponsive-model fallback in `factory/gemini.py`; per-issue failure backoff in `preflight.ts` |

**Open issues and PRs on fantasy-football (checked 2026-12-20 20:11 UTC; 15 open issues, 2 open PRs):**
- **161** "Add costUnits, unit, thinkingTokens to LlmUsage and µUSD helper", `enhancement status:plan-review priority:2 risk:high size:S plan:approved factory:accepted`: hit 7-day `failure-cap:2026-12-24T16:00Z` after 9 pre-`4ed107c` `apply` push rejections on orphan branch `feat/161-add-costunits-unit-thinkingtokens-to` (`8cf1d50`); blocks `#162`–`#166`.
- **162–166** (children of `#100`, `size:S risk:high status:backlog factory:accepted`): queued behind `#161` in a serial `blocked-by` chain (`#162`→`#161`, `#163`→`#162`, `#164`→`#163`, `#165`→`#164`, `#166`→`#165`).
- **167** "Add provider-neutral schema representation and Gemini/WorkersAI emitters", `enhancement status:plan-review priority:2 risk:high size:S factory:accepted`: plan posted `2026-12-16T19:18Z`, awaiting `plan:approved`.
- **100** (#35 part 1, `epic`, `size:S risk:high factory:accepted`): split into `#161`–`#167` on 2026-12-16; auto-closes once children finish.
- **101** (#35 part 2, `size:S risk:high status:backlog factory:accepted`): blocked by `#100`.
- **102** (#35 part 3, `epic`, `size:L risk:high factory:accepted`): stalled as an empty `epic` by `triage-202612161745-issue-102` (no child issues created); blocks `#103`.
- **103** (#35 part 4, `size:S risk:high status:backlog factory:accepted`): blocked by `#102`.
- **109** (#106 part 3, `size:S risk:high status:in-review plan:approved factory:accepted`): PR **#168** (`feat/109-implement-player-awards-client-and-name`, `autonomy:lit needs-human revise:attempted`, green CI/CodeQL, mergeable, post-revise review returned `needs_human`).
- **110** (#106 part 4, `size:M risk:high needs-human factory:accepted`, no `status:*`): held by triage (`Larger than size:S without a split`); rescope/split or close.
- **35, 106** (`epic`): tracking issues; auto-close once all child stories close (`#35` also carries `status:plan-review needs-human`).
- **Dependabot PR #169** (`dependabot/npm_and_yarn/vitest-9241591b0d`, `OPEN`, `dependencies javascript needs-human`): `vitest` group bump replacing `#140`/`#155`/`#157`/`#158`; failing `build-and-test`.
- Closed 2026-12-16: **159** (transient Cloudflare D1 internal errors; 2/336 ticks, 0 errors since Dec 13).

**Verification of the Plan B working tree (2026-10-30, uncommitted at the time of writing):**

| Check | Result |
|---|---|
| `uv run pytest -q` | 193 passed |
| `cd control-plane && npm test && npx tsc --noEmit && npx wrangler deploy --dry-run` | 30 passed, clean, succeeds |
| `actionlint`, `shellcheck -x scripts/*.sh`, `scripts/check-config-sync.sh` | clean |
| `gather-inputs.sh security` and `apply_security` with a stub `gh` | shapes, skip rules, `needs-human`, priority override, `open_pr` match and `resolved` path behave as the contract says |
| CI on `main` (`5571786`) | green on all jobs |

**Setup is complete:**
- **GitHub App** `software-factory-agent-bot` (id 5514689), installed on both repos.
- **Repo secrets:** `GEMINI_API_KEY` (dedicated Google Cloud project `gen-lang-client-0040576374`), `FACTORY_APP_ID`, `FACTORY_APP_PRIVATE_KEY`, `HONEYCOMB_API_KEY`, `HONEYCOMB_QUERY_KEY` (read-only Management API key `<KEY_ID>:<KEY_SECRET>` for Honeycomb MCP; update before enabling), `SMOKE_AUTH_TOKEN`, `FACTORY_TOKEN`, `TAVILY_API_KEY`, `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`.
- **Repo variables:** `FACTORY_URL`, `TARGET_BASE_URL`.
- **Worker:** secret `ALERT_WEBHOOK_URL` points at Discord; the target webhook (id 704460903) is registered for `issues, pull_request, check_suite, workflow_run, code_scanning_alert, dependabot_alert`. `pull_request_review` was added on 2026-11-12 for the approval trigger.
- **Target:** has the label set, squash-only merges and a `main` ruleset.
- **To rotate the Cloudflare token:** put it in `.env`, then run `sed -n 's/^CLOUDFLARE_API_TOKEN=//p' .env | tr -d '\r\n"' | gh secret set CLOUDFLARE_API_TOKEN`.

## Known gaps and judgement calls

**Gemini free tier and budget**
- **Free-tier limits & deprecations** (re-checked 2026-12-20): `gemini-helium` (active and free-tier eligible; dynamic per-project RPD in AI Studio; cached input `$0.075`/1M); `gemini-4-argon` deprecated 2026-12-15 (auto-routes to `gemini-4-carbon`); `gemini-3.8-flash` and `gemini-3.5-flash-lite` active (no shutdown announced); `gemini-3.1-flash-lite` scheduled shutdown 2027-05-07 (migrate to `gemini-3.5-flash-lite`). Earlier AI Studio checks (2026-10-29, 11-24) recorded flash-lite at 15/min and ~500/day, and 3.8 Flash at 20/day; the 400/day in `factory.config.json` is the factory's own ceiling.
- **Paid key:** billing-linked project, prepay credits, GBP 6 monthly spend cap in Google, $0.50 a day and $0.30 a run in the control plane; cached input at 10% of the input price. See Do next for what is unproven.
- **Calls the cap doesn't see:** strands' summarisation calls; overload and throttle waits count as `throttles`, not calls.
- **Other free providers**, if Gemini's free tier dries up (third-party figures, 2026-10-29): Mistral's free tier (about 1B tokens a month, prompts may train models, native Strands provider) and NVIDIA NIM (`gpt-oss-120b`). Groq and OpenRouter free are too small. Any switch needs a model adapter beside `factory/gemini.py`.

**Spikes and web research**
- **Checks are textual.** `check-findings` ties claimed statuses to fetches; nothing ties a named field to fetched content. Read a spike's findings before acting on them.
- **Search budget:** 10 searches and 20 fetches per phase. Tavily's free tier allows about 1,000 searches a month.
- **Big JSON:** bodies over 2 MB get no key tree. Very wide JSON drops samples and can still fill the 20,000 chars.
- **Prompt injection:** with `["*"]`, an injected page could get data into a URL or search query; only the prompts forbid it. The agent holds no GitHub token and the repo is public. DNS rebinding between the address check and the connect is not prevented.
- **Stuck runs:** until 2026-11-12 any failed builder or bug-fixer implement run left its issue `status:in-progress` for a human to reset. The salvage post-step (`scripts/salvage-run.sh`) now resets it, pushes the work to `backup/<N>-attempt<k>-<stop_reason>` and comments `<!-- factory:failure -->`; a run that dies before apply never set the label in the first place. Runs cancelled or lost mid-apply can still leave it; the dashboard's `stuck-in-progress` row covers that.

**Merge and review**
- **The reviewer does not notice deleted tests.** PR 126 (bug-fixer rerun on 118) removed the existing "rate limits back-to-back probes" test and added none for the new error path, yet `coverage` and `plan_drift` passed and the verdict was approve. The first attempt (`backup/118-attempt1-504`) had the right test file. Check test diffs by hand on `lit` PRs; a deterministic check (fail `coverage` when a `test/**` diff removes more `it(` blocks than it adds) would catch it.
- **Dependabot:** at most one merge per reviewer run, cron-triggered only. `wrangler` and `@cloudflare/*` bumps are always lit (`lit_dependencies`). The merge-policy trigger is inferred from the PR author.
- **Review debounce:** reviews are debounced per PR for 5 minutes, so a push during an in-flight review may leave that review covering the older commit. A human approval (`pull_request_review` `submitted`, since 2026-11-12) skips that window and only waits for an in-flight review of the same PR.
- **Approved lit PRs used to sit:** until 2026-11-12 nothing re-ran the reviewer after a human approval, so PR 126 stayed open with two approvals, green checks and a resolved thread while `bugs_first` kept the builder off 107 and 125. The control plane now maps approvals to a reviewer run; the hook still needs the event added (Do next).

**Platform**
- **Honeycomb reads:** `scripts/honeycomb-query.sh` and `factory/tools/honeycomb.py` are ported to Honeycomb's Streamable HTTP MCP server (`factory.config.json#honeycomb.mcp_url`, all plans) with `verifier` querying both `liveness` and post-deploy `errors`, `<untrusted source="honeycomb_query">` wrapping, `HONEYCOMB_CAP = 8`, and `hc[a-z](?:ik|lk|mk)_` secret guarding. Proven live against `mcp.eu1.honeycomb.io/mcp` (`fantasy-football` / `fantasy-football-agent`): 14 `incident-responder` and 9 `verifier` runs succeeded in the 2026-12-02–16 window and `incident-responder` filed `#159`.
- **Config mirroring:** the control plane mirrors agent limits in `wrangler.jsonc` and `src/config.ts`, and `scripts/check-config-sync.sh` catches drift. Its tick must stay under the free plan's 50 subrequests.
- **Example profile secret rule:** it treats `FANTASY_(EMAIL|PASSWORD|SESSION_COOKIE)=value` as a leak; bare variable names are allowed.
- **Multi-target** is out of scope; the config shape allows it later.

## Planned work

Plan A (spikes and web research) shipped on 2026-10-29. Plan B (security findings become issues) was built on 2026-10-30 and has run live daily since 2026-10-31. `CONTRACTS.md` is the reference for both; the Plan B spec is its `## Security triage` section.

### Plan B as built

- **Agent** `security-triage` (`factory.config.json`): model `cheap`, phase `triage`, tools `read_file`, `list_files`, `search_files`, 15 model calls, triage limits. Prompt `agents/security-triage/PROMPT.md`. Proposal `SecurityProposal` (`factory/schemas/models.py`).
- **Gather** `scripts/gather-inputs.sh security` writes `inputs/security.json`: per-feed availability, default-branch code-scanning alerts, Dependabot alerts grouped per package (with `relationship` and a matched open Dependabot PR), secret-scanning counts by type (the secret value is never read), and tracked issues with their current signature or null when the alert is gone.
- **Harness** stops before any model call with `stop_reason: no_inputs` when no feed is readable (`factory/run.py`); the inputs reach the model inside `<untrusted source="security.json">`.
- **Apply** `apply_security` (`scripts/apply-proposal.sh`): marker `<!-- factory:security:<hash> -->`, at most 5 new issues per run, labels `bug security status:backlog priority:N factory:accepted`, priority recomputed from the inputs, `needs-human` for secret scanning, transitive dependencies and `lit_dependencies`, skips for tracked signatures and groups with an open Dependabot PR; `resolved` entries get a comment, `status:done` and a close, only when all three feeds were readable.
- **Control plane:** dispatched on the 06:00 UTC tick (subject `<date>`, beside the incident responder) and on `code_scanning_alert` (`created`, `appeared_in_branch`) and `dependabot_alert` (`created`), debounced to one webhook run per hour.
- **Deviations from the original plan:** Dependabot findings are one per package, not one per advisory (eleven `undici` issues would have hit the cap); `needs-human` for transitive dependencies uses the API's `relationship` field; the signature for `resolved` entries carries the marker hash; the prompt file follows the single-phase `PROMPT.md` convention; the daily window is 06:00, not 06:30, because the tick check is hour-granular.
- **Known gaps:** grouped Dependabot PRs (`dependabot/npm_and_yarn/vitest-<digest>`) are not matched to their alerts, so a package covered by a grouped PR still gets an issue; the bash gather and apply paths have no automated tests (validated with a stub `gh`); `secret_scanning_alert` webhooks are not subscribed.

### Open Factory Spec gap roadmap (2026-12-26, `#24`–`#28`)

Derived from `docs/open-factory-spec-gap.md` (§4). Update `CONTRACTS.md` first before implementing each issue; keep all core invariants intact (zero-token propose/act, free-tier-first budget caps, target-agnostic core scanned by `tests/test_no_target_leaks.py`, `scripts/check-config-sync.sh` parity, Worker ≤50 subrequests/tick).

1. **Phase 1 — Evaluation loop foundation** (implemented locally 2026-12-27, uncommitted; awaiting commit/push and live board apply):
   - **#24 — Benchmarks:** SHA-pinned task replay harness (`factory/benchmarks/` CLI, `benchmarks/synthetic/` CI suite, `docs/BENCHMARKS.md`, default `budget_cap_usd: 0.0`).
   - **#25 — Scorers:** Post-run LLM-as-a-judge rubrics, secret-scrubbed `out/transcript.json` and `out/diff.patch` export, deterministic pre-checks (`no_net_test_deletion`, `plan_file_drift`), `factory.score` OTel event + Honeycomb panel, advisory `enabled: false` default. Exposes a reusable Python entrypoint (`factory.scorers.runner.grade_run`) invoked directly by `#24`.
2. **Phase 2 — Independent, parallelizable** (touch largely disjoint surfaces once each issue's `CONTRACTS.md` update lands):
   - **#26 — Security (Network egress sandboxing):** Fix `fetch_url` DNS-rebinding TOCTOU via pinned-IP dialing across redirects; add additive `NetworkPolicy`; isolate `shell_in_workspace`, `run_checks`, and `git_commit` in a loopback-only Linux netns (optional host-side allowlist CONNECT proxy), fail-closed when `FACTORY_REQUIRE_NET_SANDBOX=1`.
   - **#27 — Runtime skills:** On-demand `SKILL.md` discovery/loading (`skills/`, `agents/<agent>/skills/`, opt-in default-branch `target:<slug>` without basename flattening in `gather-inputs.sh`), conditional `load_skill` tool, starter playbooks without regressing `tests/test_prompt_budgets.py`.
   - **#28 — Generic inbound webhooks:** Declarative `webhooks/*.yaml` synced to `control-plane/src/webhook-registry.generated.ts` (drift-checked by `check-config-sync.sh`), `POST /webhooks/:source` with fail-closed auth/dedupe/per-alert locks/D1 payload storage (`0004_webhook_payloads.sql`, 7d prune), `GET /runs/:id/webhook-payload` (`FACTORY_TOKEN`), `<untrusted>` wrapping, and `short_circuit.py` bypass for event-driven `incident-responder`.

- **Out of scope (intentional architectural differences):** Deterministic control plane over an LLM Foreman, zero-token propose/act split over worker-held credentials, and multi-repo / multi-forge / shared component imports / macOS-Windows runners.

## Developer tooling for working on the factory

For developing this repo (not the factory's runtime agents, which stay Strands + Gemini), the `factory-orchestrate` skill (`.claude/skills/`) drives a change from the main Opus session. It delegates read-only research to the `factory-researcher` subagent (Fable) and scoped work packages to `factory-implementer` (Sonnet) (`.claude/agents/`). Review the implementer's diff yourself: its tests have missed real-API behaviour (the `messageStart` ordering), and one report came back empty. Deploys, workflow dispatches, secrets and target merges stay with the owner.

The `factory-audit` skill (`.claude/skills/factory-audit/`) is the read-only daily check: `collect.sh --hours 24` gathers the window's runs, their `result.json` artifacts, `/status`, and the target's issue and PR movement into one report, and the skill verifies each item of `## Do next` against that evidence and lists the stalls the tick cannot see (an approved `lit` PR nobody merges, an in-progress issue with no run, a lost in-flight run). Added 2026-11-12.

**Antigravity + Gemini:** `GEMINI.md` defines workspace rules, the developer model lineup (main session on **Neon** / **Carbon** / **Orchestrator**, read-only `research` and scoped `factory-implementer` subagents on `flash` (**Helium**), with `pro` escalation for complex work; **Argon** deprecated), and verification commands; `.agents/skills/factory-orchestrate/` coordinates changes across those tiers; `.agents/skills/factory-audit/` provides the read-only daily audit workflow; `.agents/skills/honeycomb-investigate/` provides the read-only EU Honeycomb investigation runbook; `.agents/skills/plan-issue/` reads GitHub issues and drafts implementation plans; `.agents/skills/verify-all/` runs the full local CI matrix and `.agents/` checks; `.agents/hooks.json` enforces owner-only and secret-safety guardrails at tool time; and `.agents/plugins/honeycomb-eu/` connects to the EU Honeycomb MCP server.

## How to work on it

```sh
uv sync && uv run pytest -q                       # harness
uv run python -m factory.run --agent triage --phase triage --inputs inputs/ --out out/ --fake-model
cd control-plane && npm ci && npm test            # control plane
actionlint && shellcheck -x scripts/*.sh && scripts/check-config-sync.sh
```

Change `CONTRACTS.md` before changing any interface; the four areas (harness, prompts, scripts and workflows, control plane) were built against it in parallel and only agree because of it.
