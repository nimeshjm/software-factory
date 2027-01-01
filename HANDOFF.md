# Handoff: software factory

Updated 2027-01-01. Live operational state and open decisions only.
- Interface specs: [`CONTRACTS.md`](CONTRACTS.md)
- Architecture & overview: [`README.md`](README.md), [`docs/three-amigos.md`](docs/three-amigos.md), [`docs/SETUP.md`](docs/SETUP.md)
- Dev workflow & model tiers: [`GEMINI.md`](GEMINI.md)
- History: `git log` and [`docs/history.md`](docs/history.md) (early build log)

## Do next

Target items `1–8` were last audited **2027-01-01 19:18 UTC** (via `factory-audit`). **`builder` is currently paused on backpressure (`3/3` open factory PRs: `#168`, `#176`, `#180`).**

1. **Unblock target `#102` (blocks `#103`):** The `#102` empty-epic triage bug is **fixed and shipped (`45be089`)**. Unblock the live issue with:
   `gh issue edit 102 -R nimeshjm/fantasy-football --remove-label epic --add-label status:backlog`
2. **Resolve target `#161` / Draft PR `#176` (blocks `#162`–`#166`, `#100`, `#101`; holds 1/3 backpressure slot):** Failure cap expired `2026-12-24`; `builder` (`51859476410`) moved `#161` to `status:in-review` and opened Draft PR `#176` (`feat/161-add-costunits-unit-thinkingtokens-to`, `autonomy:lit`, `needs-human`, `revise:attempted`) with a syntax error in `test/provider.test.ts` (typecheck exit 2). Revise (`51861127978`) hit `limit_turns` and saved backup to `backup/161-revise-attempt1-limit_turns`. Either fix `test/provider.test.ts` on the PR branch (or from backup), push, mark ready, and merge — or close `#176` and reset `#161` to `status:plan-review` (`plan:approved`).
3. **Re-trigger post-revise review on PR `#180` (`#167`; holds 1/3 backpressure slot):** `#167` was approved (`2026-12-31T21:35Z`), built (`53043326578`) → PR `#180`, reviewed `request_changes` (`53043737814`), and revised (`53045118454`, commit `7aef97c`, green CI/CodeQL, `autonomy:lit`, `revise:attempted`, 6 unresolved threads), but all 3 post-revise `check_suite` webhooks (`22:03Z`) were dropped by the 5m reviewer debounce. Re-trigger review (or review/merge manually):
   `gh workflow run reviewer.yml -R nimeshjm/software-factory -f pr=180 -f phase=review -f dry_run=false`
4. **Review and merge target PR `#168` (`#109`, `status:in-review`, `autonomy:lit`, `needs-human`, `revise:attempted`):** Green CI/CodeQL, post-revise review passed (`needs_human`). Fastest way to relieve backpressure:
   `gh pr merge 168 -R nimeshjm/fantasy-football --squash`
5. **Resolve target `#181` (`ws` DoS Dependabot alerts 34 & 35, `bug`, `status:backlog`, `priority:1`, `risk:low`, `size:S`, `needs-human`, `security`):** Opened by `security-triage` (`53053560756`); skipped by `bug-fixer` (`no_eligible_bug (#181:needs-human)`). Note body states `Alert(s) 34, 35 on main are closed`; verify in the Security tab and fix or close:
   `gh issue close 181 -R nimeshjm/fantasy-football`
6. **Resolve target `#110` (`#106` part 4, `size:M`, `needs-human`, no `status:*`):** Rescope/split, remove `needs-human`, and add `status:backlog`, or close:
   `gh issue close 110 -R nimeshjm/fantasy-football`
7. **Resolve target `#177` (new incident `403|fetch`, `status:plan-review`, `priority:3`, `risk:low`, `size:S`, `needs-human`):** Single occurrence `2026-12-27T14:01:16Z`; `bug-fixer` plan (`52248408402`) returned `0` files (`needs-human`: existing 403 paths already handled; likely transient external WAF/expired cookie). Inspect trace or close:
   `gh issue close 177 -R nimeshjm/fantasy-football`
8. **Resolve Dependabot PRs `#178` and `#169` (`#179` merged & verified `2026-12-31`):**
   - PR `#179` (`wrangler` `4.177.0`) was merged (`53053350637`) and verified (`53053569629`, `no_work` 0 calls) on `2026-12-31`.
   - PR `#178` (`@cloudflare/workers-types` `5.20261223.1`, `autonomy:lit`, `needs-human`, `merge:blocked`): approved `23:10Z`, hit transient merge conflicts racing `#179` (`53053440370`), then Dependabot rebased (`a82d4b9`, now `MERGEABLE`/`CLEAN` & green CI), but `check_suite` was dropped by the 5m debounce. Squash-merge directly (or dispatch `reviewer.yml` on `178`):
     `gh pr merge 178 -R nimeshjm/fantasy-football --squash`
   - Failing PR `#169` (`vitest` group, `needs-human`): `53053772046` failed `npm ci` (`ERESOLVE` `@cloudflare/vitest-pool-workers@0.23.0` vs `vitest@4.1.12`); fix/rebase or `gh pr close 169 -R nimeshjm/fantasy-football`.
9. **Fix reviewer debounce drop on new commits:** **Fixed locally (uncommitted; commit/push to deploy D1 migration `0005_run_head_sha.sql` + Worker).** `runs.head_sha` is recorded at dispatch; `isDebounced` (`control-plane/src/webhooks.ts`) excludes `dispatch_failed` and allows new commits whose `head_sha` differs from prior finished runs, and `pendingReviews` (`control-plane/src/preflight.ts`) recovers unreviewed changed-head (incl. `merge:blocked`), post-`revise`, and post-implement PRs ahead of `overloadedReviews` and the Dependabot sweep.
10. **Close factory issues `#19`–`#23` (`ba1f28b`, pushed & CI green):** All three `#21` `no_work` short-circuits are now verified live (`verifier` `53053569629`, `incident-responder` `53097778406`, `security-triage` `53097781056`); remaining owner action is closing `#19`–`#23` (and optionally re-running `scripts/honeycomb-board.sh`).
11. **Optional live-API follow-ups (2026-12-20 Honeycomb token audit):** (a) test whether Gemini thinking models accept compacted `edit_file` `toolUse.input` args alongside `reasoningSignature` (`thought_signature`) before adding `toolUse` arg compaction; (b) decide whether `PromptStats` should report post-`BatchTrimStrategy` sizes rather than pre-compaction sizes.
12. **Factory refactoring & dev-tooling backlog (`#6`–`#9`, `#15`–`#18`):** `#6` Python harness/prompts, `#7` control plane, `#8` scripts/workflows, `#9` test suites, `#15`–`#18` dev tooling (not started).
13. **Open Factory Spec gap issues (`#24`–`#28`, all closed; see `## Roadmap` and [`docs/open-factory-spec-gap.md`](docs/open-factory-spec-gap.md)):**
    - **Phase 1 (`#24`–`#25`):** shipped (`131d404`, `0938ea3`, `01938a9`), live Honeycomb board applied, `scorers.enabled: true` live (`2647953`).
    - **Phase 2 (`#26`–`#28`):** shipped & deployed (`2647953`, `31d43a9`; CI `52596212884` & CodeQL `52596211607` green; `netns` and live scorers verified on `2026-12-30/31` runs). Optional future step: set `HONEYCOMB_WEBHOOK_SECRET` and flip `webhooks/honeycomb-trigger.yaml#enabled` to `true` (then re-run `scripts/sync-webhooks.py`) to turn on event-driven Honeycomb trigger webhooks.
14. **Honeycomb board polish (optional):** Re-run `HONEYCOMB_CONFIG_KEY=... scripts/honeycomb-board.sh` (plus `--triggers` with a `Manage Triggers` key and `HONEYCOMB_RECIPIENT_ID` if desired); compare `paid_cost_usd` with AI Studio Spend once any paid overflow occurs.

### Current baseline

- **Full suite (`2026-12-31`, shipped in `45be089`; CI `53053182185` & CodeQL `53053181690` green):** `.venv/bin/pytest -q` **852 passed, 1 skipped** (831 passed sandboxed + 21 passed / 1 skipped `tests/test_net_sandbox.py` outside macOS sandbox; fresh-context `factory-reviewer` pass 2 returned `approve`); `control-plane` **164 passed** (6 files), `tsc --noEmit` & `wrangler deploy --dry-run` (`175.71 KiB / gzip 46.32 KiB`) clean; `factory.scorers validate`, `factory.skills validate`, `factory.webhooks validate` + `sync --check`, `factory.benchmarks validate` + `--fake-model` replay, `scripts/honeycomb-board.sh --dry-run`, `actionlint`, `check-config-sync.sh`, profiles (`3,082` & `20,495 <= 60,000`), prompt lint, and `.agents/` checks (`GEMINI.md: 7,050 bytes`) green. Pre-existing `shellcheck` warnings remain only in `scripts/ledger-post.sh:98`, `scripts/salvage-run.sh:86`, and `.agents/skills/factory-audit/scripts/collect.sh:144`.
- **Local uncommitted (`2027-01-01`, Issue #30 + `CONTRACTS.md` trim; fresh-context `factory-reviewer` pass 6 returned `approve`):** Added [`scripts/canary-rollout.sh`](scripts/canary-rollout.sh) (Cloudflare Workers Gradual Deployments `10% → 50% → 100%` gated by `smoke/http.spec.ts` + `scripts/honeycomb-query.sh` SLO error budget with automatic rollback and exit codes `0/2/3/4/5`), wired `.github/workflows/ci.yml` (`deploy-control-plane`), tightened `.agents/hooks/guard-owner-actions.sh` with a fail-closed allowlist for `wrangler`/`canary-rollout.sh`/`honeycomb-board.sh`, added `tests/test_canary_rollout.py` + expanded `tests/test_agent_hooks.py`, updated `scripts/README.md`, and trimmed `CONTRACTS.md` from `62,188 B` to `37,497 B` (adding `## Deploy & verify` while keeping all 26 `## ` headings and exact `## Index` line numbers). Verified: full `.venv/bin/pytest -q` **994 passed, 1 skipped** (prior to final guard-hook edits; only 2 expected macOS sandbox localhost socket errors in `tests/test_net_sandbox.py`), targeted `test_canary_rollout.py` + `test_agent_hooks.py` **166 passed**, `control-plane` **182 passed** (7 files) + `tsc --noEmit` + `wrangler deploy --dry-run` (`182.05 KiB / gzip 47.50 KiB`), `scripts/canary-rollout.sh --dry-run`, `scorers`/`skills`/`webhooks`/`honeycomb-board.sh --dry-run`/synthetic benchmarks/profiles/prompt-lint/`.agents/` checks, `actionlint`, `shellcheck -x` (0 warnings in touched files), and `scripts/check-config-sync.sh` all green.
- **Live Dec 31–Jan 1 proof (post-`45be089`):** Control plane healthy (`paused: false`, `0/400` calls today, `$0.00` paid spend, `0` in-flight). PR `#179` auto-merged (`53053350637`) and verified via `verifier` `no_work` short-circuit (`53053569629`, 0 calls); `incident-responder` (`53097778406`) and `security-triage` (`53097781056`) also ran `no_work` 0-call short-circuits. `builder` implemented (`53043326578`) and revised (`53045118454`) `#167` → PR `#180`; `reviewer` (`53043737814`) fell back `gemini-3.8-flash` → `gemini-helium` on the free tier after 503/RPD.
- **Live Dec 30–31 proof (post-`2647953`/`31d43a9`):** All 5 runs created and ran inside the `#26` Linux `netns` sandbox cleanly; `#25` live scorers graded `run-efficiency=efficient(1.0)` on `52865464119` (`skip:not_sampled` on `52868846855`); `no_work` 0-call short-circuits verified live on `52912559337` (`incident-responder`) and `52912562100` (`security-triage`); `52865442970` (`reviewer` PR `#178`) hit `model_overloaded` on free tier (stayed off paid key) and self-healed 24m later in `52868846855`.
- **Earlier live Honeycomb proof (`2026-12-02`–`16`, EU `factory` & `software-factory` datasets):** 267 live runs, `$0.00` paid spend; `overload_wait` (90), `throttled_wait` (18), `server_error` (21), `stall` (10), and `model_overloaded` (1) all stayed on the free key.
- **Prompt & tool proof:** `builder/implement` turn-1 avg `8,370` total / `2,990` `task_tokens` (down from `14.8k`); `edit_guard` nudges (10), `read_context` calls (26), and Honeycomb MCP `honeycomb_query` calls (7 across 14 `incident-responder` and 9 `verifier` runs) verified live.
- **Recent shipped milestones:** `45be089` (empty-epic triage guard, `edit_error_stall`, `finalize_only` / `first_stop`), `31d43a9` / `2647953` (Phase 2 `#26`–`#28`), `f85e25a` (doc cleanup, removed legacy `.claude/`), `ba1f28b` (`#19`–`#23`), `4ed107c` (`BatchTrimStrategy`, 7d/5-failure hard cap, `--force-with-lease`), `gemini-helium` migration (`2026-12-20`), Phase 1 `#24`/`#25` (`131d404`, `0938ea3`, `01938a9`).

### Open issues and PRs on fantasy-football

Last checked **2027-01-01 19:18 UTC** (17 open issues, 5 open PRs; `#179` merged & verified `2026-12-31`; `#172` & `#175` auto-merged & verified `2026-12-23`; `#173` & `#174` superseded `2026-12-30`).

| Item | State / labels | Status / blocker |
|---|---|---|
| `#161` / PR `#176` | `status:in-review plan:approved risk:high size:S`; Draft PR `autonomy:lit needs-human revise:attempted` | `build-and-test` failing (typecheck exit 2 in `test/provider.test.ts`); revise (`51861127978`) hit `limit_turns` (backup `backup/161-revise-attempt1-limit_turns`); blocks `#162`–`#166`; holds 1/3 backpressure slot |
| `#162`–`#166` | `size:S risk:high status:backlog factory:accepted` (children of `#100`) | Serial `blocked-by` chain behind `#161` (`#162`→`#161` … `#166`→`#165`) |
| `#167` / PR `#180` | `status:in-review plan:approved risk:high size:S`; PR `autonomy:lit revise:attempted` | Green CI/CodeQL, 6 unresolved threads; post-revise review (`7aef97c`) debounced; holds 1/3 backpressure slot |
| `#100` | `epic size:S risk:high factory:accepted` (`#35` part 1) | Split into `#161`–`#167`; auto-closes when children close |
| `#101` | `size:S risk:high status:backlog factory:accepted` (`#35` part 2) | Blocked by `#100` |
| `#102` | `epic size:L risk:high factory:accepted` (`#35` part 3) | Stalled as empty `epic` by `triage-202612161745-issue-102`; blocks `#103` (factory fix shipped in `45be089`; live issue awaits relabel) |
| `#103` | `size:S risk:high status:backlog factory:accepted` (`#35` part 4) | Blocked by `#102` |
| `#109` / PR `#168` | `status:in-review plan:approved`, PR `autonomy:lit needs-human revise:attempted` | Green CI/CodeQL, post-revise review passed (`needs_human`); awaiting human merge; holds 1/3 backpressure slot |
| `#181` | `bug status:backlog priority:1 risk:low size:S needs-human factory:accepted security` | `ws` DoS Dependabot alerts 34/35 opened by `53053560756`; skipped by `bug-fixer` (`no_eligible_bug (#181:needs-human)`) |
| `#110` | `size:M risk:high needs-human factory:accepted` (no `status:*`, `#106` part 4) | Held by triage (`Larger than size:S without a split`); rescope/split or close |
| `#177` | `bug status:plan-review priority:3 risk:low size:S needs-human factory:accepted` | Incident `403\|fetch` (`2026-12-27T14:01:16Z`); `0`-file plan (`52248408402`); inspect or close |
| `#35`, `#106` | `epic` (`#35` also `status:plan-review needs-human`) | Tracking epics; auto-close once all child stories close |
| PR `#178` | Dependabot `@cloudflare/workers-types` `5.20261223.1` (`autonomy:lit needs-human merge:blocked`) | Approved `23:10Z`; Dependabot rebased `a82d4b9` (now `MERGEABLE`/`CLEAN` & green CI); re-review debounced |
| PR `#169` | Dependabot `vitest` group (`dependencies javascript needs-human`) | Failing `build-and-test`; `53053772046` failed `npm ci` (`ERESOLVE` `@cloudflare/vitest-pool-workers@0.23.0` vs `vitest@4.1.12`); fix/rebase or close |

## Known gaps and judgement calls

- **Gemini & budget:**
  - `gemini-3.1-flash-lite` has a scheduled shutdown on **2027-05-07** (migrate to `gemini-3.5-flash-lite`); `gemini-4-argon` was deprecated `2026-12-15`.
  - `model_overloaded` counts toward the 24h failure cap (excluded only from the 7d hard cap).
  - Strands summarisation calls are invisible to the call cap; overload/throttle waits count as `throttles`, not calls.
  - Unverified: mid-phase Gemini 3↔4 model switches (`thought_signature`) on design/review, and `gemini-3.8-flash`'s real free RPD (spike notes saw ~20/day; `factory.config.json` caps factory total at 400/day).
  - Free-tier fallback options if Gemini shrinks: Mistral (~1B tokens/mo, may train on prompts, native Strands provider) and NVIDIA NIM (`gpt-oss-120b`); either needs a model adapter beside `factory/gemini.py`.
- **Spikes & web research:**
  - `check-findings` is textual (verifies claimed HTTP statuses against fetches, not named fields against fetched content).
  - JSON bodies >2 MB get no key tree; wide JSON drops samples and can still hit the 20,000-char limit.
  - Tavily free tier allows ~1,000 searches/month (10 searches / 20 fetches per phase).
  - With `web.allowed_hosts: ["*"]`, prompt injection could leak text into a URL/query (forbidden only by prompts; agent holds no GitHub token and repo is public). `fetch_url` DNS-rebinding TOCTOU is fixed in `#26` (`_PinnedIPBackend` / `_PinnedHTTPTransport`).
- **Review, merge & security:**
  - Live `reviewer` agent does not yet block net test deletions unless `#25`'s `no_net_test_deletion` scorer is enabled/gated.
  - Reviews debounce pushes for 5m (human `pull_request_review` approvals bypass the debounce and wait only on an in-flight review of the same PR). **Fixed locally (`2027-01-01`, uncommitted):** `DEBOUNCE_MS` (`control-plane/src/webhooks.ts`) now compares `head_sha` (excluding `dispatch_failed`, checking in-flight `pr_number`, appending an 8-hex webhook `run_id` nonce), and `pendingReviews` (`control-plane/src/preflight.ts`) recovers unreviewed changed-head, post-`revise`, and post-implement PRs with bounded `dispatch_failed` backoff/cap. Pre-`0005` rows with `head_sha IS NULL` fall back to time-based debounce and will not trigger Rule A (so existing `#178` still needs a manual merge or re-review if not yet cleared).
  - `security-triage` does not match grouped Dependabot PRs (`dependabot/npm_and_yarn/vitest-<digest>`) to their alerts; `gather`/`apply` bash paths lack automated unit tests; `secret_scanning_alert` webhooks are not subscribed.
  - Runs cancelled or lost mid-apply can still leave `status:in-progress` (surfaced on `/dashboard`).
- **Platform:** Single-target only (multi-target out of scope); Worker tick must stay `<= 50` subrequests; example profile secret rule blocks `FANTASY_(EMAIL|PASSWORD|SESSION_COOKIE)=value` (bare names allowed).

## Roadmap (Open Factory Spec #24–#28)

Derived from [`docs/open-factory-spec-gap.md`](docs/open-factory-spec-gap.md) §4. Update `CONTRACTS.md` first before changing interfaces.

- **Phase 1 — Done (`131d404`, `0938ea3`, `01938a9`; closed `#24`–`#25`, board applied, `scorers.enabled: true`):** `#24` Benchmarks (`factory/benchmarks/`, `benchmarks/synthetic/`, [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md)) and `#25` Scorers (`factory/scorers/`, `scorers/`, `factory.score` OTel event, advisory `enabled: true`).
- **Phase 2 — Done (`2647953`, `31d43a9`; closed `#26`–`#28`, CI `52596212884` & CodeQL `52596211607` green):**
  - `#26` **Network egress sandboxing:** pinned-IP dialing in `fetch_url` (`_PinnedIPBackend` / `_PinnedHTTPTransport`), additive `NetworkPolicy`, loopback-only Linux netns (`factory/tools/net_sandbox.py`, `FACTORY_NETNS` + optional `AllowlistConnectProxy`), fail-closed with `FACTORY_REQUIRE_NET_SANDBOX=1`, CI `ubuntu-24.04` `net-sandbox` job.
  - `#27` **Runtime `SKILL.md` support:** on-demand discovery/loading (`factory/skills.py`, `factory/tools/skills.py`, `skills/`, `agents/<agent>/skills/`, isolated default-branch `target:<slug>`), conditional `load_skill` tool + `ReadDedupeGuard` dedupe, 3 starter playbooks (`spike-research`, `issue-splitting`, `revise-checklist`), all 14 `tests/test_prompt_budgets.py` pairs pass without raising ceilings.
  - `#28` **Generic inbound webhooks:** declarative `webhooks/*.yaml` (starter `webhooks/honeycomb-trigger.yaml`, `enabled: false`) synced via stdlib+`yq` `scripts/sync-webhooks.py` / `factory/webhooks.py` to `control-plane/src/webhook-registry.generated.ts`, `POST /webhooks/:source`, `GET /runs/:id/webhook-payload`, D1 `0004_webhook_payloads.sql` (7d prune), reserved `Env` denylist parity test, fail-closed `gather-inputs.sh webhook` (`TRIGGER=webhook:*` or `RUN_ID=incident-responder-*-webhook-*`), `short_circuit.py` bypass.
- **Out of scope:** LLM Foreman, worker-held credentials, multi-repo/multi-forge, shared component imports, macOS/Windows runners.

## Operations quick reference

- **Status / Dashboard:** `https://factory-control-plane.nimeshjm.workers.dev/status` · `/dashboard`
- **GitHub App:** `software-factory-agent-bot` (`id 5514689`), installed on `software-factory` and `fantasy-football`
- **GCP project (Gemini):** `gen-lang-client-0040576374`
- **Target webhook:** `id 704460903` (events: `issues, pull_request, pull_request_review, check_suite, workflow_run, code_scanning_alert, dependabot_alert`)
- **Rotate Cloudflare token:** put in `.env`, then run `sed -n 's/^CLOUDFLARE_API_TOKEN=//p' .env | tr -d '\r\n"' | gh secret set CLOUDFLARE_API_TOKEN`
