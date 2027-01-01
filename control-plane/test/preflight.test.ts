import { describe, expect, it } from "vitest";
import {
  planTick,
  parseDependencies,
  parseParentEpics,
  epicsWithoutOpenChildren,
  closableEpics,
  blockReason,
  candidateQueue,
  urgentBugs,
  failureBackoff,
  reviseCandidates,
  overloadedReviews,
  pendingReviews,
  triageCandidates,
  type TickState,
  type IssueInfo,
  type PRInfo,
  type RecentRun,
} from "../src/preflight";
import { AGENT_SPECS } from "../src/config";

const NOW = new Date("2026-10-21T10:07:00Z");
const issue = (n: number, labels: string[], extra: Partial<IssueInfo> = {}): IssueInfo => ({
  number: n, labels, authorAssociation: "OWNER", body: "", ...extra,
});
const feat = (n: number, extra: string[] = [], o: Partial<IssueInfo> = {}) =>
  issue(n, ["status:backlog", "feature", "risk:low", "size:S", ...extra], o);
const base = (over: Partial<TickState> = {}): TickState => ({
  paused: false,
  quota: { daily: 400, usedToday: 0, reservedInFlight: 0 },
  inFlight: [], recentRuns: [], openPRs: [], openIssues: [],
  agentSpecs: AGENT_SPECS, maxOpenFactoryPrs: 3, unlabeledIssues: [], ...over,
});
const dispatched = (d: ReturnType<typeof planTick>) => d.filter((x) => x.kind === "dispatch") as any[];

describe("planTick", () => {
  it("returns nothing when paused", () => {
    expect(planTick(base({ paused: true, openIssues: [feat(1)] }), NOW)).toEqual([]);
  });
  it("marks stale in-flight lost and frees the agent", () => {
    const d = planTick(base({
      inFlight: [{ runId: "r1", agent: "builder", subject: "issue:1", dispatchedAt: "2026-10-21T08:00:00Z", timeoutMinutes: 60, reservedCalls: 100 }],
      openIssues: [feat(2)],
    }), NOW);
    expect(d[0]).toEqual({ kind: "mark_lost", runId: "r1" });
    expect(dispatched(d)[0].subject).toBe("issue:2");
  });
  it("keeps non-stale in flight and allows one per agent", () => {
    const d = planTick(base({
      inFlight: [{ runId: "r1", agent: "builder", subject: "issue:1", dispatchedAt: "2026-10-21T10:00:00Z", timeoutMinutes: 60 }],
      openIssues: [feat(2)],
    }), NOW);
    expect(dispatched(d)).toHaveLength(0);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "in_flight" });
  });
  it("reserves quota per dispatch", () => {
    const st = base({ quota: { daily: 400, usedToday: 0, reservedInFlight: 0 }, unlabeledIssues: [5], openIssues: [issue(5, []), feat(1)] });
    st.quota = { daily: 110, usedToday: 0, reservedInFlight: 0 }; // triage 20 + builder 100 > 110
    const d = planTick(st, NOW);
    expect(dispatched(d).map((x) => x.agent)).toEqual(["triage"]);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "quota" });
  });
  it("dispatches nothing while the free quota and the paid budget are both gone", () => {
    const st = base({ unlabeledIssues: [5], openIssues: [issue(5, []), feat(1)], paidExhausted: true });
    const d = planTick(st, NOW);
    expect(d.some((x) => x.kind === "dispatch")).toBe(false);
    expect(d).toContainEqual({ kind: "skip", agent: "triage", reason: "paid_budget" });
  });
  it("applies backpressure on open factory PRs", () => {
    const prs = [1, 2, 3].map((n) => ({ number: 10 + n, headRef: `feat/${n}-x`, body: "", author: "app" }));
    const d = planTick(base({ openPRs: prs, openIssues: [feat(9)] }), NOW);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "backpressure" });
  });
  it("does bugs first: urgent bug blocks builder and bug-fixer dispatches", () => {
    const d = planTick(base({ openIssues: [feat(1), issue(2, ["status:backlog", "bug", "priority:1", "size:S"])] }), NOW);
    expect(dispatched(d).map((x) => x.agent)).toEqual(["bug-fixer"]);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "bugs_first" });
  });
  it("an urgent bug waiting on a human does not block the builder", () => {
    const d = planTick(base({ openIssues: [feat(1), issue(2, ["status:backlog", "bug", "priority:1", "size:S", "needs-human"])] }), NOW);
    expect(dispatched(d).map((x) => x.agent)).toEqual(["builder"]);
    expect(d).not.toContainEqual({ kind: "skip", agent: "builder", reason: "bugs_first" });
    expect(d).toContainEqual({ kind: "skip", agent: "bug-fixer", reason: "no_eligible_bug (#2:needs-human)" });
  });
  it("skips bug with an open PR referencing it", () => {
    const d = planTick(base({
      openIssues: [issue(2, ["status:backlog", "bug", "priority:3", "size:S"])],
      openPRs: [{ number: 7, headRef: "fix/2-thing", body: "", author: "a" }],
    }), NOW);
    expect(dispatched(d)).toHaveLength(0);
  });
  it("respects dependency chain", () => {
    expect(parseDependencies("Depends on #1, #2\nBlocked by #3")).toEqual([1, 2, 3]);
    const d = planTick(base({ openIssues: [feat(2, [], { body: "Depends on #1" }), feat(1)] }), NOW);
    expect(dispatched(d)[0].subject).toBe("issue:1");
    const d2 = planTick(base({ openIssues: [feat(2, [], { body: "Depends on #1" }), issue(1, ["status:in-progress"])] }), NOW);
    expect(dispatched(d2)).toHaveLength(0);
    const d3 = planTick(base({ openIssues: [feat(2, [], { body: "Blocked by #99" })] }), NOW); // 99 closed
    expect(dispatched(d3)[0].subject).toBe("issue:2");
  });
  it("orders by priority then number", () => {
    const d = planTick(base({ openIssues: [feat(1, ["priority:3"]), feat(5, ["priority:1"]), feat(4, ["priority:1"])] }), NOW);
    expect(dispatched(d)[0].subject).toBe("issue:4");
  });
  it("applies author gate", () => {
    const stranger = feat(1, [], { authorAssociation: "NONE" });
    expect(dispatched(planTick(base({ openIssues: [stranger] }), NOW))).toHaveLength(0);
    expect(dispatched(planTick(base({ openIssues: [feat(1, ["factory:accepted"], { authorAssociation: "NONE" })] }), NOW))).toHaveLength(1);
    expect(dispatched(planTick(base({ openIssues: [feat(1, ["needs-human"])] }), NOW))).toHaveLength(0);
  });
  it("applies risk gate: unrated waits, risk:high is dispatched", () => {
    const unrated = issue(1, ["status:backlog", "feature", "size:S"]);
    const d = planTick(base({ openIssues: [unrated] }), NOW);
    expect(dispatched(d)).toHaveLength(0);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "no_eligible_feature (#1:awaiting-risk)" });
    const high = issue(1, ["status:backlog", "feature", "risk:high", "size:S"]);
    const dh = dispatched(planTick(base({ openIssues: [high] }), NOW));
    expect(dh).toHaveLength(1);
    expect(dh[0].subject).toBe("issue:1");
  });
  it("resumes a plan-approved feature from status:plan-review, ordered with the backlog", () => {
    const resumed = issue(3, ["status:plan-review", "feature", "risk:high", "size:S", "plan:approved", "priority:1"]);
    const d = planTick(base({ openIssues: [feat(1, ["priority:3"]), feat(2, ["priority:1"]), resumed] }), NOW);
    expect(dispatched(d)[0].subject).toBe("issue:2");
    const d2 = planTick(base({ openIssues: [feat(1, ["priority:3"]), resumed] }), NOW);
    expect(dispatched(d2)[0].subject).toBe("issue:3");
    expect(dispatched(d2)[0].inputs.phase).toBe("");
  });
  it("status:plan-review without plan:approved is not a candidate", () => {
    const parked = issue(1, ["status:plan-review", "feature", "risk:high", "size:S"]);
    const d = planTick(base({ openIssues: [parked] }), NOW);
    expect(dispatched(d)).toHaveLength(0);
    expect(d.filter((x) => x.kind === "skip" && x.agent === "builder")).toHaveLength(0);
  });
  it("a plan-approved resume still honours needs-human", () => {
    const held = issue(1, ["status:plan-review", "feature", "risk:high", "size:S", "plan:approved", "needs-human"]);
    const d = planTick(base({ openIssues: [held] }), NOW);
    expect(dispatched(d)).toHaveLength(0);
    expect(d).toContainEqual({ kind: "skip", agent: "builder", reason: "no_eligible_feature (#1:needs-human)" });
  });
  it("resumes a plan-approved bug via the bug-fixer, and ignores an unapproved one", () => {
    const approved = issue(4, ["status:plan-review", "bug", "size:S", "plan:approved"]);
    const d = dispatched(planTick(base({ openIssues: [approved] }), NOW));
    expect(d.map((x) => x.agent)).toEqual(["bug-fixer"]);
    expect(d[0].subject).toBe("issue:4");
    const parked = issue(4, ["status:plan-review", "bug", "size:S"]);
    expect(dispatched(planTick(base({ openIssues: [parked] }), NOW))).toHaveLength(0);
    const held = issue(4, ["status:plan-review", "bug", "size:S", "plan:approved", "needs-human"]);
    expect(planTick(base({ openIssues: [held] }), NOW)).toContainEqual({ kind: "skip", agent: "bug-fixer", reason: "no_eligible_bug (#4:needs-human)" });
  });
  it("skip reason lists every blocked feature in order", () => {
    const d = planTick(base({
      openIssues: [
        issue(35, ["status:backlog", "feature", "priority:1", "size:S"]),
        feat(100, [], { authorAssociation: "NONE" }),
        feat(106, ["needs-human"]),
        feat(107, [], { body: "Blocked by #106" }),
      ],
    }), NOW);
    expect(d).toContainEqual({
      kind: "skip", agent: "builder",
      reason: "no_eligible_feature (#35:awaiting-risk, #100:author-not-trusted, #106:needs-human, #107:blocked-by:#106)",
    });
  });
  it("skip reason lists every blocked bug", () => {
    const d = planTick(base({
      openIssues: [
        issue(1, ["status:backlog", "bug"], { authorAssociation: "NONE" }),
        issue(2, ["status:backlog", "bug", "needs-human"]),
      ],
    }), NOW);
    expect(d).toContainEqual({ kind: "skip", agent: "bug-fixer", reason: "no_eligible_bug (#1:author-not-trusted, #2:needs-human)" });
  });
  it("skip reason caps at 10 entries with +N more", () => {
    const issues = Array.from({ length: 13 }, (_, i) => feat(i + 1, [], { authorAssociation: "NONE" }));
    const d = planTick(base({ openIssues: issues }), NOW);
    const skip = d.find((x) => x.kind === "skip" && x.agent === "builder") as any;
    expect(skip.reason).toBe(
      `no_eligible_feature (${Array.from({ length: 10 }, (_, i) => `#${i + 1}:author-not-trusted`).join(", ")}, +3 more)`,
    );
  });
  it("triage sweep for unlabeled issues", () => {
    const d = planTick(base({ unlabeledIssues: [8, 3], openIssues: [issue(3, []), issue(8, [])] }), NOW);
    expect(dispatched(d)[0]).toMatchObject({ agent: "triage", subject: "issue:3" });
  });
  it("dependabot reviewer hourly", () => {
    const prs = [
      { number: 7, headRef: "dependabot/npm/y", body: "", author: "app/dependabot" },
      { number: 0, headRef: "dependabot/npm/broken", body: "", author: "app/dependabot", labels: ["needs-human"] },
      { number: 1, headRef: "dependabot/npm/x", body: "", author: "app/dependabot" },
      { number: 3, headRef: "feat/3-x", body: "", author: "app/software-factory-agent-bot" },
    ];
    expect(dispatched(planTick(base({ openPRs: prs }), NOW))[0]).toMatchObject({
      agent: "reviewer", subject: "dependabot", inputs: { pr: "1" },
    });
    const recent = [{ agent: "reviewer", subject: "dependabot", dispatchedAt: "2026-10-21T09:30:00Z", status: "success" }];
    expect(dispatched(planTick(base({ openPRs: prs, recentRuns: recent }), NOW))).toHaveLength(0);
    const old = [{ agent: "reviewer", subject: "dependabot", dispatchedAt: "2026-10-21T09:00:00Z", status: "success" }];
    expect(dispatched(planTick(base({ openPRs: prs, recentRuns: old }), NOW))).toHaveLength(1);
    expect(dispatched(planTick(base({}), NOW))).toHaveLength(0);
  });
  it("incident responder once daily at 06:00 UTC", () => {
    const six = new Date("2026-10-21T06:05:00Z");
    const both = dispatched(planTick(base(), six));
    expect(both.map((d) => d.agent)).toEqual(["incident-responder", "security-triage"]);
    expect(both[0]).toMatchObject({ agent: "incident-responder", subject: "2026-10-21" });
    expect(both[1]).toMatchObject({ agent: "security-triage", subject: "2026-10-21" });
    expect(both[1].inputs.phase).toBe("triage");
    const recent = [{ agent: "incident-responder", subject: "2026-10-21", dispatchedAt: "2026-10-21T06:00:00Z", status: "success" }];
    expect(dispatched(planTick(base({ recentRuns: recent }), six)).map((d) => d.agent)).toEqual(["security-triage"]);
    const secRecent = [{ agent: "security-triage", subject: "2026-10-21", dispatchedAt: "2026-10-21T06:00:00Z", status: "success" }];
    expect(dispatched(planTick(base({ recentRuns: secRecent }), six)).map((d) => d.agent)).toEqual(["incident-responder"]);
    expect(dispatched(planTick(base({ recentRuns: [...recent, ...secRecent] }), six))).toHaveLength(0);
    expect(dispatched(planTick(base(), NOW))).toHaveLength(0);
  });
});

const minAgo = (m: number) => new Date(NOW.getTime() - m * 60_000).toISOString();
const rr = (status: string, minutesAgo: number, subject = "issue:7", agent = "builder"): RecentRun => ({
  agent, subject, status, dispatchedAt: minAgo(minutesAgo),
});

describe("failureBackoff", () => {
  it("is null with no failures", () => {
    expect(failureBackoff("issue:7", [], NOW)).toBeNull();
  });
  it("waits 60 minutes after one failure", () => {
    expect(failureBackoff("issue:7", [rr("failed", 30)], NOW)).toBe("retry-after:2026-10-21T10:37Z");
    expect(failureBackoff("issue:7", [rr("failed", 61)], NOW)).toBeNull();
  });
  it("waits 180 minutes after the latest of two failures", () => {
    expect(failureBackoff("issue:7", [rr("timeout", 300), rr("lost", 120)], NOW)).toBe("retry-after:2026-10-21T11:07Z");
    expect(failureBackoff("issue:7", [rr("failed", 400), rr("failed", 181)], NOW)).toBeNull();
  });
  it("caps at three failures until 24 h after the oldest", () => {
    const r = failureBackoff("issue:7", [rr("failed", 600), rr("failed", 300), rr("failed", 10)], NOW);
    expect(r).toBe("failure-cap:2026-10-22T00:07Z");
  });
  it("a success after the failures resets the count", () => {
    expect(failureBackoff("issue:7", [rr("failed", 200), rr("failed", 190), rr("success", 120, "issue:7", "bug-fixer")], NOW)).toBeNull();
    expect(failureBackoff("issue:7", [rr("failed", 200), rr("success", 120), rr("failed", 30)], NOW)).toBe("retry-after:2026-10-21T10:37Z");
  });
  it("ignores denied, in-flight and other subjects", () => {
    const runs = [rr("denied", 5), rr("started", 5), rr("dispatched", 5), rr("failed", 5, "issue:8")];
    expect(failureBackoff("issue:7", runs, NOW)).toBeNull();
  });
  it("ignores failures older than 24 h (below the 7-day hard cap)", () => {
    expect(failureBackoff("issue:7", [rr("failed", 24 * 60 + 1), rr("failed", 25 * 60), rr("failed", 26 * 60)], NOW)).toBeNull();
  });
  it("caps at 5 non-transient failures spread over 7 days until t0+7d", () => {
    const hAgo = (h: number, stopReason?: string): RecentRun => ({ ...rr("failed", h * 60), ...(stopReason ? { stopReason } : {}) });
    const runs = [hAgo(72), hAgo(60), hAgo(48), hAgo(36), hAgo(25)];
    expect(failureBackoff("issue:7", runs, NOW)).toBe("failure-cap:2026-10-25T10:07Z");
    expect(failureBackoff("issue:7", runs.slice(1), NOW)).toBeNull();
    expect(failureBackoff("issue:7", [hAgo(7 * 24 + 1), ...runs.slice(1)], NOW)).toBeNull();
  });
  it("a success resets the 7-day hard cap", () => {
    const hAgo = (h: number): RecentRun => rr("failed", h * 60);
    const sAgo = (h: number): RecentRun => rr("success", h * 60);
    expect(failureBackoff("issue:7", [hAgo(72), hAgo(60), hAgo(48), hAgo(36), hAgo(25), sAgo(20)], NOW)).toBeNull();
    expect(failureBackoff("issue:7", [hAgo(72), hAgo(60), hAgo(48), hAgo(36), sAgo(20), rr("failed", 30)], NOW)).toBe(
      "retry-after:2026-10-21T10:37Z",
    );
  });
  it("excludes model_overloaded, paid_budget and billing_blocked from the 7-day hard cap but keeps 24h backoff", () => {
    const hAgo = (h: number, stopReason: string): RecentRun => ({ ...rr("failed", h * 60), stopReason });
    const spread = [
      hAgo(72, "model_overloaded"),
      hAgo(60, "paid_budget"),
      hAgo(48, "billing_blocked"),
      hAgo(36, "model_overloaded"),
      hAgo(25, "paid_budget"),
    ];
    expect(failureBackoff("issue:7", spread, NOW)).toBeNull();
    expect(failureBackoff("issue:7", [{ ...rr("failed", 30), stopReason: "model_overloaded" }], NOW)).toBe(
      "retry-after:2026-10-21T10:37Z",
    );
    const day = [
      { ...rr("failed", 600), stopReason: "model_overloaded" },
      { ...rr("failed", 300), stopReason: "paid_budget" },
      { ...rr("failed", 10), stopReason: "billing_blocked" },
    ];
    expect(failureBackoff("issue:7", day, NOW)).toBe("failure-cap:2026-10-22T00:07Z");
  });
  it("counts null/undefined stopReason and timeout/lost statuses toward the 7-day cap and beats 24h retry-after", () => {
    const hAgo = (h: number, status = "failed", stopReason?: string | null): RecentRun => ({
      ...rr(status, h * 60),
      ...(stopReason !== undefined ? { stopReason } : {}),
    });
    const runs = [
      hAgo(6 * 24, "timeout", null),
      hAgo(5 * 24, "lost", undefined),
      hAgo(4 * 24, "failed", null),
      hAgo(2 * 24, "timeout"),
      { ...rr("failed", 30), stopReason: null },
    ];
    expect(failureBackoff("issue:7", runs, NOW)).toBe("failure-cap:2026-10-22T10:07Z");
  });
});

describe("planTick failure backoff", () => {
  it("walks past a backed-off issue to the next candidate", () => {
    const d = planTick(base({ openIssues: [feat(7), feat(8)], recentRuns: [rr("failed", 30)] }), NOW);
    expect(dispatched(d).map((x) => x.subject)).toEqual(["issue:8"]);
  });
  it("redispatches after the backoff", () => {
    const d = planTick(base({ openIssues: [feat(7), feat(8)], recentRuns: [rr("failed", 61)] }), NOW);
    expect(dispatched(d).map((x) => x.subject)).toEqual(["issue:7"]);
  });
  it("reports the reason in the skip when nothing else is eligible", () => {
    const d = planTick(base({ openIssues: [feat(7)], recentRuns: [rr("failed", 30)] }), NOW);
    expect(d.find((x) => x.kind === "skip" && x.agent === "builder")).toEqual({
      kind: "skip", agent: "builder", reason: "no_eligible_feature (#7:retry-after:2026-10-21T10:37Z)",
    });
  });
  it("stops at the cap", () => {
    const d = planTick(base({ openIssues: [feat(7)], recentRuns: [rr("failed", 600), rr("failed", 300), rr("failed", 10)] }), NOW);
    expect(dispatched(d)).toEqual([]);
    expect(JSON.stringify(d)).toContain("#7:failure-cap:2026-10-22T00:07Z");
  });
});

const rpr = (number: number, headRef: string, labels: string[]) => ({ number, headRef, body: "", author: "software-factory-agent-bot[bot]", labels });

describe("reviseCandidates", () => {
  it("filters by label and head, picks the agent by prefix, orders by PR number", () => {
    const openPRs = [
      rpr(30, "fix/9-crash", ["revise:requested"]),
      rpr(20, "feat/7-thing", ["revise:requested"]),
      rpr(21, "feat/8-done", ["revise:requested", "revise:attempted"]),
      rpr(22, "feat/10-none", []),
      rpr(23, "chore/5-x", ["revise:requested"]),
      rpr(24, "feat/nodigits", ["revise:requested"]),
      rpr(25, "feat/11-parked", ["revise:requested", "needs-human"]),
      { ...rpr(26, "feat/12-x", ["revise:requested"]), author: "alice" },
    ];
    expect(reviseCandidates({ openPRs, recentRuns: [] }, NOW)).toEqual([
      { pr: 20, issue: 7, agent: "builder", reason: null },
      { pr: 30, issue: 9, agent: "bug-fixer", reason: null },
    ]);
  });
  it("carries the revise:N backoff reason", () => {
    const openPRs = [rpr(20, "feat/7-thing", ["revise:requested"])];
    const recentRuns = [rr("failed", 30, "revise:7")];
    expect(reviseCandidates({ openPRs, recentRuns }, NOW)[0].reason).toBe("retry-after:2026-10-21T10:37Z");
  });
});

describe("planTick revise", () => {
  const revPR = (n: number, ref: string) => rpr(n, ref, ["revise:requested"]);
  it("revise before new work", () => {
    const d = planTick(base({ openPRs: [revPR(40, "feat/7-thing")], openIssues: [feat(8)] }), NOW);
    expect(dispatched(d)).toHaveLength(1);
    expect(dispatched(d)[0]).toMatchObject({
      agent: "builder", subject: "revise:7", inputs: { issue: "7", pr: "40", phase: "revise" },
    });
    expect(d.filter((x) => x.kind === "skip" && x.agent === "builder")).toEqual([]);
  });
  it("fix PR goes to bug-fixer", () => {
    const d = planTick(base({ openPRs: [revPR(41, "fix/9-crash")] }), NOW);
    expect(dispatched(d).map((x) => [x.agent, x.subject, x.inputs.pr, x.inputs.phase])).toEqual([["bug-fixer", "revise:9", "41", "revise"]]);
  });
  it("revise ignores backpressure", () => {
    const openPRs = [revPR(40, "feat/7-thing"), rpr(41, "feat/8-a", []), rpr(42, "fix/3-b", [])];
    const d = planTick(base({ openPRs, openIssues: [feat(8)], maxOpenFactoryPrs: 3 }), NOW);
    expect(dispatched(d).map((x) => x.subject)).toEqual(["revise:7"]);
  });
  it("backed-off revise falls through to the normal queue", () => {
    const d = planTick(base({ openPRs: [revPR(40, "feat/7-thing")], openIssues: [feat(8)], recentRuns: [rr("failed", 30, "revise:7")] }), NOW);
    expect(dispatched(d).map((x) => x.subject)).toEqual(["issue:8"]);
  });
});

describe("overloadedReviews", () => {
  const pr = (number: number, labels: string[] = []) => ({ number, headRef: `feat/${number}-x`, body: "", author: "app/software-factory-agent-bot", labels });
  const ov = (minutesAgo: number, n = 9): RecentRun => ({ ...rr("failed", minutesAgo, `pr:${n}`, "reviewer"), stopReason: "model_overloaded" });

  it("retries the latest overloaded review after the wait, lowest PR first", () => {
    const state = { openPRs: [pr(9), pr(4)], recentRuns: [ov(61), { ...ov(70, 4) }] };
    expect(overloadedReviews(state, NOW)).toEqual([4, 9]);
    expect(dispatched(planTick(base(state), NOW))[0]).toMatchObject({ agent: "reviewer", subject: "pr:4", inputs: { pr: "4" } });
  });
  it("waits, respects later runs, needs-human, other failures and the cap", () => {
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [ov(30)] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [ov(90), rr("success", 20, "pr:9", "reviewer")] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [pr(9, ["needs-human"])], recentRuns: [ov(90)] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [{ ...rr("failed", 90, "pr:9", "reviewer"), stopReason: "exception" }] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [ov(300), ov(200), ov(100)] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [], recentRuns: [ov(90)] }, NOW)).toEqual([]);
  });
  it("ignores model_overloaded runs older than 26h", () => {
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [ov(27 * 60)] }, NOW)).toEqual([]);
    expect(overloadedReviews({ openPRs: [pr(9)], recentRuns: [ov(30 * 60), ov(28 * 60), ov(90)] }, NOW)).toEqual([9]);
  });
});

describe("pendingReviews", () => {
  const isoAgo = (minutesAgo: number) => new Date(NOW.getTime() - minutesAgo * 60_000).toISOString();
  const pr = (number: number, over: Partial<PRInfo> = {}): PRInfo => ({
    number,
    headRef: `feat/${number}-x`,
    headSha: "sha2",
    body: "",
    author: "software-factory-agent-bot[bot]",
    labels: [],
    isDraft: false,
    updatedAt: isoAgo(15),
    ...over,
  });
  const rev = (minutesAgo: number, over: Partial<RecentRun> = {}): RecentRun => ({
    agent: "reviewer",
    subject: "pr:9",
    dispatchedAt: isoAgo(minutesAgo),
    finishedAt: isoAgo(Math.max(0, minutesAgo - 1)),
    status: "success",
    stopReason: "end_turn",
    headSha: "sha1",
    ...over,
  });

  it("Rule A: recovers PR when headSha changed after grace, at most once per headSha", () => {
    // Dispatches after 10m grace
    expect(pendingReviews({ openPRs: [pr(9, { headSha: "sha2" })], recentRuns: [rev(30, { headSha: "sha1" })] }, NOW)).toEqual([
      { number: 9, headSha: "sha2" },
    ]);
    // Held during 10m grace on updatedAt
    expect(
      pendingReviews({ openPRs: [pr(9, { headSha: "sha2", updatedAt: isoAgo(5) })], recentRuns: [rev(30, { headSha: "sha1" })] }, NOW),
    ).toEqual([]);
    // Held during 10m grace on lastReview when updatedAt is missing
    expect(
      pendingReviews({ openPRs: [pr(9, { headSha: "sha2", updatedAt: null })], recentRuns: [rev(5, { headSha: "sha1" })] }, NOW),
    ).toEqual([]);
    // At-most-once once sha2 is recorded on pr:N
    expect(
      pendingReviews({ openPRs: [pr(9, { headSha: "sha2" })], recentRuns: [rev(30, { headSha: "sha1" }), rev(12, { headSha: "sha2" })] }, NOW),
    ).toEqual([]);
    // At-most-once once sha2 is recorded via dependabot sweep with prNumber
    expect(
      pendingReviews(
        {
          openPRs: [pr(9, { headRef: "dependabot/npm/x", author: "dependabot[bot]", headSha: "sha2" })],
          recentRuns: [rev(30, { subject: "dependabot", prNumber: 9, headSha: "sha2" })],
        },
        NOW,
      ),
    ).toEqual([]);
  });

  it("Rule A: skips draft, in-flight, needs-human (unless merge:blocked), invalid updatedAt grace, and bounds dispatch_failed retries", () => {
    expect(pendingReviews({ openPRs: [pr(9, { isDraft: true })], recentRuns: [rev(30)] }, NOW)).toEqual([]);
    expect(pendingReviews({ openPRs: [pr(9, { headSha: null })], recentRuns: [rev(30)] }, NOW)).toEqual([]);
    expect(pendingReviews({ openPRs: [pr(9, { headSha: "sha2" })], recentRuns: [rev(30, { headSha: null })] }, NOW)).toEqual([]);
    expect(
      pendingReviews({ openPRs: [pr(9)], recentRuns: [rev(30), rev(5, { status: "started", finishedAt: null, headSha: "sha2" })] }, NOW),
    ).toEqual([]);
    // Non-empty invalid updatedAt still enforces grace on lastReview
    expect(
      pendingReviews({ openPRs: [pr(9, { headSha: "sha2", updatedAt: "not-a-date" })], recentRuns: [rev(5, { headSha: "sha1" })] }, NOW),
    ).toEqual([]);
    // dispatch_failed does not mark sha2 reviewed, but backs off 60m -> 180m and caps at 3
    expect(
      pendingReviews(
        { openPRs: [pr(9)], recentRuns: [rev(30, { headSha: "sha1" }), rev(15, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" })] },
        NOW,
      ),
    ).toEqual([]);
    expect(
      pendingReviews(
        { openPRs: [pr(9)], recentRuns: [rev(120, { headSha: "sha1" }), rev(62, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" })] },
        NOW,
      ),
    ).toEqual([{ number: 9, headSha: "sha2" }]);
    expect(
      pendingReviews(
        {
          openPRs: [pr(9)],
          recentRuns: [
            rev(300, { headSha: "sha1" }),
            rev(240, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" }),
            rev(90, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" }),
          ],
        },
        NOW,
      ),
    ).toEqual([]);
    expect(
      pendingReviews(
        {
          openPRs: [pr(9)],
          recentRuns: [
            rev(400, { headSha: "sha1" }),
            rev(300, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" }),
            rev(200, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" }),
            rev(100, { status: "failed", stopReason: "dispatch_failed", headSha: "sha2" }),
          ],
        },
        NOW,
      ),
    ).toEqual([]);
    // Plain needs-human skipped
    expect(pendingReviews({ openPRs: [pr(9, { labels: ["needs-human"] })], recentRuns: [rev(30)] }, NOW)).toEqual([]);
    // merge:blocked + needs-human (#178) recovers once on new SHA, then stops
    const depPr = pr(178, {
      headRef: "dependabot/npm/workers-types",
      author: "dependabot[bot]",
      labels: ["autonomy:lit", "needs-human", "merge:blocked"],
      headSha: "sha2",
    });
    expect(pendingReviews({ openPRs: [depPr], recentRuns: [rev(30, { subject: "pr:178", headSha: "sha1" })] }, NOW)).toEqual([
      { number: 178, headSha: "sha2" },
    ]);
    expect(
      pendingReviews(
        { openPRs: [depPr], recentRuns: [rev(30, { subject: "pr:178", headSha: "sha1" }), rev(12, { subject: "pr:178", headSha: "sha2" })] },
        NOW,
      ),
    ).toEqual([]);
    // Ancient PR with no recent runs is ignored
    expect(pendingReviews({ openPRs: [pr(9)], recentRuns: [] }, NOW)).toEqual([]);
  });

  it("Rule B: recovers revise:attempted factory PR (#180) with no subsequent review, even when prior review has null headSha", () => {
    const pr180 = pr(180, { headRef: "feat/167-schema", labels: ["autonomy:lit", "revise:attempted"], headSha: "sha2" });
    const oldReview = rev(40, { subject: "pr:180", headSha: null });
    const reviseRun: RecentRun = {
      agent: "builder",
      subject: "revise:167",
      dispatchedAt: isoAgo(25),
      finishedAt: isoAgo(20),
      status: "success",
      stopReason: "end_turn",
    };
    expect(pendingReviews({ openPRs: [pr180], recentRuns: [oldReview, reviseRun] }, NOW)).toEqual([{ number: 180, headSha: "sha2" }]);
    // Held if revise finished < 10m ago
    expect(
      pendingReviews({ openPRs: [pr180], recentRuns: [oldReview, { ...reviseRun, finishedAt: isoAgo(5) }] }, NOW),
    ).toEqual([]);
    // Stops once a review was dispatched after revise
    expect(
      pendingReviews({ openPRs: [pr180], recentRuns: [oldReview, reviseRun, rev(12, { subject: "pr:180", headSha: null })] }, NOW),
    ).toEqual([]);
    // Skips needs-human factory PRs for Rule B
    expect(pendingReviews({ openPRs: [{ ...pr180, labels: ["revise:attempted", "needs-human"] }], recentRuns: [oldReview, reviseRun] }, NOW)).toEqual([]);
  });

  it("Rule C: recovers newly implemented factory PR with no subsequent review", () => {
    const pr182 = pr(182, { headRef: "fix/170-bug", headSha: "sha-impl" });
    const implRun: RecentRun = {
      agent: "bug-fixer",
      subject: "issue:170",
      dispatchedAt: isoAgo(30),
      finishedAt: isoAgo(20),
      status: "success",
      stopReason: "end_turn",
    };
    expect(pendingReviews({ openPRs: [pr182], recentRuns: [implRun] }, NOW)).toEqual([{ number: 182, headSha: "sha-impl" }]);
    expect(pendingReviews({ openPRs: [pr182], recentRuns: [implRun, rev(12, { subject: "pr:182", headSha: "sha-impl" })] }, NOW)).toEqual([]);
    // Human-authored PR is ignored by Rule C
    expect(pendingReviews({ openPRs: [{ ...pr182, author: "alice" }], recentRuns: [implRun] }, NOW)).toEqual([]);
    // needs-human, non-success, and triage runs are ignored by Rule C
    expect(pendingReviews({ openPRs: [{ ...pr182, labels: ["needs-human"] }], recentRuns: [implRun] }, NOW)).toEqual([]);
    expect(pendingReviews({ openPRs: [pr182], recentRuns: [{ ...implRun, status: "failed" }] }, NOW)).toEqual([]);
    expect(pendingReviews({ openPRs: [pr182], recentRuns: [{ ...implRun, agent: "triage" }] }, NOW)).toEqual([]);
    // Outside 26h window is ignored
    expect(pendingReviews({ openPRs: [pr182], recentRuns: [{ ...implRun, dispatchedAt: isoAgo(27 * 60) }] }, NOW)).toEqual([]);
  });

  it("planTick prioritizes pendingReviews ahead of dependabot sweep, emits one reviewer decision, and carries headSha", () => {
    const prs = [
      pr(180, { headSha: "sha2" }),
      pr(50, { headRef: "dependabot/npm/x", author: "dependabot[bot]", headSha: "dep-sha" }),
    ];
    const recent: RecentRun[] = [rev(30, { subject: "pr:180", headSha: "sha1" })];
    const d = planTick(base({ openPRs: prs, recentRuns: recent }), NOW);
    const revDecisions = d.filter((x) => "agent" in x && x.agent === "reviewer");
    expect(revDecisions).toHaveLength(1);
    expect(revDecisions[0]).toMatchObject({ kind: "dispatch", agent: "reviewer", subject: "pr:180", inputs: { pr: "180" }, headSha: "sha2" });

    // Dependabot sweep carries headSha when no pending/overloaded reviews exist
    const depOnly = planTick(base({ openPRs: [prs[1]], recentRuns: [] }), NOW);
    expect(dispatched(depOnly)[0]).toMatchObject({ agent: "reviewer", subject: "dependabot", inputs: { pr: "50" }, headSha: "dep-sha" });

    // overloadedReviews carries headSha
    const ovPr = pr(9, { headSha: "ov-sha" });
    const ovRun: RecentRun = { ...rev(90, { subject: "pr:9", status: "failed", stopReason: "model_overloaded", headSha: "ov-sha" }) };
    const ovOnly = planTick(base({ openPRs: [ovPr], recentRuns: [ovRun] }), NOW);
    expect(dispatched(ovOnly)[0]).toMatchObject({ agent: "reviewer", subject: "pr:9", inputs: { pr: "9" }, headSha: "ov-sha" });
  });
});

describe("epic policy and auto-close", () => {
  it("excludes epic-labelled issues from candidateQueue, planTick, and urgentBugs", () => {
    const epicFeature = issue(115, ["status:plan-review", "plan:approved", "enhancement", "risk:high", "epic"]);
    const epicBug = issue(120, ["status:backlog", "bug", "priority:1", "epic"]);
    const normalFeature = feat(104, ["priority:2"]);
    expect(blockReason(epicFeature, new Set([115]))).toBe("epic");
    expect(candidateQueue({ openIssues: [epicFeature, normalFeature], openPRs: [] }, ["feature", "enhancement"], NOW).map((c) => c.issue.number)).toEqual([104]);
    expect(candidateQueue({ openIssues: [epicBug], openPRs: [] }, ["bug"], NOW)).toEqual([]);
    expect(urgentBugs([epicBug])).toEqual([]);
    const d = planTick(base({ openIssues: [epicFeature, epicBug, normalFeature] }), NOW);
    expect(dispatched(d).map((x) => [x.agent, x.subject])).toEqual([["builder", "issue:104"]]);
  });

  it("parseParentEpics matches standalone Part of #N lines only", () => {
    expect(parseParentEpics("Context\n\nPart of #115\n")).toEqual([115]);
    expect(parseParentEpics("Part of: #106\r\nPart of #115\r\n")).toEqual([106, 115]);
    expect(parseParentEpics("this was part of #115 earlier")).toEqual([]);
    expect(parseParentEpics(null)).toEqual([]);
  });

  it("closableEpics finds epics with zero open children and >=1 closed child, ignoring self-refs and unsplit epics", () => {
    const epic115 = issue(115, ["epic", "status:plan-review"], { body: "Part of #115" });
    const epic106 = issue(106, ["epic", "status:plan-review"]);
    const epic200 = issue(200, ["epic"]); // unsplit manual epic: 0 closed children
    const nonEpic = issue(300, ["enhancement"]);
    const openChild109 = issue(109, ["enhancement", "status:backlog"], { body: "Part of #106" });
    const closedChild116 = issue(116, ["enhancement"], { body: "Part of #115" });
    const closedChild117 = issue(117, ["enhancement"], { body: "Part of #115" });
    const closedChild301 = issue(301, ["enhancement"], { body: "Part of #300" });

    const open = [epic115, epic106, epic200, nonEpic, openChild109];
    expect(epicsWithoutOpenChildren(open).map((i) => i.number)).toEqual([115, 200]);
    expect(closableEpics(open, [closedChild117, closedChild116, closedChild301])).toEqual([
      { epic: 115, closedChildren: [116, 117] },
    ]);
  });

  it("planTick emits close_epic decisions (skipped when paused)", () => {
    const epic115 = issue(115, ["epic", "status:plan-review", "plan:approved"]);
    const closed116 = issue(116, ["enhancement"], { body: "Part of #115" });
    const closed117 = issue(117, ["enhancement"], { body: "Part of #115" });
    const d = planTick(base({ openIssues: [epic115], closedIssues: [closed116, closed117] }), NOW);
    expect(d).toEqual([{ kind: "close_epic", epic: 115, closedChildren: [116, 117] }]);
    expect(planTick(base({ paused: true, openIssues: [epic115], closedIssues: [closed116, closed117] }), NOW)).toEqual([]);
  });
});

describe("size:S enforcement and triage refinement", () => {
  it("candidateQueue blocks size:M/L as needs-split (before awaiting-risk) and unsized as awaiting-size (after awaiting-risk), while exempting spikes", () => {
    const mNoRisk = issue(1, ["status:backlog", "feature", "size:M"]);
    const noRiskNoSize = issue(2, ["status:backlog", "feature"]);
    const riskLowNoSize = issue(3, ["status:backlog", "feature", "risk:low"]);
    const spikeNoSize = issue(4, ["status:backlog", "enhancement", "risk:low", "spike"]);
    const readyS = feat(5);
    const q = candidateQueue({ openIssues: [mNoRisk, noRiskNoSize, riskLowNoSize, spikeNoSize, readyS], openPRs: [] }, ["feature", "enhancement"], NOW);
    expect(q.map((c) => [c.issue.number, c.reason])).toEqual([
      [1, "needs-split"],
      [2, "awaiting-risk"],
      [3, "awaiting-size"],
      [4, null],
      [5, null],
    ]);
    const bugM = issue(6, ["status:backlog", "bug", "size:L"]);
    const bugNoSize = issue(7, ["status:backlog", "bug", "priority:1"]);
    const bq = candidateQueue({ openIssues: [bugM, bugNoSize], openPRs: [] }, ["bug"], NOW);
    expect(bq.map((c) => [c.issue.number, c.reason])).toEqual([
      [7, "awaiting-size"],
      [6, "needs-split"],
    ]);
  });

  it("triageCandidates orders unlabeled first, then refinement candidates by priority, skipping ineligible issues and enforcing cooldown/backoff", () => {
    const openIssues = [
      issue(10, ["status:backlog", "feature", "risk:low", "size:M", "priority:2"]),
      issue(11, ["status:backlog", "bug", "priority:1"]),
      issue(12, ["status:backlog", "feature", "size:L", "epic"]),
      issue(13, ["status:backlog", "feature", "size:L", "needs-human"]),
      issue(14, ["status:backlog", "enhancement", "spike"]),
      issue(15, ["status:in-progress", "feature", "size:M"]),
      issue(16, ["status:backlog", "feature", "size:M"], { authorAssociation: "NONE" }),
      issue(17, ["status:backlog", "feature", "size:M"]),
      issue(18, ["feature", "size:L", "priority:3"]),
      issue(19, []),
    ];
    const openPRs = [{ number: 50, headRef: "feat/17-x", body: "", author: "app/bot" }];
    const recentRuns: RecentRun[] = [
      { agent: "triage", subject: "issue:11", status: "success", dispatchedAt: minAgo(30) },
      { agent: "triage", subject: "issue:18", status: "denied", dispatchedAt: minAgo(10) },
    ];
    const cands = triageCandidates({ openIssues, openPRs, recentRuns, unlabeledIssues: [19] }, NOW);
    expect(cands).toEqual([
      { number: 19, kind: "unlabeled", reason: null },
      { number: 11, kind: "awaiting-size", reason: "triage-cooldown" },
      { number: 10, kind: "needs-split", reason: null },
      { number: 18, kind: "needs-split", reason: null },
    ]);
  });

  it("planTick dispatches triage on oversized/unsized issues alongside builder on size:S issues", () => {
    const d = planTick(base({
      openIssues: [
        issue(20, ["status:backlog", "feature", "risk:low", "size:M"]),
        feat(21),
      ],
    }), NOW);
    expect(dispatched(d).map((x) => [x.agent, x.subject])).toEqual([
      ["triage", "issue:20"],
      ["builder", "issue:21"],
    ]);
  });
});
