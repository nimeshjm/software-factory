# Handoff: software factory

Updated 2026-12-31. Live operational state and open decisions only.
- Interface specs: [`CONTRACTS.md`](CONTRACTS.md)
- Architecture & overview: [`README.md`](README.md), [`docs/three-amigos.md`](docs/three-amigos.md), [`docs/SETUP.md`](docs/SETUP.md)
- Dev workflow & model tiers: [`GEMINI.md`](GEMINI.md)
- History: `git log` and [`docs/history.md`](docs/history.md) (early build log)

## Do next

Target items `1–7` were last audited **2026-12-31 21:31 UTC** (via `factory-audit`).

1. **Unblock target `#102` (blocks `#103`):** The `#102` empty-epic triage bug is **fixed locally** (uncommitted; commit/push to deploy). Unblock the live issue with:
   `gh issue edit 102 -R nimeshjm/fantasy-football --remove-label epic --add-label status:backlog`
2. **Resolve target `#161` / Draft PR `#176` (blocks `#162`–`#166`, `#100`, `#101`):** Failure cap expired `2026-12-24`; `builder` (`51859476410`) moved `#161` to `status:in-review` and opened Draft PR `#176` (`feat/161-add-costunits-unit-thinkingtokens-to`, `autonomy:lit`, `needs-human`, `revise:attempted`) with a syntax error in `test/provider.test.ts` (typecheck exit 2). Revise (`51861127978`) hit `limit_turns` and saved backup to `backup/161-revise-attempt1-limit_turns`. Either fix `test/provider.test.ts` on the PR branch (or from backup), push, mark ready, and merge — or close `#176` and reset `#161` to `status:plan-review` (`plan:approved`).
3. **Approve target `#167` (`status:plan-review`, `risk:high`, `size:S`):** Plan posted `2026-12-16T19:18Z`. Approve with:
   `gh issue edit 167 -R nimeshjm/fantasy-football --add-label plan:approved`
4. **Review and merge target PR `#168` (`#109`, `status:in-review`, `autonomy:lit`, `needs-human`, `revise:attempted`):** Green CI/CodeQL, post-revise review passed (`needs_human`):
   `gh pr merge 168 -R nimeshjm/fantasy-football --squash`
5. **Resolve target `#110` (`#106` part 4, `size:M`, `needs-human`, no `status:*`):** Rescope/split, remove `needs-human`, and add `status:backlog`, or close:
   `gh issue close 110 -R nimeshjm/fantasy-football`
6. **Resolve target `#177` (new incident `403|fetch`, `status:plan-review`, `priority:3`, `risk:low`, `size:S`, `needs-human`):** Single occurrence `2026-12-27T14:01:16Z`; `bug-fixer` plan (`52248408402`) returned `0` files (`needs-human`: existing 403 paths already handled; likely transient external WAF/expired cookie). Inspect trace or close:
   `gh issue close 177 -R nimeshjm/fantasy-football`
7. **Resolve Dependabot PRs `#178`, `#179`, and `#169`:**
   - Green `autonomy:lit` PRs (reviewed `needs_human` on `2026-12-30/31`): approve or squash-merge `#178` (`@cloudflare/workers-types` `5.20261223.1`, supersedes `#173`) and `#179` (`wrangler` `4.177.0`, supersedes `#174`).
   - Failing PR `#169` (`vitest` group, `needs-human`, failing `build-and-test`): fix/rebase or `gh pr close 169 -R nimeshjm/fantasy-football`.
8. **Commit & push uncommitted local work:** Today's 3 reliability fixes (`#102` empty-epic guard in `triage_gate.py`/`apply-proposal.sh`/`factory/run.py`, `EditGuard` per-file `edit_file` error hard stop `edit_error_stall`, `ToolGuard` `finalize_only` restriction + `first_stop` preservation), updated `CONTRACTS.md`, `HANDOFF.md`, and `docs/open-factory-spec-gap.md` are verified locally and awaiting commit/push.
9. **Close factory issues `#19`–`#23` (`ba1f28b`, pushed & CI green):** `stop_reason: no_work` is now verified live (`52912559337`, `52912562100`); remaining owner action is closing `#19`–`#23` (and optionally re-running `scripts/honeycomb-board.sh`).
10. **Optional live-API follow-ups (2026-12-20 Honeycomb token audit):** (a) test whether Gemini thinking models accept compacted `edit_file` `toolUse.input` args alongside `reasoningSignature` (`thought_signature`) before adding `toolUse` arg compaction; (b) decide whether `PromptStats` should report post-`BatchTrimStrategy` sizes rather than pre-compaction sizes.
11. **Factory refactoring & dev-tooling backlog (`#6`–`#9`, `#15`–`#18`):** `#6` Python harness/prompts, `#7` control plane, `#8` scripts/workflows, `#9` test suites, `#15`–`#18` dev tooling (not started).
12. **Open Factory Spec gap issues (`#24`–`#28`, all closed; see `## Roadmap` and [`docs/open-factory-spec-gap.md`](docs/open-factory-spec-gap.md)):**
    - **Phase 1 (`#24`–`#25`):** shipped (`131d404`, `0938ea3`, `01938a9`), live Honeycomb board applied, `scorers.enabled: true` live (`2647953`).
    - **Phase 2 (`#26`–`#28`):** shipped & deployed (`2647953`, `31d43a9`; CI `52596212884` & CodeQL `52596211607` green; `netns` and live scorers verified on `2026-12-30/31` runs). Optional future step: set `HONEYCOMB_WEBHOOK_SECRET` and flip `webhooks/honeycomb-trigger.yaml#enabled` to `true` (then re-run `scripts/sync-webhooks.py`) to turn on event-driven Honeycomb trigger webhooks.
13. **Honeycomb board polish (optional):** Re-run `HONEYCOMB_CONFIG_KEY=... scripts/honeycomb-board.sh` (plus `--triggers` with a `Manage Triggers` key and `HONEYCOMB_RECIPIENT_ID` if desired); compare `paid_cost_usd` with AI Studio Spend once any paid overflow occurs.

### Current baseline

- **Full suite (`2026-12-31`, uncommitted reliability fixes on `31d43a9`):** `.venv/bin/pytest -q` **852 passed, 1 skipped** (831 passed sandboxed + 21 passed / 1 skipped `tests/test_net_sandbox.py` outside macOS sandbox; fresh-context `factory-reviewer` pass 2 returned `approve`); `control-plane` **164 passed** (6 files), `tsc --noEmit` & `wrangler deploy --dry-run` (`175.71 KiB / gzip 46.32 KiB`) clean; `factory.scorers validate`, `factory.skills validate`, `factory.webhooks validate` + `sync --check`, `factory.benchmarks validate` + `--fake-model` replay, `scripts/honeycomb-board.sh --dry-run`, `actionlint`, `check-config-sync.sh`, profiles (`3,082` & `20,495 <= 60,000`), prompt lint, and `.agents/` checks (`GEMINI.md: 7,050 bytes`) green. Pre-existing `shellcheck` warnings remain only in `scripts/ledger-post.sh:98`, `scripts/salvage-run.sh:86`, and `.agents/skills/factory-audit/scripts/collect.sh:144`.
- **Live Dec 30–31 proof (post-`2647953`/`31d43a9`):** Control plane healthy (`paused: false`, `18/400` calls, `$0.00` paid spend, `0` in-flight). All 5 runs created and ran inside the `#26` Linux `netns` sandbox cleanly; `#25` live scorers graded `run-efficiency=efficient(1.0)` on `52865464119` (`skip:not_sampled` on `52868846855`); `no_work` 0-call short-circuits verified live on `52912559337` (`incident-responder`) and `52912562100` (`security-triage`); `52865442970` (`reviewer` PR `#178`) hit `model_overloaded` on free tier (stayed off paid key) and self-healed 24m later in `52868846855`.
- **Earlier live Honeycomb proof (`2026-12-02`–`16`, EU `factory` & `software-factory` datasets):** 267 live runs, `$0.00` paid spend; `overload_wait` (90), `throttled_wait` (18), `server_error` (21), `stall` (10), and `model_overloaded` (1) all stayed on the free key.
- **Prompt & tool proof:** `builder/implement` turn-1 avg `8,370` total / `2,990` `task_tokens` (down from `14.8k`); `edit_guard` nudges (10), `read_context` calls (26), and Honeycomb MCP `honeycomb_query` calls (7 across 14 `incident-responder` and 9 `verifier` runs) verified live.
- **Recent shipped milestones:** `31d43a9` / `2647953` (Phase 2 `#26`–`#28`), `f85e25a` (doc cleanup, removed legacy `.claude/`), `ba1f28b` (`#19`–`#23`), `4ed107c` (`BatchTrimStrategy`, 7d/5-failure hard cap, `--force-with-lease`), `gemini-helium` migration (`2026-12-20`), Phase 1 `#24`/`#25` (`131d404`, `0938ea3`, `01938a9`).

### Open issues and PRs on fantasy-football

Last checked **2026-12-31 21:31 UTC** (16 open issues, 5 open PRs; `#172` & `#175` auto-merged & verified `2026-12-23`; `#173` & `#174` superseded `2026-12-30`).

| Item | State / labels | Status / blocker |
|---|---|---|
| `#161` / PR `#176` | `status:in-review plan:approved risk:high size:S`; Draft PR `autonomy:lit needs-human revise:attempted` | `build-and-test` failing (typecheck exit 2 in `test/provider.test.ts`); revise (`51861127978`) hit `limit_turns` (backup `backup/161-revise-attempt1-limit_turns`); blocks `#162`–`#166` |
| `#162`–`#166` | `size:S risk:high status:backlog factory:accepted` (children of `#100`) | Serial `blocked-by` chain behind `#161` (`#162`→`#161` … `#166`→`#165`) |
| `#167` | `enhancement status:plan-review priority:2 risk:high size:S factory:accepted` | Plan posted `2026-12-16T19:18Z`; awaiting `plan:approved` |
| `#100` | `epic size:S risk:high factory:accepted` (`#35` part 1) | Split into `#161`–`#167`; auto-closes when children close |
| `#101` | `size:S risk:high status:backlog factory:accepted` (`#35` part 2) | Blocked by `#100` |
| `#102` | `epic size:L risk:high factory:accepted` (`#35` part 3) | Stalled as empty `epic` by `triage-202612161745-issue-102`; blocks `#103` (factory bug fixed locally) |
| `#103` | `size:S risk:high status:backlog factory:accepted` (`#35` part 4) | Blocked by `#102` |
| `#109` / PR `#168` | `status:in-review plan:approved`, PR `autonomy:lit needs-human revise:attempted` | Green CI/CodeQL, post-revise review passed (`needs_human`); awaiting human merge |
| `#110` | `size:M risk:high needs-human factory:accepted` (no `status:*`, `#106` part 4) | Held by triage (`Larger than size:S without a split`); rescope/split or close |
| `#177` | `bug status:plan-review priority:3 risk:low size:S needs-human factory:accepted` | Incident `403\|fetch` (`2026-12-27T14:01:16Z`); `0`-file plan (`52248408402`); inspect or close |
| `#35`, `#106` | `epic` (`#35` also `status:plan-review needs-human`) | Tracking epics; auto-close once all child stories close |
| PR `#178` | Dependabot `@cloudflare/workers-types` `5.20261223.1` (`autonomy:lit needs-human`) | Green CI, reviewed `needs_human` (`52868846855`); supersedes `#173` |
| PR `#179` | Dependabot `wrangler` `4.177.0` (`autonomy:lit needs-human`) | Green CI, reviewed `needs_human` (`52865464119`); supersedes `#174` |
| PR `#169` | Dependabot `vitest` group (`dependencies javascript needs-human`) | Failing `build-and-test`; fix/rebase or close |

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
  - Reviews debounce pushes for 5m (human `pull_request_review` approvals bypass the debounce and wait only on an in-flight review of the same PR).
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
