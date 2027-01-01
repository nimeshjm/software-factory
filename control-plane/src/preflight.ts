// PURE policy: no I/O, no clock reads. Unit-tested in test/preflight.test.ts.

export interface InFlight {
  runId: string;
  agent: string;
  subject: string;
  dispatchedAt: string;
  timeoutMinutes: number;
  reservedCalls?: number;
}
export interface RecentRun {
  agent: string;
  subject: string;
  dispatchedAt: string;
  /** Ledger status: dispatched, started, success, failed, timeout, denied or lost. */
  status: string;
  /** The finished run's stop_reason (null until it reports). */
  stopReason?: string | null;
  prNumber?: number | null;
  finishedAt?: string | null;
  headSha?: string | null;
}
export interface PRInfo {
  number: number;
  headRef: string;
  body: string | null;
  author: string;
  labels?: string[];
  headSha?: string | null;
  isDraft?: boolean;
  updatedAt?: string | null;
}
export interface IssueInfo {
  number: number;
  labels: string[];
  authorAssociation: string;
  body: string | null;
}
export interface TickState {
  paused: boolean;
  quota: { daily: number; usedToday: number; reservedInFlight: number };
  inFlight: InFlight[];
  /** Runs dispatched in the last 7 days (any status); used for failure backoff and hourly/daily cadence. */
  recentRuns?: RecentRun[];
  openPRs: PRInfo[];
  openIssues: IssueInfo[];
  agentSpecs: Record<string, { maxModelCalls: number; timeoutMinutes: number }>;
  maxOpenFactoryPrs: number;
  /** Open issues with no labels at all. */
  unlabeledIssues: number[];
  /** Closed issues (loaded only when an open epic has no open children); used for epic auto-close. */
  closedIssues?: IssueInfo[];
  /** Free quota and paid budget both gone (quota.ts paidExhausted): dispatch nothing, skip reason paid_budget. */
  paidExhausted?: boolean;
}

export interface DispatchInputs {
  run_id: string;
  issue: string;
  pr: string;
  phase: string;
  dry_run: string;
}
export type Decision =
  | { kind: "dispatch"; agent: string; subject: string; inputs: DispatchInputs; reservedCalls: number; headSha?: string | null }
  | { kind: "mark_lost"; runId: string }
  | { kind: "close_epic"; epic: number; closedChildren: number[] }
  | { kind: "skip"; agent: string; reason: string };

const TRUSTED = new Set(["OWNER", "COLLABORATOR", "MEMBER"]);
export const STALE_GRACE_MIN = 10;

export function priorityOf(labels: string[]): number {
  for (const l of labels) {
    const m = /^priority:(\d)$/.exec(l);
    if (m) return Number(m[1]);
  }
  return 9;
}

export function parseDependencies(body: string | null): number[] {
  if (!body) return [];
  const out = new Set<number>();
  const re = /(?:depends\s+on|blocked\s+by)\s*:?\s*((?:#\d+(?:\s*(?:,|and|&)\s*)?)+)/gi;
  for (const m of body.matchAll(re)) {
    for (const n of m[1].matchAll(/#(\d+)/g)) out.add(Number(n[1]));
  }
  return [...out];
}

/** Pure: parent epic issue numbers referenced by a standalone `Part of #N` (or `Part of: #N`) line in an issue body. */
export function parseParentEpics(body: string | null): number[] {
  if (!body) return [];
  const out = new Set<number>();
  for (const m of body.matchAll(/^\s*part\s+of\s*:?\s*#(\d+)\s*$/gim)) {
    out.add(Number(m[1]));
  }
  return [...out];
}

export const MAX_EPIC_CLOSES_PER_TICK = 5;

/** Pure: open issues labelled `epic` that have no other open issue referencing them via `Part of #N`. */
export function epicsWithoutOpenChildren(openIssues: IssueInfo[]): IssueInfo[] {
  const hasOpenChild = new Set<number>();
  for (const i of openIssues) {
    for (const p of parseParentEpics(i.body)) {
      if (p !== i.number) hasOpenChild.add(p);
    }
  }
  return openIssues.filter((i) => i.labels.includes("epic") && !hasOpenChild.has(i.number));
}

/**
 * Pure: open epics ready to auto-close — zero open children and at least one closed child referencing `Part of #N`.
 * Ordered by epic number, capped at MAX_EPIC_CLOSES_PER_TICK.
 */
export function closableEpics(
  openIssues: IssueInfo[],
  closedIssues: IssueInfo[],
): { epic: number; closedChildren: number[] }[] {
  const candidates = epicsWithoutOpenChildren(openIssues);
  if (!candidates.length || !closedIssues.length) return [];
  const closedByParent = new Map<number, number[]>();
  for (const i of closedIssues) {
    for (const p of parseParentEpics(i.body)) {
      if (p === i.number) continue;
      const list = closedByParent.get(p) ?? [];
      list.push(i.number);
      closedByParent.set(p, list);
    }
  }
  const out: { epic: number; closedChildren: number[] }[] = [];
  for (const epic of candidates) {
    const closed = [...new Set(closedByParent.get(epic.number) ?? [])].sort((a, b) => a - b);
    if (closed.length) out.push({ epic: epic.number, closedChildren: closed });
  }
  return out.sort((a, b) => a.epic - b.epic).slice(0, MAX_EPIC_CLOSES_PER_TICK);
}

export const OVERLOAD_WINDOW_MS = 26 * 3600_000;
export const OVERLOAD_RETRY_MIN = 60;
export const OVERLOAD_RETRY_CAP = 3;
export const REVIEW_RECOVERY_GRACE_MIN = 10;
export const REVIEW_RECOVERY_WINDOW_MS = 26 * 3600_000;
export const REVIEW_DISPATCH_FAIL_CAP = 3;

export interface PendingReview {
  number: number;
  headSha: string;
}

/**
 * Pure: open non-draft PRs with a non-empty headSha that have no non-dispatch_failed reviewer run matching
 * that headSha (at most once per headSha, after REVIEW_RECOVERY_GRACE_MIN from updatedAt and triggering run;
 * dispatch_failed attempts for the same PR + headSha back off 60m/180m and stop at REVIEW_DISPATCH_FAIL_CAP):
 *   (a) SHA changed since the last recorded review (non-needs-human PRs, or merge:blocked even with needs-human);
 *   (b) non-needs-human revise:attempted factory PR with a successful builder/bug-fixer revise:<N> run in 26h and no later reviewer run;
 *   (c) non-needs-human factory PR with a successful builder/bug-fixer issue:<N> run in 26h and no later reviewer run.
 * Lowest PR number first.
 */
export function pendingReviews(state: Pick<TickState, "openPRs" | "recentRuns">, now: Date): PendingReview[] {
  const out: PendingReview[] = [];
  const nowMs = now.getTime();
  const graceMs = REVIEW_RECOVERY_GRACE_MIN * 60_000;
  const allRuns = state.recentRuns ?? [];

  for (const p of state.openPRs) {
    if (p.isDraft || !p.headSha) continue;
    const labels = p.labels ?? [];
    const hasNeedsHuman = labels.includes("needs-human");
    const isMergeBlocked = labels.includes("merge:blocked");
    if (hasNeedsHuman && !isMergeBlocked) continue;

    const reviewRuns = allRuns
      .filter(
        (r) =>
          r.agent === "reviewer" &&
          r.stopReason !== "dispatch_failed" &&
          (r.subject === `pr:${p.number}` || r.prNumber === p.number),
      )
      .sort((a, b) => Date.parse(a.dispatchedAt) - Date.parse(b.dispatchedAt));

    if (reviewRuns.some((r) => r.status === "dispatched" || r.status === "started")) continue;
    if (reviewRuns.some((r) => r.headSha === p.headSha)) continue;

    // Bound dispatch_failed retries so persistent dispatch errors cannot alert-storm or starve other PRs.
    const dispatchFailures = allRuns
      .filter(
        (r) =>
          r.agent === "reviewer" &&
          r.stopReason === "dispatch_failed" &&
          (r.subject === `pr:${p.number}` || r.prNumber === p.number) &&
          r.headSha === p.headSha &&
          nowMs - Date.parse(r.dispatchedAt) < REVIEW_RECOVERY_WINDOW_MS,
      )
      .sort((a, b) => Date.parse(a.dispatchedAt) - Date.parse(b.dispatchedAt));
    if (dispatchFailures.length >= REVIEW_DISPATCH_FAIL_CAP) continue;
    if (dispatchFailures.length > 0) {
      const lastFail = dispatchFailures[dispatchFailures.length - 1];
      const waitMin = dispatchFailures.length === 1 ? 60 : 180;
      if (nowMs - Date.parse(lastFail.finishedAt ?? lastFail.dispatchedAt) < waitMin * 60_000) continue;
    }

    const updatedMs = p.updatedAt ? Date.parse(p.updatedAt) : NaN;
    if (Number.isFinite(updatedMs) && nowMs - updatedMs < graceMs) continue;

    // Rule A: SHA changed since the last recorded review.
    const lastReview = reviewRuns[reviewRuns.length - 1];
    if (lastReview?.headSha && lastReview.headSha !== p.headSha) {
      if (!Number.isFinite(updatedMs) && nowMs - Date.parse(lastReview.finishedAt ?? lastReview.dispatchedAt) < graceMs) continue;
      out.push({ number: p.number, headSha: p.headSha });
      continue;
    }

    if (hasNeedsHuman) continue;
    const issue = factoryHeadIssue(p.headRef);
    if (issue === null || !p.author.endsWith("[bot]")) continue;

    // Rule B: post-revise factory PR with no subsequent review.
    if (labels.includes("revise:attempted")) {
      const reviseRuns = allRuns
        .filter(
          (r) =>
            (r.agent === "builder" || r.agent === "bug-fixer") &&
            r.subject === `revise:${issue}` &&
            r.status === "success" &&
            nowMs - Date.parse(r.dispatchedAt) < REVIEW_RECOVERY_WINDOW_MS,
        )
        .sort((a, b) => Date.parse(a.dispatchedAt) - Date.parse(b.dispatchedAt));
      const lastRevise = reviseRuns[reviseRuns.length - 1];
      if (
        lastRevise &&
        nowMs - Date.parse(lastRevise.finishedAt ?? lastRevise.dispatchedAt) >= graceMs &&
        !reviewRuns.some((r) => Date.parse(r.dispatchedAt) >= Date.parse(lastRevise.dispatchedAt))
      ) {
        out.push({ number: p.number, headSha: p.headSha });
        continue;
      }
    }

    // Rule C: post-implement factory PR with no subsequent review.
    const implRuns = allRuns
      .filter(
        (r) =>
          (r.agent === "builder" || r.agent === "bug-fixer") &&
          r.subject === `issue:${issue}` &&
          r.status === "success" &&
          nowMs - Date.parse(r.dispatchedAt) < REVIEW_RECOVERY_WINDOW_MS,
      )
      .sort((a, b) => Date.parse(a.dispatchedAt) - Date.parse(b.dispatchedAt));
    const lastImpl = implRuns[implRuns.length - 1];
    if (
      lastImpl &&
      nowMs - Date.parse(lastImpl.finishedAt ?? lastImpl.dispatchedAt) >= graceMs &&
      !reviewRuns.some((r) => Date.parse(r.dispatchedAt) >= Date.parse(lastImpl.dispatchedAt))
    ) {
      out.push({ number: p.number, headSha: p.headSha });
    }
  }
  return out.sort((a, b) => a.number - b.number);
}

/**
 * Pure: open PRs (not needs-human) whose latest reviewer run (subject `pr:N`) failed with stop_reason
 * model_overloaded at least OVERLOAD_RETRY_MIN ago, with fewer than OVERLOAD_RETRY_CAP such failures in the
 * OVERLOAD_WINDOW_MS (26 h) window; lowest number first. Factory-PR reviews start only on webhooks, so
 * without this a review cut short by a busy free tier waits for the next push, check suite or approval.
 */
export function overloadedReviews(state: Pick<TickState, "openPRs" | "recentRuns">, now: Date): number[] {
  const out: number[] = [];
  const nowMs = now.getTime();
  for (const p of state.openPRs) {
    if ((p.labels ?? []).includes("needs-human")) continue;
    const runs = (state.recentRuns ?? [])
      .filter(
        (r) =>
          r.agent === "reviewer" &&
          r.subject === `pr:${p.number}` &&
          nowMs - Date.parse(r.dispatchedAt) < OVERLOAD_WINDOW_MS,
      )
      .sort((a, b) => Date.parse(a.dispatchedAt) - Date.parse(b.dispatchedAt));
    const last = runs[runs.length - 1];
    if (!last || last.status !== "failed" || last.stopReason !== "model_overloaded") continue;
    if (nowMs - Date.parse(last.dispatchedAt) < OVERLOAD_RETRY_MIN * 60_000) continue;
    if (runs.filter((r) => r.stopReason === "model_overloaded").length >= OVERLOAD_RETRY_CAP) continue;
    out.push(p.number);
  }
  return out.sort((a, b) => a - b);
}

export function isDependabot(author: string): boolean {
  return /dependabot/i.test(author);
}

export function prReferences(pr: PRInfo, issue: number): boolean {
  if (new RegExp(`^(feat|fix)/${issue}(?!\\d)`).test(pr.headRef)) return true;
  return new RegExp(`#${issue}(?!\\d)`).test(pr.body ?? "");
}

/** The issue number in a factory head ref (`feat/N-...` or `fix/N-...`), else null. */
export function factoryHeadIssue(headRef: string): number | null {
  const m = /^(?:feat|fix)\/(\d+)-/.exec(headRef);
  return m ? Number(m[1]) : null;
}

function slug(s: string): string {
  return s.replace(/[^A-Za-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 40);
}

export function makeRunId(agent: string, subject: string, now: Date): string {
  const ts = now.toISOString().replace(/[-:T]/g, "").slice(0, 12);
  return `${agent}-${ts}-${slug(subject)}`;
}

export function blockReason(i: IssueInfo, openNumbers: Set<number>): string | null {
  if (i.labels.includes("epic")) return "epic";
  if (i.labels.includes("needs-human")) return "needs-human";
  if (!TRUSTED.has(i.authorAssociation) && !i.labels.includes("factory:accepted")) return "author-not-trusted";
  const open = parseDependencies(i.body).filter((n) => openNumbers.has(n));
  if (open.length) return `blocked-by:${open.map((n) => `#${n}`).join(",")}`;
  return null;
}

export const BUILDER_TYPES = ["feature", "enhancement"];
export const BUG_TYPES = ["bug"];
export const WORK_TYPES = ["feature", "enhancement", "bug", "chore", "performance"];
export const OVERSIZE_LABELS = ["size:M", "size:L"];
export const TRIAGE_REFINEMENT_COOLDOWN_MIN = 60;

export function hasOversize(labels: string[]): boolean {
  return labels.some((l) => OVERSIZE_LABELS.includes(l));
}

export function hasSize(labels: string[]): boolean {
  return labels.includes("size:S") || hasOversize(labels);
}

/** An issue in the tick's candidate order with the reason it would be passed over (null = dispatchable). */
export interface Candidate {
  issue: IssueInfo;
  reason: string | null;
}

/** An issue in the triage tick order (unlabeled first, then oversized or unsized refinement candidates). */
export interface TriageCandidate {
  number: number;
  kind: "unlabeled" | "needs-split" | "awaiting-size";
  reason: string | null;
}

export const FAILURE_STATUSES = ["failed", "timeout", "lost"];
export const FAILURE_WINDOW_MS = 24 * 3600_000;
export const FAILURE_CAP = 3;
export const HARD_FAILURE_WINDOW_MS = 7 * 24 * 3600_000;
export const HARD_FAILURE_CAP = 5;
export const TRANSIENT_FAILURE_REASONS = ["model_overloaded", "paid_budget", "billing_blocked"];
/** Minutes to wait after the 1st and the 2nd recent failure. */
export const BACKOFF_MIN = [60, 180];

const isoMinute = (ms: number): string => new Date(ms).toISOString().slice(0, 16) + "Z";

/**
 * Pure: per-subject failure backoff. Enforces both a 7-day hard cap (HARD_FAILURE_CAP non-transient
 * failures since the latest success) and the 24 h window (retry after 60 m / 180 m, cap at FAILURE_CAP).
 * Returns `retry-after:<ISO>` while waiting, `failure-cap:<ISO>` at either cap, null when the subject may run.
 */
export function failureBackoff(subject: string, recent: RecentRun[], now: Date): string | null {
  const runs = recent.filter((r) => r.subject === subject);
  const lastSuccess = runs
    .filter((r) => r.status === "success")
    .map((r) => Date.parse(r.dispatchedAt))
    .reduce((a, b) => Math.max(a, b), -Infinity);
  const nowMs = now.getTime();
  const hardFailures = runs
    .filter((r) => FAILURE_STATUSES.includes(r.status) && !TRANSIENT_FAILURE_REASONS.includes(r.stopReason ?? ""))
    .map((r) => Date.parse(r.dispatchedAt))
    .filter((t) => nowMs - t < HARD_FAILURE_WINDOW_MS && t > lastSuccess)
    .sort((a, b) => a - b);
  if (hardFailures.length >= HARD_FAILURE_CAP) {
    return `failure-cap:${isoMinute(hardFailures[0] + HARD_FAILURE_WINDOW_MS)}`;
  }
  const failures = runs
    .filter((r) => FAILURE_STATUSES.includes(r.status))
    .map((r) => Date.parse(r.dispatchedAt))
    .filter((t) => nowMs - t < FAILURE_WINDOW_MS && t > lastSuccess)
    .sort((a, b) => a - b);
  const n = failures.length;
  if (n === 0) return null;
  if (n >= FAILURE_CAP) return `failure-cap:${isoMinute(failures[0] + FAILURE_WINDOW_MS)}`;
  const retryAt = failures[n - 1] + BACKOFF_MIN[n - 1] * 60_000;
  return nowMs < retryAt ? `retry-after:${isoMinute(retryAt)}` : null;
}

/**
 * Pure: the ordered candidate list the tick walks for one agent (builder: feature and enhancement;
 * bug-fixer: bug), with each issue's skip reason. The tick dispatches the first candidate whose
 * reason is null; the dashboard shows the whole list as "what happens next".
 */
export function candidateQueue(
  state: Pick<TickState, "openIssues" | "openPRs" | "recentRuns">,
  types: string[],
  now: Date,
): Candidate[] {
  const openNumbers = new Set(state.openIssues.map((i) => i.number));
  const hasPR = (n: number) => state.openPRs.some((p) => prReferences(p, n));
  const builder = types.includes("feature");
  return state.openIssues
    .filter(
      (i) =>
        !i.labels.includes("epic") &&
        (i.labels.includes("status:backlog") || (i.labels.includes("status:plan-review") && i.labels.includes("plan:approved"))) &&
        i.labels.some((l) => types.includes(l)),
    )
    .sort((a, b) => priorityOf(a.labels) - priorityOf(b.labels) || a.number - b.number)
    .map((issue) => {
      let reason: string | null = hasPR(issue.number) ? "has-open-pr" : blockReason(issue, openNumbers);
      const isSpike = issue.labels.includes("spike");
      if (reason === null && !isSpike && hasOversize(issue.labels)) reason = "needs-split";
      // risk:high is dispatched too: the pipeline stops after the plan and parks the issue in status:plan-review.
      if (builder && reason === null && !issue.labels.includes("risk:low") && !issue.labels.includes("risk:high")) reason = "awaiting-risk";
      if (reason === null && !isSpike && !issue.labels.includes("size:S")) reason = "awaiting-size";
      if (reason === null) reason = failureBackoff(`issue:${issue.number}`, state.recentRuns ?? [], now);
      return { issue, reason };
    });
}

/**
 * Pure: triage candidates in dispatch order — unlabeled issues first (lowest number first), then trusted
 * non-epic/non-spike/non-needs-human backlog items needing split (`size:M`/`size:L`) or sizing (`awaiting-size`).
 */
export function triageCandidates(
  state: Pick<TickState, "openIssues" | "openPRs" | "recentRuns" | "unlabeledIssues">,
  now: Date,
): TriageCandidate[] {
  const recent = state.recentRuns ?? [];
  const unlabeledNums = new Set<number>(state.unlabeledIssues);
  for (const i of state.openIssues) {
    if (i.labels.length === 0) unlabeledNums.add(i.number);
  }
  const out: TriageCandidate[] = [];
  for (const n of [...unlabeledNums].sort((a, b) => a - b)) {
    out.push({
      number: n,
      kind: "unlabeled",
      reason: failureBackoff(`issue:${n}`, recent, now),
    });
  }

  const hasPR = (n: number) => state.openPRs.some((p) => prReferences(p, n));
  const nowMs = now.getTime();
  const refinement: { issue: IssueInfo; kind: "needs-split" | "awaiting-size" }[] = [];
  for (const i of state.openIssues) {
    if (unlabeledNums.has(i.number)) continue;
    const labels = i.labels;
    if (
      labels.includes("epic") ||
      labels.includes("needs-human") ||
      labels.includes("spike") ||
      labels.includes("status:in-progress") ||
      labels.includes("status:in-review") ||
      labels.includes("status:done")
    ) {
      continue;
    }
    if (!TRUSTED.has(i.authorAssociation) && !labels.includes("factory:accepted")) continue;
    if (hasPR(i.number)) continue;

    const hasStatus = labels.some((l) => l.startsWith("status:"));
    const readyStatus = labels.includes("status:backlog") || (labels.includes("status:plan-review") && labels.includes("plan:approved"));
    if (hasOversize(labels) && (!hasStatus || readyStatus)) {
      refinement.push({ issue: i, kind: "needs-split" });
    } else if (!hasSize(labels) && readyStatus && labels.some((l) => WORK_TYPES.includes(l))) {
      refinement.push({ issue: i, kind: "awaiting-size" });
    }
  }

  refinement.sort((a, b) => priorityOf(a.issue.labels) - priorityOf(b.issue.labels) || a.issue.number - b.issue.number);
  for (const r of refinement) {
    const subject = `issue:${r.issue.number}`;
    let reason = failureBackoff(subject, recent, now);
    if (reason === null) {
      const recentTriage = recent.some(
        (run) =>
          run.agent === "triage" &&
          run.subject === subject &&
          run.status !== "denied" &&
          nowMs - Date.parse(run.dispatchedAt) < TRIAGE_REFINEMENT_COOLDOWN_MIN * 60_000,
      );
      if (recentTriage) reason = "triage-cooldown";
    }
    out.push({ number: r.issue.number, kind: r.kind, reason });
  }
  return out;
}

/** An open factory PR waiting for its one revise run, with the reason it would be passed over (null = dispatchable). */
export interface ReviseCandidate {
  pr: number;
  issue: number;
  agent: "builder" | "bug-fixer";
  reason: string | null;
}

/** Pure: open factory PRs labelled revise:requested (and not revise:attempted), by PR number. */
export function reviseCandidates(state: Pick<TickState, "openPRs" | "recentRuns">, now: Date): ReviseCandidate[] {
  const out: ReviseCandidate[] = [];
  for (const p of state.openPRs) {
    const labels = p.labels ?? [];
    const issue = factoryHeadIssue(p.headRef);
    if (issue === null || !labels.includes("revise:requested") || labels.includes("revise:attempted")) continue;
    // Never push to a PR a human parked, nor to a human's PR (the workflow would deny it and the denial is no backoff).
    if (labels.includes("needs-human") || !p.author.endsWith("[bot]")) continue;
    out.push({
      pr: p.number,
      issue,
      agent: p.headRef.startsWith("feat/") ? "builder" : "bug-fixer",
      reason: failureBackoff(`revise:${issue}`, state.recentRuns ?? [], now),
    });
  }
  return out.sort((a, b) => a.pr - b.pr);
}

/** Pure: an open bug at priority 1 or 2 that no human is parked on; while one exists the builder waits (bugs_first). */
export function urgentBugs(issues: IssueInfo[]): IssueInfo[] {
  // A bug parked on a human (needs-human) or split into an epic is nothing an agent acts on directly.
  return issues.filter(
    (i) =>
      !i.labels.includes("epic") &&
      i.labels.includes("bug") &&
      !i.labels.includes("needs-human") &&
      (i.labels.includes("priority:1") || i.labels.includes("priority:2")),
  );
}

export function countFactoryPRs(prs: Pick<PRInfo, "headRef">[]): number {
  return prs.filter((p) => /^(feat|fix)\//.test(p.headRef)).length;
}

const MAX_BLOCKED_LISTED = 10;
// "#35:reason, #100:reason, ... , +N more": every blocked candidate in backlog order, bounded for D1 and the status table.
function formatBlocked(blocked: string[]): string {
  const shown = blocked.slice(0, MAX_BLOCKED_LISTED).join(", ");
  return blocked.length > MAX_BLOCKED_LISTED ? `${shown}, +${blocked.length - MAX_BLOCKED_LISTED} more` : shown;
}

export function planTick(state: TickState, now: Date): Decision[] {
  if (state.paused) return [];
  const decisions: Decision[] = [];
  const nowMs = now.getTime();

  const live: InFlight[] = [];
  let remaining = state.quota.daily - state.quota.usedToday - state.quota.reservedInFlight;
  for (const f of state.inFlight) {
    const deadline = Date.parse(f.dispatchedAt) + (f.timeoutMinutes + STALE_GRACE_MIN) * 60_000;
    if (deadline < nowMs) {
      decisions.push({ kind: "mark_lost", runId: f.runId });
      remaining += f.reservedCalls ?? 0;
    } else live.push(f);
  }
  const busy = new Set(live.map((f) => f.agent));
  const recent = state.recentRuns ?? [];

  for (const c of closableEpics(state.openIssues, state.closedIssues ?? [])) {
    decisions.push({ kind: "close_epic", epic: c.epic, closedChildren: c.closedChildren });
  }

  const dispatch = (
    agent: string,
    subject: string,
    issue: number | null,
    pr: number | null,
    phase: string,
    headSha: string | null = null,
  ): boolean => {
    if (busy.has(agent)) {
      decisions.push({ kind: "skip", agent, reason: "in_flight" });
      return false;
    }
    const spec = state.agentSpecs[agent];
    if (!spec) {
      decisions.push({ kind: "skip", agent, reason: "no_spec" });
      return false;
    }
    if (state.paidExhausted) {
      decisions.push({ kind: "skip", agent, reason: "paid_budget" });
      return false;
    }
    if (spec.maxModelCalls > remaining) {
      decisions.push({ kind: "skip", agent, reason: "quota" });
      return false;
    }
    remaining -= spec.maxModelCalls;
    busy.add(agent);
    decisions.push({
      kind: "dispatch",
      agent,
      subject,
      reservedCalls: spec.maxModelCalls,
      ...(headSha ? { headSha } : {}),
      inputs: {
        run_id: makeRunId(agent, subject, now),
        issue: issue === null ? "" : String(issue),
        pr: pr === null ? "" : String(pr),
        phase,
        dry_run: "false",
      },
    });
    return true;
  };

  // incident-responder: once per day, 06:00 UTC hour window
  if (now.getUTCHours() === 6) {
    const date = now.toISOString().slice(0, 10);
    if (!recent.some((r) => r.agent === "incident-responder" && r.subject === date)) {
      dispatch("incident-responder", date, null, null, "respond");
    }
    // security-triage: same daily window, its own quota reservation
    if (!recent.some((r) => r.agent === "security-triage" && r.subject === date)) {
      dispatch("security-triage", date, null, null, "triage");
    }
  }

  // reviewer: at most one reviewer decision per tick, in priority order:
  // 1) pendingReviews (unreviewed new head / post-revise / post-implement missed by webhooks)
  // 2) overloadedReviews (retry a factory-PR review that stopped model_overloaded)
  // 3) hourly Dependabot sweep (oldest open without needs-human)
  const prByNumber = new Map(state.openPRs.map((p) => [p.number, p]));
  let reviewerTried = false;

  const pending = pendingReviews(state, now);
  if (pending.length) {
    reviewerTried = true;
    dispatch("reviewer", `pr:${pending[0].number}`, null, pending[0].number, "review", pending[0].headSha);
  }

  if (!reviewerTried) {
    const overloaded = overloadedReviews(state, now);
    if (overloaded.length) {
      reviewerTried = true;
      const prNum = overloaded[0];
      dispatch("reviewer", `pr:${prNum}`, null, prNum, "review", prByNumber.get(prNum)?.headSha ?? null);
    }
  }

  if (!reviewerTried) {
    // The reviewer needs a concrete PR: without one it reviews nothing and still spends its model calls.
    // Oldest (lowest number) first; the subject stays "dependabot" so the cadence and lock are per loop, not per PR.
    // needs-human marks a PR the pipeline could not handle (for example a broken lockfile); leave it to the owner.
    const dependabotPRs = state.openPRs
      .filter((p) => isDependabot(p.author) && !(p.labels ?? []).includes("needs-human"))
      .map((p) => p.number);
    if (dependabotPRs.length) {
      const last = recent
        .filter((r) => r.agent === "reviewer" && r.subject === "dependabot")
        .map((r) => Date.parse(r.dispatchedAt))
        .reduce((a, b) => Math.max(a, b), 0);
      if (nowMs - last >= 50 * 60_000) {
        const prNum = Math.min(...dependabotPRs);
        dispatch("reviewer", "dependabot", null, prNum, "review", prByNumber.get(prNum)?.headSha ?? null);
      }
    }
  }

  // triage sweep and size:S refinement
  const triages = triageCandidates(state, now);
  const nextTriage = triages.find((c) => c.reason === null);
  if (nextTriage) {
    dispatch("triage", `issue:${nextTriage.number}`, nextTriage.number, null, "triage");
  }

  // Walk the candidate order until the first dispatchable issue; everything before it is reported as blocked.
  const pick = (queue: Candidate[]): { chosen: IssueInfo | null; blocked: string[] } => {
    const blocked: string[] = [];
    for (const c of queue) {
      if (c.reason === null) return { chosen: c.issue, blocked };
      blocked.push(`#${c.issue.number}:${c.reason}`);
    }
    return { chosen: null, blocked };
  };

  // Revise first: finishing a PR that is already open ignores backpressure and bugs_first, not quota or busy.
  const revises = reviseCandidates(state, now);
  const dispatchRevise = (agent: string): boolean => {
    const r = revises.find((c) => c.agent === agent && c.reason === null);
    return r ? dispatch(agent, `revise:${r.issue}`, r.issue, r.pr, "revise") : false;
  };

  // bug-fixer
  const bugRevised = dispatchRevise("bug-fixer");
  const bugs = bugRevised ? [] : candidateQueue(state, BUG_TYPES, now);
  if (bugs.length) {
    const { chosen, blocked } = pick(bugs);
    if (chosen) dispatch("bug-fixer", `issue:${chosen.number}`, chosen.number, null, "");
    else decisions.push({ kind: "skip", agent: "bug-fixer", reason: `no_eligible_bug (${formatBlocked(blocked)})` });
  }

  // builder
  const featureRevised = dispatchRevise("builder");
  const features = featureRevised ? [] : candidateQueue(state, BUILDER_TYPES, now);
  if (features.length) {
    if (countFactoryPRs(state.openPRs) >= state.maxOpenFactoryPrs) {
      decisions.push({ kind: "skip", agent: "builder", reason: "backpressure" });
    } else if (urgentBugs(state.openIssues).length) {
      decisions.push({ kind: "skip", agent: "builder", reason: "bugs_first" });
    } else {
      const { chosen, blocked } = pick(features);
      if (chosen) dispatch("builder", `issue:${chosen.number}`, chosen.number, null, "");
      else decisions.push({ kind: "skip", agent: "builder", reason: `no_eligible_feature (${formatBlocked(blocked)})` });
    }
  }

  return decisions;
}
