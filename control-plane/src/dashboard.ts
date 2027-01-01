// GET /dashboard: what happened, what is blocked, what happens next. Read-only.
// buildDashboard and dashboardHtml are pure (unit-tested); handleDashboard does the I/O.
import { agentSpec, AGENT_SPECS, dailyPaidCap, dailyQuota, maxOpenFactoryPrs, runPaidCap } from "./config";
import type { GhIssue, GhPR } from "./github";
import { listIssues, listMergeBlockers, listOpenPRs } from "./github";
import {
  BUG_TYPES,
  BUILDER_TYPES,
  candidateQueue,
  reviseCandidates,
  countFactoryPRs,
  failureBackoff,
  HARD_FAILURE_WINDOW_MS,
  isDependabot,
  priorityOf,
  prReferences,
  STALE_GRACE_MIN,
  triageCandidates,
  urgentBugs,
  type IssueInfo,
  type PRInfo,
  type RecentRun,
} from "./preflight";
import { computePaidBudget, computeQuota, isPaused, paidExhausted, utcMonth } from "./quota";
import type { Env, RunRow } from "./types";
import { IN_FLIGHT_STATUSES } from "./types";
import { json, startOfUtcDay } from "./util";
import { AUTO_REFRESH_SECONDS, STORAGE_PREFIX, THEMES, dashboardHtml, issueUrl, prUrl } from "./dashboard-html";

export { AUTO_REFRESH_SECONDS, STORAGE_PREFIX, THEMES, dashboardHtml };

export const DEFAULT_WINDOW_HOURS = 48;
export const MAX_WINDOW_HOURS = 168;
const TICK_MINUTES = 15;
const DEPENDABOT_REVIEW_MINUTES = 60;
const DAILY_HOUR_UTC = 6;

export interface DashboardInput {
  now: Date;
  windowHours: number;
  paused: boolean;
  lastTick: string | null;
  dailyQuota: number;
  maxOpenFactoryPrs: number;
  /** In-flight rows plus every row dispatched or finished inside the window (and today, for quota). */
  runs: RunRow[];
  /** null when GitHub could not be read; the ledger half of the page still renders. */
  openIssues: GhIssue[] | null;
  openPRs: GhPR[] | null;
  /** Issues and pull requests updated since the window start, any state. */
  updatedSince: GhIssue[] | null;
  targetRepo: string;
  githubError: string | null;
  /** Blockers parsed from each `merge:blocked` PR's factory comment, by PR number; null or missing when unreadable. */
  mergeBlockers?: Record<number, string[] | null>;
  /** Daily paid budget (CONTRACTS.md, Daily paid budget); missing = no paid key configured (cap 0). */
  paid?: { cap: number; runCap: number; blocked: boolean };
}

export type BlockKind =
  | "paused"
  | "overdue-run"
  | "stuck-in-progress"
  | "orphan-in-review"
  | "failed-run"
  | "failure-cap"
  | "plan-review"
  | "needs-human"
  | "merge-blocked"
  | "awaiting-risk"
  | "author-not-trusted"
  | "blocked-by"
  | "backoff"
  | "lit-pr"
  | "needs-human-pr"
  | "bugs-first"
  | "backpressure"
  | "quota"
  | "paid-blocked"
  | "paid-budget";

const BLOCK_ORDER: BlockKind[] = [
  "paused", "overdue-run", "stuck-in-progress", "orphan-in-review", "failed-run", "failure-cap", "plan-review", "needs-human",
  "merge-blocked", "awaiting-risk", "author-not-trusted", "blocked-by", "backoff", "lit-pr", "needs-human-pr", "bugs-first", "backpressure", "quota", "paid-blocked", "paid-budget",
];
/** Kinds a human has to act on; the rest clear on their own (a dependency closes, the day rolls over). */
const HUMAN_KINDS = new Set<BlockKind>([
  "paused", "stuck-in-progress", "orphan-in-review", "failed-run", "failure-cap", "plan-review", "needs-human", "merge-blocked", "awaiting-risk",
  "author-not-trusted", "lit-pr", "needs-human-pr", "backpressure", "paid-blocked",
]);

export interface BlockerRunMeta {
  run_id: string;
  agent: string;
  status: string;
  stop_reason: string | null;
  finished_at: string | null;
  url: string | null;
  error: string | null;
}

export interface OpenPRSummary {
  number: number;
  title: string;
  head_ref: string;
  author: string;
  labels: string[];
  is_draft: boolean;
  url: string;
  linked_issue?: number;
  priority?: number;
  state: "needs-human" | "merge-blocked" | "awaiting-approval" | "revise-queued" | "in-review";
}

export interface Blocker {
  kind: BlockKind;
  /** `issue:N`, `pr:N`, `run:<id>` or `factory`. */
  subject: string;
  title: string;
  reason: string;
  /** Plain-English step for a human (set a label, approve a PR), or what it is waiting on. */
  todo: string;
  /** What clears it: a command when one exists, otherwise a sentence. */
  action: string;
  /** Pure runnable CLI command without prose, when one exists (for copy buttons). */
  cmd?: string;
  url: string | null;
  needs_human: boolean;
  /** Raw run error text for `failed-run`; null when the run reported none. */
  detail?: string | null;
  /** Present when this blocker directly causes an active factory-wide gate (`bugs-first` or `backpressure`). */
  blocks_factory?: "bugs-first" | "backpressure";
  /** Open issue number referenced by a PR blocker or run, when known. */
  linked_issue?: number;
  /** Open or referenced PR number for a run blocker, when known. */
  linked_pr?: number;
  /** Priority number (1-8) from the issue or linked issue's `priority:N` label. */
  priority?: number;
  /** True when a `needs-human-pr` also carries `autonomy:lit` (still needs human approval after clearing `needs-human`). */
  also_lit?: boolean;
  /** Underlying run metadata for `failed-run` / `overdue-run` cards so the UI can fold them into entity cards. */
  run?: BlockerRunMeta;
}

export interface RunSummary {
  run_id: string;
  agent: string;
  subject: string;
  trigger: string | null;
  status: string;
  stop_reason: string | null;
  model_calls: number;
  dispatched_at: string;
  started_at: string | null;
  finished_at: string | null;
  duration_min: number | null;
  issue_number: number | null;
  pr_number: number | null;
  workflow_run_url: string | null;
  /** Estimated paid-key spend in USD (0 on the free key or when the run reported none). */
  paid_cost_usd: number;
}

export interface QueueItem {
  number: number;
  title: string;
  eligible: boolean;
  reason: string | null;
  labels: string[];
  url: string | null;
}

export interface DashboardDoc {
  generated_at: string;
  window_hours: number;
  window_start: string;
  target_repo: string;
  paused: boolean;
  today: { model_calls: number; reserved: number; quota: number; remaining: number; resets_at: string };
  in_flight: {
    run_id: string; agent: string; subject: string; status: string; dispatched_at: string; started_at: string | null;
    age_min: number; overdue: boolean; pr_number: number | null; workflow_run_url: string | null;
  }[];
  blocked: Blocker[];
  open_prs: OpenPRSummary[];
  next: {
    next_tick_at: string;
    queue: { agent: string; gate: string | null; items: QueueItem[] }[];
    scheduled: { agent: string; subject: string; at: string | null; note: string }[];
    last_tick: { at: string; decisions: unknown[] } | null;
  };
  happened: {
    runs: RunSummary[];
    counts: Record<string, Record<string, number>>;
    calls_by_day: { day: string; calls: number }[];
    target: {
      closed_issues: { number: number; title: string; closed_at: string; labels: string[]; url: string | null }[];
      merged_prs: { number: number; title: string; merged_at: string; author: string; url: string | null }[];
      closed_prs: { number: number; title: string; closed_at: string; author: string; url: string | null }[];
    };
  };
  /** Estimated paid-key spend (token usage x billing.prices_usd_per_m); the free key costs nothing. */
  costs: {
    today: {
      spent_usd: number; reserved_usd: number; cap_usd: number; remaining_usd: number; run_cap_usd: number;
      blocked: boolean; exhausted: boolean; resets_at: string;
    };
    window_usd: number;
    by_day: { day: string; usd: number }[];
    by_agent: { agent: string; usd: number; runs: number; paid_runs: number }[];
  };
  github_error: string | null;
}

/** USD to 4 decimals for display and JSON; costs are estimates, so more precision only adds noise. */
export const usd4 = (n: number): number => Math.round(n * 10_000) / 10_000;
const paidOf = (r: RunRow): number => (typeof r.paid_cost_usd === "number" && Number.isFinite(r.paid_cost_usd) ? r.paid_cost_usd : 0);

// ------------------------------------------------------------------ helpers

export function clampWindow(raw: string | null): number {
  const n = Number(raw);
  if (!Number.isFinite(n) || n <= 0) return DEFAULT_WINDOW_HOURS;
  return Math.min(MAX_WINDOW_HOURS, Math.max(1, Math.floor(n)));
}

export function nextTickAt(now: Date): Date {
  const ms = TICK_MINUTES * 60_000;
  return new Date(Math.floor(now.getTime() / ms) * ms + ms);
}

function nextDailyAt(now: Date, ranToday: boolean): Date {
  const d = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate(), DAILY_HOUR_UTC));
  if (now.getUTCHours() === DAILY_HOUR_UTC && !ranToday) return nextTickAt(now);
  if (now.getTime() >= d.getTime() + 3600_000 || ranToday) d.setUTCDate(d.getUTCDate() + 1);
  else if (now.getTime() > d.getTime()) return nextTickAt(now);
  return d;
}

function minutesBetween(a: string | null, b: string | null): number | null {
  if (!a || !b) return null;
  const ms = Date.parse(b) - Date.parse(a);
  return Number.isFinite(ms) ? Math.max(0, Math.round(ms / 60_000)) : null;
}

function toIssueInfo(i: GhIssue): IssueInfo {
  return { number: i.number, labels: i.labels, authorAssociation: i.authorAssociation, body: i.body };
}
function toPRInfo(p: GhPR): PRInfo {
  return {
    number: p.number,
    headRef: p.headRef,
    headSha: p.headSha ?? null,
    body: p.body,
    author: p.author,
    labels: p.labels,
    isDraft: p.isDraft,
    updatedAt: p.updatedAt ?? null,
  };
}

function runIssue(r: RunRow): number | null {
  if (r.issue_number) return r.issue_number;
  const m = /^(?:issue|revise):(\d+)$/.exec(r.subject);
  return m ? Number(m[1]) : null;
}

function runPr(r: RunRow): number | null {
  if (r.pr_number) return r.pr_number;
  const m = /^pr:(\d+)$/.exec(r.subject);
  return m ? Number(m[1]) : null;
}

/** Pure: why a run failed, plus what the tick will do about it (same backoff computation as the tick). */
function failedRunReason(r: RunRow, now: Date, recent: RecentRun[], openPrByNum?: Map<number, GhPR>): string {
  const why = (r.error || r.stop_reason || "").replace(/[.\s]+$/, "");
  let s = `Last run ${r.status} at ${r.finished_at ?? "?"}${why ? `: ${why}` : ""}.`;
  const isRevise = /^revise:\d+$/.test(r.subject);
  if (isRevise) {
    const prNum = runPr(r);
    const pr = prNum !== null ? openPrByNum?.get(prNum) : undefined;
    if (pr && (!pr.labels.includes("revise:requested") || pr.labels.includes("revise:attempted") || pr.labels.includes("needs-human"))) {
      return `${s} Revise is already spent or parked on a human; nothing will retry it.`;
    }
  }
  const subject = isRevise ? r.subject : r.issue_number ? `issue:${r.issue_number}` : r.subject;
  const back = /^(issue|revise):/.test(subject) ? failureBackoff(subject, recent, now) : null;
  if (back?.startsWith("retry-after:")) s += ` Retries automatically after ${back.slice(back.indexOf("T") + 1, -1)} UTC.`;
  else if (back?.startsWith("failure-cap:")) s += ` Failure cap: no retry until ${back.slice("failure-cap:".length, -1).replace("T", " ")} UTC.`;
  else if (back === null && /^(issue|revise):/.test(subject)) s += " The backoff is over, so the next tick retries it.";
  else s += " Nothing will retry it.";
  return s;
}

/** One plain-English sentence per block kind: what a human does on GitHub, or what the item is waiting for. */
export function humanTodo(kind: BlockKind, subject: string): string {
  const m = /^(issue|pr|run):(.+)$/.exec(subject);
  const ref = m ? (m[1] === "run" ? "the run" : `${m[1] === "pr" ? "PR" : "issue"} #${m[2]}`) : "it";
  switch (kind) {
    case "paused": return "Resume the factory once whatever made you pause it is fixed.";
    case "overdue-run": return "Wait for the next tick to mark it lost. If the Actions run died, move its issue back to status:backlog.";
    case "stuck-in-progress": return `On ${ref}, swap the label status:in-progress for status:backlog so a tick picks it up again.`;
    case "orphan-in-review": return `Check whether the PR for ${ref} merged. If it did, label it status:done and close it. If not, relabel it status:backlog.`;
    case "failed-run": return "Read the run log. If the failure was transient, relabel the issue status:backlog to retry. If a guard stopped it, fix the cause first.";
    case "failure-cap": return `Read why the last runs on ${ref} failed and fix the cause, then re-run it by hand or wait for the cap to lift.`;
    case "plan-review": return `Read the plan comment on ${ref}. If it looks right, add the label plan:approved.`;
    case "needs-human": return `Do what the factory asked for in the comments on ${ref}, then remove the label needs-human.`;
    case "merge-blocked": return `Read why the merge is blocked on ${ref}. Fix it, or merge it yourself if the blockers are acceptable.`;
    case "awaiting-risk": return `Size ${ref}: add the label risk:low to let the builder go ahead, or risk:high to hold its plan for your review.`;
    case "author-not-trusted": return `Read ${ref}. If the factory should work on it, add the label factory:accepted.`;
    case "blocked-by": return "Nothing to do: it starts when the issues it depends on close.";
    case "backoff": return "Nothing to do: the tick retries it automatically after the backoff.";
    case "lit-pr": return `Review ${ref} and approve it on GitHub. The reviewer agent merges it once checks are green and threads are resolved.`;
    case "needs-human-pr": return `Take over ${ref}: fix it by hand (see the factory comments), then remove the label needs-human.`;
    case "bugs-first": return "Nothing to do unless the bug can wait: label it needs-human to let the builder move on.";
    case "backpressure": return "Merge or close one of the open factory PRs so the builder can start another.";
    case "quota": return "Nothing to do: the daily model-call quota resets at midnight UTC.";
    case "paid-blocked": return "Top up the Gemini prepay balance or raise the spend cap in AI Studio, then resume the factory to use the paid key again.";
    case "paid-budget": return "Nothing to do: the paid budget resets at midnight UTC and the free key's quota around 08:00 UTC.";
  }
}

/** Short hint for a held queue item, keyed by the tick's skip reason. */
export function queueHint(reason: string | null): string {
  if (!reason) return "";
  if (reason === "needs-human") return "you: act, then remove needs-human";
  if (reason === "needs-split") return "waits: triage will split into size:S";
  if (reason === "awaiting-risk") return "you: add risk:low or risk:high";
  if (reason === "awaiting-size") return "waits: triage will size/refine to size:S";
  if (reason === "triage-cooldown") return "waits: triage cooldown";
  if (reason === "author-not-trusted") return "you: add factory:accepted";
  if (reason === "has-open-pr") return "waits: its PR is open";
  if (reason === "revise") return "";
  if (reason.startsWith("blocked-by:")) return "waits: dependency open";
  if (reason.startsWith("retry-after:")) return "waits: retry backoff";
  if (reason.startsWith("failure-cap:")) return "you: check the failed runs";
  return "";
}

// ------------------------------------------------------------------ pure build

export function buildDashboard(input: DashboardInput): DashboardDoc {
  const { now, targetRepo } = input;
  const nowMs = now.getTime();
  const windowStart = new Date(nowMs - input.windowHours * 3600_000).toISOString();
  const q = computeQuota(input.runs, now);
  const remaining = Math.max(0, input.dailyQuota - q.usedToday - q.reservedInFlight);
  const resets = new Date(startOfUtcDay(now));
  resets.setUTCDate(resets.getUTCDate() + 1);
  const edit = (n: number, args: string) => `gh issue edit ${n} -R ${targetRepo} ${args}`;

  // ---- in flight
  const inFlightRows = input.runs.filter((r) => (IN_FLIGHT_STATUSES as string[]).includes(r.status));
  const in_flight = inFlightRows
    .map((r) => {
      const deadline = Date.parse(r.dispatched_at) + (agentSpec(r.agent).timeoutMinutes + STALE_GRACE_MIN) * 60_000;
      return {
        run_id: r.id, agent: r.agent, subject: r.subject, status: r.status, dispatched_at: r.dispatched_at, started_at: r.started_at,
        age_min: minutesBetween(r.dispatched_at, now.toISOString()) ?? 0,
        overdue: deadline < nowMs,
        pr_number: runPr(r),
        workflow_run_url: r.workflow_run_url,
      };
    })
    .sort((a, b) => a.dispatched_at.localeCompare(b.dispatched_at));
  const inFlightIssues = new Set(inFlightRows.map(runIssue).filter((n): n is number => n !== null));
  const inFlightAgents = new Set(inFlightRows.map((r) => r.agent));

  // ---- happened: runs in the window, newest first
  const windowRuns = input.runs
    .filter((r) => r.dispatched_at >= windowStart || (r.finished_at ?? "") >= windowStart || (IN_FLIGHT_STATUSES as string[]).includes(r.status))
    .sort((a, b) => b.dispatched_at.localeCompare(a.dispatched_at));
  const runs: RunSummary[] = windowRuns.map((r) => ({
    run_id: r.id, agent: r.agent, subject: r.subject, trigger: r.trigger, status: r.status, stop_reason: r.stop_reason,
    model_calls: r.model_calls, dispatched_at: r.dispatched_at, started_at: r.started_at, finished_at: r.finished_at,
    duration_min: minutesBetween(r.started_at ?? r.dispatched_at, r.finished_at),
    issue_number: r.issue_number, pr_number: r.pr_number, workflow_run_url: r.workflow_run_url,
    paid_cost_usd: usd4(paidOf(r)),
  }));
  const counts: Record<string, Record<string, number>> = {};
  for (const r of windowRuns) {
    const status = (IN_FLIGHT_STATUSES as string[]).includes(r.status) ? "in_flight" : r.status;
    counts[r.agent] ??= {};
    counts[r.agent][status] = (counts[r.agent][status] ?? 0) + 1;
  }
  const byDay = new Map<string, number>();
  for (let d = new Date(startOfUtcDay(new Date(windowStart))); d.getTime() <= nowMs; d.setUTCDate(d.getUTCDate() + 1)) byDay.set(d.toISOString().slice(0, 10), 0);
  for (const r of windowRuns) {
    if (!r.finished_at || r.finished_at < windowStart) continue;
    const day = r.finished_at.slice(0, 10);
    byDay.set(day, (byDay.get(day) ?? 0) + r.model_calls);
  }
  const calls_by_day = [...byDay.entries()].map(([day, calls]) => ({ day, calls }));

  // ---- costs: paid spend by finish day and by agent, and today's budget
  const usdByDay = new Map([...byDay.keys()].map((day) => [day, 0]));
  const byAgent = new Map<string, { usd: number; runs: number; paid_runs: number }>();
  for (const r of windowRuns) {
    const a = byAgent.get(r.agent) ?? { usd: 0, runs: 0, paid_runs: 0 };
    a.runs += 1;
    const cost = paidOf(r);
    if (cost > 0) a.paid_runs += 1;
    a.usd += cost;
    byAgent.set(r.agent, a);
    if (r.finished_at && r.finished_at >= windowStart) usdByDay.set(r.finished_at.slice(0, 10), (usdByDay.get(r.finished_at.slice(0, 10)) ?? 0) + cost);
  }
  const paidCfg = input.paid ?? { cap: 0, runCap: 0, blocked: false };
  const budget = computePaidBudget(input.runs, now, paidCfg.cap, paidCfg.runCap, paidCfg.blocked);
  const costs: DashboardDoc["costs"] = {
    today: {
      spent_usd: usd4(budget.spentToday), reserved_usd: usd4(budget.reservedInFlight), cap_usd: paidCfg.cap,
      remaining_usd: usd4(Math.max(0, paidCfg.cap - budget.spentToday - budget.reservedInFlight)), run_cap_usd: paidCfg.runCap,
      blocked: paidCfg.blocked, exhausted: paidExhausted(budget),
      resets_at: new Date(Date.parse(startOfUtcDay(now)) + 86_400_000).toISOString(),
    },
    window_usd: usd4([...usdByDay.values()].reduce((a, b) => a + b, 0)),
    by_day: [...usdByDay.entries()].map(([day, usd]) => ({ day, usd: usd4(usd) })),
    by_agent: [...byAgent.entries()].map(([agent, v]) => ({ agent, usd: usd4(v.usd), runs: v.runs, paid_runs: v.paid_runs }))
      .sort((a, b) => b.usd - a.usd || a.agent.localeCompare(b.agent)),
  };

  // ---- happened: target movement
  const since = input.updatedSince ?? [];
  const target = {
    closed_issues: since
      .filter((i) => !i.isPullRequest && i.state === "closed" && (i.closedAt ?? "") >= windowStart)
      .map((i) => ({ number: i.number, title: i.title, closed_at: i.closedAt!, labels: i.labels, url: i.htmlUrl }))
      .sort((a, b) => b.closed_at.localeCompare(a.closed_at)),
    merged_prs: since
      .filter((i) => i.isPullRequest && (i.mergedAt ?? "") >= windowStart)
      .map((i) => ({ number: i.number, title: i.title, merged_at: i.mergedAt!, author: i.author, url: i.htmlUrl }))
      .sort((a, b) => b.merged_at.localeCompare(a.merged_at)),
    closed_prs: since
      .filter((i) => i.isPullRequest && !i.mergedAt && i.state === "closed" && (i.closedAt ?? "") >= windowStart)
      .map((i) => ({ number: i.number, title: i.title, closed_at: i.closedAt!, author: i.author, url: i.htmlUrl }))
      .sort((a, b) => b.closed_at.localeCompare(a.closed_at)),
  };

  const closedPrNums = new Set([
    ...target.merged_prs.map((p) => p.number),
    ...target.closed_prs.map((p) => p.number),
  ]);
  const closedIssueNums = new Set(target.closed_issues.map((i) => i.number));

  // ---- blocked
  const blocked: Blocker[] = [];
  const add = (b: Omit<Blocker, "needs_human" | "todo"> & { needs_human?: boolean; todo?: string }) =>
    blocked.push({ ...b, todo: b.todo ?? humanTodo(b.kind, b.subject), needs_human: b.needs_human ?? HUMAN_KINDS.has(b.kind) });
  if (input.paused) {
    const resumeCmd = 'curl -X POST -H "Authorization: Bearer $FACTORY_TOKEN" $FACTORY_URL/admin/resume';
    add({
      kind: "paused", subject: "factory", title: "Control plane paused", reason: "The kill switch is on: ticks dispatch nothing and webhooks are skipped.",
      action: resumeCmd, cmd: resumeCmd, url: null,
    });
  }
  const inFlightById = new Map(inFlightRows.map((r) => [r.id, r]));
  for (const f of in_flight) {
    if (f.overdue) {
      const raw = inFlightById.get(f.run_id);
      const prNum = raw ? runPr(raw) : null;
      const issueNum = raw ? runIssue(raw) : null;
      add({
        kind: "overdue-run", subject: `run:${f.run_id}`, title: `${f.agent} ${f.subject}`,
        reason: `Dispatched ${f.age_min} min ago and past its timeout without reporting; the next tick marks it lost and frees the agent.`,
        action: "Open the Actions run; if it is still running, wait; if it died, the issue it carried needs status:backlog again.",
        url: f.workflow_run_url,
        ...(prNum !== null ? { linked_pr: prNum } : {}),
        ...(issueNum !== null ? { linked_issue: issueNum } : {}),
        run: {
          run_id: f.run_id, agent: f.agent, status: f.status,
          stop_reason: null, finished_at: null, url: f.workflow_run_url, error: null,
        },
      });
    }
  }
  const issues = input.openIssues ?? [];
  const prs = input.openPRs ?? [];
  const openPrByNum = new Map(prs.map((p) => [p.number, p]));

  // Latest run per subject that ended badly, unless a later run on the same subject succeeded.
  // A manual rerun carries subject manual:<id>, so runs are keyed by their issue, PR, or agent (for manual runs).
  const subjectKey = (r: RunRow) => {
    const issueNum = runIssue(r);
    if (issueNum !== null) return `issue:${issueNum}`;
    const prNum = runPr(r);
    if (prNum !== null) return `pr:${prNum}`;
    if (r.subject.startsWith("manual:")) return `manual:${r.agent}`;
    return r.subject;
  };
  const latestBySubject = new Map<string, RunRow>();
  for (const r of windowRuns) if (!latestBySubject.has(subjectKey(r))) latestBySubject.set(subjectKey(r), r);
  for (const r of latestBySubject.values()) {
    if (r.status === "failed" || r.status === "timeout" || r.status === "lost") {
      const prNum = runPr(r);
      const issueNum = runIssue(r);
      if ((prNum !== null && closedPrNums.has(prNum)) || (issueNum !== null && closedIssueNums.has(issueNum))) continue;
      const isReviseRun = /^revise:\d+$/.test(r.subject);
      const isIssueRun = !isReviseRun && (issueNum !== null || ["builder", "bug-fixer", "triage"].includes(r.agent));
      const isPrRun = !isIssueRun && (prNum !== null || r.agent === "reviewer" || isReviseRun);
      const guardBlocked = Boolean(r.error && /blocked:|protected/.test(r.error));
      const title = r.subject === "dependabot" && prNum !== null ? `${r.agent} pr:${prNum} (dependabot)` : `${r.agent} ${r.subject}`;
      const todo = isReviseRun
        ? prNum !== null
          ? `Read the revise run log and factory comments on PR #${prNum}. Fix the PR by hand, or close it and delete its branch to restart the issue.`
          : "Read the revise run log. Fix the PR by hand, or close it and delete its branch to restart the issue."
        : isIssueRun
          ? humanTodo("failed-run", `run:${r.id}`)
          : isPrRun
            ? "Read the reviewer run log. Fix any guard or check issue on the PR, or approve/merge it by hand."
            : "Read the run log to see why the run stopped.";
      const action = guardBlocked
        ? "A guard blocked it, so a retry fails the same way: fix the cause first (the blocked path or command is named above)."
        : isReviseRun
          ? "Read the revise run log. Revise runs once per PR; fix the PR by hand, or close it and delete its branch to start the issue over."
          : isIssueRun
            ? "Read the run log. A guard stop (quota, latency, context, turns) repeats on retry; a transient GitHub error is cleared by relabelling the issue status:backlog."
            : isPrRun
              ? prNum !== null
                ? `Read the run log, or re-run review manually: gh workflow run reviewer.yml -f pr=${prNum}`
                : "Read the run log and re-run review if needed."
              : "Read the run log and re-run manually if needed.";
      const cmd = isPrRun && !isReviseRun && !guardBlocked && prNum !== null ? `gh workflow run reviewer.yml -f pr=${prNum}` : undefined;
      add({
        kind: "failed-run", subject: `run:${r.id}`, title,
        reason: failedRunReason(r, input.now, input.runs.map((x) => ({ agent: x.agent, subject: x.subject, dispatchedAt: x.dispatched_at, status: x.status, stopReason: x.stop_reason ?? null })), openPrByNum),
        todo,
        action,
        ...(cmd ? { cmd } : {}),
        url: r.workflow_run_url,
        detail: r.error ?? null,
        ...(prNum !== null ? { linked_pr: prNum } : {}),
        ...(issueNum !== null ? { linked_issue: issueNum } : {}),
        run: {
          run_id: r.id, agent: r.agent, status: r.status,
          stop_reason: r.stop_reason ?? null, finished_at: r.finished_at ?? null, url: r.workflow_run_url, error: r.error ?? null,
        },
      });
    }
  }

  const openPRInfos = prs.map(toPRInfo);
  const stateLike = {
    openIssues: issues.map(toIssueInfo),
    openPRs: openPRInfos,
    recentRuns: input.runs.map((r) => ({ agent: r.agent, subject: r.subject, dispatchedAt: r.dispatched_at, status: r.status, stopReason: r.stop_reason ?? null })),
  };
  const titleOf = new Map(issues.map((i) => [i.number, i.title]));
  const issuePriority = (labels: string[]): number | undefined => {
    const p = priorityOf(labels);
    return p < 9 ? p : undefined;
  };
  const urgent = urgentBugs(stateLike.openIssues);
  const urgentNums = new Set(urgent.map((u) => u.number));
  const linkedOpenIssue = (p: GhPR): GhIssue | undefined => {
    const info = toPRInfo(p);
    const matches = issues
      .filter((i) => prReferences(info, i.number))
      .sort((a, b) => priorityOf(a.labels) - priorityOf(b.labels) || a.number - b.number);
    if (!matches.length) return undefined;
    return matches.find((i) => urgentNums.has(i.number)) ?? matches[0];
  };

  for (const i of issues) {
    const url = i.htmlUrl ?? issueUrl(targetRepo, i.number);
    const pri = issuePriority(i.labels);
    const priField = pri !== undefined ? { priority: pri } : {};
    if (i.labels.includes("status:in-progress") && !inFlightIssues.has(i.number)) {
      const c = edit(i.number, "--remove-label status:in-progress --add-label status:backlog");
      add({
        kind: "stuck-in-progress", subject: `issue:${i.number}`, title: i.title,
        reason: "Labelled status:in-progress but no run is in flight on it: a run died without resetting the label, so no tick will pick it up.",
        action: c, cmd: c, url, ...priField,
      });
    }
    if (i.labels.includes("status:in-review") && !openPRInfos.some((p) => prReferences(p, i.number))) {
      const c = `${edit(i.number, "--remove-label status:in-review --add-label status:done")} && gh issue close ${i.number} -R ${targetRepo}`;
      add({
        kind: "orphan-in-review", subject: `issue:${i.number}`, title: i.title,
        reason: "Labelled status:in-review but no open PR references it: the PR merged or closed without the issue moving on.",
        action: `If the PR merged: ${c}; otherwise relabel status:backlog.`, cmd: c,
        url, ...priField,
      });
    }
    if (i.labels.includes("status:plan-review") && !i.labels.includes("plan:approved") && !i.labels.includes("epic")) {
      const c = edit(i.number, "--add-label plan:approved");
      add({
        kind: "plan-review", subject: `issue:${i.number}`, title: i.title,
        reason: "The plan is posted and held for a human (risk:high or the plan asked for one). Nothing happens until it is approved.",
        action: `Read the plan comment, then ${c}`, cmd: c, url, ...priField,
      });
    }
  }

  const queues = [
    { agent: "builder", items: candidateQueue(stateLike, BUILDER_TYPES, now) },
    { agent: "bug-fixer", items: candidateQueue(stateLike, BUG_TYPES, now) },
  ];
  for (const { agent, items } of queues) {
    for (const c of items) {
      const n = c.issue.number;
      const url = issues.find((i) => i.number === n)?.htmlUrl ?? issueUrl(targetRepo, n);
      const title = titleOf.get(n) ?? "";
      const pri = issuePriority(c.issue.labels);
      const priField = pri !== undefined ? { priority: pri } : {};
      if (c.reason === "needs-human") {
        const cmdStr = edit(n, "--remove-label needs-human");
        add({
          kind: "needs-human", subject: `issue:${n}`, title,
          reason: `In the ${agent} backlog but parked on a human (needs-human).`,
          action: `When you have acted: ${cmdStr}`, cmd: cmdStr, url, ...priField,
        });
      } else if (c.reason === "awaiting-risk") {
        const cmdStr = edit(n, "--add-label risk:low");
        add({
          kind: "awaiting-risk", subject: `issue:${n}`, title,
          reason: "Backlog feature with neither risk:low nor risk:high, so the builder cannot size the gate.",
          action: cmdStr + "   # or risk:high to hold the plan for review", cmd: cmdStr, url, ...priField,
        });
      } else if (c.reason === "author-not-trusted") {
        const cmdStr = edit(n, "--add-label factory:accepted");
        add({
          kind: "author-not-trusted", subject: `issue:${n}`, title,
          reason: "Filed by someone who is not a collaborator and not accepted by a human.",
          action: cmdStr, cmd: cmdStr, url, ...priField,
        });
      } else if (c.reason?.startsWith("blocked-by:")) {
        add({
          kind: "blocked-by", subject: `issue:${n}`, title,
          reason: `Depends on open ${c.reason.slice("blocked-by:".length)}; it is picked up once they close.`,
          action: "Nothing to do unless the dependency is wrong in the issue body.", url, ...priField,
        });
      } else if (c.reason?.startsWith("retry-after:")) {
        const cmdStr = `gh workflow run ${agent}.yml -f issue=${n}`;
        add({
          kind: "backoff", subject: `issue:${n}`, title,
          reason: `Its last run failed; the tick retries at ${c.reason.slice("retry-after:".length)} (1 failure: 60 min, 2: 180 min, 3 in 24 h or 5 non-transient in 7 d: stop).`,
          action: `Nothing to do unless you want it now: ${cmdStr}`, cmd: cmdStr, url, ...priField,
        });
      } else if (c.reason?.startsWith("failure-cap:")) {
        const cmdStr = `gh workflow run ${agent}.yml -f issue=${n}`;
        add({
          kind: "failure-cap", subject: `issue:${n}`, title,
          reason: `3+ failed runs in 24 h or 5+ non-transient failures in 7 d; the tick stops retrying until ${c.reason.slice("failure-cap:".length)}. Read the failed runs' stop_reason first.`,
          action: cmdStr, cmd: cmdStr, url, ...priField,
        });
      }
    }
  }

  for (const p of prs) {
    const url = p.htmlUrl ?? prUrl(targetRepo, p.number);
    const linked = linkedOpenIssue(p);
    const linkedPri = linked ? issuePriority(linked.labels) : undefined;
    const prMeta = {
      ...(linked ? { linked_issue: linked.number } : {}),
      ...(linkedPri !== undefined ? { priority: linkedPri } : {}),
    };
    if (p.labels.includes("needs-human")) {
      const alsoLit = p.labels.includes("autonomy:lit");
      const cmdStr = alsoLit
        ? `gh pr edit ${p.number} -R ${targetRepo} --remove-label needs-human && gh pr review ${p.number} -R ${targetRepo} --approve`
        : `gh pr edit ${p.number} -R ${targetRepo} --remove-label needs-human`;
      add({
        kind: "needs-human-pr", subject: `pr:${p.number}`, title: p.title,
        reason: p.labels.includes("revise:attempted")
          ? "revise attempted; a human must take over (see the factory comments on the PR)"
          : "The pipeline could not handle this PR (needs-human); the reviewer skips it.",
        action: `Fix it by hand, then ${cmdStr}`,
        cmd: cmdStr,
        ...(alsoLit
          ? {
              also_lit: true,
              todo: `Take over PR #${p.number}: fix it by hand (see the factory comments), remove needs-human, then approve it on GitHub so the reviewer merges it (autonomy:lit).`,
            }
          : {}),
        url, ...prMeta,
      });
    } else if (p.labels.includes("merge:blocked")) {
      const bl = input.mergeBlockers?.[p.number];
      const cmdStr = `gh pr merge ${p.number} -R ${targetRepo} --squash`;
      add({
        kind: "merge-blocked", subject: `pr:${p.number}`, title: p.title,
        reason: bl?.length
          ? `Approved, but the merge rules block it: ${bl.join("; ")}.`
          : "Approved, but the merge rules block it (see the factory comment on the PR).",
        action: `Fix the blockers, or merge it by hand if you accept them: ${cmdStr}`, cmd: cmdStr, url, ...prMeta,
      });
    } else if (p.labels.includes("autonomy:lit")) {
      const cmdStr = `gh pr review ${p.number} -R ${targetRepo} --approve`;
      add({
        kind: "lit-pr", subject: `pr:${p.number}`, title: p.title,
        reason: `Lit PR (${isDependabot(p.author) ? "dependency bump outside dark paths" : p.headRef}): it merges only after a human APPROVED review with green checks and no open threads.`,
        action: `Review it; an approval dispatches the reviewer, which merges it: ${cmdStr}`, cmd: cmdStr, url, ...prMeta,
      });
    }
  }

  const builderQueue = queues[0].items;
  const factoryPrs = countFactoryPRs(openPRInfos);
  let builderGate: string | null = null;
  if (builderQueue.length) {
    if (factoryPrs >= input.maxOpenFactoryPrs) {
      builderGate = "backpressure";
      const prByNum = new Map(prs.map((p) => [p.number, p]));
      for (const b of blocked) {
        const pm = /^pr:(\d+)$/.exec(b.subject);
        if (pm) {
          const p = prByNum.get(Number(pm[1]));
          if (p && countFactoryPRs([toPRInfo(p)]) > 0) b.blocks_factory ??= "backpressure";
        }
      }
      add({
        kind: "backpressure", subject: "factory", title: `${factoryPrs} open factory PRs (max ${input.maxOpenFactoryPrs})`,
        reason: "The builder stops while this many feat/ or fix/ PRs are open.",
        action: "Merge or close a factory PR.", url: `https://github.com/${targetRepo}/pulls`,
      });
    } else if (urgent.length) {
      builderGate = "bugs_first";
      for (const b of blocked) {
        const im = /^issue:(\d+)$/.exec(b.subject);
        if ((im && urgentNums.has(Number(im[1]))) || (b.linked_issue !== undefined && urgentNums.has(b.linked_issue))) {
          b.blocks_factory = "bugs-first";
        }
      }
      const humanForUrgent = urgent.map((u) =>
        blocked.filter((b) => b.needs_human && (b.subject === `issue:${u.number}` || b.linked_issue === u.number)),
      );
      if (humanForUrgent.every((list) => list.length > 0)) {
        const urgentBlockers = [...new Set(humanForUrgent.flat())].sort(
          (a, b) =>
            BLOCK_ORDER.indexOf(a.kind) - BLOCK_ORDER.indexOf(b.kind)
            || (a.priority ?? 9) - (b.priority ?? 9)
            || a.subject.localeCompare(b.subject),
        );
        const summary = urgentBlockers
          .map((b) =>
            b.subject.startsWith("pr:") && b.linked_issue !== undefined
              ? `PR #${b.subject.slice(3)} for #${b.linked_issue} (${b.kind})`
              : b.subject.startsWith("issue:")
                ? `issue #${b.subject.slice(6)} (${b.kind})`
                : `${b.subject} (${b.kind})`,
          )
          .join(", ");
        add({
          kind: "bugs-first", subject: "factory", title: `Open bug${urgent.length > 1 ? "s" : ""} ${urgent.map((b) => `#${b.number}`).join(", ")} at priority 1 or 2`,
          needs_human: true,
          todo: `The builder is waiting on urgent bugs that need you first: ${summary}. Clear them, or label a bug needs-human to park it.`,
          reason: "Bugs first: the builder waits for features while an urgent bug is open, and every urgent bug currently needs a human.",
          action: urgentBlockers[0].action,
          ...(urgentBlockers[0].cmd ? { cmd: urgentBlockers[0].cmd } : {}),
          url: urgentBlockers[0].url ?? issueUrl(targetRepo, urgent[0].number),
        });
      } else {
        const cmdStr = edit(urgent[0].number, "--add-label needs-human");
        add({
          kind: "bugs-first", subject: "factory", title: `Open bug${urgent.length > 1 ? "s" : ""} ${urgent.map((b) => `#${b.number}`).join(", ")} at priority 1 or 2`,
          reason: "Bugs first: the builder waits for features while an urgent bug is open and not parked on a human.",
          action: "Let the bug-fixer finish, or park the bug: " + cmdStr,
          cmd: cmdStr,
          url: issueUrl(targetRepo, urgent[0].number),
        });
      }
    } else if (inFlightAgents.has("builder")) builderGate = "in_flight";
    else if (builderQueue.some((c) => c.reason === null) && remaining < AGENT_SPECS.builder.maxModelCalls) builderGate = "quota";
  }
  let bugGate: string | null = null;
  const bugQueue = queues[1].items;
  if (bugQueue.length) {
    if (inFlightAgents.has("bug-fixer")) bugGate = "in_flight";
    else if (bugQueue.some((c) => c.reason === null) && remaining < AGENT_SPECS["bug-fixer"].maxModelCalls) bugGate = "quota";
  }
  if (builderGate === "quota" || bugGate === "quota") {
    add({
      kind: "quota", subject: "factory", title: `${remaining} model calls left today`,
      reason: `An eligible issue is waiting but a builder or bug-fixer run reserves ${AGENT_SPECS.builder.maxModelCalls} calls.`,
      action: `Nothing to do: the daily ceiling (${input.dailyQuota}) resets at ${resets.toISOString()}.`, url: null,
    });
  }
  if (costs.today.blocked) {
    const resumeCmd = 'curl -X POST -H "Authorization: Bearer $FACTORY_TOKEN" $FACTORY_URL/admin/resume';
    add({
      kind: "paid-blocked", subject: "factory", title: `Paid Gemini key blocked for ${utcMonth(now)}`,
      reason: "A run hit the prepay balance or the monthly spend cap. Runs continue on the free key only, and stop when its daily quota runs out.",
      action: resumeCmd, cmd: resumeCmd, url: null,
    });
  }
  if (costs.today.exhausted) {
    add({
      kind: "paid-budget", subject: "factory", title: `Paid budget spent: $${costs.today.spent_usd.toFixed(2)} of $${paidCfg.cap.toFixed(2)} today`,
      reason: "A run stopped because the free quota was used up and today's paid budget was too. Ticks dispatch nothing until one of them resets.",
      action: `Nothing to do: the paid budget resets at ${costs.today.resets_at}; raise billing.daily_paid_cap_usd to spend more.`, url: null,
    });
  }
  const subjectNum = (s: string): number => {
    const m = /^(?:issue|pr):(\d+)$/.exec(s);
    return m ? Number(m[1]) : Number.MAX_SAFE_INTEGER;
  };
  blocked.sort(
    (a, b) =>
      BLOCK_ORDER.indexOf(a.kind) - BLOCK_ORDER.indexOf(b.kind)
      || (a.blocks_factory ? 0 : 1) - (b.blocks_factory ? 0 : 1)
      || (a.priority ?? 9) - (b.priority ?? 9)
      || subjectNum(a.subject) - subjectNum(b.subject)
      || a.subject.localeCompare(b.subject),
  );

  // ---- next
  const reviseItems = (agent: string): QueueItem[] =>
    reviseCandidates(stateLike, now)
      .filter((r) => r.agent === agent)
      .map((r) => {
        const p = prs.find((x) => x.number === r.pr);
        return {
          number: r.pr, title: p?.title ?? "", eligible: r.reason === null, reason: r.reason ?? "revise",
          labels: p?.labels ?? [], url: p?.htmlUrl ?? prUrl(targetRepo, r.pr),
        };
      });
  const toItem = (c: { issue: IssueInfo; reason: string | null }): QueueItem => ({
    number: c.issue.number, title: titleOf.get(c.issue.number) ?? "", eligible: c.reason === null, reason: c.reason, labels: c.issue.labels,
    url: issues.find((i) => i.number === c.issue.number)?.htmlUrl ?? issueUrl(targetRepo, c.issue.number),
  });
  const unlabeled = issues.filter((i) => i.labels.length === 0).sort((a, b) => a.number - b.number);
  const issueByNum = new Map(issues.map((i) => [i.number, i]));
  const triageItems: QueueItem[] = triageCandidates(
    { ...stateLike, unlabeledIssues: unlabeled.map((i) => i.number) },
    now,
  ).map((c) => {
    const found = issueByNum.get(c.number);
    return {
      number: c.number,
      title: found?.title ?? "",
      eligible: c.reason === null,
      reason: c.reason ?? (c.kind === "unlabeled" ? null : c.kind),
      labels: found?.labels ?? [],
      url: found?.htmlUrl ?? issueUrl(targetRepo, c.number),
    };
  });
  const queue = [
    { agent: "triage", gate: inFlightAgents.has("triage") ? "in_flight" : null, items: triageItems },
    { agent: "bug-fixer", gate: bugGate, items: [...reviseItems("bug-fixer"), ...bugQueue.map(toItem)] },
    { agent: "builder", gate: builderGate, items: [...reviseItems("builder"), ...builderQueue.map(toItem)] },
  ];

  const scheduled: DashboardDoc["next"]["scheduled"] = [];
  const dependabot = prs.filter((p) => isDependabot(p.author) && !p.labels.includes("needs-human")).map((p) => p.number);
  if (dependabot.length) {
    const last = input.runs
      .filter((r) => r.agent === "reviewer" && r.subject === "dependabot")
      .map((r) => Date.parse(r.dispatched_at))
      .reduce((a, b) => Math.max(a, b), 0);
    const earliest = Math.max(nextTickAt(now).getTime(), last + (DEPENDABOT_REVIEW_MINUTES - 10) * 60_000);
    scheduled.push({
      agent: "reviewer", subject: "dependabot", at: nextTickAt(new Date(earliest - 1)).toISOString(),
      note: `hourly review of the oldest open Dependabot PR, #${Math.min(...dependabot)} (${dependabot.length} open)`,
    });
  }
  const today = now.toISOString().slice(0, 10);
  for (const agent of ["incident-responder", "security-triage"]) {
    const ranToday = input.runs.some((r) => r.agent === agent && r.subject === today);
    scheduled.push({ agent, subject: "daily", at: nextDailyAt(now, ranToday).toISOString(), note: `once a day in the 06:00 UTC tick${ranToday ? " (ran today)" : ""}` });
  }
  scheduled.push({ agent: "verifier", subject: "deploy", at: null, note: "after each successful Deploy of the default branch" });
  scheduled.push({ agent: "reviewer", subject: "pr", at: null, note: "on every factory PR push, check suite and human approval" });

  let last_tick: DashboardDoc["next"]["last_tick"] = null;
  try {
    last_tick = input.lastTick ? JSON.parse(input.lastTick) : null;
  } catch {
    last_tick = null;
  }

  const prState = (p: GhPR): OpenPRSummary["state"] => {
    if (p.labels.includes("needs-human")) return "needs-human";
    if (p.labels.includes("merge:blocked")) return "merge-blocked";
    if (p.labels.includes("revise:requested") && !p.labels.includes("revise:attempted")) return "revise-queued";
    if (p.labels.includes("autonomy:lit")) return "awaiting-approval";
    return "in-review";
  };
  const prStateRank: Record<OpenPRSummary["state"], number> = {
    "needs-human": 0,
    "merge-blocked": 1,
    "awaiting-approval": 2,
    "revise-queued": 3,
    "in-review": 4,
  };
  const open_prs: OpenPRSummary[] = prs
    .map((p) => {
      const linked = linkedOpenIssue(p);
      const linkedPri = linked ? issuePriority(linked.labels) : undefined;
      return {
        number: p.number,
        title: p.title,
        head_ref: p.headRef,
        author: p.author,
        labels: p.labels,
        is_draft: p.isDraft,
        url: p.htmlUrl ?? prUrl(targetRepo, p.number),
        ...(linked ? { linked_issue: linked.number } : {}),
        ...(linkedPri !== undefined ? { priority: linkedPri } : {}),
        state: prState(p),
      };
    })
    .sort((a, b) => prStateRank[a.state] - prStateRank[b.state] || (a.priority ?? 9) - (b.priority ?? 9) || a.number - b.number);

  return {
    generated_at: now.toISOString(),
    window_hours: input.windowHours,
    window_start: windowStart,
    target_repo: targetRepo,
    paused: input.paused,
    today: { model_calls: q.usedToday, reserved: q.reservedInFlight, quota: input.dailyQuota, remaining, resets_at: resets.toISOString() },
    in_flight,
    blocked,
    open_prs,
    next: { next_tick_at: nextTickAt(now).toISOString(), queue, scheduled, last_tick },
    happened: { runs, counts, calls_by_day, target },
    costs,
    github_error: input.githubError,
  };
}

// ------------------------------------------------------------------ I/O

export async function handleDashboard(req: Request, env: Env): Promise<Response> {
  const url = new URL(req.url);
  const now = new Date();
  const windowHours = clampWindow(url.searchParams.get("hours"));
  const since = new Date(now.getTime() - windowHours * 3600_000).toISOString();
  const hardFloor = new Date(now.getTime() - HARD_FAILURE_WINDOW_MS).toISOString();
  const floor = [since, startOfUtcDay(now), hardFloor].sort()[0];
  const [runs, lt, paused, paidBlocked] = await Promise.all([
    env.DB.prepare("SELECT * FROM runs WHERE status IN ('dispatched','started') OR dispatched_at >= ? OR finished_at >= ? ORDER BY dispatched_at DESC LIMIT 500")
      .bind(floor, floor)
      .all<RunRow>(),
    env.DB.prepare("SELECT value FROM config WHERE key = 'last_tick'").first<{ value: string }>(),
    isPaused(env),
    env.DB.prepare("SELECT value FROM config WHERE key = 'paid_blocked_month'").first<{ value: string }>(),
  ]);
  let openIssues: GhIssue[] | null = null;
  let openPRs: GhPR[] | null = null;
  let updatedSince: GhIssue[] | null = null;
  let githubError: string | null = null;
  try {
    // 3 list calls (up to 3 pages each) plus cached token: well inside the 50-subrequest budget.
    [openPRs, openIssues, updatedSince] = await Promise.all([
      listOpenPRs(env, env.TARGET_REPO),
      listIssues(env, env.TARGET_REPO, { state: "open" }),
      listIssues(env, env.TARGET_REPO, { state: "closed", since, includePRs: true }),
    ]);
  } catch (e) {
    githubError = e instanceof Error ? e.message : String(e);
  }
  let mergeBlockers: Record<number, string[] | null> = {};
  if (openPRs) {
    // One comments call per merge:blocked PR (rare); a failed read falls back to the generic reason.
    const labelled = openPRs.filter((p) => p.labels.includes("merge:blocked") && !p.labels.includes("needs-human"));
    const got = await Promise.all(labelled.map((p) => listMergeBlockers(env, env.TARGET_REPO, p.number).catch(() => null)));
    mergeBlockers = Object.fromEntries(labelled.map((p, i) => [p.number, got[i]]));
  }
  const doc = buildDashboard({
    now, windowHours, paused, lastTick: lt?.value ?? null, dailyQuota: dailyQuota(env), maxOpenFactoryPrs: maxOpenFactoryPrs(env),
    runs: runs.results ?? [], openIssues, openPRs, updatedSince, targetRepo: env.TARGET_REPO, githubError, mergeBlockers,
    paid: { cap: dailyPaidCap(env), runCap: runPaidCap(env), blocked: paidBlocked?.value === utcMonth(now) },
  });
  const wantsHtml = url.searchParams.get("format") !== "json" && (req.headers.get("accept") ?? "").includes("text/html");
  const headers = { "cache-control": "public, max-age=60" };
  if (wantsHtml) return new Response(dashboardHtml(doc), { headers: { ...headers, "content-type": "text/html; charset=utf-8" } });
  const res = json(doc);
  res.headers.set("cache-control", headers["cache-control"]);
  return res;
}
