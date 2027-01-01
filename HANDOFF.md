# Handoff: software factory

Updated 2027-01-01. Live operational state and open decisions only.
- Interface specs: [`CONTRACTS.md`](CONTRACTS.md)
- Architecture & overview: [`README.md`](README.md), [`docs/three-amigos.md`](docs/three-amigos.md), [`docs/SETUP.md`](docs/SETUP.md)
- Dev workflow & model tiers: [`GEMINI.md`](GEMINI.md)
- History: `git log` and [`docs/history.md`](docs/history.md) (early build log)

## Do next

Target items last audited **2027-01-01 22:17 UTC**. **`builder` is NOT paused on backpressure (`2/3` open factory PRs: `#176` draft, `#180`; PRs `#168` and `#178` merged `2027-01-01 19:24–19:25 UTC`).**

1. **Fix `deploy-control-plane` canary Honeycomb SLO failure (`31839a6`, CI run `53207772694`):** Stage `10%` passed Playwright smoke (`2/2`) then failed `scripts/honeycomb-query.sh` (`factory.tools.honeycomb` injected calculated field `event_ts`, colliding with existing `factory` dataset derived column `event_ts`) and auto-rolled back to `e50c1247-37b7-4a6f-b896-7c5787c10f4d@100%` (exit `4`). Rename/avoid the colliding calculated field in `factory/tools/honeycomb.py` so canary promotion succeeds.
2. **Unblock target `#102` (blocks `#103`):** The empty-epic triage bug is fixed and shipped (`45be089`). Unblock the live issue:
   `gh issue edit 102 -R nimeshjm/fantasy-football --remove-label epic --add-label status:backlog`
3. **Resolve target `#161` / Draft PR `#176` (blocks `#162`–`#166`, `#100`, `#101`; holds 1/3 backpressure slot):** Typecheck exit 2 in `test/provider.test.ts`; revise (`51861127978`) hit `limit_turns` (backup at `backup/161-revise-attempt1-limit_turns`). Fix, push, mark ready, and merge — or close `#176` and reset `#161` to `status:plan-review` (`plan:approved`).
4. **Review and merge target PR `#180` (`#167`; holds 1/3 backpressure slot):** Post-revise review (`7aef97c`) already auto-recovered via `pendingReviews` (`53189708760`, `2027-01-01T19:53Z`) with **Verdict: `approve`** (green CI/CodeQL, `autonomy:lit`, `revise:attempted`). Resolve remaining review threads and merge:
   `gh pr merge 180 -R nimeshjm/fantasy-football --squash`
5. **Resolve target `#181` (`ws` DoS Dependabot alerts 34 & 35, `needs-human`):** Body states `Alert(s) 34, 35 on main are closed`; verify in the Security tab and fix or close:
   `gh issue close 181 -R nimeshjm/fantasy-football`
6. **Resolve target `#110` (`#106` part 4, `size:M`, `needs-human`, no `status:*`):** Rescope/split, remove `needs-human`, and add `status:backlog`, or close:
   `gh issue close 110 -R nimeshjm/fantasy-football`
7. **Resolve target `#177` (incident `403|fetch`, `0`-file plan, `needs-human`):** Single occurrence `2026-12-27T14:01:16Z`; inspect trace or close:
   `gh issue close 177 -R nimeshjm/fantasy-football`
8. **Resolve failing Dependabot PR `#169` (`vitest` group, `needs-human`):** `53053772046` failed `npm ci` (`ERESOLVE` `@cloudflare/vitest-pool-workers@0.23.0` vs `vitest@4.1.12`); fix/rebase or close:
   `gh pr close 169 -R nimeshjm/fantasy-football`
9. **Optional live-API follow-ups:** (a) test whether Gemini thinking models accept compacted `edit_file` `toolUse.input` args alongside `thought_signature`; (b) decide whether `PromptStats` should report post-`BatchTrimStrategy` sizes.
10. **Open `software-factory` backlog:** Refactoring `#6`–`#8`, dev tooling `#16`–`#17`, infra/ops/DR/compliance `#29`, `#31`–`#33` (`#9`, `#15`, `#18`–`#28`, `#30` are closed).
11. **Optional ops follow-ups:** Set `HONEYCOMB_WEBHOOK_SECRET` and flip `webhooks/honeycomb-trigger.yaml#enabled` to `true` (then re-run `scripts/sync-webhooks.py`) for event-driven trigger webhooks; optionally re-run `scripts/honeycomb-board.sh` (plus `--triggers`); compare `paid_cost_usd` with AI Studio Spend once paid overflow occurs.

### Current baseline

- **HEAD (`31839a6` on `origin/main`):** Landed `45be089` (empty-epic triage guard, `edit_error_stall`, `finalize_only`), `4b7bfaf` (`head_sha` reviewer debounce + `pendingReviews` recovery, D1 `0005`), `ca2377e` (red-test-first TDD guard + expanded gather/apply/runtime tests), and `31839a6` (progressive Worker canary rollout + `CONTRACTS.md` trim). CI `53207772694` passed `lint`, `profiles`, `python`, `net-sandbox`, `control-plane`, `sync-labels`, and CodeQL; `deploy-control-plane` failed on Honeycomb SLO `event_ts` collision and cleanly rolled back (see `Do next` #1).
- **Known local verification caveats:** Pre-existing `shellcheck` warnings remain only in `scripts/ledger-post.sh:98`, `scripts/salvage-run.sh:86`, and `.agents/skills/factory-audit/scripts/collect.sh:144`; `tests/test_net_sandbox.py` requires Linux `ip netns` (passes in CI `net-sandbox`, skips/fails loopback socket checks inside the macOS sandbox).

### Open issues and PRs on fantasy-football

Last checked **2027-01-01 22:17 UTC** (16 open issues, 3 open PRs; PRs `#168` & `#178` merged `2027-01-01`).

| Item | State / labels | Status / blocker |
|---|---|---|
| `#161` / PR `#176` | `status:in-review plan:approved risk:high size:S`; Draft PR `autonomy:lit needs-human revise:attempted` | `build-and-test` failing (typecheck exit 2 in `test/provider.test.ts`); backup `backup/161-revise-attempt1-limit_turns`; blocks `#162`–`#166`; holds 1/3 backpressure slot |
| `#162`–`#166` | `size:S risk:high status:backlog factory:accepted` (children of `#100`) | Serial `blocked-by` chain behind `#161` (`#162`→`#161` … `#166`→`#165`) |
| `#167` / PR `#180` | `status:in-review plan:approved risk:high size:S`; PR `autonomy:lit revise:attempted` | Green CI/CodeQL; post-revise review (`53189708760`) returned `approve`; awaiting human thread resolution & merge; holds 1/3 backpressure slot |
| `#100` | `epic size:S risk:high factory:accepted` (`#35` part 1) | Split into `#161`–`#167`; auto-closes when children close |
| `#101` | `size:S risk:high status:backlog factory:accepted` (`#35` part 2) | Blocked by `#100` |
| `#102` | `epic size:L risk:high factory:accepted` (`#35` part 3) | Stalled as empty `epic`; blocks `#103` (fix shipped in `45be089`; live issue awaits relabel) |
| `#103` | `size:S risk:high status:backlog factory:accepted` (`#35` part 4) | Blocked by `#102` |
| `#181` | `bug status:backlog priority:1 risk:low size:S needs-human factory:accepted security` | `ws` DoS Dependabot alerts 34/35; skipped by `bug-fixer` (`needs-human`) |
| `#110` | `size:M risk:high needs-human factory:accepted` (no `status:*`, `#106` part 4) | Held by triage (`Larger than size:S without a split`); rescope/split or close |
| `#177` | `bug status:plan-review priority:3 risk:low size:S needs-human factory:accepted` | Incident `403\|fetch` (`2026-12-27T14:01:16Z`); `0`-file plan (`52248408402`); inspect or close |
| `#35`, `#106` | `epic` (`#35` also `status:plan-review needs-human`) | Tracking epics; auto-close once all child stories close |
| PR `#169` | Dependabot `vitest` group (`dependencies javascript needs-human`) | Failing `npm ci` (`ERESOLVE` `@cloudflare/vitest-pool-workers@0.23.0` vs `vitest@4.1.12`); fix/rebase or close |

## Known gaps and judgement calls

- **Gemini & budget:**
  - `gemini-3.1-flash-lite` has a scheduled shutdown on **2027-05-07** (migrate to `gemini-3.5-flash-lite`).
  - `model_overloaded` counts toward the 24h failure cap (excluded only from the 7d hard cap).
  - Strands summarisation calls are invisible to the call cap; overload/throttle waits count as `throttles`, not calls.
  - Unverified: mid-phase Gemini 3↔4 model switches (`thought_signature`) on design/review, and `gemini-3.8-flash`'s real free RPD (spike notes saw ~20/day; `factory.config.json` caps factory total at 400/day).
  - Free-tier fallback options if Gemini shrinks: Mistral (~1B tokens/mo, may train on prompts, native Strands provider) and NVIDIA NIM (`gpt-oss-120b`); either needs a model adapter beside `factory/gemini.py`.
- **Spikes & web research:**
  - `check-findings` is textual (verifies claimed HTTP statuses against fetches, not named fields against fetched content).
  - JSON bodies >2 MB get no key tree; wide JSON drops samples and can still hit the 20,000-char limit.
  - Tavily free tier allows ~1,000 searches/month (10 searches / 20 fetches per phase).
  - With `web.allowed_hosts: ["*"]`, prompt injection could leak text into a URL/query (forbidden only by prompts; agent holds no GitHub token and repo is public).
- **Review, merge & security:**
  - `scorers/test-quality` already runs `no_net_test_deletion` advisory-only (`continue-on-error: true`), but `merge_policy` / live `reviewer` does not gate merges on net test deletions.
  - Pre-`0005` D1 rows with `head_sha IS NULL` fall back to time-based reviewer debounce (new dispatches record `head_sha`, shipped in `4b7bfaf`).
  - `security-triage` does not match grouped Dependabot PRs (`dependabot/npm_and_yarn/vitest-<digest>`) to their alerts; `gather-inputs.sh` modes `json`, `verify`, and `pr` lack dedicated bash unit tests (all `apply_*` handlers and `phases`/`context`/`security`/`webhook` gather modes are unit-tested); `secret_scanning_alert` webhooks are not subscribed.
  - Runs cancelled or lost mid-apply can still leave `status:in-progress` (surfaced on `/dashboard`).
- **Platform:** Single-target only (multi-target out of scope); example profile secret rule blocks `FANTASY_(EMAIL|PASSWORD|SESSION_COOKIE)=value` (bare names allowed).

## Operations quick reference

- **Status / Dashboard:** `https://factory-control-plane.nimeshjm.workers.dev/status` · `/dashboard`
- **GitHub App:** `software-factory-agent-bot` (`id 5514689`), installed on `software-factory` and `fantasy-football`
- **GCP project (Gemini):** `gen-lang-client-0040576374`
- **Target webhook:** `id 704460903` (event list in `CONTRACTS.md`)
- **Rotate Cloudflare token:** put in `.env`, then run `sed -n 's/^CLOUDFLARE_API_TOKEN=//p' .env | tr -d '\r\n"' | gh secret set CLOUDFLARE_API_TOKEN`
