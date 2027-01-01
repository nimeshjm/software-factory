import { afterEach, describe, expect, it, vi } from "vitest";
import { DEBOUNCE_MS, SECURITY_DEBOUNCE_MS, debounceWindowMs, hmacHex, isDebounced, isDroppedSender, handleWebhook, mapEvent, prClosedEvent, prOpenedEvent, verifySignature } from "../src/webhooks";

const T = "acme/widgets";
const DEPLOY = { workflowName: "Ship it", branch: "trunk" };
describe("webhooks", () => {
  it("verifies signature", async () => {
    const sig = "sha256=" + (await hmacHex("s3cret", "{}"));
    expect(await verifySignature("s3cret", "{}", sig)).toBe(true);
    expect(await verifySignature("s3cret", "{}x", sig)).toBe(false);
    expect(await verifySignature("other", "{}", sig)).toBe(false);
    expect(await verifySignature("s3cret", "{}", null)).toBe(false);
    expect(await verifySignature("s3cret", "{}", "sha1=abc")).toBe(false);
  });
  it("drops bot senders except check_suite/workflow_run", () => {
    const p = { sender: { login: "dependabot[bot]" } };
    expect(isDroppedSender("issues", p)).toBe(true);
    expect(isDroppedSender("pull_request", p)).toBe(true);
    expect(isDroppedSender("check_suite", p)).toBe(false);
    expect(isDroppedSender("workflow_run", p)).toBe(false);
    expect(isDroppedSender("issues", { sender: { login: "octocat" } })).toBe(false);
  });
  it("exempts security alert events from the bot-sender drop", () => {
    expect(isDroppedSender("code_scanning_alert", { sender: { login: "github[bot]" } })).toBe(false);
    expect(isDroppedSender("dependabot_alert", { sender: { login: "dependabot[bot]" } })).toBe(false);
  });
  it("maps security alert events", () => {
    const repository = { full_name: T };
    const want = [{ agent: "security-triage", subject: "security", phase: "triage", issue: "", pr: "" }];
    expect(mapEvent("code_scanning_alert", { action: "created", alert: { number: 1 }, repository }, T, DEPLOY)).toEqual(want);
    expect(mapEvent("code_scanning_alert", { action: "appeared_in_branch", alert: { number: 1 }, repository }, T, DEPLOY)).toEqual(want);
    expect(mapEvent("dependabot_alert", { action: "created", alert: { number: 2 }, repository }, T, DEPLOY)).toEqual(want);
    expect(mapEvent("code_scanning_alert", { action: "fixed", alert: { number: 1 }, repository }, T, DEPLOY)).toEqual([]);
    expect(mapEvent("code_scanning_alert", { action: "closed_by_user", repository }, T, DEPLOY)).toEqual([]);
    expect(mapEvent("dependabot_alert", { action: "dismissed", alert: { number: 2 }, repository }, T, DEPLOY)).toEqual([]);
    expect(mapEvent("dependabot_alert", { action: "appeared_in_branch", repository }, T, DEPLOY)).toEqual([]);
    expect(mapEvent("dependabot_alert", { action: "created", repository: { full_name: "x/y" } }, T, DEPLOY)).toEqual([]);
  });
  it("maps events", () => {
    const repository = { full_name: T };
    expect(mapEvent("issues", { action: "opened", issue: { number: 4 }, repository }, T, DEPLOY)).toEqual([
      { agent: "triage", subject: "issue:4", phase: "triage", issue: "4", pr: "" }]);
    expect(mapEvent("pull_request", { action: "synchronize", pull_request: { number: 9 }, repository }, T, DEPLOY)[0].subject).toBe("pr:9");
    expect(mapEvent("pull_request", { action: "closed", pull_request: { number: 9 }, repository }, T, DEPLOY)).toEqual([]);
    expect(mapEvent("check_suite", { action: "completed", check_suite: { pull_requests: [{ number: 3 }] }, repository }, T, DEPLOY)[0].subject).toBe("pr:3");
    expect(mapEvent("check_suite", { action: "completed", check_suite: { pull_requests: [] }, repository }, T, DEPLOY)).toEqual([]);
    const wr = (o: object) => ({ action: "completed", repository, workflow_run: { name: DEPLOY.workflowName, head_branch: DEPLOY.branch, conclusion: "success", head_sha: "abc", ...o } });
    expect(mapEvent("workflow_run", wr({}), T, DEPLOY)[0]).toMatchObject({ agent: "verifier", subject: "deploy:abc" });
    expect(mapEvent("workflow_run", wr({ conclusion: "failure" }), T, DEPLOY)).toEqual([]);
    expect(mapEvent("workflow_run", wr({ name: "CI" }), T, DEPLOY)).toEqual([]);
    expect(mapEvent("workflow_run", wr({ head_branch: "dev" }), T, DEPLOY)).toEqual([]);
    expect(mapEvent("issues", { action: "opened", issue: { number: 4 }, repository: { full_name: "x/y" } }, T, DEPLOY)).toEqual([]);
  });
  it("maps a submitted human approval to the reviewer, and nothing else from reviews", () => {
    const repository = { full_name: T };
    const review = (state: string, action = "submitted") => ({ action, repository, pull_request: { number: 126 }, review: { state }, sender: { login: "alice" } });
    expect(mapEvent("pull_request_review", review("approved"), T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:126", phase: "review", issue: "", pr: "126" }]);
    expect(mapEvent("pull_request_review", review("APPROVED"), T, DEPLOY)[0].subject).toBe("pr:126");
    expect(mapEvent("pull_request_review", review("commented"), T, DEPLOY)).toEqual([]);
    expect(mapEvent("pull_request_review", review("changes_requested"), T, DEPLOY)).toEqual([]);
    expect(mapEvent("pull_request_review", review("approved", "dismissed"), T, DEPLOY)).toEqual([]);
    expect(mapEvent("pull_request_review", review("approved", "edited"), T, DEPLOY)).toEqual([]);
    expect(mapEvent("pull_request_review", { action: "submitted", repository, review: { state: "approved" } }, T, DEPLOY)).toEqual([]);
    // A bot's approval is dropped before mapping, like any other bot-sent event.
    expect(isDroppedSender("pull_request_review", { sender: { login: "software-factory-agent-bot[bot]" } })).toBe(true);
    expect(isDroppedSender("pull_request_review", { sender: { login: "alice" } })).toBe(false);
  });
  it("debounces an approval only against an in-flight run", () => {
    expect(debounceWindowMs("reviewer", "pull_request")).toBe(DEBOUNCE_MS);
    expect(debounceWindowMs("reviewer", "check_suite")).toBe(DEBOUNCE_MS);
    expect(debounceWindowMs("reviewer", "pull_request_review")).toBe(0);
    expect(debounceWindowMs("security-triage", "dependabot_alert")).toBe(SECURITY_DEBOUNCE_MS);
    const now = new Date("2026-10-21T10:00:00Z");
    const w = debounceWindowMs("reviewer", "pull_request_review");
    expect(isDebounced([{ status: "started", finished_at: null }], now, w)).toBe(true);
    expect(isDebounced([{ status: "dispatched", finished_at: null }], now, w)).toBe(true);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:59:30Z" }], now, w)).toBe(false);
  });
  it("verifier trigger follows the configured workflow name and branch", () => {
    const repository = { full_name: T };
    const run = (name: string, head_branch: string) => ({
      action: "completed",
      repository,
      workflow_run: { name, head_branch, conclusion: "success", head_sha: "def" },
    });
    const other = { workflowName: "Release", branch: "production" };
    expect(mapEvent("workflow_run", run("Release", "production"), T, other)[0]).toMatchObject({ agent: "verifier", subject: "deploy:def" });
    expect(mapEvent("workflow_run", run("Ship it", "trunk"), T, other)).toEqual([]);
    expect(mapEvent("workflow_run", run("Release", "trunk"), T, other)).toEqual([]);
    expect(mapEvent("workflow_run", run("Ship it", "production"), T, other)).toEqual([]);
    expect(mapEvent("workflow_run", run("Deploy", "main"), T, DEPLOY)).toEqual([]);
  });
  it("debounces reviewer", () => {
    const now = new Date("2026-10-21T10:00:00Z");
    expect(isDebounced([{ status: "started", finished_at: null }], now)).toBe(true);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:57:00Z" }], now)).toBe(true);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:50:00Z" }], now)).toBe(false);
    expect(isDebounced([], now)).toBe(false);
  });
  it("debounces security-triage to one run per 60 minutes", () => {
    const now = new Date("2026-10-21T10:00:00Z");
    const w = SECURITY_DEBOUNCE_MS;
    expect(w).toBe(3_600_000);
    expect(isDebounced([{ status: "started", finished_at: null }], now, w)).toBe(true);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:30:00Z" }], now, w)).toBe(true);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T08:59:00Z" }], now, w)).toBe(false);
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:30:00Z" }], now)).toBe(false);
  });
  it("extracts headSha from pull_request, pull_request_review, and check_suite", () => {
    const repository = { full_name: T };
    expect(mapEvent("pull_request", { action: "synchronize", pull_request: { number: 9, head: { sha: "sha-pr" } }, repository }, T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:9", phase: "review", issue: "", pr: "9", headSha: "sha-pr" },
    ]);
    expect(mapEvent("pull_request", { action: "opened", pull_request: { number: 9, head: { sha: "" } }, repository }, T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:9", phase: "review", issue: "", pr: "9" },
    ]);
    expect(mapEvent("pull_request_review", { action: "submitted", repository, pull_request: { number: 126, head: { sha: "sha-rev" } }, review: { state: "approved" } }, T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:126", phase: "review", issue: "", pr: "126", headSha: "sha-rev" },
    ]);
    expect(mapEvent("check_suite", { action: "completed", repository, check_suite: { head_sha: "sha-suite", pull_requests: [{ number: 3, head: { sha: "sha-p" } }] } }, T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:3", phase: "review", issue: "", pr: "3", headSha: "sha-p" },
    ]);
    expect(mapEvent("check_suite", { action: "completed", repository, check_suite: { head_sha: "sha-suite", pull_requests: [{ number: 3 }] } }, T, DEPLOY)).toEqual([
      { agent: "reviewer", subject: "pr:3", phase: "review", issue: "", pr: "3", headSha: "sha-suite" },
    ]);
    expect(mapEvent("check_suite", { action: "completed", repository, check_suite: { pull_requests: [{ number: 3 }] } }, T, DEPLOY)[0]).not.toHaveProperty("headSha");
  });
  it("debounces reviewer by head_sha when both SHAs are known and ignores dispatch_failed", () => {
    const now = new Date("2026-10-21T10:00:00Z");
    const recentSame = { status: "success", finished_at: "2026-10-21T09:57:00Z", head_sha: "sha1" };
    // Same SHA within 5m: debounced
    expect(isDebounced([recentSame], now, DEBOUNCE_MS, "sha1")).toBe(true);
    // Different SHA within 5m: NOT debounced
    expect(isDebounced([recentSame], now, DEBOUNCE_MS, "sha2")).toBe(false);
    // In-flight still debounces even when SHA differs
    expect(isDebounced([{ status: "started", finished_at: null, head_sha: "sha1" }], now, DEBOUNCE_MS, "sha2")).toBe(true);
    expect(isDebounced([{ status: "dispatched", finished_at: null, head_sha: "sha1" }], now, DEBOUNCE_MS, "sha2")).toBe(true);
    // Missing either SHA falls back to time debounce
    expect(isDebounced([{ status: "success", finished_at: "2026-10-21T09:57:00Z", head_sha: null }], now, DEBOUNCE_MS, "sha2")).toBe(true);
    expect(isDebounced([recentSame], now, DEBOUNCE_MS, null)).toBe(true);
    expect(isDebounced([recentSame], now, DEBOUNCE_MS, undefined)).toBe(true);
    // dispatch_failed never debounces
    expect(isDebounced([{ status: "failed", stop_reason: "dispatch_failed", finished_at: "2026-10-21T09:59:00Z", head_sha: "sha2" }], now, DEBOUNCE_MS, "sha2")).toBe(false);
    // Approval window (0ms) still ignores finished runs even with same SHA
    expect(isDebounced([recentSame], now, 0, "sha1")).toBe(false);
  });
});

describe("prClosedEvent", () => {
  const pr = (o: Record<string, unknown> = {}, labels: string[] = []) => ({
    action: "closed",
    pull_request: {
      number: 5, user: { login: "factory-app[bot]" }, head: { ref: "feat/12-add-x" }, merged: true, merged_by: { login: "alice" },
      created_at: "2026-11-20T10:00:00Z", closed_at: "2026-11-20T11:01:05Z", labels: labels.map((name) => ({ name })), ...o,
    },
  });
  it("merged first pass on a dark PR", () => {
    expect(prClosedEvent(pr({}, ["autonomy:dark"]))).toEqual({
      name: "pr.closed", pr_number: 5, issue_number: 12, agent: "builder", merged: true, outcome: "merged_first_pass", revised: false,
      needs_human: false, autonomy: "dark", author: "factory-app[bot]", merged_by: "alice", open_s: 3665,
    });
  });
  it("merged after revise", () => {
    expect(prClosedEvent(pr({}, ["revise:attempted", "autonomy:lit"]))).toMatchObject({ outcome: "merged_after_revise", revised: true, autonomy: "lit" });
  });
  it("closed unmerged with needs-human", () => {
    expect(prClosedEvent(pr({ merged: false, merged_by: null }, ["needs-human"]))).toMatchObject({
      merged: false, outcome: "closed_unmerged", needs_human: true, autonomy: null, merged_by: null,
    });
  });
  it("maps fix/ to bug-fixer", () => {
    expect(prClosedEvent(pr({ head: { ref: "fix/3-bug" } }))).toMatchObject({ agent: "bug-fixer", issue_number: 3 });
  });
  it("returns null for dependabot and human PRs", () => {
    expect(prClosedEvent(pr({ user: { login: "dependabot[bot]" }, head: { ref: "dependabot/npm_and_yarn/x" } }))).toBeNull();
    expect(prClosedEvent(pr({ user: { login: "alice" } }))).toBeNull();
  });
});

describe("prOpenedEvent", () => {
  const pr = (o: Record<string, unknown> = {}) => ({
    action: "opened",
    pull_request: { number: 7, user: { login: "factory-app[bot]" }, head: { ref: "fix/12-x" }, draft: true, labels: [], ...o },
  });
  it("builds the event for a factory PR", () => {
    expect(prOpenedEvent(pr())).toEqual({ name: "pr.opened", pr_number: 7, issue_number: 12, agent: "bug-fixer", draft: true, author: "factory-app[bot]" });
    expect(prOpenedEvent(pr({ head: { ref: "feat/4-y" }, draft: false }))).toMatchObject({ agent: "builder", issue_number: 4, draft: false });
  });
  it("returns null for dependabot and human PRs", () => {
    expect(prOpenedEvent(pr({ user: { login: "dependabot[bot]" }, head: { ref: "dependabot/npm_and_yarn/x" } }))).toBeNull();
    expect(prOpenedEvent(pr({ user: { login: "alice" } }))).toBeNull();
  });
});

describe("handleWebhook pr.closed", () => {
  afterEach(() => vi.unstubAllGlobals());
  const deliver = async (repo: string, action = "closed") => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const env = {
      GITHUB_WEBHOOK_SECRET: "s", HONEYCOMB_API_KEY: "k", TARGET_REPO: "o/r", DEPLOY_WORKFLOW_NAME: "d", TARGET_DEFAULT_BRANCH: "main",
      DB: { prepare: () => ({ bind: () => ({ run: async () => ({ meta: { changes: 1 } }) }) }) },
    } as never;
    const body = JSON.stringify({
      action, repository: { full_name: repo }, sender: { login: "factory-app[bot]" },
      pull_request: { number: 5, user: { login: "factory-app[bot]" }, head: { ref: "fix/3-x" }, merged: true, created_at: "2026-11-20T10:00:00Z", closed_at: "2026-11-20T10:00:10Z", labels: [] },
    });
    const req = new Request("https://x/webhook", {
      method: "POST", body,
      headers: { "x-github-event": "pull_request", "x-github-delivery": "d1", "x-hub-signature-256": `sha256=${await hmacHex("s", body)}` },
    });
    const res = await handleWebhook(req, env, { waitUntil() {} } as never);
    expect(await res.json()).toEqual({ ignored: "bot sender" });
    return fetchMock;
  };
  it("emits the event for a bot-sender closed delivery and dispatches nothing", async () => {
    const fetchMock = await deliver("O/R");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({ name: "pr.closed", agent: "bug-fixer", outcome: "merged_first_pass" });
  });
  it("emits pr.opened for a bot-sender opened delivery and dispatches nothing", async () => {
    const fetchMock = await deliver("o/r", "opened");
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({ name: "pr.opened", agent: "bug-fixer", issue_number: 3, pr_number: 5 });
  });
  it("emits nothing for a factory-shaped PR from another repository", async () => {
    const fetchMock = await deliver("other/repo");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("handleWebhook epic auto-close on issues closed", () => {
  afterEach(() => vi.unstubAllGlobals());

  function mockEnv(paused = false) {
    return {
      GITHUB_WEBHOOK_SECRET: "s",
      HONEYCOMB_API_KEY: "k",
      TARGET_REPO: "o/r",
      DEPLOY_WORKFLOW_NAME: "d",
      TARGET_DEFAULT_BRANCH: "main",
      DB: {
        prepare: (sql: string) => ({
          bind: (...args: unknown[]) => ({
            run: async () => ({ meta: { changes: 1 } }),
            first: async () => {
              if (sql.includes("FROM tokens")) return { token: "ghs_test", expires_at: "2099-01-01T00:00:00Z" };
              if (sql.includes("FROM config") && args[0] === "paused") return { value: paused ? "1" : "0" };
              return null;
            },
          }),
          first: async () => (sql.includes("FROM config") ? { value: paused ? "1" : "0" } : null),
        }),
      },
    } as never;
  }

  async function sendClosedIssue(
    env: any,
    issueObj: { number: number; body: string | null },
    fetchMock: ReturnType<typeof vi.fn>,
    opts: { sender?: string; repo?: string } = {},
  ) {
    vi.stubGlobal("fetch", fetchMock);
    const body = JSON.stringify({
      action: "closed",
      repository: { full_name: opts.repo ?? "o/r" },
      sender: { login: opts.sender ?? "software-factory-agent-bot[bot]" },
      issue: issueObj,
    });
    const req = new Request("https://x/webhook", {
      method: "POST",
      body,
      headers: {
        "x-github-event": "issues",
        "x-github-delivery": "d-epic",
        "x-hub-signature-256": `sha256=${await hmacHex("s", body)}`,
      },
    });
    return handleWebhook(req, env, { waitUntil() {} } as never);
  }

  it("closes parent epic on bot-closed last child (even if child still appears in open list)", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/repos/o/r/issues?state=open")) {
        return new Response(
          JSON.stringify([
            { number: 115, title: "Epic", body: "desc", labels: [{ name: "epic" }, { name: "status:plan-review" }, { name: "plan:approved" }], state: "open" },
            // Simulate GitHub read-replica lag still returning child #117 as open:
            { number: 117, title: "Child 2", body: "Part of #115", labels: [{ name: "spike" }], state: "open" },
          ]),
        );
      }
      if (url.endsWith("/repos/o/r/issues/115") && (!init?.method || init.method === "GET")) {
        return new Response(
          JSON.stringify({
            number: 115,
            title: "Epic",
            body: "desc",
            labels: [{ name: "epic" }, { name: "enhancement" }, { name: "status:plan-review" }, { name: "plan:approved" }],
            state: "open",
          }),
        );
      }
      return new Response("{}");
    });

    const res = await sendClosedIssue(mockEnv(), { number: 117, body: "Spike\n\nPart of #115" }, fetchMock);
    expect(await res.json()).toEqual({ ignored: "bot sender" });

    const commentCall = fetchMock.mock.calls.find(([u, i]) => String(u).endsWith("/repos/o/r/issues/115/comments") && i?.method === "POST");
    expect(commentCall).toBeDefined();
    expect(JSON.parse(String(commentCall![1]!.body)).body).toContain("<!-- factory:epic-closed -->");
    expect(JSON.parse(String(commentCall![1]!.body)).body).toContain("#117");

    const patchCall = fetchMock.mock.calls.find(([u, i]) => String(u).endsWith("/repos/o/r/issues/115") && i?.method === "PATCH");
    expect(patchCall).toBeDefined();
    expect(JSON.parse(String(patchCall![1]!.body))).toEqual({
      state: "closed",
      state_reason: "completed",
      labels: ["epic", "enhancement", "status:done"],
    });

    const hcCall = fetchMock.mock.calls.find(([u]) => String(u).includes("honeycomb.io"));
    expect(hcCall).toBeDefined();
    expect(JSON.parse(String(hcCall![1]!.body))).toMatchObject({
      name: "epic.closed",
      epic_number: 115,
      trigger: "webhook",
      trigger_issue: 117,
    });
  });

  it("does not close parent epic when another child issue is still open", async () => {
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.includes("/repos/o/r/issues?state=open")) {
        return new Response(
          JSON.stringify([
            { number: 115, title: "Epic", body: "desc", labels: [{ name: "epic" }], state: "open" },
            { number: 118, title: "Child 3", body: "Part of #115", labels: [], state: "open" },
          ]),
        );
      }
      return new Response("{}");
    });

    await sendClosedIssue(mockEnv(), { number: 117, body: "Part of #115" }, fetchMock, { sender: "alice" });
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === "PATCH")).toBe(false);
  });

  it("does not close when parent lacks epic label or is already closed", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/repos/o/r/issues?state=open")) {
        return new Response(JSON.stringify([]));
      }
      if (url.endsWith("/repos/o/r/issues/115") && (!init?.method || init.method === "GET")) {
        return new Response(JSON.stringify({ number: 115, title: "Not epic", body: "", labels: [{ name: "enhancement" }], state: "open" }));
      }
      return new Response("{}");
    });

    await sendClosedIssue(mockEnv(), { number: 117, body: "Part of #115" }, fetchMock);
    expect(fetchMock.mock.calls.some(([, i]) => i?.method === "PATCH")).toBe(false);
  });

  it("skips GitHub calls when closed issue has no Part of #N, when paused, or for another repo", async () => {
    const fetchMock = vi.fn(async () => new Response("{}"));
    await sendClosedIssue(mockEnv(), { number: 50, body: "Standalone issue" }, fetchMock);
    await sendClosedIssue(mockEnv(true), { number: 117, body: "Part of #115" }, fetchMock);
    await sendClosedIssue(mockEnv(), { number: 117, body: "Part of #115" }, fetchMock, { repo: "other/repo" });
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("handleWebhook SHA-aware reviewer debounce", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  interface TestRun {
    id: string;
    agent: string;
    subject: string;
    pr_number?: number | null;
    status: string;
    stop_reason: string | null;
    dispatched_at: string;
    finished_at: string | null;
    head_sha: string | null;
  }

  function makeHarness(initialRuns: TestRun[] = [], opts: { workflowStatus?: number } = {}) {
    const runs: TestRun[] = [...initialRuns];
    const locks = new Set<string>();
    const events = new Set<string>();
    const env = {
      GITHUB_WEBHOOK_SECRET: "s",
      FACTORY_TOKEN: "t",
      HONEYCOMB_API_KEY: "k",
      HONEYCOMB_DATASET: "factory",
      TARGET_REPO: "o/r",
      FACTORY_REPO: "o/f",
      FACTORY_REF: "main",
      DEPLOY_WORKFLOW_NAME: "d",
      TARGET_DEFAULT_BRANCH: "main",
      DAILY_MODEL_CALLS: "400",
      DAILY_PAID_CAP_USD: "0.5",
      RUN_PAID_CAP_USD: "0.3",
      DB: {
        prepare: (sql: string) => {
          const exec = {
            args: [] as unknown[],
            bind(...args: unknown[]) {
              exec.args = args;
              return exec;
            },
            async run() {
              const a = exec.args;
              if (sql.startsWith("INSERT OR IGNORE INTO events")) {
                const id = a[0] as string;
                if (events.has(id)) return { meta: { changes: 0 } };
                events.add(id);
                return { meta: { changes: 1 } };
              }
              if (sql.startsWith("DELETE FROM events WHERE delivery_id = ?")) {
                events.delete(a[0] as string);
                return { meta: { changes: 1 } };
              }
              if (sql.startsWith("INSERT OR IGNORE INTO locks")) {
                const key = `${a[0]}:${a[1]}`;
                if (locks.has(key)) return { meta: { changes: 0 } };
                locks.add(key);
                return { meta: { changes: 1 } };
              }
              if (sql.startsWith("DELETE FROM locks")) {
                locks.delete(`${a[0]}:${a[1]}`);
                return { meta: { changes: 1 } };
              }
              if (sql.startsWith("INSERT INTO runs")) {
                const id = a[0] as string;
                if (runs.some((r) => r.id === id)) throw new Error("UNIQUE constraint failed: runs.id");
                runs.push({
                  id,
                  agent: a[1] as string,
                  subject: a[3] as string,
                  pr_number: (a[6] as number | null) ?? null,
                  status: "dispatched",
                  stop_reason: null,
                  dispatched_at: a[7] as string,
                  finished_at: null,
                  head_sha: (a[9] as string | null) ?? null,
                });
                return { meta: { changes: 1 } };
              }
              if (sql.startsWith("UPDATE runs SET status = 'failed', stop_reason = 'dispatch_failed'")) {
                const [finished_at, id] = a as [string, string];
                const row = runs.find((r) => r.id === id && (!sql.includes("status = 'dispatched'") || r.status === "dispatched"));
                if (!row) return { meta: { changes: 0 } };
                row.status = "failed";
                row.stop_reason = "dispatch_failed";
                row.finished_at = finished_at;
                return { meta: { changes: 1 } };
              }
              return { meta: { changes: 1 } };
            },
            async first() {
              if (sql.includes("FROM tokens")) return { token: "ghs_test", expires_at: "2099-01-01T00:00:00Z" };
              if (sql.includes("FROM config") && exec.args[0] === "paused") return { value: "0" };
              return null;
            },
            async all() {
              if (sql.startsWith("SELECT status, finished_at, head_sha, stop_reason FROM runs WHERE agent = ?")) {
                const matchesPr = sql.includes("pr_number = ?");
                const [agent, subject, prNum] = exec.args as [string, string, number | undefined];
                const filtered = runs
                  .filter(
                    (r) =>
                      r.agent === agent &&
                      (r.subject === subject ||
                        (matchesPr && r.pr_number === prNum && (r.status === "dispatched" || r.status === "started"))) &&
                      r.stop_reason !== "dispatch_failed",
                  )
                  .sort((x, y) => y.dispatched_at.localeCompare(x.dispatched_at))
                  .slice(0, 5);
                return { results: filtered };
              }
              if (sql.startsWith("SELECT status, finished_at, model_calls, reserved_calls FROM runs")) return { results: [] };
              if (sql.startsWith("SELECT id, status, finished_at, stop_reason, paid_cost_usd, paid_reserved_usd FROM runs")) return { results: [] };
              return { results: [] };
            },
          };
          return exec;
        },
      },
    } as never;

    const workflowStatus = opts.workflowStatus ?? 204;
    let nextStatus = workflowStatus;
    const fetchMock = vi.fn(async (url: string) => {
      if (String(url).includes("/actions/workflows/")) {
        return nextStatus === 204 ? new Response(null, { status: 204 }) : new Response("err", { status: nextStatus });
      }
      return new Response("{}");
    });
    vi.stubGlobal("fetch", fetchMock);

    const post = async (delivery: string, event: string, payload: unknown) => {
      const body = JSON.stringify(payload);
      const req = new Request("https://x/webhook", {
        method: "POST",
        body,
        headers: {
          "x-github-event": event,
          "x-github-delivery": delivery,
          "x-hub-signature-256": `sha256=${await hmacHex("s", body)}`,
        },
      });
      return handleWebhook(req, env, { waitUntil() {} } as never);
    };
    return {
      runs,
      locks,
      fetchMock,
      post,
      setWorkflowStatus(code: number) {
        nextStatus = code;
      },
    };
  }

  it("dispatches post-revise check_suite on sha2 3m after sha1 review, records head_sha, then debounces duplicate sha2", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T22:03:00Z"));
    const h = makeHarness([
      {
        id: "rev-1",
        agent: "reviewer",
        subject: "pr:180",
        status: "success",
        stop_reason: "end_turn",
        dispatched_at: "2026-12-31T21:49:00Z",
        finished_at: "2026-12-31T22:00:00Z",
        head_sha: "sha1",
      },
    ]);

    const res1 = await h.post("d-1", "check_suite", {
      action: "completed",
      repository: { full_name: "o/r" },
      sender: { login: "github-actions[bot]" },
      check_suite: { head_sha: "sha2", pull_requests: [{ number: 180, head: { sha: "sha2" } }] },
    });
    const body1 = (await res1.json()) as { outcomes: Record<string, unknown>[] };
    expect(res1.status).toBe(202);
    expect(body1.outcomes[0]).toMatchObject({ agent: "reviewer", subject: "pr:180", head_sha: "sha2" });
    expect(body1.outcomes[0].skipped).toBeUndefined();
    expect(h.runs[1]).toMatchObject({ agent: "reviewer", subject: "pr:180", head_sha: "sha2" });

    // Finish the sha2 review and verify a duplicate check_suite on sha2 within 5m IS debounced.
    h.runs[1].status = "success";
    h.runs[1].finished_at = "2026-12-31T22:04:00Z";
    h.locks.delete("reviewer:pr:180");
    vi.setSystemTime(new Date("2026-12-31T22:06:00Z"));

    const res2 = await h.post("d-2", "check_suite", {
      action: "completed",
      repository: { full_name: "o/r" },
      sender: { login: "github-actions[bot]" },
      check_suite: { head_sha: "sha2", pull_requests: [{ number: 180, head: { sha: "sha2" } }] },
    });
    const body2 = (await res2.json()) as { outcomes: Record<string, unknown>[] };
    expect(body2.outcomes[0]).toMatchObject({ agent: "reviewer", subject: "pr:180", head_sha: "sha2", skipped: "debounced" });
  });

  it("dispatches check_suite on rebased sha2 2m after approval-triggered sha1 review (#178)", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T23:12:30Z"));
    const h = makeHarness([
      {
        id: "rev-178",
        agent: "reviewer",
        subject: "pr:178",
        status: "success",
        stop_reason: "reused_review",
        dispatched_at: "2026-12-31T23:10:00Z",
        finished_at: "2026-12-31T23:10:30Z",
        head_sha: "sha1",
      },
    ]);

    const res = await h.post("d-178", "check_suite", {
      action: "completed",
      repository: { full_name: "o/r" },
      sender: { login: "github-actions[bot]" },
      check_suite: { head_sha: "sha2", pull_requests: [{ number: 178 }] },
    });
    const body = (await res.json()) as { outcomes: Record<string, unknown>[] };
    expect(res.status).toBe(202);
    expect(body.outcomes[0]).toMatchObject({ agent: "reviewer", subject: "pr:178", head_sha: "sha2" });
    expect(body.outcomes[0].skipped).toBeUndefined();
    expect(h.runs[1].head_sha).toBe("sha2");
  });

  it("does not debounce retry when the only recent run was dispatch_failed", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T23:12:00Z"));
    const h = makeHarness([
      {
        id: "rev-fail",
        agent: "reviewer",
        subject: "pr:180",
        status: "failed",
        stop_reason: "dispatch_failed",
        dispatched_at: "2026-12-31T23:11:00Z",
        finished_at: "2026-12-31T23:11:01Z",
        head_sha: "sha2",
      },
    ]);

    const res = await h.post("d-retry", "check_suite", {
      action: "completed",
      repository: { full_name: "o/r" },
      sender: { login: "github-actions[bot]" },
      check_suite: { head_sha: "sha2", pull_requests: [{ number: 180, head: { sha: "sha2" } }] },
    });
    const body = (await res.json()) as { outcomes: Record<string, unknown>[] };
    expect(res.status).toBe(202);
    expect(body.outcomes[0]).toMatchObject({ agent: "reviewer", subject: "pr:180", head_sha: "sha2" });
    expect(body.outcomes[0].skipped).toBeUndefined();
  });

  it("handles same-minute dispatch failure and retry via unique nonce without collision", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T23:12:10Z"));
    const h = makeHarness([], { workflowStatus: 500 });
    const payload = {
      action: "completed",
      repository: { full_name: "o/r" },
      sender: { login: "github-actions[bot]" },
      check_suite: { head_sha: "sha2", pull_requests: [{ number: 180, head: { sha: "sha2" } }] },
    };

    const failRes = await h.post("d-same-min", "check_suite", payload);
    expect(failRes.status).toBe(502);
    expect(h.runs[0]).toMatchObject({ status: "failed", stop_reason: "dispatch_failed", head_sha: "sha2" });

    vi.setSystemTime(new Date("2026-12-31T23:12:40Z"));
    h.setWorkflowStatus(204);
    const retryRes = await h.post("d-same-min", "check_suite", payload);
    expect(retryRes.status).toBe(202);
    expect(h.runs).toHaveLength(2);
    expect(h.runs[0].id).not.toBe(h.runs[1].id);
    expect(h.runs[1]).toMatchObject({ status: "dispatched", head_sha: "sha2" });
  });

  it("debounces pre-0005 null head_sha rows, persists head_sha on pull_request/pull_request_review, and blocks concurrent dependabot review", async () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-31T23:12:00Z"));
    const h = makeHarness([
      {
        id: "rev-null",
        agent: "reviewer",
        subject: "pr:180",
        status: "success",
        stop_reason: "end_turn",
        dispatched_at: "2026-12-31T23:09:00Z",
        finished_at: "2026-12-31T23:10:00Z",
        head_sha: null,
      },
      {
        id: "rev-dep-inflight",
        agent: "reviewer",
        subject: "dependabot",
        pr_number: 178,
        status: "started",
        stop_reason: null,
        dispatched_at: "2026-12-31T23:11:00Z",
        finished_at: null,
        head_sha: "dep-sha1",
      },
    ]);

    // Pre-0005 null head_sha row still debounces within 5m
    const resNull = await h.post("d-null", "pull_request", {
      action: "synchronize",
      repository: { full_name: "o/r" },
      sender: { login: "alice" },
      pull_request: { number: 180, head: { sha: "sha2" } },
    });
    expect(((await resNull.json()) as { outcomes: Record<string, unknown>[] }).outcomes[0]).toMatchObject({ skipped: "debounced" });

    // In-flight dependabot sweep for pr_number 178 blocks concurrent pr:178 webhook
    const resDep = await h.post("d-dep", "pull_request", {
      action: "synchronize",
      repository: { full_name: "o/r" },
      sender: { login: "alice" },
      pull_request: { number: 178, head: { sha: "dep-sha2" } },
    });
    expect(((await resDep.json()) as { outcomes: Record<string, unknown>[] }).outcomes[0]).toMatchObject({ skipped: "debounced" });

    // pull_request_review approval persists head_sha
    const resApp = await h.post("d-app", "pull_request_review", {
      action: "submitted",
      repository: { full_name: "o/r" },
      sender: { login: "alice" },
      pull_request: { number: 180, head: { sha: "sha-app" } },
      review: { state: "approved" },
    });
    expect(resApp.status).toBe(202);
    expect(h.runs[h.runs.length - 1]).toMatchObject({ agent: "reviewer", subject: "pr:180", head_sha: "sha-app" });

    // New pull_request.synchronize on a fresh PR persists head_sha
    const resPr = await h.post("d-pr", "pull_request", {
      action: "synchronize",
      repository: { full_name: "o/r" },
      sender: { login: "alice" },
      pull_request: { number: 185, head: { sha: "sha-pr" } },
    });
    expect(resPr.status).toBe(202);
    expect(h.runs[h.runs.length - 1]).toMatchObject({ agent: "reviewer", subject: "pr:185", head_sha: "sha-pr" });
  });
});
