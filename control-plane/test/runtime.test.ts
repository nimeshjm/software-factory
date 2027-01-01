import { afterEach, describe, expect, it, vi } from "vitest";
import { isHttps, sendAlert } from "../src/alert";
import { dispatchRun } from "../src/dispatch";
import worker from "../src/index";
import { runTick } from "../src/scheduler";
import type { Env, RunRow } from "../src/types";

const NOW = new Date("2027-01-01T12:00:00.000Z");

interface LockRow {
  agent: string;
  subject: string;
  run_id: string;
  created_at: string;
}

class StrictMemoryDB {
  runs = new Map<string, RunRow>();
  locks = new Map<string, LockRow>();
  config = new Map<string, string>([["paused", "0"]]);
  tokens = new Map<string, { token: string; expires_at: string }>();

  prepare(rawSql: string) {
    const sql = rawSql.replace(/\s+/g, " ").trim();
    const db = this;
    const make = (args: unknown[]) => ({
      bind: (...next: unknown[]) => make(next),
      async first<T>() {
        if (sql.startsWith("SELECT value FROM config WHERE key =")) {
          const k = String(args[0]);
          const v = db.config.get(k);
          return (v === undefined ? null : { value: v }) as T | null;
        }
        if (sql === "SELECT * FROM runs WHERE id = ?") {
          return (db.runs.get(String(args[0])) ?? null) as T | null;
        }
        if (sql.startsWith("SELECT COALESCE(SUM(")) {
          return { used: 0, reserved: 0, paid: 0, paid_reserved: 0 } as T;
        }
        if (sql.startsWith("SELECT token, expires_at FROM tokens")) {
          const row = db.tokens.get(String(args[0]));
          return (row ?? null) as T | null;
        }
        throw new Error(`StrictMemoryDB unhandled first(): ${sql}`);
      },
      async all<T>() {
        if (sql.includes("FROM runs WHERE status IN ('dispatched','started')")) {
          const results = [...db.runs.values()].filter((r) => r.status === "dispatched" || r.status === "started");
          return { results } as D1Result<T>;
        }
        if (sql.includes("FROM runs WHERE dispatched_at >=")) {
          const since = String(args[0]);
          const results = [...db.runs.values()].filter((r) => r.dispatched_at >= since);
          return { results } as D1Result<T>;
        }
        if (sql.startsWith("SELECT key, value FROM config")) {
          return { results: [...db.config.entries()].map(([key, value]) => ({ key, value })) } as D1Result<T>;
        }
        throw new Error(`StrictMemoryDB unhandled all(): ${sql}`);
      },
      async run() {
        if (sql.startsWith("INSERT INTO config (key, value) VALUES ('paused'")) {
          db.config.set("paused", String(args[0]));
          return { meta: { changes: 1 } };
        }
        if (sql === "DELETE FROM config WHERE key = 'paid_blocked_month'") {
          const existed = db.config.delete("paid_blocked_month");
          return { meta: { changes: existed ? 1 : 0 } };
        }
        if (sql.startsWith("INSERT INTO config (key, value) VALUES ('last_tick'")) {
          db.config.set("last_tick", String(args[0]));
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("INSERT OR IGNORE INTO locks")) {
          const [agent, subject, run_id, created_at] = args as [string, string, string, string];
          const k = `${agent}:${subject}`;
          if (db.locks.has(k)) return { meta: { changes: 0 } };
          db.locks.set(k, { agent, subject, run_id, created_at });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("DELETE FROM locks WHERE agent = ? AND subject = ? AND run_id = ?")) {
          const [agent, subject, run_id] = args as [string, string, string];
          const k = `${agent}:${subject}`;
          const cur = db.locks.get(k);
          if (cur && cur.run_id === run_id) {
            db.locks.delete(k);
            return { meta: { changes: 1 } };
          }
          return { meta: { changes: 0 } };
        }
        if (sql === "DELETE FROM locks WHERE run_id = ?") {
          let changes = 0;
          for (const [k, v] of db.locks.entries()) {
            if (v.run_id === String(args[0])) {
              db.locks.delete(k);
              changes += 1;
            }
          }
          return { meta: { changes } };
        }
        if (sql.startsWith("INSERT INTO runs")) {
          const [id, agent, phase, subject, trigger, issue_number, pr_number, dispatched_at, reserved_calls, head_sha] = args as [
            string, string, string, string, string, number | null, number | null, string, number, string | null,
          ];
          db.runs.set(id, {
            id,
            agent,
            phase,
            subject,
            trigger,
            issue_number,
            pr_number,
            dispatched_at,
            started_at: null,
            finished_at: null,
            status: "dispatched",
            stop_reason: null,
            model_calls: 0,
            reserved_calls,
            workflow_run_url: null,
            error: null,
            paid_cost_usd: 0,
            paid_reserved_usd: 0,
            head_sha,
          });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("UPDATE runs SET status = 'failed', stop_reason = 'dispatch_failed'")) {
          const [finished_at, id] = args as [string, string];
          const r = db.runs.get(id);
          if (r && r.status === "dispatched") {
            r.status = "failed";
            r.stop_reason = "dispatch_failed";
            r.finished_at = finished_at;
            return { meta: { changes: 1 } };
          }
          return { meta: { changes: 0 } };
        }
        if (sql.startsWith("UPDATE runs SET status = 'lost', stop_reason = 'timeout_no_report'")) {
          const [finished_at, id] = args as [string, string];
          const r = db.runs.get(id);
          if (r && (r.status === "dispatched" || r.status === "started")) {
            r.status = "lost";
            r.stop_reason = "timeout_no_report";
            r.finished_at = finished_at;
            return { meta: { changes: 1 } };
          }
          return { meta: { changes: 0 } };
        }
        if (sql.startsWith("DELETE FROM webhook_payloads")) {
          return { meta: { changes: 0 } };
        }
        if (sql.startsWith("INSERT OR REPLACE INTO tokens") || sql.startsWith("INSERT INTO tokens")) {
          const [key, token, expires_at] = args as [string, string, string];
          db.tokens.set(key, { token, expires_at });
          return { meta: { changes: 1 } };
        }
        throw new Error(`StrictMemoryDB unhandled run(): ${sql}`);
      },
    });
    return make([]);
  }
}

function makeCtx(): ExecutionContext {
  return {
    waitUntil: () => undefined,
    passThroughOnException: () => undefined,
    props: {},
  } as unknown as ExecutionContext;
}

function makeEnv(db: StrictMemoryDB, overrides: Partial<Env> = {}): Env {
  return {
    DB: db as unknown as D1Database,
    FACTORY_TOKEN: "secret-tok",
    GITHUB_WEBHOOK_SECRET: "wh-secret",
    FACTORY_REPO: "o/factory",
    FACTORY_REF: "main",
    TARGET_REPO: "o/target",
    FACTORY_APP_ID: "1",
    FACTORY_APP_PRIVATE_KEY: "",
    DAILY_MODEL_CALLS: "400",
    MAX_OPEN_FACTORY_PRS: "3",
    ...overrides,
  } as Env;
}

function seedTokens(db: StrictMemoryDB): void {
  const farFuture = "2099-01-01T00:00:00.000Z";
  db.tokens.set("install:o/factory", { token: "tok-f", expires_at: farFuture });
  db.tokens.set("install:o/target", { token: "tok-t", expires_at: farFuture });
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("alert.ts", () => {
  it("validates https URLs strictly", () => {
    expect(isHttps("https://hooks.example.com/abc")).toBe(true);
    expect(isHttps("http://hooks.example.com/abc")).toBe(false);
    expect(isHttps("not a url")).toBe(false);
  });

  it("posts JSON on https and never throws on network error or http URL", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(new Response("ok", { status: 200 }));
    await sendAlert(makeEnv(new StrictMemoryDB(), { ALERT_WEBHOOK_URL: "http://insecure.example" }), "no");
    expect(fetchMock).not.toHaveBeenCalled();

    await sendAlert(makeEnv(new StrictMemoryDB(), { ALERT_WEBHOOK_URL: "https://hooks.example.com/x" }), "hello", makeCtx());
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("https://hooks.example.com/x");
    expect(JSON.parse(String(init?.body))).toEqual({ text: "hello", content: "hello" });

    fetchMock.mockRejectedValueOnce(new Error("boom"));
    await expect(
      sendAlert(makeEnv(new StrictMemoryDB(), { ALERT_WEBHOOK_URL: "https://hooks.example.com/x" }), "fail-safe"),
    ).resolves.toBeUndefined();
  });
});

describe("dispatch.ts", () => {
  it("enforces lock contention, records head_sha on success, and releases lock on dispatch failure", async () => {
    const db = new StrictMemoryDB();
    seedTokens(db);
    const env = makeEnv(db, { ALERT_WEBHOOK_URL: "https://hooks.example.com/a" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response(null, { status: 204 }));

    const req = {
      agent: "reviewer",
      subject: "pr:10",
      inputs: { run_id: "r1", issue: "", pr: "10", phase: "review", dry_run: "false" },
      reservedCalls: 10,
      trigger: "webhook",
      headSha: "deadbeef",
    };

    const ok = await dispatchRun(env, req, makeCtx(), NOW);
    expect(ok).toEqual({ ok: true, runId: "r1" });
    expect(db.runs.get("r1")?.head_sha).toBe("deadbeef");

    const locked = await dispatchRun(env, { ...req, inputs: { ...req.inputs, run_id: "r2" } }, makeCtx(), NOW);
    expect(locked).toEqual({ ok: false, reason: "locked" });

    // Dispatch failure releases lock, marks dispatch_failed, and fires alert.
    fetchMock.mockResolvedValueOnce(new Response("bad", { status: 500 }));
    fetchMock.mockResolvedValueOnce(new Response("ok", { status: 200 }));
    const fail = await dispatchRun(
      env,
      { ...req, subject: "pr:11", inputs: { ...req.inputs, run_id: "r3", pr: "11" } },
      makeCtx(),
      NOW,
    );
    expect(fail.ok).toBe(false);
    if (!fail.ok) expect(fail.reason).toBe("dispatch_failed");
    expect(db.locks.has("reviewer:pr:11")).toBe(false);
    expect(db.runs.get("r3")?.status).toBe("failed");
    expect(db.runs.get("r3")?.stop_reason).toBe("dispatch_failed");
    expect(fetchMock.mock.calls.some(([u]) => String(u) === "https://hooks.example.com/a")).toBe(true);
  });
});

describe("index.ts routing and auth", () => {
  it("handles admin pause/resume clearing paid_blocked_month, auth 401, 400, 404, status, and dashboard", async () => {
    const db = new StrictMemoryDB();
    db.config.set("paid_blocked_month", "2027-01");
    const env = makeEnv(db);
    const ctx = makeCtx();

    const unauth = await worker.fetch(new Request("https://cp.test/admin/pause", { method: "POST" }), env, ctx);
    expect(unauth.status).toBe(401);

    const authHeaders = { authorization: "Bearer secret-tok" };
    const pause = await worker.fetch(new Request("https://cp.test/admin/pause", { method: "POST", headers: authHeaders }), env, ctx);
    expect(pause.status).toBe(200);
    expect(await pause.json()).toEqual({ paused: true });
    expect(db.config.get("paused")).toBe("1");

    const resume = await worker.fetch(new Request("https://cp.test/admin/resume", { method: "POST", headers: authHeaders }), env, ctx);
    expect(resume.status).toBe(200);
    expect(await resume.json()).toEqual({ paused: false });
    expect(db.config.get("paused")).toBe("0");
    expect(db.config.has("paid_blocked_month")).toBe(false);

    const badPath = await worker.fetch(new Request("https://cp.test/runs/%E0%A4%A/started", { method: "POST", headers: authHeaders }), env, ctx);
    expect(badPath.status).toBe(400);

    const notFound = await worker.fetch(new Request("https://cp.test/nope"), env, ctx);
    expect(notFound.status).toBe(404);

    const statusRes = await worker.fetch(new Request("https://cp.test/status"), env, ctx);
    expect(statusRes.status).toBe(200);
    const statusJson = (await statusRes.json()) as { paused: boolean };
    expect(statusJson.paused).toBe(false);

    // Dashboard JSON & HTML routing (with cached token and mocked GitHub lists).
    seedTokens(db);
    vi.spyOn(globalThis, "fetch").mockResolvedValue(new Response("[]", { status: 200 }));
    const dashJson = await worker.fetch(new Request("https://cp.test/dashboard?format=json"), env, ctx);
    expect(dashJson.status).toBe(200);
    expect(dashJson.headers.get("cache-control")).toBe("public, max-age=60");
    expect(dashJson.headers.get("content-type")).toContain("application/json");

    const dashHtml = await worker.fetch(
      new Request("https://cp.test/dashboard", { headers: { accept: "text/html" } }),
      env,
      ctx,
    );
    expect(dashHtml.status).toBe(200);
    expect(dashHtml.headers.get("content-type")).toContain("text/html");
  });
});

describe("scheduler.ts non-paused runTick", () => {
  it("marks overdue runs lost, releases locks, alerts, and persists last_tick", async () => {
    const db = new StrictMemoryDB();
    seedTokens(db);
    const oldTime = "2027-01-01T08:00:00.000Z";
    db.runs.set("lost-1", {
      id: "lost-1",
      agent: "builder",
      phase: "implement",
      subject: "issue:1",
      trigger: "cron",
      issue_number: 1,
      pr_number: null,
      dispatched_at: oldTime,
      started_at: null,
      finished_at: null,
      status: "dispatched",
      stop_reason: null,
      model_calls: 0,
      reserved_calls: 20,
      workflow_run_url: null,
      error: null,
      paid_cost_usd: 0,
      paid_reserved_usd: 0,
      head_sha: null,
    });
    db.locks.set("builder:issue:1", { agent: "builder", subject: "issue:1", run_id: "lost-1", created_at: oldTime });

    const env = makeEnv(db, { ALERT_WEBHOOK_URL: "https://hooks.example.com/alert" });
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const u = String(input);
      if (u.includes("api.github.com")) return new Response("[]", { status: 200 });
      return new Response("ok", { status: 200 });
    });

    const decisions = await runTick(env, makeCtx(), NOW);
    expect(decisions.some((d) => d.kind === "mark_lost" && d.runId === "lost-1")).toBe(true);
    expect(db.runs.get("lost-1")?.status).toBe("lost");
    expect(db.runs.get("lost-1")?.stop_reason).toBe("timeout_no_report");
    expect(db.locks.size).toBe(0);
    expect(fetchMock.mock.calls.some(([u]) => String(u) === "https://hooks.example.com/alert")).toBe(true);
    expect(db.config.has("last_tick")).toBe(true);
  });

  it("catches errors in runTick and records tick error in last_tick", async () => {
    const db = new StrictMemoryDB();
    seedTokens(db);
    const env = makeEnv(db, { ALERT_WEBHOOK_URL: "https://hooks.example.com/alert" });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      if (String(input).includes("api.github.com")) return new Response("boom", { status: 502 });
      return new Response("ok", { status: 200 });
    });

    const decisions = await runTick(env, makeCtx(), NOW);
    expect(decisions).toEqual([]);
    const lastTick = JSON.parse(db.config.get("last_tick") ?? "{}") as { decisions: Array<{ kind: string }> };
    expect(lastTick.decisions[0]?.kind).toBe("error");
  });
});
