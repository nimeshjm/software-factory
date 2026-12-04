# factory-control-plane

Cloudflare Worker + D1 control plane for the software factory. Receives GitHub webhooks, runs a `*/15` cron pre-flight (`src/preflight.ts`, pure and unit-tested), dispatches `workflow_dispatch` runs in the factory repo under a per-(agent, subject) lock, and keeps the run ledger and daily model-call quota. HTTP contract: `../CONTRACTS.md`.

## Deploy

```bash
cd control-plane && npm install
npx wrangler d1 create factory          # copy database_id into wrangler.jsonc
npx wrangler d1 migrations apply factory --remote

# secrets (never vars)
npx wrangler secret put FACTORY_APP_ID
# GitHub gives a PKCS#1 key (BEGIN RSA PRIVATE KEY); WebCrypto needs PKCS#8:
openssl pkcs8 -topk8 -inform PEM -outform PEM -nocrypt -in app.pem -out app-pkcs8.pem
npx wrangler secret put FACTORY_APP_PRIVATE_KEY < app-pkcs8.pem
npx wrangler secret put GITHUB_WEBHOOK_SECRET
npx wrangler secret put FACTORY_TOKEN          # bearer for /runs/* and /admin/*
npx wrangler secret put HONEYCOMB_API_KEY      # optional (ingest key)
npx wrangler secret put ALERT_WEBHOOK_URL      # optional, https only (Slack/Discord): failed or timed-out runs, lost runs, tick and dispatch failures

npx wrangler deploy
```

After the first manual deploy, CI redeploys automatically: the `deploy-control-plane` job in `.github/workflows/ci.yml` runs on a push to `main` that changes `control-plane/**` or `ci.yml` (other pushes skip it), once the control-plane tests and lint jobs pass, applies D1 migrations with `--remote`, then runs `wrangler deploy`. It needs the repo secrets `CLOUDFLARE_API_TOKEN` (API token with Workers Scripts: Edit and D1: Edit on the account) and `CLOUDFLARE_ACCOUNT_ID`; without them the job logs a warning and skips. Secrets set with `wrangler secret put` are not touched by a deploy.

The GitHub App must be installed on both `<owner>/<target>` (Issues: write, Pull requests: read) and `<owner>/<factory>` (Actions: write).

Register the webhook on the target repo (or configure it on the App):

```bash
gh api repos/<owner>/<target>/hooks -X POST \
  -f name=web -F active=true \
  -f 'config[url]=https://factory-control-plane.<subdomain>.workers.dev/webhooks/github' \
  -f 'config[content_type]=json' -f "config[secret]=$GITHUB_WEBHOOK_SECRET" \
  -f 'events[]=issues' -f 'events[]=pull_request' -f 'events[]=pull_request_review' \
  -f 'events[]=check_suite' -f 'events[]=workflow_run' \
  -f 'events[]=code_scanning_alert' -f 'events[]=dependabot_alert'
```

For an existing hook, add events without replacing the list (`events` replaces the array, `add_events` appends):

```bash
gh api repos/<owner>/<target>/hooks/<hook_id> -X PATCH \
  -f 'add_events[]=pull_request_review' -f 'add_events[]=code_scanning_alert' -f 'add_events[]=dependabot_alert'
```

A human `APPROVED` review (`pull_request_review` `submitted`) dispatches the reviewer on that PR, so a `lit` PR merges once a human approves it without waiting for a push or a check suite. Other review states are ignored, bot reviews are dropped like every other bot-sent event, and the approval skips the 5-minute review debounce (it still waits for an in-flight review of the same PR to finish; the per-subject lock covers that).

The security-triage agent runs once a day in the 06:00 UTC tick (alongside the incident responder) and on a new code-scanning or Dependabot alert, at most one webhook-triggered run per 60 minutes.

Vars in `wrangler.jsonc` (non-secret):

| Var | Meaning |
|---|---|
| `TARGET_REPO` / `FACTORY_REPO` | `<owner>/<target>` and `<owner>/<factory>`; mirror `factory.config.json` |
| `TARGET_DEFAULT_BRANCH` | target branch whose successful deploy triggers the verifier; mirrors `deploy.branch` in the target's `factory.yml` |
| `DEPLOY_WORKFLOW_NAME` | name of the target's deploy workflow; mirrors `deploy.workflow_name` in `factory.yml` |
| `FACTORY_REF` | ref of the factory repo that `workflow_dispatch` runs against (default `main`) |
| `DAILY_MODEL_CALLS` / `MAX_OPEN_FACTORY_PRS` | quota and PR cap; mirror `factory.config.json` |
| `HONEYCOMB_DATASET` | Honeycomb dataset for events |

`scripts/check-config-sync.sh` verifies these match `factory.config.json` and the target's `factory.yml`.

Operate: `curl -H "Authorization: Bearer $FACTORY_TOKEN" -X POST <url>/admin/pause` (or `/admin/resume`); `curl <url>/status` (a browser gets an HTML table).

## Status endpoint

`GET /status` is the control plane's health page: one unauthenticated read that answers "is the factory running, what is it doing, and why did the last tick do nothing". It needs no token (it exposes only run ids, agent names, issue and PR numbers and quota counts), returns JSON by default, and renders the same data as an HTML table when the request's `Accept` header includes `text/html`, so opening `https://factory-control-plane.nimeshjm.workers.dev/status` in a browser works.

```bash
curl -s $FACTORY_URL/status | jq
```

```json
{
  "paused": false,
  "today": { "model_calls": 156, "reserved": 0, "quota": 400 },
  "in_flight": [
    { "run_id": "builder-202610282230-issue-104", "agent": "builder", "subject": "issue:104",
      "status": "started", "dispatched_at": "...", "started_at": "...", "workflow_run_url": "..." }
  ],
  "last_tick": {
    "at": "2026-10-28T23:00:36.100Z",
    "decisions": [
      { "kind": "skip", "agent": "builder", "reason": "no_eligible_feature (#35:awaiting-risk, #100:author-not-trusted)" }
    ]
  }
}
```

| Field | Meaning |
|---|---|
| `paused` | the kill switch (`POST /admin/pause`); while true the cron tick dispatches nothing |
| `today.model_calls` | model calls reported by runs finished since 00:00 UTC |
| `today.reserved` | calls reserved by runs still in flight (each agent's `max_model_calls`) |
| `today.quota` | `DAILY_MODEL_CALLS`; a dispatch is skipped with `quota` when used plus reserved plus the agent's cap would exceed it |
| `in_flight` | runs in `dispatched` or `started` state, with the Actions run URL once the harness has reported `started` |
| `last_tick` | when the cron last ran (every 15 minutes) and every decision it took; `null` until the first tick |

Decision kinds in `last_tick.decisions`:

- `dispatch`: an agent was started; `subject` is `issue:N` for triage, builder and bug-fixer, `dependabot` for the hourly review (the PR number travels in the inputs), or the date for the incident responder.
- `mark_lost`: a run exceeded its timeout plus grace without reporting `finished`; its reservation is released and the ledger marks it `lost`.
- `close_epic`: an open `epic` issue whose `Part of #N` child issues are all closed was auto-closed (`status:done`, `<!-- factory:epic-closed -->` comment); also triggered immediately on `issues` `closed` webhooks when the last open child closes.
- `skip`: the agent was considered and not started. `reason` is one of `in_flight` (that agent already has a run), `no_spec`, `quota`, `backpressure` (open factory PRs at `MAX_OPEN_FACTORY_PRS`), `bugs_first` (a priority 1 or 2 bug without `needs-human` is open, so the builder waits; a bug parked on a human does not block features), or `no_eligible_feature (...)` / `no_eligible_bug (...)` listing every candidate with why it was passed over: `has-open-pr`, `needs-human`, `author-not-trusted` (author is not a collaborator and the issue lacks `factory:accepted`), `blocked-by:#N` (an open `Depends on` issue), `awaiting-risk` (neither `risk:low` nor `risk:high`), `retry-after:<time>` (its last run failed; retried 60 minutes after one failure, 180 after two), or `failure-cap:<time>` (3 failed runs in 24 h; no retry until 24 h after the oldest, or dispatch it by hand). Failures are the ledger's `failed`, `timeout` and `lost` runs since the subject's last `success`. The list is capped at 10 entries with `+N more`.

Candidates for the bug-fixer and builder are open non-`epic` issues of the right type labelled `status:backlog`, plus those labelled `status:plan-review` and `plan:approved` (a human approved the plan, so the agent resumes with phase `""`). A `risk:high` feature is dispatched without `plan:approved`; the pipeline stops after the plan.

Revise candidates (`preflight.reviseCandidates`) are open factory PRs (head `feat/N-*` or `fix/N-*`) labelled `revise:requested` and not `revise:attempted`; `feat` goes to the builder, `fix` to the bug-fixer. The first one without a backoff is dispatched before the agent's issue candidates, ignoring `backpressure` and `bugs_first`, with subject `revise:N` and inputs `issue=N`, `pr=<PR>`, `phase=revise`; its failure backoff is keyed on `revise:N`, and a dispatched revise makes that agent's normal candidate skip `in_flight` for the tick.

An agent absent from the decisions was not a candidate on that tick (nothing in its backlog, or it runs on a schedule such as the hourly Dependabot review and the daily incident responder).

## Dashboard

`GET /dashboard` answers the three owner questions on one left-to-right flow page: what is queued, what is being planned/built, what is in review/merge, and what shipped. No token (it shows only what `/status` and the public target repo already show), HTML in a browser, JSON with `?format=json` or without an HTML `Accept`. `?hours=N` sets the "happened" window (default 48, max 168). Open `https://factory-control-plane.nimeshjm.workers.dev/dashboard`; it refreshes itself every 60 seconds (`AUTO_REFRESH_SECONDS`) while auto-refresh is ticked and the response is cached for one minute (`Cache-Control: public, max-age=60`).

- **UI & controls:** Single inline-only HTML/CSS/JS left-to-right flow renderer (`dashboardHtml` and `THEMES` at WCAG AA >= 4.5:1 across light and dark themes, zero external scripts or stylesheets) with native `<details>` panels whose open/close state persists in `localStorage` (`factory-dash:panels`). Header controls cover theme (`system`/`light`/`dark`), auto-refresh (60 s), expand all / collapse all, and window-range links (`24 h`, `48 h`, `168 h`); a flow filter bar switches between `All`, `Needs you`, and `In flight` (`factory-dash:filter`). Actionable cards separate pure runnable CLI commands into copyable command bars with a `Copy` button.
- **Tiles:** running or paused, unique items needing a human, runs in flight, runs and failures in the window, model calls used plus reserved against the daily quota, paid spend today against the daily cap, and PRs merged / issues closed.
- **Unblocking callout, system alerts & 4-column entity-centric flow board:** When a factory-wide gate (`paused`, `bugs-first`, `backpressure`, `paid-blocked`, `paid-budget`, `quota`) is active, a top callout names the gate and links the root-cause `blocks_factory` items directly. A `System & background` alert strip above the board surfaces non-PR/non-issue background runs (keeping `Shipped` purely for target movement). Below it, four columns fold matching `in_flight`, `overdue-run`, and `failed-run` entries into a single card per issue or PR:
  1. **Intake & Queue:** `triage` in-flight runs, `triage` / `bug-fixer` / `builder` candidate queues in the tick's own order (`preflight.candidateQueue`, highlighting the next eligible dispatch), plus `awaiting-risk`, `blocked-by`, and `author-not-trusted` (collapsed when > 2 items).
  2. **Plan & Build:** `stuck-in-progress`, `failure-cap`, `plan-review` (urgent bugs pinned above epics), `needs-human`, `backoff`, and any standalone build/triage failures or in-flight runs.
  3. **Review & Merge:** every open PR (`open_prs`: `needs-human`, `merge-blocked`, `awaiting-approval`, `revise-queued`, `in-review`) with its live/latest reviewer run folded in, plus `orphan-in-review`, standalone review/verify runs, and the Dependabot review schedule note.
  4. **Shipped (window):** merged PRs, closed issues, closed unmerged PRs, and compact per-agent run counts.
- **Schedule & telemetry:** Collapsible full-width panels below the flow board hold `Scheduled` + `Last tick` decisions, `Model calls per day`, `Paid spend`, `Runs by agent`, and the full `Runs` table (with trigger, outcome, stop reason, duration, calls, paid spend, and Actions log link).
- **Blocker details:** `stuck-in-progress`, `orphan-in-review`, and `failed-run` surface stalls the tick itself cannot see. `failed-run` explains the `runs.error` (migration `0002_run_error.sql`), retry backoff (`preflight.failureBackoff`), or guard block. When every urgent bug holding `bugs-first` already needs a human, `bugs-first` sets `needs_human: true` and points directly at those items.

The page reads the ledger (one query, at most 500 rows) and makes three GitHub list calls (open PRs, open issues, issues and PRs updated since the window start). When GitHub cannot be read the ledger half still renders and `github_error` says why. `buildDashboard` and `dashboardHtml` (split across `src/dashboard.ts` and `src/dashboard-html.ts`) are pure and tested in `test/dashboard.test.ts`.

## Local dev

```bash
touch .dev.vars   # secrets as KEY=value lines (PEM with \n escapes)
npx wrangler d1 migrations apply factory --local
npx wrangler dev --test-scheduled
curl "http://localhost:8787/__scheduled?cron=*/15+*+*+*+*"   # run a tick
# replay a webhook
BODY=$(cat payload.json); SIG=$(printf %s "$BODY" | openssl dgst -sha256 -hmac "$GITHUB_WEBHOOK_SECRET" | sed 's/.* //')
curl -X POST localhost:8787/webhooks/github -H "x-github-event: issues" -H "x-github-delivery: $(uuidgen)" \
  -H "x-hub-signature-256: sha256=$SIG" --data "$BODY"
```

Tests: `npm test` (plain node vitest; WebCrypto is global). `npm run typecheck` for tsc.

## Free-tier limits that matter

- Cron triggers: 5 per account on free; this Worker uses 1.
- D1: 100k rows written/day, 5M read/day. A tick writes a handful of rows; the ledger writes about 3 per run.
- Subrequests: 50 per invocation. A tick does at most: 2 GitHub list calls (up to 3 pages each via the `maxPages` cap), 0-4 token/installation calls (cached in `tokens` until 5 min before expiry), 1 dispatch per dispatch decision, 1 Honeycomb event per decision (the 06:00 UTC tick makes two dispatch decisions, incident responder and security-triage), alerts. Do not raise `maxPages` without budgeting.
- Report handlers: each `started` and `finished` report does one extra D1 read (the run row for the Honeycomb event; `finished`'s failure alert reuses it). Each lost run in a tick adds one D1 read and one Honeycomb event (`run.finished`).
- CPU: 10 ms per request on free; JWT signing only happens on a token cache miss (about hourly).

## Notes

- `src/config.ts` mirrors per-agent limits from `factory.config.json`; keep them in sync. Builder and bug-fixer are dispatched with empty `phase` (all phases) and reserve/timeout the sum of their phases.
- Factory-filed issues must carry `factory:accepted` (or come from OWNER/MEMBER/COLLABORATOR) to pass the author gate.
