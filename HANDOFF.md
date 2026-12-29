# Handoff: software factory

Updated 2026-12-29. Live operational state and open decisions only.
- Interface specs: [`CONTRACTS.md`](CONTRACTS.md)
- Architecture & overview: [`README.md`](README.md), [`docs/three-amigos.md`](docs/three-amigos.md), [`docs/SETUP.md`](docs/SETUP.md)
- Dev workflow & model tiers: [`GEMINI.md`](GEMINI.md)
- History: `git log` and [`docs/history.md`](docs/history.md) (early build log)

## Do next

Target items `1–6` were last audited **2026-12-20 20:11 UTC** — re-check live state before acting (e.g. via `factory-audit`).

1. **Fix `#102` empty-epic triage bug:** `triage-202612161745-issue-102` marked target `#102` as `epic` and removed `status:backlog` while commenting `"Splitting into child issues #101, #102, #103"` (existing issues, including itself) without creating new children, stalling `#102` and `#103`. Fix `triage_gate` / `apply_triage` so `epic` is never applied unless `>= 2` new child issues were created; unblock target with:
   `gh issue edit 102 -R nimeshjm/fantasy-football --remove-label epic --add-label status:backlog`
2. **Unblock target `#161` (`failure-cap:2026-12-24T16:00Z`, blocks `#162`–`#166`, `#100`, `#101`):** 9 pre-`4ed107c` failures on orphan branch `feat/161-add-costunits-unit-thinkingtokens-to` (`8cf1d50`). Run:
   `gh workflow run builder.yml -R nimeshjm/software-factory -f issue=161 -f phase=implement -f dry_run=false`
3. **Approve target `#167` (`status:plan-review`, `risk:high`, `size:S`):** Plan posted `2026-12-16T19:18Z`. Approve with:
   `gh issue edit 167 -R nimeshjm/fantasy-football --add-label plan:approved`
4. **Review and merge target PR `#168` (`#109`, `status:in-review`, `autonomy:lit`, `needs-human`, `revise:attempted`):** Green CI/CodeQL, mergeable, post-revise review passed (`needs_human`):
   `gh pr merge 168 -R nimeshjm/fantasy-football --squash`
5. **Resolve target `#110` (`#106` part 4, `size:M`, `needs-human`, no `status:*`):** Rescope/split, remove `needs-human`, and add `status:backlog`, or close:
   `gh issue close 110 -R nimeshjm/fantasy-football`
6. **Resolve Dependabot PR `#169` (`vitest` group, `needs-human`):** Replaces `#140`/`#155`/`#157`/`#158`; failing `build-and-test`. Fix/rebase or close.
7. **Close factory issues `#19`–`#23` (`ba1f28b`, pushed & CI green):** Close the GitHub issues, re-run `scripts/honeycomb-board.sh` (ops panels `00`/`02`/`04`/`10`/`12` updated for `no_work`), and verify `stop_reason: no_work` on `06:00Z` runs and the next `builder` run.
8. **Optional live-API follow-ups (2026-12-20 Honeycomb token audit):** (a) test whether Gemini thinking models accept compacted `edit_file` `toolUse.input` args alongside `reasoningSignature` (`thought_signature`) before adding `toolUse` arg compaction; (b) decide whether `PromptStats` should report post-`BatchTrimStrategy` sizes rather than pre-compaction sizes.
9. **Factory refactoring & dev-tooling backlog (`#6`–`#9`, `#15`–`#18`):** `#6` Python harness/prompts, `#7` control plane, `#8` scripts/workflows, `#9` test suites, `#15`–`#18` dev tooling (not started).
10. **Open Factory Spec gap issues (`#24`–`#28`, see `## Roadmap` and [`docs/open-factory-spec-gap.md`](docs/open-factory-spec-gap.md)):**
    - **Phase 1 (`#24` Benchmarks + `#25` Scorers) is closed and live (`131d404`, `0938ea3`, `01938a9`; live Honeycomb board applied, `factory.config.json#scorers.enabled` flipped to `true`).**
    - **Phase 2 (`#26`–`#28`) is implemented in the working tree (uncommitted, verified locally).** Remaining owner steps: commit/push (which triggers CI `ubuntu-24.04` `net-sandbox` integration test + D1 migration `0004_webhook_payloads.sql` & Worker deploy, and activates `scorers.enabled: true` on live runs), close `#26`–`#28`, and when ready to enable generic webhooks set `HONEYCOMB_WEBHOOK_SECRET` and flip `webhooks/honeycomb-trigger.yaml#enabled` to `true` (then re-run `scripts/sync-webhooks.py`).
11. **Honeycomb board polish (optional):** Re-run `HONEYCOMB_CONFIG_KEY=... scripts/honeycomb-board.sh` (plus `--triggers` with a `Manage Triggers` key and `HONEYCOMB_RECIPIENT_ID` if desired); compare `paid_cost_usd` with AI Studio Spend once any paid overflow occurs.

### Current baseline

- **Doc cleanup (`2026-12-29`):** Trimmed 8 docs (129.3 KB → 76.5 KB, `HANDOFF.md` 46.0 KB → ~12 KB) and removed legacy `.claude/` + `CLAUDE.md`; 85/85 relative links, `test_no_target_leaks.py` + `test_prompts_revise.py`, `check-config-sync.sh`, prompt lint, and `.agents/` checks green.
- **Full suite (`2026-12-29`, uncommitted Phase 2 `#26`–`#28`):** `.venv/bin/pytest -q` **826 passed, 1 skipped** (805 passed sandboxed + 21 passed / 1 skipped `tests/test_net_sandbox.py`, live Linux netns test runs in CI `ubuntu-24.04`; 48 warnings); `control-plane` **164 passed** (6 files), `tsc --noEmit` & `wrangler deploy --dry-run` (`175.71 KiB / gzip 46.32 KiB`) clean; `factory.scorers validate`, `factory.skills validate`, `factory.webhooks validate`, `factory.benchmarks validate` + `--fake-model` replay, `scripts/honeycomb-board.sh --dry-run`, `actionlint`, `check-config-sync.sh`, profiles (`3,082` & `20,495 <= 60,000`), prompt lint, and `.agents/` checks (`GEMINI.md: 7,050 bytes`) green. Pre-existing `shellcheck` warnings remain only in `scripts/ledger-post.sh:98`, `scripts/salvage-run.sh:86`, and `.agents/skills/factory-audit/scripts/collect.sh:144`.
- **Live Honeycomb proof (`2026-12-02`–`16`, EU `factory` & `software-factory` datasets):** 267 live runs, `$0.00` paid spend; `overload_wait` (90), `throttled_wait` (18), `server_error` (21), `stall` (10), and `model_overloaded` (1) all stayed on the free key.
- **Prompt & tool proof:** `builder/implement` turn-1 avg `8,370` total / `2,990` `task_tokens` (down from `14.8k`); `edit_guard` nudges (10), `read_context` calls (26), and Honeycomb MCP `honeycomb_query` calls (7 across 14 `incident-responder` and 9 `verifier` runs) verified live.
- **Recent shipped milestones:** `ba1f28b` (`#19`–`#23` plan-file inlining, `run_checks` auto-format/cache, `no_work` short-circuits, `ReadDedupeGuard`/`EditGuard`, tool trimming + prompt budgets), `4ed107c` (`BatchTrimStrategy`, 7d/5-failure hard cap, `--force-with-lease`), `gemini-helium` migration (`2026-12-20`), Phase 1 `#24`/`#25` (`131d404`, `0938ea3`, `01938a9`).

### Open issues and PRs on fantasy-football

Last checked **2026-12-20 20:11 UTC** (15 open issues, 2 open PRs; `#159` closed 2026-12-16).

| Item | State / labels | Status / blocker |
|---|---|---|
| `#161` | `enhancement status:plan-review priority:2 risk:high size:S plan:approved factory:accepted` | Hit 7d `failure-cap:2026-12-24T16:00Z` after 9 pre-`4ed107c` push rejections on orphan branch `feat/161-...` (`8cf1d50`); blocks `#162`–`#166` |
| `#162`–`#166` | `size:S risk:high status:backlog factory:accepted` (children of `#100`) | Serial `blocked-by` chain behind `#161` (`#162`→`#161` … `#166`→`#165`) |
| `#167` | `enhancement status:plan-review priority:2 risk:high size:S factory:accepted` | Plan posted `2026-12-16T19:18Z`; awaiting `plan:approved` |
| `#100` | `epic size:S risk:high factory:accepted` (`#35` part 1) | Split into `#161`–`#167`; auto-closes when children close |
| `#101` | `size:S risk:high status:backlog factory:accepted` (`#35` part 2) | Blocked by `#100` |
| `#102` | `epic size:L risk:high factory:accepted` (`#35` part 3) | Stalled as empty `epic` by `triage-202612161745-issue-102`; blocks `#103` |
| `#103` | `size:S risk:high status:backlog factory:accepted` (`#35` part 4) | Blocked by `#102` |
| `#109` / PR `#168` | `status:in-review plan:approved`, PR `autonomy:lit needs-human revise:attempted` | Green CI/CodeQL, mergeable, post-revise review passed (`needs_human`); awaiting human merge |
| `#110` | `size:M risk:high needs-human factory:accepted` (no `status:*`, `#106` part 4) | Held by triage (`Larger than size:S without a split`); rescope/split or close |
| `#35`, `#106` | `epic` (`#35` also `status:plan-review needs-human`) | Tracking epics; auto-close once all child stories close |
| PR `#169` | Dependabot `vitest` group (`dependencies javascript needs-human`) | Replaces `#140`/`#155`/`#157`/`#158`; failing `build-and-test` |

## Known gaps and judgement calls

- **Triage:** `#102` empty-epic bug — `triage_gate` / `apply_triage` can apply `epic` (stripping `status:backlog`) without actually creating `>= 2` new child issues.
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
  - With `web.allowed_hosts: ["*"]`, prompt injection could leak text into a URL/query (forbidden only by prompts; agent holds no GitHub token and repo is public). `fetch_url` DNS-rebinding TOCTOU is tracked in `#26`.
- **Review, merge & security:**
  - Live `reviewer` agent does not yet block net test deletions unless `#25`'s `no_net_test_deletion` scorer is enabled/gated.
  - Reviews debounce pushes for 5m (human `pull_request_review` approvals bypass the debounce and wait only on an in-flight review of the same PR).
  - `security-triage` does not match grouped Dependabot PRs (`dependabot/npm_and_yarn/vitest-<digest>`) to their alerts; `gather`/`apply` bash paths lack automated unit tests; `secret_scanning_alert` webhooks are not subscribed.
  - Runs cancelled or lost mid-apply can still leave `status:in-progress` (surfaced on `/dashboard`).
- **Platform:** Single-target only (multi-target out of scope); Worker tick must stay `<= 50` subrequests; example profile secret rule blocks `FANTASY_(EMAIL|PASSWORD|SESSION_COOKIE)=value` (bare names allowed).

## Roadmap (Open Factory Spec #24–#28)

Derived from [`docs/open-factory-spec-gap.md`](docs/open-factory-spec-gap.md) §4. Update `CONTRACTS.md` first before changing interfaces.

- **Phase 1 — Done (`131d404`, `0938ea3`, `01938a9`; closed `#24`–`#25`, board applied, `scorers.enabled: true`):** `#24` Benchmarks (`factory/benchmarks/`, `benchmarks/synthetic/`, [`docs/BENCHMARKS.md`](docs/BENCHMARKS.md)) and `#25` Scorers (`factory/scorers/`, `scorers/`, `factory.score` OTel event, advisory `enabled: true`).
- **Phase 2 — Implemented locally (uncommitted, `2026-12-29`):**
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
