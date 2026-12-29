# factory-control-plane

Cloudflare Worker + D1 control plane for the software factory. Receives GitHub webhooks, runs a `*/15` cron pre-flight (`src/preflight.ts`, pure and unit-tested), dispatches `workflow_dispatch` runs in the factory repo under a per-(agent, subject) lock, and keeps the run ledger and daily model-call quota. HTTP contract: [`../CONTRACTS.md`](../CONTRACTS.md).

## Deploy

```bash
cd control-plane && npm install
npx wrangler d1 create factory          # copy database_id into wrangler.jsonc
npx wrangler d1 migrations apply factory --remote

# secrets (never vars)
npx wrangler secret put FACTORY_APP_ID
# GitHub gives PKCS#1 (BEGIN RSA PRIVATE KEY); WebCrypto needs PKCS#8:
openssl pkcs8 -topk8 -inform PEM -outform PEM -nocrypt -in app.pem -out app-pkcs8.pem
npx wrangler secret put FACTORY_APP_PRIVATE_KEY < app-pkcs8.pem
npx wrangler secret put GITHUB_WEBHOOK_SECRET
npx wrangler secret put FACTORY_TOKEN          # bearer for /runs/* and /admin/*
npx wrangler secret put HONEYCOMB_API_KEY      # optional (ingest key)
npx wrangler secret put ALERT_WEBHOOK_URL      # optional, https only (Slack/Discord)

npx wrangler deploy
```

CI (`deploy-control-plane` in `.github/workflows/ci.yml`) auto-migrates and redeploys on pushes to `main` touching `control-plane/**` or `ci.yml` when `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ACCOUNT_ID` are set. Secrets set via `wrangler secret put` are preserved.

The GitHub App must be installed on `<owner>/<target>` (Issues: write, Pull requests: read) and `<owner>/<factory>` (Actions: write). Register the webhook on the target repo:

```bash
gh api repos/<owner>/<target>/hooks -X POST \
  -f name=web -F active=true \
  -f 'config[url]=https://factory-control-plane.<subdomain>.workers.dev/webhooks/github' \
  -f 'config[content_type]=json' -f "config[secret]=$GITHUB_WEBHOOK_SECRET" \
  -f 'events[]=issues' -f 'events[]=pull_request' -f 'events[]=pull_request_review' \
  -f 'events[]=check_suite' -f 'events[]=workflow_run' \
  -f 'events[]=code_scanning_alert' -f 'events[]=dependabot_alert'
```

To append events to an existing hook without replacing the array, use `PATCH` with `add_events[]`.

Vars in `wrangler.jsonc` (non-secret; synced against `factory.config.json` and `factory.yml` by `scripts/check-config-sync.sh`):

| Var | Meaning |
|---|---|
| `TARGET_REPO` / `FACTORY_REPO` | `<owner>/<target>` and `<owner>/<factory>` |
| `TARGET_DEFAULT_BRANCH` | target branch whose deploy triggers `verifier` (`deploy.branch`) |
| `DEPLOY_WORKFLOW_NAME` | target deploy workflow name (`deploy.workflow_name`) |
| `FACTORY_REF` | ref dispatched via `workflow_dispatch` (default `main`) |
| `DAILY_MODEL_CALLS` / `MAX_OPEN_FACTORY_PRS` | quota and open PR cap |
| `HONEYCOMB_DATASET` | Honeycomb dataset for control-plane events |

Operate: `curl -H "Authorization: Bearer $FACTORY_TOKEN" -X POST <url>/admin/pause` (or `/admin/resume`, which also clears `paid_blocked_month`); `curl <url>/status` (HTML in browser).

## Status endpoint

`GET /status` is unauthenticated, returns JSON by default, and renders an HTML table when `Accept` includes `text/html`.

```bash
curl -s $FACTORY_URL/status | jq
```

```json
{
  "paused": false,
  "today": {
    "model_calls": 156,
    "reserved": 0,
    "quota": 400,
    "paid_usd": 0,
    "paid_reserved_usd": 0,
    "paid_cap_usd": 0.5,
    "paid_blocked": false
  },
  "in_flight": [
    {
      "run_id": "builder-202610282230-issue-104",
      "agent": "builder",
      "subject": "issue:104",
      "status": "started",
      "dispatched_at": "...",
      "started_at": "...",
      "workflow_run_url": "..."
    }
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
| `paused` | kill switch (`POST /admin/pause`); while true cron dispatches nothing |
| `today.model_calls` / `reserved` / `quota` | finished calls since 00:00 UTC, in-flight reservations, and `DAILY_MODEL_CALLS` |
| `today.paid_usd` / `paid_reserved_usd` / `paid_cap_usd` / `paid_blocked` | paid-key spend estimate today, in-flight reservation, daily USD cap, and monthly billing-block flag |
| `in_flight` | runs in `dispatched` or `started` state |
| `last_tick` | last cron timestamp and decisions (`null` before first tick) |

Decision kinds in `last_tick.decisions`:
- `dispatch`: `subject` is `issue:N` (`triage`, `builder`, `bug-fixer`), `revise:N` (`builder`/`bug-fixer` revise), `dependabot` (hourly `reviewer`), or the UTC date (`incident-responder`, `security-triage` daily at `06:00` UTC). `security-triage` also dispatches on alert webhooks (max 1/hour).
- `mark_lost`: run exceeded timeout + grace without reporting `finished`; releases reservation and marks `lost`.
- `close_epic`: open `epic` with all `Part of #N` children closed was auto-closed (also runs on `issues` `closed` webhooks).
- `skip`: `reason` is one of `in_flight`, `no_spec`, `quota`, `paid_budget`, `backpressure`, `bugs_first`, or `no_eligible_feature (...)` / `no_eligible_bug (...)` listing up to 10 candidates (`+N more`) with: `has-open-pr`, `needs-human`, `author-not-trusted`, `blocked-by:#N`, `needs-split`, `awaiting-risk`, `awaiting-size`, `triage-cooldown`, `retry-after:<time>` (60m after 1 failure, 180m after 2), or `failure-cap:<time>` (24h cap at 3 failures in 24h, or 7-day cap at 5 non-transient failures in 7d).

Approved `status:plan-review` + `plan:approved` issues resume with `phase ""`, which `gather-inputs.sh phases` resolves to `implement` only (unless the plan is empty or exceeds `max_plan_files`). Revise runs (`revise:N`) dispatch ahead of normal backlog issues, bypassing `backpressure` and `bugs_first`.

## Dashboard

`GET /dashboard[?hours=48&format=json]` is unauthenticated (`Accept: text/html` renders inline-only HTML/CSS/JS; `hours` `1..168`; `Cache-Control: public, max-age=60`; auto-refreshes every 60s). Full `DashboardDoc` JSON schema and the 20-kind blocker taxonomy live in [`../CONTRACTS.md`](../CONTRACTS.md) (`## Control plane HTTP`).

- **Flow board:** top callout for active factory-wide gates (`paused`, `bugs-first`, `backpressure`, `paid-blocked`, `paid-budget`, `quota`), `System & background` strip for non-issue/PR runs, and 4 columns folding live/failed runs into each card: **Intake & Queue**, **Plan & Build**, **Review & Merge**, **Shipped (window)**.
- **Controls & telemetry:** theme (`system`/`light`/`dark`), `All`/`Needs you`/`In flight` filter, auto-refresh, expand/collapse persisted in `localStorage`, copyable CLI commands, plus collapsible `Scheduled` + `Last tick`, `Model calls per day`, `Paid spend`, `Runs by agent`, and `Runs` tables.
- **Data path:** 1 D1 query (≤500 rows) + 3 GitHub list calls (falls back to ledger-only with `github_error`). `buildDashboard` and `dashboardHtml` (`src/dashboard.ts`, `src/dashboard-html.ts`) are pure and tested in `test/dashboard.test.ts`.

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

Tests: `npm test` (vitest). Typecheck: `npm run typecheck`.

## Free-tier limits that matter

- Cron triggers: 1 of 5 free triggers used.
- D1: 100k writes/day, 5M reads/day (a tick writes a handful of rows; ~3 per run).
- Subrequests: **50/invocation**. A tick uses at most 2 GitHub list calls (`maxPages=3`), 0–4 token calls (cached), 1 dispatch per decision, 1 Honeycomb event per decision, and alerts. Do not raise `maxPages` without budgeting.
- Report handlers: 1 extra D1 read per `started`/`finished` report (plus 1 D1 read and 1 Honeycomb event per lost run in a tick).
- CPU: 10 ms/request; JWT signing runs only on token cache misses (~hourly).

## Notes

- `src/config.ts` mirrors per-agent limits from `factory.config.json`; keep them synced via `scripts/check-config-sync.sh`.
- Factory-filed issues need `factory:accepted` (or OWNER/MEMBER/COLLABORATOR author) to pass the author gate.
