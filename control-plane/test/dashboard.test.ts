import { describe, expect, it } from "vitest";
import {
  AUTO_REFRESH_SECONDS,
  buildDashboard,
  clampWindow,
  dashboardHtml,
  nextTickAt,
  THEMES,
  type DashboardInput,
} from "../src/dashboard";
import type { GhIssue, GhPR } from "../src/github";
import { candidateQueue, planTick, type TickState } from "../src/preflight";
import { AGENT_SPECS } from "../src/config";
import type { RunRow } from "../src/types";

const NOW = new Date("2026-11-12T13:40:00Z");
const REPO = "o/target";

const run = (o: Partial<RunRow>): RunRow => ({
  id: "r", agent: "builder", phase: null, subject: "issue:1", trigger: "cron", issue_number: null, pr_number: null,
  dispatched_at: "2026-11-12T13:30:00Z", started_at: null, finished_at: null, status: "dispatched",
  stop_reason: null, error: null, model_calls: 0, reserved_calls: 0, workflow_run_url: null, ...o,
});
const issue = (number: number, labels: string[], o: Partial<GhIssue> = {}): GhIssue => ({
  number, title: `Issue ${number}`, body: "", labels, authorAssociation: "OWNER", state: "open", author: "owner",
  createdAt: null, updatedAt: null, closedAt: null, htmlUrl: `https://github.com/${REPO}/issues/${number}`, isPullRequest: false, mergedAt: null, ...o,
});
const pr = (number: number, headRef: string, o: Partial<GhPR> = {}): GhPR => ({
  number, title: `PR ${number}`, body: "", author: "app/bot", headRef, labels: [], isDraft: false,
  createdAt: null, updatedAt: null, htmlUrl: `https://github.com/${REPO}/pull/${number}`, ...o,
});
const input = (o: Partial<DashboardInput> = {}): DashboardInput => ({
  now: NOW, windowHours: 48, paused: false, lastTick: null, dailyQuota: 400, maxOpenFactoryPrs: 3,
  runs: [], openIssues: [], openPRs: [], updatedSince: [], targetRepo: REPO, githubError: null, ...o,
});

describe("merge-blocked card", () => {
  const blocked = (o: Partial<DashboardInput>) => buildDashboard(input(o)).blocked;
  it("replaces lit-pr, joins blockers, and sorts before lit-pr", () => {
    const b = blocked({
      openPRs: [pr(88, "dependabot/x", { labels: ["autonomy:lit"] }), pr(136, "feat/1-x", { labels: ["autonomy:lit", "merge:blocked"] })],
      mergeBlockers: { 136: ["CI not green", "diff too large: 400 lines > 300 (lockfiles excluded)"] },
    });
    expect(b.map((x) => [x.kind, x.subject, x.needs_human])).toEqual([["merge-blocked", "pr:136", true], ["lit-pr", "pr:88", true]]);
    expect(b[0].reason).toBe("Approved, but the merge rules block it: CI not green; diff too large: 400 lines > 300 (lockfiles excluded).");
    expect(b[0].action).toBe(`Fix the blockers, or merge it by hand if you accept them: gh pr merge 136 -R ${REPO} --squash`);
    expect(b[0].todo).toBe("Read why the merge is blocked on PR #136. Fix it, or merge it yourself if the blockers are acceptable.");
    expect(b[0].url).toBe(`https://github.com/${REPO}/pull/136`);
  });
  it("falls back when blockers are missing, null or empty", () => {
    const fallback = "Approved, but the merge rules block it (see the factory comment on the PR).";
    const prs = [pr(1, "feat/1-a", { labels: ["merge:blocked"] })];
    expect(blocked({ openPRs: prs })[0].reason).toBe(fallback);
    expect(blocked({ openPRs: prs, mergeBlockers: { 1: null } })[0].reason).toBe(fallback);
    expect(blocked({ openPRs: prs, mergeBlockers: { 1: [] } })[0].reason).toBe(fallback);
  });
  it("needs-human wins over merge:blocked", () => {
    const b = blocked({ openPRs: [pr(2, "feat/2-b", { labels: ["merge:blocked", "needs-human"] })] });
    expect(b.map((x) => x.kind)).toEqual(["needs-human-pr"]);
  });
});

describe("buildDashboard", () => {
  it("quota, window and empty state", () => {
    const d = buildDashboard(input());
    expect(d.today).toEqual({ model_calls: 0, reserved: 0, quota: 400, remaining: 400, resets_at: "2026-11-13T00:00:00.000Z" });
    expect(d.window_start).toBe("2026-11-10T13:40:00.000Z");
    expect(d.next.next_tick_at).toBe("2026-11-12T13:45:00.000Z");
    expect(d.blocked).toEqual([]);
    expect(d.in_flight).toEqual([]);
    expect(d.happened.calls_by_day.map((x) => x.day)).toEqual(["2026-11-10", "2026-11-11", "2026-11-12"]);
    expect(d.next.queue.map((q) => q.agent)).toEqual(["triage", "bug-fixer", "builder"]);
  });

  it("happened: runs in the window, counts, calls per day, target movement", () => {
    const d = buildDashboard(
      input({
        runs: [
          run({ id: "old", status: "success", dispatched_at: "2026-11-09T10:00:00Z", finished_at: "2026-11-09T10:30:00Z", model_calls: 50 }),
          run({ id: "a", agent: "reviewer", subject: "pr:126", status: "success", dispatched_at: "2026-11-12T13:11:00Z", started_at: "2026-11-12T13:11:20Z", finished_at: "2026-11-12T13:12:20Z", model_calls: 12, pr_number: 126, trigger: "webhook:pull_request_review" }),
          run({ id: "b", agent: "bug-fixer", subject: "issue:118", status: "failed", stop_reason: "exception", dispatched_at: "2026-11-11T09:00:00Z", finished_at: "2026-11-11T09:40:00Z", model_calls: 30 }),
          run({ id: "c", agent: "bug-fixer", subject: "issue:118", status: "success", dispatched_at: "2026-11-11T10:00:00Z", finished_at: "2026-11-11T10:40:00Z", model_calls: 35 }),
          run({ id: "f", status: "started", reserved_calls: 100, started_at: "2026-11-12T13:30:40Z", subject: "issue:107", workflow_run_url: "https://gh/run/1" }),
        ],
        updatedSince: [
          issue(118, ["status:done"], { state: "closed", closedAt: "2026-11-12T13:12:30Z" }),
          issue(126, [], { isPullRequest: true, state: "closed", closedAt: "2026-11-12T13:12:00Z", mergedAt: "2026-11-12T13:12:00Z", author: "app/bot" }),
          issue(90, [], { isPullRequest: true, state: "closed", closedAt: "2026-11-12T08:00:00Z", author: "dependabot[bot]" }),
          issue(5, [], { state: "closed", closedAt: "2026-11-01T00:00:00Z" }),
        ],
      }),
    );
    expect(d.happened.runs.map((r) => r.run_id)).toEqual(["f", "a", "c", "b"]);
    expect(d.happened.runs[1].duration_min).toBe(1);
    expect(d.happened.counts).toEqual({ builder: { in_flight: 1 }, reviewer: { success: 1 }, "bug-fixer": { failed: 1, success: 1 } });
    expect(d.happened.calls_by_day).toEqual([{ day: "2026-11-10", calls: 0 }, { day: "2026-11-11", calls: 65 }, { day: "2026-11-12", calls: 12 }]);
    expect(d.today).toMatchObject({ model_calls: 12, reserved: 100, remaining: 288 });
    expect(d.happened.target.closed_issues.map((i) => i.number)).toEqual([118]);
    expect(d.happened.target.merged_prs.map((p) => p.number)).toEqual([126]);
    expect(d.happened.target.closed_prs.map((p) => p.number)).toEqual([90]);
    // the failed 118 run was followed by a success on the same subject, so it is not a blocker
    expect(d.blocked.map((b) => b.kind)).toEqual([]);
    expect(d.in_flight).toEqual([
      expect.objectContaining({ run_id: "f", subject: "issue:107", age_min: 10, overdue: false, workflow_run_url: "https://gh/run/1" }),
    ]);
  });

  it("blocked: every kind, in severity order, with the human flag", () => {
    const d = buildDashboard(
      input({
        paused: true,
        runs: [
          run({ id: "stale", agent: "triage", subject: "issue:3", status: "started", dispatched_at: "2026-11-12T12:00:00Z" }),
          run({ id: "dead", agent: "builder", subject: "issue:50", status: "lost", stop_reason: "timeout_no_report", dispatched_at: "2026-11-12T08:00:00Z", finished_at: "2026-11-12T09:10:00Z" }),
        ],
        openIssues: [
          issue(50, ["feature", "status:in-progress", "risk:low"]),
          issue(60, ["feature", "status:in-review"]),
          issue(116, ["feature", "status:plan-review", "risk:high", "size:S"]),
          issue(117, ["feature", "status:backlog", "needs-human", "risk:low", "size:S"]),
          issue(100, ["feature", "status:backlog", "size:S"]),
          issue(101, ["feature", "status:backlog", "risk:low", "size:S"], { authorAssociation: "NONE" }),
          issue(102, ["feature", "status:backlog", "risk:low", "size:S"], { body: "Depends on #116" }),
          issue(119, ["bug", "status:backlog", "priority:2", "size:S", "needs-human"]),
          issue(125, ["bug", "status:backlog", "priority:2", "size:S"]),
          issue(130, ["feature", "status:backlog", "risk:low", "size:S"]),
        ],
        openPRs: [pr(88, "dependabot/npm_and_yarn/vitest", { author: "dependabot[bot]", labels: ["autonomy:lit"] }), pr(99, "fix/9-x", { labels: ["needs-human"] }), pr(98, "feat/4-y", { labels: ["needs-human", "revise:attempted"] })],
      }),
    );
    expect(d.blocked.map((b) => [b.kind, b.subject, b.needs_human])).toEqual([
      ["paused", "factory", true],
      ["overdue-run", "run:stale", false],
      ["stuck-in-progress", "issue:50", true],
      ["orphan-in-review", "issue:60", true],
      ["failed-run", "run:dead", true],
      ["plan-review", "issue:116", true],
      ["needs-human", "issue:119", true],
      ["needs-human", "issue:117", true],
      ["awaiting-risk", "issue:100", true],
      ["author-not-trusted", "issue:101", true],
      ["blocked-by", "issue:102", false],
      ["lit-pr", "pr:88", true],
      ["needs-human-pr", "pr:98", true],
      ["needs-human-pr", "pr:99", true],
      ["bugs-first", "factory", false],
    ]);
    expect(d.blocked.find((b) => b.subject === "pr:98")?.reason).toBe("revise attempted; a human must take over (see the factory comments on the PR)");
    expect(d.blocked.find((b) => b.subject === "pr:99")?.reason).toContain("could not handle");
    expect(d.blocked.find((b) => b.kind === "stuck-in-progress")?.action).toBe(`gh issue edit 50 -R ${REPO} --remove-label status:in-progress --add-label status:backlog`);
    expect(d.blocked.find((b) => b.kind === "bugs-first")?.title).toBe("Open bug #125 at priority 1 or 2");
    // every blocker carries a plain-English step for a human
    expect(d.blocked.every((b) => b.todo.length > 0)).toBe(true);
    expect(d.blocked.find((b) => b.kind === "awaiting-risk")?.todo).toContain("risk:low");
    expect(d.blocked.find((b) => b.kind === "plan-review")?.todo).toBe("Read the plan comment on issue #116. If it looks right, add the label plan:approved.");
    expect(d.blocked.find((b) => b.kind === "lit-pr")?.todo).toContain("approve it");
    const builder = d.next.queue.find((q) => q.agent === "builder")!;
    expect(builder.gate).toBe("bugs_first");
    expect(builder.items.map((i) => [i.number, i.reason])).toEqual([
      [100, "awaiting-risk"], [101, "author-not-trusted"], [102, "blocked-by:#116"], [117, "needs-human"], [130, null],
    ]);
    const bugs = d.next.queue.find((q) => q.agent === "bug-fixer")!;
    expect(bugs.items.map((i) => [i.number, i.eligible])).toEqual([[119, false], [125, true]]);
    expect(bugs.gate).toBeNull();
  });

  it("a failed builder run puts the issue in backoff, then at the cap", () => {
    const openIssues = [issue(107, ["feature", "status:backlog", "risk:low", "size:S"])];
    const fail = (id: string, at: string) => run({ id, subject: "issue:107", status: "failed", dispatched_at: at });
    const one = buildDashboard(input({ openIssues, runs: [fail("a", "2026-11-12T13:15:00Z")] }));
    const b = one.blocked.find((x) => x.subject === "issue:107" && x.kind === "backoff")!;
    expect(b.needs_human).toBe(false);
    expect(b.reason).toContain("2026-11-12T14:15Z");
    expect(b.action).toBe("Nothing to do unless you want it now: gh workflow run builder.yml -f issue=107");
    const three = buildDashboard(input({
      openIssues,
      runs: [fail("a", "2026-11-12T11:00:00Z"), fail("b", "2026-11-12T12:00:00Z"), fail("c", "2026-11-12T13:15:00Z")],
    }));
    const cap = three.blocked.find((x) => x.kind === "failure-cap")!;
    expect(cap.needs_human).toBe(true);
    expect(cap.reason).toContain("2026-11-13T11:00Z");
    expect(cap.action).toBe("gh workflow run builder.yml -f issue=107");
    expect(three.next.queue.find((q) => q.agent === "builder")!.items[0].reason).toBe("failure-cap:2026-11-13T11:00Z");
  });

  it("5 failures spread across 4 days surface a failure-cap card on a 48h window while keeping happened.runs within 48h", () => {
    const openIssues = [issue(107, ["feature", "status:backlog", "risk:low", "size:S"])];
    const fail = (id: string, at: string) =>
      run({ id, subject: "issue:107", issue_number: 107, status: "failed", stop_reason: "exception", dispatched_at: at, finished_at: at });
    const runs = [
      fail("d1", "2026-11-08T14:00:00Z"),
      fail("d2", "2026-11-09T14:00:00Z"),
      fail("d3", "2026-11-10T10:00:00Z"),
      fail("d4", "2026-11-11T10:00:00Z"),
      fail("d5", "2026-11-12T10:00:00Z"),
    ];
    const d = buildDashboard(input({ windowHours: 48, openIssues, runs }));
    const cap = d.blocked.find((x) => x.kind === "failure-cap")!;
    expect(cap.needs_human).toBe(true);
    expect(cap.reason).toContain("3+ failed runs in 24 h or 5+ non-transient failures in 7 d");
    expect(cap.reason).not.toContain("3 or more failed runs in 24 h");
    expect(cap.reason).toContain("2026-11-15T14:00Z");
    expect(d.next.queue.find((q) => q.agent === "builder")!.items[0].reason).toBe("failure-cap:2026-11-15T14:00Z");
    expect(d.happened.runs.map((r) => r.run_id)).toEqual(["d5", "d4"]);
  });

  it("5 transient failures across >24h do not trigger Failure cap on the failed-run card", () => {
    const tFail = (id: string, at: string, stop_reason: string) =>
      run({ id, subject: "issue:107", issue_number: 107, status: "failed", stop_reason, dispatched_at: at, finished_at: at });
    const runs = [
      tFail("t1", "2026-11-08T14:00:00Z", "model_overloaded"),
      tFail("t2", "2026-11-09T14:00:00Z", "paid_budget"),
      tFail("t3", "2026-11-10T10:00:00Z", "billing_blocked"),
      tFail("t4", "2026-11-11T10:00:00Z", "model_overloaded"),
      tFail("t5", "2026-11-12T10:00:00Z", "paid_budget"),
    ];
    const d = buildDashboard(input({ windowHours: 48, runs }));
    const card = d.blocked.find((x) => x.kind === "failed-run")!;
    expect(card.reason).not.toContain("Failure cap:");
    expect(card.reason).toContain("The backoff is over, so the next tick retries it.");
  });

  describe("failed-run card", () => {
    const failed = (o: Partial<RunRow> = {}) =>
      run({ id: "f1", agent: "bug-fixer", subject: "issue:121", issue_number: 121, status: "failed", stop_reason: "end_turn",
        error: "apply: no commits ahead of main; blocked: edit_file: package.json is protected by the target profile (package.json)",
        dispatched_at: "2026-11-12T13:00:00Z", finished_at: "2026-11-12T13:01:25Z", ...o });
    const card = (runs: RunRow[]) => buildDashboard(input({ runs })).blocked.find((b) => b.kind === "failed-run")!;

    it("says what failed and when the tick retries", () => {
      const c = card([failed()]);
      expect(c.reason).toBe(
        "Last run failed at 2026-11-12T13:01:25Z: apply: no commits ahead of main; blocked: edit_file: package.json is protected by the target profile (package.json). Retries automatically after 14:00 UTC.",
      );
      expect(c.detail).toContain("package.json is protected");
    });

    it("guard text as the action when the error contains blocked:", () => {
      expect(card([failed()]).action).toMatch(/^A guard blocked it, so a retry fails the same way/);
      expect(card([failed({ error: "boom" })]).action).toMatch(/^Read the run log/);
    });

    it("says the next tick retries an issue once its backoff is over", () => {
      const c = card([failed({ dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:01:25Z" })]);
      expect(c.reason).toMatch(/: apply: .*\. The backoff is over, so the next tick retries it\.$/);
      expect(c.reason).not.toContain("Nothing will retry it");
    });

    it("failure cap sentence", () => {
      const runs = [0, 1, 2].map((n) => failed({ id: `f${n}`, dispatched_at: `2026-11-12T0${n + 6}:00:00Z`, finished_at: `2026-11-12T0${n + 6}:05:00Z` }));
      expect(card(runs).reason).toContain("Failure cap: no retry until 2026-11-13 06:00 UTC.");
    });

    it("falls back to stop_reason, then status alone, and says nothing retries non-issue subjects", () => {
      const c = card([failed({ error: null })]);
      expect(c.reason).toContain("failed at 2026-11-12T13:01:25Z: end_turn.");
      expect(c.detail).toBeNull();
      const d = card([failed({ error: null, stop_reason: null, subject: "deploy:1", issue_number: null })]);
      expect(d.reason).toBe("Last run failed at 2026-11-12T13:01:25Z. Nothing will retry it.");
    });
  });

  it("a manual rerun that succeeded clears the failed-run of the cron run on the same issue", () => {
    const d = buildDashboard(
      input({
        runs: [
          run({ id: "cron", subject: "issue:118", issue_number: 118, status: "failed", dispatched_at: "2026-11-11T15:00:00Z", finished_at: "2026-11-11T15:07:00Z" }),
          run({ id: "manual", subject: "manual:manual", issue_number: 118, trigger: "manual", status: "success", dispatched_at: "2026-11-11T15:45:00Z", finished_at: "2026-11-11T15:50:00Z" }),
        ],
      }),
    );
    expect(d.blocked).toEqual([]);
  });

  it("stuck-in-progress is not raised while a run is in flight on the issue", () => {
    const d = buildDashboard(input({ runs: [run({ id: "x", subject: "issue:107", status: "started" })], openIssues: [issue(107, ["feature", "status:in-progress"])] }));
    expect(d.blocked).toEqual([]);
  });

  it("backpressure and quota gates", () => {
    const prs = [1, 2, 3].map((n) => pr(n, `feat/${n}-x`));
    const d = buildDashboard(input({ openPRs: prs, openIssues: [issue(7, ["feature", "status:backlog", "risk:low", "size:S"])] }));
    expect(d.blocked.map((b) => b.kind)).toEqual(["backpressure"]);
    expect(d.next.queue.find((q) => q.agent === "builder")!.gate).toBe("backpressure");

    const q = buildDashboard(
      input({
        runs: [run({ id: "t", agent: "reviewer", subject: "pr:1", status: "success", finished_at: "2026-11-12T10:00:00Z", model_calls: 350 })],
        openIssues: [issue(7, ["feature", "status:backlog", "risk:low", "size:S"])],
      }),
    );
    expect(q.today.remaining).toBe(50);
    expect(q.blocked.map((b) => b.kind)).toEqual(["quota"]);
    expect(q.next.queue.find((x) => x.agent === "builder")!.gate).toBe("quota");
  });

  it("scheduled: dependabot cadence and the daily window", () => {
    const d = buildDashboard(
      input({
        openPRs: [pr(88, "dependabot/a", { author: "dependabot[bot]" }), pr(112, "dependabot/b", { author: "dependabot[bot]" })],
        runs: [run({ id: "dep", agent: "reviewer", subject: "dependabot", status: "success", dispatched_at: "2026-11-12T13:00:00Z", finished_at: "2026-11-12T13:05:00Z" })],
      }),
    );
    const dep = d.next.scheduled.find((s) => s.subject === "dependabot")!;
    expect(dep.at).toBe("2026-11-12T14:00:00.000Z");
    expect(dep.note).toContain("#88");
    expect(d.next.scheduled.find((s) => s.agent === "security-triage")!.at).toBe("2026-11-13T06:00:00.000Z");
    const morning = buildDashboard(input({ now: new Date("2026-11-12T06:03:00Z") }));
    expect(morning.next.scheduled.find((s) => s.agent === "incident-responder")!.at).toBe("2026-11-12T06:15:00.000Z");
    const ran = buildDashboard(input({ now: new Date("2026-11-12T06:03:00Z"), runs: [run({ id: "ir", agent: "incident-responder", subject: "2026-11-12", status: "success", dispatched_at: "2026-11-12T06:00:30Z" })] }));
    expect(ran.next.scheduled.find((s) => s.agent === "incident-responder")!.at).toBe("2026-11-13T06:00:00.000Z");
  });

  it("keeps the ledger half when GitHub is down", () => {
    const d = buildDashboard(input({ openIssues: null, openPRs: null, updatedSince: null, githubError: "installation lookup failed: 401", runs: [run({ id: "x", status: "started" })] }));
    expect(d.github_error).toBe("installation lookup failed: 401");
    expect(d.in_flight).toHaveLength(1);
    expect(d.next.queue.every((q) => q.items.length === 0)).toBe(true);
  });

  it("queue order matches what planTick dispatches", () => {
    const openIssues = [issue(2, ["feature", "status:backlog", "risk:low", "size:S", "priority:3"]), issue(9, ["feature", "status:backlog", "risk:low", "size:S", "priority:1"]), issue(4, ["feature", "status:backlog", "size:S"])];
    const d = buildDashboard(input({ openIssues }));
    const first = d.next.queue.find((q) => q.agent === "builder")!.items.find((i) => i.eligible)!;
    const state: TickState = {
      paused: false, quota: { daily: 400, usedToday: 0, reservedInFlight: 0 }, inFlight: [], recentRuns: [], openPRs: [],
      openIssues: openIssues.map((i) => ({ number: i.number, labels: i.labels, authorAssociation: i.authorAssociation, body: i.body })),
      agentSpecs: AGENT_SPECS, maxOpenFactoryPrs: 3, unlabeledIssues: [],
    };
    const dispatched = planTick(state, NOW).find((x) => x.kind === "dispatch") as any;
    expect(dispatched.subject).toBe(`issue:${first.number}`);
    expect(first.number).toBe(9);
    expect(candidateQueue(state, ["feature", "enhancement"], NOW).map((c) => c.issue.number)).toEqual([9, 2, 4]);
  });

  it("revise candidates lead the queue row and match the dispatch", () => {
    const openIssues = [issue(2, ["feature", "status:backlog", "risk:low", "size:S"])];
    const bot = "software-factory-agent-bot[bot]";
    const openPRs = [pr(40, "feat/7-thing", { author: bot, labels: ["revise:requested"], title: "Thing" }), pr(41, "fix/9-x", { author: bot, labels: ["revise:requested"] }), pr(42, "feat/12-h", { author: "alice", labels: ["revise:requested"] })];
    const runs = [run({ id: "x", agent: "bug-fixer", subject: "revise:9", status: "failed", dispatched_at: "2026-11-12T13:00:00Z", finished_at: "2026-11-12T13:10:00Z" })];
    const d = buildDashboard(input({ openIssues, openPRs, runs }));
    const b = d.next.queue.find((q) => q.agent === "builder")!.items;
    expect(b[0]).toMatchObject({ number: 40, title: "Thing", eligible: true, reason: "revise", url: `https://github.com/${REPO}/pull/40` });
    expect(b.map((i) => i.number)).toEqual([40, 2]);
    const f = d.next.queue.find((q) => q.agent === "bug-fixer")!.items;
    expect(f).toHaveLength(1);
    expect(f[0]).toMatchObject({ number: 41, eligible: false });
    expect(f[0].reason).toMatch(/^retry-after:/);
    const state: TickState = {
      paused: false, quota: { daily: 400, usedToday: 0, reservedInFlight: 0 }, inFlight: [], recentRuns: [], openPRs: openPRs.map((p) => ({ number: p.number, headRef: p.headRef, body: p.body, author: p.author, labels: p.labels })),
      openIssues: openIssues.map((i) => ({ number: i.number, labels: i.labels, authorAssociation: i.authorAssociation, body: i.body })),
      agentSpecs: AGENT_SPECS, maxOpenFactoryPrs: 3, unlabeledIssues: [],
    };
    const first = planTick(state, NOW).find((x) => x.kind === "dispatch" && x.agent === "builder") as any;
    expect(first.subject).toBe("revise:7");
  });
});

describe("helpers and html", () => {
  it("clamps the window", () => {
    expect(clampWindow(null)).toBe(48);
    expect(clampWindow("abc")).toBe(48);
    expect(clampWindow("0")).toBe(48);
    expect(clampWindow("24")).toBe(24);
    expect(clampWindow("9999")).toBe(168);
  });
  it("next tick is the next quarter hour", () => {
    expect(nextTickAt(new Date("2026-11-12T13:40:00Z")).toISOString()).toBe("2026-11-12T13:45:00.000Z");
    expect(nextTickAt(new Date("2026-11-12T13:45:00Z")).toISOString()).toBe("2026-11-12T14:00:00.000Z");
  });
  it("renders and escapes untrusted titles without a UI toggle", () => {
    const d = buildDashboard(input({ openIssues: [issue(1, ["feature", "status:backlog", "size:S"], { title: "<script>alert(1)</script>" })], paused: true }));
    const html = dashboardHtml(d);
    expect(html).toContain("<!doctype html>");
    expect(html).toContain("PAUSED");
    expect(html).toContain("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(html).not.toContain("<script>alert");
    expect(html).toContain("awaiting-risk");
    expect(html).toContain("<b>To do:</b> Size issue #1: add the label risk:low");
    expect(html).toContain("you: add risk:low or risk:high");
    expect(html).toContain('<a href="?hours=24">');
    expect(html).not.toContain("ui-toggle");
    expect(html).not.toContain("ui=old");
    expect(html).not.toContain("ui=new");
  });
});

function contrastRatio(a: string, b: string): number {
  const lum = (hex: string) => {
    const [r, g, bl] = [1, 3, 5]
      .map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
      .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * bl;
  };
  return (Math.max(lum(a), lum(b)) + 0.05) / (Math.min(lum(a), lum(b)) + 0.05);
}

describe("html (flow UI): refresh, theme, panels and left-to-right stages", () => {
  const doc = buildDashboard(
    input({
      openIssues: [
        issue(1, ["feature", "status:backlog"], { title: "A very long title ".repeat(6) }),
        issue(2, ["feature", "status:backlog"]),
        issue(10, ["feature", "status:plan-review", "risk:high"]),
      ],
      openPRs: [pr(20, "dependabot/npm_and_yarn/vitest", { author: "dependabot[bot]", labels: ["autonomy:lit"] })],
      runs: [
        run({ id: "stale", agent: "triage", subject: "issue:3", status: "started", dispatched_at: "2026-11-12T12:00:00Z" }),
        run({ id: "bld", agent: "builder", subject: "issue:4", status: "started", dispatched_at: "2026-11-12T13:35:00Z", workflow_run_url: "https://gh/run/4" }),
        run({ id: "rev", agent: "reviewer", subject: "pr:21", status: "dispatched", dispatched_at: "2026-11-12T13:38:00Z" }),
      ],
      updatedSince: [
        issue(30, [], { isPullRequest: true, state: "closed", closedAt: "2026-11-12T13:00:00Z", mergedAt: "2026-11-12T13:00:00Z", author: "app/bot" }),
      ],
    }),
  );
  const html = dashboardHtml(doc);
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);

  it("auto-refresh: no meta refresh, a hidden-until-JS toggle, 60 s", () => {
    expect(AUTO_REFRESH_SECONDS).toBe(60);
    expect(html).not.toContain("http-equiv");
    expect(html).toContain('<div class="ctl" id="ctl" hidden>');
    expect(html).toContain('<input type="checkbox" id="ar"> auto-refresh (60 s)');
    expect(html).toContain('<span id="arc" class="dim"></span>');
    expect(html).not.toContain("Refreshes every 5 minutes");
    expect(html).toContain("reloads every 60 s while auto-refresh is ticked");
    expect(html).toContain('<a href="?hours=24">');
    expect(html).not.toContain("ui-toggle");
  });

  it("theme: light / dark / system select, data-theme overrides on the tokens, set before paint", () => {
    expect(html).toContain('<select id="theme" aria-label="Colour theme"><option value="system">system</option><option value="light">light</option><option value="dark">dark</option></select>');
    expect(html).toContain('@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){color-scheme:dark;--bg:#1a1a19');
    expect(html).toContain(':root[data-theme="dark"]{color-scheme:dark;--bg:#1a1a19');
    expect(html.indexOf("factory-dash:theme")).toBeLessThan(html.indexOf("<style>"));
    const boot = scripts[0];
    expect(boot).not.toContain("factory-dash:ui");
    expect(boot).not.toContain("location.replace");
    const attrs: Record<string, string> = {};
    const d = { documentElement: { setAttribute: (k: string, v: string) => { attrs[k] = v; } } };
    const ls = { getItem: (k: string) => (k === "factory-dash:theme" ? "dark" : null) };
    new Function("document", "localStorage", boot)(d, ls);
    expect(attrs["data-theme"]).toBe("dark");
  });

  it("inline only: no external scripts or stylesheets, and the scripts parse with guarded storage", () => {
    expect(html).not.toMatch(/<script[^>]*\ssrc=|<link[^>]*stylesheet/);
    expect(scripts).toHaveLength(2);
    for (const body of scripts) expect(() => new Function(body)).not.toThrow();
    for (const k of ["localStorage", "sessionStorage"]) {
      const body = scripts.join("\n");
      expect(body.split(k).length - 1).toBe((body.match(new RegExp(`try\\{[^}]*${k}`, "g")) ?? []).length);
    }
  });

  it("panels: flow board open by default, schedule and telemetry collapsed below", () => {
    const open = (id: string) => new RegExp(`<details class="panel p\\d" id="${id}" open>`).test(html);
    const exists = (id: string) => html.includes(`id="${id}"`);
    expect(open("p-flow")).toBe(true);
    for (const id of ["p-scheduled", "p-calls", "p-costs", "p-counts", "p-runs"]) {
      expect([id, exists(id), open(id)]).toEqual([id, true, false]);
    }
    expect(html).toContain('<details id="p-decisions">');
    expect(html).toContain('<button type="button" id="expand">expand all</button>');
    expect(html).toContain('<nav aria-label="Sections"><a href="#p-flow">Flow</a>');
  });

  it("renders 4 flow stages left-to-right and places in-flight runs and blockers in matching stages", () => {
    const s1 = html.indexOf("1. Intake &amp; Queue");
    const s2 = html.indexOf("2. Plan &amp; Build");
    const s3 = html.indexOf("3. Review &amp; Merge");
    const s4 = html.indexOf("4. Shipped (48 h)");
    expect(s1).toBeGreaterThan(0);
    expect(s1).toBeLessThan(s2);
    expect(s2).toBeLessThan(s3);
    expect(s3).toBeLessThan(s4);

    // Stage 1: awaiting-risk + triage in-flight
    expect(html.slice(s1, s2)).toContain("awaiting-risk");
    expect(html.slice(s1, s2)).toContain("triage");
    // Stage 2: plan-review + builder in-flight
    expect(html.slice(s2, s3)).toContain("plan-review");
    expect(html.slice(s2, s3)).toContain("issue:4");
    // Stage 3: lit-pr + reviewer in-flight
    expect(html.slice(s3, s4)).toContain("lit-pr");
    expect(html.slice(s3, s4)).toContain("pr:21");
    // Stage 4: shipped PR #30
    expect(html.slice(s4)).toContain("PR #30");

    const t = "A very long title ".repeat(6);
    expect(html).toContain(`<span class="trunc" title="${t}">${t}</span>`);
  });

  it("routes failed-run and otherFlight to their matching stages", () => {
    const d = buildDashboard(
      input({
        runs: [
          run({ id: "r1", agent: "reviewer", subject: "pr:55", status: "failed", dispatched_at: "2026-11-12T12:00:00Z", finished_at: "2026-11-12T12:05:00Z" }),
          run({ id: "r2", agent: "security-triage", subject: "2026-11-11", status: "failed", dispatched_at: "2026-11-11T06:00:00Z", finished_at: "2026-11-11T06:02:00Z" }),
          run({ id: "r3", agent: "incident-responder", subject: "2026-11-12", status: "started", dispatched_at: "2026-11-12T13:35:00Z" }),
        ],
      }),
    );
    const out = dashboardHtml(d);
    const sys = out.indexOf('aria-label="System and background runs"');
    const s3 = out.indexOf("3. Review &amp; Merge");
    const s4 = out.indexOf("4. Shipped (48 h)");
    expect(sys).toBeGreaterThan(0);
    expect(sys).toBeLessThan(s3);
    expect(out.slice(sys, s3)).toContain("security-triage 2026-11-11");
    expect(out.slice(sys, s3)).toContain("incident-responder");
    expect(out.slice(s3, s4)).toContain("reviewer pr:55");
    expect(out.slice(s4)).not.toContain("security-triage 2026-11-11");
  });

  it("collapses bulk author-not-trusted items (>2) inside details, and keeps <=2 uncollapsed above blocked-by", () => {
    const bulk = buildDashboard(
      input({
        openIssues: [100, 101, 102].map((n) => issue(n, ["feature", "status:backlog", "risk:low"], { authorAssociation: "NONE" })),
      }),
    );
    const bulkHtml = dashboardHtml(bulk);
    expect(bulkHtml).toContain('<details class="sub-blk" id="p-intake-untrusted">');
    expect(bulkHtml).toContain("(3 awaiting factory:accepted)");

    const small = buildDashboard(
      input({
        openIssues: [
          issue(99, ["feature", "status:plan-review", "risk:high"]),
          issue(10, ["feature", "status:backlog", "risk:low", "size:S"], { body: "Depends on #99" }),
          issue(2, ["feature", "status:backlog", "risk:low", "size:S"], { authorAssociation: "NONE" }),
          issue(11, ["feature", "status:backlog", "risk:low", "size:S"], { authorAssociation: "NONE" }),
        ],
      }),
    );
    expect(small.blocked.filter((b) => b.kind === "author-not-trusted").map((b) => b.subject)).toEqual(["issue:2", "issue:11"]);
    const smallHtml = dashboardHtml(small);
    expect(smallHtml).not.toContain('id="p-intake-untrusted"');
    expect(smallHtml.indexOf("issue:2")).toBeLessThan(smallHtml.indexOf("issue:10"));
  });

  it("text and status colours pass WCAG AA on the background and cards in both themes", () => {
    for (const [name, t] of Object.entries(THEMES))
      for (const fg of ["fg", "fg2", "accent", "good", "warn", "bad", "mute"] as const)
        for (const bg of ["bg", "card"] as const) expect([name, fg, bg, contrastRatio(t[fg], t[bg]) >= 4.5]).toEqual([name, fg, bg, true]);
  });
});

describe("flow blockers: causal links, priority, bugs-first & two-step PRs (1.1-1.3)", () => {
  it("1.1 & 1.2: tags urgent bug blockers with blocks_factory, linked_issue, priority, and flips bugs-first to needs_human when all urgent bugs need a human", () => {
    const d = buildDashboard(
      input({
        openIssues: [
          issue(115, ["enhancement", "status:plan-review", "risk:high"]),
          issue(119, ["bug", "status:in-review", "priority:1"]),
          issue(120, ["bug", "status:plan-review", "priority:1"]),
          issue(100, ["enhancement", "status:backlog", "risk:low"]),
        ],
        openPRs: [
          pr(143, "fix/119-sharp", { labels: ["needs-human", "autonomy:lit"] }),
        ],
      }),
    );

    const plan120 = d.blocked.find((b) => b.subject === "issue:120")!;
    const plan115 = d.blocked.find((b) => b.subject === "issue:115")!;
    const pr143 = d.blocked.find((b) => b.subject === "pr:143")!;
    const bf = d.blocked.find((b) => b.kind === "bugs-first")!;

    expect(plan120).toMatchObject({ kind: "plan-review", blocks_factory: "bugs-first", priority: 1 });
    expect(plan115.blocks_factory).toBeUndefined();
    expect(plan115.priority).toBeUndefined();
    // P1 bug plan sorts ahead of epic #115 inside plan-review
    expect(d.blocked.indexOf(plan120)).toBeLessThan(d.blocked.indexOf(plan115));

    expect(pr143).toMatchObject({ kind: "needs-human-pr", linked_issue: 119, priority: 1, blocks_factory: "bugs-first", also_lit: true });

    // Every urgent bug (#119 via pr:143, #120 via plan-review) needs a human -> bugs-first flips to needs_human
    expect(bf.needs_human).toBe(true);
    expect(bf.todo).toContain("issue #120 (plan-review)");
    expect(bf.todo).toContain("PR #143 for #119 (needs-human-pr)");
    expect(bf.reason).toContain("every urgent bug currently needs a human");

    // Top gate callout renders on the HTML page linking both root causes
    const html = dashboardHtml(d);
    expect(html).toContain('<section class="gate-banner gate-you" aria-label="Unblocking the factory">');
    expect(html).toContain("Unblock directly:");
    expect(html).toContain("blocks factory");
    expect(html).toContain("P1");
    expect(html).toContain("issue:120");
    expect(html).toContain("pr:143");
    expect(html).toContain("#119");
  });

  it("1.2: keeps bugs-first as waits when at least one urgent bug is eligible or in flight", () => {
    const d = buildDashboard(
      input({
        openIssues: [
          issue(120, ["bug", "status:plan-review", "priority:1"]),
          issue(121, ["bug", "status:backlog", "priority:2"]),
          issue(100, ["feature", "status:backlog", "risk:low"]),
        ],
      }),
    );
    const bf = d.blocked.find((b) => b.kind === "bugs-first")!;
    expect(bf.needs_human).toBe(false);
    expect(bf.todo).toContain("Nothing to do unless the bug can wait");
  });

  it("1.1: tags factory PRs with blocks_factory: backpressure when backpressure holds the builder", () => {
    const d = buildDashboard(
      input({
        openIssues: [issue(10, ["feature", "status:backlog", "risk:low", "size:S"])],
        openPRs: [
          pr(1, "feat/1-a", { labels: ["autonomy:lit"] }),
          pr(2, "feat/2-b", { labels: ["needs-human"] }),
          pr(3, "feat/3-c"),
        ],
      }),
    );
    expect(d.blocked.find((b) => b.subject === "pr:1")?.blocks_factory).toBe("backpressure");
    expect(d.blocked.find((b) => b.subject === "pr:2")?.blocks_factory).toBe("backpressure");
  });

  it("1.3: needs-human-pr with autonomy:lit chains approve in todo/action; without autonomy:lit stays single-step", () => {
    const d = buildDashboard(
      input({
        openPRs: [
          pr(143, "fix/119-sharp", { labels: ["needs-human", "autonomy:lit"] }),
          pr(140, "dependabot/npm_and_yarn/vitest", { labels: ["needs-human"] }),
        ],
      }),
    );
    const lit = d.blocked.find((b) => b.subject === "pr:143")!;
    const plain = d.blocked.find((b) => b.subject === "pr:140")!;
    expect(lit.also_lit).toBe(true);
    expect(lit.todo).toContain("remove needs-human, then approve it on GitHub");
    expect(lit.action).toBe(`Fix it by hand, then gh pr edit 143 -R ${REPO} --remove-label needs-human && gh pr review 143 -R ${REPO} --approve`);
    expect(plain.also_lit).toBeUndefined();
    expect(plain.action).toBe(`Fix it by hand, then gh pr edit 140 -R ${REPO} --remove-label needs-human`);
  });
});

describe("costs", () => {
  const runs = [
    run({ id: "a", agent: "builder", status: "success", dispatched_at: "2026-11-12T09:00:00Z", finished_at: "2026-11-12T09:30:00Z", paid_cost_usd: 0.12345 }),
    run({ id: "b", agent: "reviewer", status: "success", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:05:00Z", paid_cost_usd: 0 }),
    run({ id: "c", agent: "reviewer", status: "failed", dispatched_at: "2026-11-11T10:00:00Z", finished_at: "2026-11-11T10:05:00Z", paid_cost_usd: 0.05 }),
    run({ id: "d", agent: "builder", status: "started", dispatched_at: "2026-11-12T13:30:00Z", paid_reserved_usd: 0.3 }),
  ];
  const paid = { cap: 0.5, runCap: 0.3, blocked: false };

  it("sums today's spend and reservations against the cap, by day and by agent", () => {
    const c = buildDashboard(input({ runs, paid })).costs;
    expect(c.today).toMatchObject({ spent_usd: 0.1235, reserved_usd: 0.3, cap_usd: 0.5, remaining_usd: 0.0766, run_cap_usd: 0.3, blocked: false, exhausted: false });
    expect(c.today.resets_at).toBe("2026-11-13T00:00:00.000Z");
    expect(c.window_usd).toBe(0.1735);
    expect(c.by_day.find((x) => x.day === "2026-11-11")?.usd).toBe(0.05);
    expect(c.by_day.find((x) => x.day === "2026-11-12")?.usd).toBe(0.1235);
    expect(c.by_agent).toEqual([
      { agent: "builder", usd: 0.1235, runs: 2, paid_runs: 1 },
      { agent: "reviewer", usd: 0.05, runs: 2, paid_runs: 1 },
    ]);
    expect(buildDashboard(input({ runs, paid })).happened.runs.find((r) => r.run_id === "a")?.paid_cost_usd).toBe(0.1235);
  });

  it("without a paid key the cap is 0 and nothing is blocked", () => {
    const d = buildDashboard(input({ runs: [] }));
    expect(d.costs.today).toMatchObject({ spent_usd: 0, cap_usd: 0, blocked: false, exhausted: false });
    expect(d.blocked.some((b) => b.kind.startsWith("paid-"))).toBe(false);
  });

  it("shows a human card when the paid key is blocked and a waiting card when the budget is spent", () => {
    const spent = [run({ id: "x", status: "failed", stop_reason: "paid_budget", dispatched_at: "2026-11-12T12:00:00Z", finished_at: "2026-11-12T12:10:00Z", paid_cost_usd: 0.5 })];
    const d = buildDashboard(input({ runs: spent, paid: { ...paid, blocked: true } }));
    const kinds = d.blocked.map((b) => [b.kind, b.needs_human]);
    expect(kinds).toContainEqual(["paid-blocked", true]);
    expect(kinds).toContainEqual(["paid-budget", false]);
    expect(d.blocked.find((b) => b.kind === "paid-budget")?.title).toBe("Paid budget spent: $0.50 of $0.50 today");
  });

  it("renders the tile, panel and run column", () => {
    const d = buildDashboard(input({ runs, paid }));
    const html = dashboardHtml(d);
    expect(html).toContain("Paid spend today");
    expect(html).toContain("Paid spend: $0.17 in 48 h");
    expect(html).toContain('id="p-costs"');
    expect(html).toContain("$0.12");
    expect(html).toContain(">paid<");
    expect(dashboardHtml(buildDashboard(input()))).toContain("no paid key");
  });
});

describe("entity folding, open PRs, run attribution & copyable commands", () => {
  it("drops failed-run blockers for closed/merged PRs and closed issues", () => {
    const d = buildDashboard(
      input({
        runs: [
          run({ id: "dep-142", agent: "reviewer", subject: "dependabot", pr_number: 142, status: "failed", error: "post-step failed", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:01:00Z" }),
          run({ id: "iss-147", agent: "bug-fixer", subject: "issue:147", issue_number: 147, status: "failed", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:02:00Z" }),
        ],
        updatedSince: [
          issue(142, [], { isPullRequest: true, state: "closed", closedAt: "2026-11-12T11:00:00Z", author: "dependabot[bot]" }),
          issue(147, ["status:done"], { state: "closed", closedAt: "2026-11-12T11:00:00Z" }),
        ],
      }),
    );
    expect(d.blocked).toEqual([]);
  });

  it("supersedes earlier manual failures per agent when a later manual run succeeds, and collapses repeated manual failures", () => {
    const cleared = buildDashboard(
      input({
        runs: [
          run({ id: "m1", agent: "incident-responder", subject: "manual:gh-1-1", trigger: "manual", status: "timeout", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:01:00Z" }),
          run({ id: "m2", agent: "incident-responder", subject: "manual:gh-2-1", trigger: "manual", status: "timeout", dispatched_at: "2026-11-12T10:15:00Z", finished_at: "2026-11-12T10:16:00Z" }),
          run({ id: "m3", agent: "incident-responder", subject: "manual:gh-3-1", trigger: "manual", status: "success", dispatched_at: "2026-11-12T10:30:00Z", finished_at: "2026-11-12T10:31:00Z" }),
        ],
      }),
    );
    expect(cleared.blocked).toEqual([]);

    const stillFailed = buildDashboard(
      input({
        runs: [
          run({ id: "m1", agent: "incident-responder", subject: "manual:gh-1-1", trigger: "manual", status: "timeout", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:01:00Z" }),
          run({ id: "m2", agent: "incident-responder", subject: "manual:gh-2-1", trigger: "manual", status: "timeout", dispatched_at: "2026-11-12T10:15:00Z", finished_at: "2026-11-12T10:16:00Z" }),
        ],
      }),
    );
    expect(stillFailed.blocked).toHaveLength(1);
    expect(stillFailed.blocked[0].subject).toBe("run:m2");
    expect(stillFailed.blocked[0].todo).not.toContain("status:backlog");
  });

  it("attributes dependabot PR failures with linked_pr and PR-specific copy/cmd", () => {
    const d = buildDashboard(
      input({
        openPRs: [pr(140, "dependabot/npm_and_yarn/vitest", { author: "dependabot[bot]", labels: ["autonomy:lit"] })],
        runs: [
          run({ id: "dep-140", agent: "reviewer", subject: "dependabot", pr_number: 140, status: "failed", error: "post-step failed", dispatched_at: "2026-11-12T10:00:00Z", finished_at: "2026-11-12T10:01:00Z" }),
        ],
      }),
    );
    const fr = d.blocked.find((b) => b.kind === "failed-run")!;
    expect(fr.title).toBe("reviewer pr:140 (dependabot)");
    expect(fr.linked_pr).toBe(140);
    expect(fr.todo).not.toContain("status:backlog");
    expect(fr.cmd).toBe("gh workflow run reviewer.yml -f pr=140");
  });

  it("folds PR blockers, in-flight runs and failed-run into one Review & Merge card and deduplicates Needs you", () => {
    const failedDoc = buildDashboard(
      input({
        openPRs: [
          pr(140, "dependabot/npm_and_yarn/vitest", { title: "Bump vitest", author: "dependabot[bot]", labels: ["needs-human"] }),
        ],
        runs: [
          run({ id: "rev-fail", agent: "reviewer", subject: "pr:140", pr_number: 140, status: "timeout", stop_reason: "timeout", dispatched_at: "2026-11-12T12:00:00Z", finished_at: "2026-11-12T12:01:00Z", workflow_run_url: "https://gh/run/140-fail" }),
        ],
      }),
    );
    const failHtml = dashboardHtml(failedDoc);
    const s3 = failHtml.indexOf("3. Review &amp; Merge");
    const s4 = failHtml.indexOf("4. Shipped (48 h)");
    const failCol = failHtml.slice(s3, s4);
    expect(failCol).toContain('3. Review &amp; Merge <span class="count">(1)</span>');
    expect((failCol.match(/class="card /g) ?? [])).toHaveLength(1);
    expect(failCol).toContain("pr:140");
    expect(failCol).toContain("https://gh/run/140-fail");
    // Needs you tile counts PR #140 once, not once per blocker (needs-human-pr + failed-run)
    expect(failHtml).toContain('<div class="label">Needs you</div><div class="value">1</div>');

    const liveDoc = buildDashboard(
      input({
        openPRs: [
          pr(140, "dependabot/npm_and_yarn/vitest", { title: "Bump vitest", author: "dependabot[bot]", labels: ["needs-human"] }),
        ],
        runs: [
          run({ id: "rev-live", agent: "reviewer", subject: "pr:140", pr_number: 140, status: "started", dispatched_at: "2026-11-12T13:35:00Z", workflow_run_url: "https://gh/run/140-live" }),
        ],
      }),
    );
    const liveHtml = dashboardHtml(liveDoc);
    const liveCol = liveHtml.slice(liveHtml.indexOf("3. Review &amp; Merge"), liveHtml.indexOf("4. Shipped (48 h)"));
    expect((liveCol.match(/class="card /g) ?? [])).toHaveLength(1);
    expect(liveCol).toContain('data-active="1"');
    expect(liveCol).toContain("https://gh/run/140-live");
  });

  it("shows all open PRs in Review & Merge (including dark in-review and revise-queued PRs)", () => {
    const d = buildDashboard(
      input({
        openPRs: [
          pr(150, "feat/10-dark", { title: "Dark PR", isDraft: true }),
          pr(151, "fix/11-revise", { title: "Revise PR", labels: ["revise:requested"] }),
        ],
      }),
    );
    expect(d.open_prs.map((p) => [p.number, p.state])).toEqual([[151, "revise-queued"], [150, "in-review"]]);
    const html = dashboardHtml(d);
    const s3 = html.indexOf("3. Review &amp; Merge");
    const s4 = html.indexOf("4. Shipped (48 h)");
    const reviewCol = html.slice(s3, s4);
    expect(reviewCol).toContain('3. Review &amp; Merge <span class="count">(2)</span>');
    expect(reviewCol).toContain("pr:150");
    expect(reviewCol).toContain("in-review");
    expect(reviewCol).toContain("draft");
    expect(reviewCol).toContain("pr:151");
    expect(reviewCol).toContain("revise-queued");
  });

  it("folds Plan & Build issue blocker with failed-run and in-flight run into one card", () => {
    const d = buildDashboard(
      input({
        openIssues: [issue(50, ["feature", "status:in-progress", "risk:low"])],
        runs: [
          run({ id: "b-fail", agent: "builder", subject: "issue:50", issue_number: 50, status: "failed", error: "apply: no commits ahead of main; blocked: edit_file: x is protected by the target profile", dispatched_at: "2026-11-12T11:00:00Z", finished_at: "2026-11-12T11:05:00Z", workflow_run_url: "https://gh/run/50" }),
        ],
      }),
    );
    const html = dashboardHtml(d);
    const s2 = html.indexOf("2. Plan &amp; Build");
    const s3 = html.indexOf("3. Review &amp; Merge");
    const buildCol = html.slice(s2, s3);
    expect(buildCol).toContain('2. Plan &amp; Build <span class="count">(1)</span>');
    expect((buildCol.match(/class="card /g) ?? [])).toHaveLength(1);
    expect(buildCol).toContain("stuck-in-progress");
    expect(buildCol).toContain("https://gh/run/50");
    expect(buildCol).toContain('<details class="run-detail">');
  });

  it("exposes pure copyable cmd bars and flow filter controls", () => {
    const d = buildDashboard(
      input({
        openIssues: [issue(35, ["feature", "status:plan-review", "risk:high"])],
      }),
    );
    const plan = d.blocked.find((b) => b.kind === "plan-review")!;
    expect(plan.cmd).toBe(`gh issue edit 35 -R ${REPO} --add-label plan:approved`);
    const html = dashboardHtml(d);
    expect(html).toContain('id="flow-ctl"');
    expect(html).toContain('data-f="you"');
    expect(html).toContain('data-attn="you"');
    expect(html).toContain(`data-copy="gh issue edit 35 -R ${REPO} --add-label plan:approved"`);
  });

  it("excludes epic issues from plan-review blocker cards and next.queue", () => {
    const d = buildDashboard(
      input({
        openIssues: [
          issue(115, ["enhancement", "status:plan-review", "plan:approved", "risk:high", "epic"]),
          issue(104, ["enhancement", "status:backlog", "risk:low"]),
        ],
      }),
    );
    expect(d.blocked.some((b) => b.kind === "plan-review" && b.subject === "issue:115")).toBe(false);
    const builderQueue = d.next.queue.find((q) => q.agent === "builder")!;
    expect(builderQueue.items.map((x) => x.number)).toEqual([104]);
  });

  it("folds failed builder revise run into Review & Merge PR card with non-retry revise copy", () => {
    const d = buildDashboard(
      input({
        openIssues: [issue(100, ["enhancement", "status:in-review", "priority:2", "risk:high", "plan:approved"])],
        openPRs: [
          pr(154, "feat/100-cost-abstraction", {
            title: "Add cost abstraction (#100)",
            labels: ["autonomy:lit", "needs-human", "revise:attempted"],
          }),
        ],
        runs: [
          run({
            id: "builder-rev-100",
            agent: "builder",
            subject: "revise:100",
            issue_number: 100,
            pr_number: 154,
            status: "failed",
            stop_reason: "end_turn",
            error: "apply: revise push failed",
            dispatched_at: "2026-11-12T08:00:00Z",
            finished_at: "2026-11-12T08:07:00Z",
            workflow_run_url: "https://gh/run/48119128447",
          }),
        ],
      }),
    );
    const fr = d.blocked.find((b) => b.kind === "failed-run")!;
    expect(fr.reason).toContain("Revise is already spent or parked on a human; nothing will retry it.");
    expect(fr.reason).not.toContain("next tick retries it");
    expect(fr.todo).not.toContain("status:backlog");
    expect(fr.cmd).toBeUndefined();

    const html = dashboardHtml(d);
    const s2 = html.indexOf("2. Plan &amp; Build");
    const s3 = html.indexOf("3. Review &amp; Merge");
    const s4 = html.indexOf("4. Shipped (48 h)");
    const buildCol = html.slice(s2, s3);
    const reviewCol = html.slice(s3, s4);
    expect(buildCol).toContain('2. Plan &amp; Build <span class="count">(0)</span>');
    expect(buildCol).toContain("nothing in planning or build");
    expect(reviewCol).toContain('3. Review &amp; Merge <span class="count">(1)</span>');
    expect((reviewCol.match(/class="card /g) ?? [])).toHaveLength(1);
    expect(reviewCol).toContain("pr:154");
    expect(reviewCol).toContain("https://gh/run/48119128447");
    expect(html).toContain('<div class="label">Needs you</div><div class="value">1</div>');
  });

  it("uses revise backoff (not issue backoff) while PR still has revise:requested, and folds in-flight revise into Step 3", () => {
    const failedDoc = buildDashboard(
      input({
        openPRs: [
          pr(154, "feat/100-cost-abstraction", {
            title: "Add cost abstraction (#100)",
            labels: ["autonomy:lit", "revise:requested"],
          }),
        ],
        runs: [
          run({
            id: "builder-rev-overload",
            agent: "builder",
            subject: "revise:100",
            issue_number: 100,
            pr_number: 154,
            status: "failed",
            stop_reason: "model_overloaded",
            dispatched_at: "2026-11-12T13:15:00Z",
            finished_at: "2026-11-12T13:20:00Z",
          }),
        ],
      }),
    );
    const fr = failedDoc.blocked.find((b) => b.kind === "failed-run")!;
    expect(fr.reason).toContain("Retries automatically after 14:15 UTC.");

    const liveDoc = buildDashboard(
      input({
        openPRs: [
          pr(154, "feat/100-cost-abstraction", {
            title: "Add cost abstraction (#100)",
            labels: ["autonomy:lit", "revise:requested"],
          }),
        ],
        runs: [
          run({
            id: "builder-rev-live",
            agent: "builder",
            subject: "revise:100",
            issue_number: 100,
            pr_number: 154,
            status: "started",
            dispatched_at: "2026-11-12T13:35:00Z",
            workflow_run_url: "https://gh/run/rev-live",
          }),
        ],
      }),
    );
    expect(liveDoc.in_flight[0].pr_number).toBe(154);

    const html = dashboardHtml(liveDoc);
    const buildCol = html.slice(html.indexOf("2. Plan &amp; Build"), html.indexOf("3. Review &amp; Merge"));
    const reviewCol = html.slice(html.indexOf("3. Review &amp; Merge"), html.indexOf("4. Shipped (48 h)"));
    expect(buildCol).toContain('2. Plan &amp; Build <span class="count">(0)</span>');
    expect(reviewCol).toContain('3. Review &amp; Merge <span class="count">(1)</span>');
    expect(reviewCol).toContain('data-active="1"');
    expect(reviewCol).toContain("https://gh/run/rev-live");
  });

  it("keeps revise-queued and draft badges on dark draft PRs that have a folded failed revise run", () => {
    const d = buildDashboard(
      input({
        openPRs: [
          pr(155, "feat/101-dark-draft", {
            title: "Dark draft revise (#101)",
            labels: ["autonomy:dark", "revise:requested"],
            isDraft: true,
          }),
        ],
        runs: [
          run({
            id: "builder-rev-101",
            agent: "builder",
            subject: "revise:101",
            issue_number: 101,
            pr_number: 155,
            status: "failed",
            stop_reason: "model_overloaded",
            dispatched_at: "2026-11-12T13:15:00Z",
            finished_at: "2026-11-12T13:20:00Z",
          }),
        ],
      }),
    );
    const html = dashboardHtml(d);
    const reviewCol = html.slice(html.indexOf("3. Review &amp; Merge"), html.indexOf("4. Shipped (48 h)"));
    expect(reviewCol).toContain('3. Review &amp; Merge <span class="count">(1)</span>');
    expect(reviewCol).toContain("revise-queued");
    expect(reviewCol).toContain("draft");
  });

  it("shows oversized and unsized issues in triage queue and renders size hints in builder/bug-fixer queues", () => {
    const d = buildDashboard(
      input({
        openIssues: [
          issue(201, ["feature", "status:backlog", "risk:low", "size:M"], { title: "Oversized feature" }),
          issue(202, ["bug", "status:backlog", "priority:2"], { title: "Unsized bug" }),
        ],
      }),
    );
    const triageQ = d.next.queue.find((q) => q.agent === "triage")!;
    expect(triageQ.items.map((x) => [x.number, x.eligible, x.reason])).toEqual([
      [202, true, "awaiting-size"],
      [201, true, "needs-split"],
    ]);
    const builderQ = d.next.queue.find((q) => q.agent === "builder")!;
    expect(builderQ.items.map((x) => [x.number, x.eligible, x.reason])).toEqual([[201, false, "needs-split"]]);
    const bugQ = d.next.queue.find((q) => q.agent === "bug-fixer")!;
    expect(bugQ.items.map((x) => [x.number, x.eligible, x.reason])).toEqual([[202, false, "awaiting-size"]]);

    const html = dashboardHtml(d);
    expect(html).toContain("needs-split");
    expect(html).toContain("awaiting-size");
    expect(html).toContain("waits: triage will split into size:S");
    expect(html).toContain("waits: triage will size/refine to size:S");
  });
});
