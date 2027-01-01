import { afterEach, describe, expect, it, vi } from "vitest";
import {
  MAX_STORED_PAYLOAD_BYTES,
  handleGenericWebhook,
  handleGetWebhookPayload,
  pruneExpiredWebhookPayloads,
  type WebhookSourceConfig,
} from "../src/generic-webhooks";
import worker from "../src/index";
import { runTick } from "../src/scheduler";
import type { Env } from "../src/types";
import { hmacHex } from "../src/webhooks";

interface EventRow {
  delivery_id: string;
  received_at: string;
  event: string | null;
  action: string | null;
}

interface LockRow {
  agent: string;
  subject: string;
  run_id: string;
  created_at: string;
}

interface RunDbRow {
  id: string;
  agent: string;
  phase: string | null;
  subject: string;
  trigger: string | null;
  issue_number: number | null;
  pr_number: number | null;
  dispatched_at: string;
  started_at: string | null;
  finished_at: string | null;
  status: string;
  stop_reason: string | null;
  model_calls: number;
  reserved_calls: number;
  workflow_run_url: string | null;
  paid_cost_usd?: number;
  paid_reserved_usd?: number;
  head_sha?: string | null;
}

interface WebhookPayloadRow {
  run_id: string;
  source: string;
  subject: string;
  received_at: string;
  payload_json: string;
}

class MemoryD1 {
  events = new Map<string, EventRow>();
  locks = new Map<string, LockRow>();
  runs = new Map<string, RunDbRow>();
  config = new Map<string, string>([["paused", "0"]]);
  tokens = new Map<string, { token: string; expires_at: string }>([
    ["install:o/factory", { token: "ghs_test", expires_at: "2099-01-01T00:00:00.000Z" }],
    ["install:o/target", { token: "ghs_test", expires_at: "2099-01-01T00:00:00.000Z" }],
  ]);
  webhookPayloads = new Map<string, WebhookPayloadRow>();

  prepare(sql: string) {
    const db = this;
    const exec = {
      args: [] as unknown[],
      bind(...args: unknown[]) {
        exec.args = args;
        return exec;
      },
      async run() {
        const a = exec.args;
        if (sql.startsWith("INSERT OR IGNORE INTO events")) {
          const [delivery_id, received_at, event, action] = a as [string, string, string | null, string | null];
          if (db.events.has(delivery_id)) return { meta: { changes: 0 } };
          db.events.set(delivery_id, { delivery_id, received_at, event, action });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("DELETE FROM events WHERE delivery_id = ?")) {
          const existed = db.events.delete(a[0] as string);
          return { meta: { changes: existed ? 1 : 0 } };
        }
        if (sql.startsWith("INSERT OR IGNORE INTO locks")) {
          const [agent, subject, run_id, created_at] = a as [string, string, string, string];
          const key = `${agent}\0${subject}`;
          if (db.locks.has(key)) return { meta: { changes: 0 } };
          db.locks.set(key, { agent, subject, run_id, created_at });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("DELETE FROM locks WHERE agent = ? AND subject = ? AND run_id = ?")) {
          const [agent, subject, run_id] = a as [string, string, string];
          const key = `${agent}\0${subject}`;
          const row = db.locks.get(key);
          if (row && row.run_id === run_id) {
            db.locks.delete(key);
            return { meta: { changes: 1 } };
          }
          return { meta: { changes: 0 } };
        }
        if (sql.startsWith("DELETE FROM locks WHERE run_id = ?")) {
          let changes = 0;
          for (const [k, v] of db.locks.entries()) {
            if (v.run_id === a[0]) {
              db.locks.delete(k);
              changes++;
            }
          }
          return { meta: { changes } };
        }
        if (sql.startsWith("INSERT INTO runs")) {
          const [id, agent, phase, subject, trigger, issue_number, pr_number, dispatched_at, reserved_calls, head_sha] = a as [
            string,
            string,
            string | null,
            string,
            string | null,
            number | null,
            number | null,
            string,
            number,
            string | null | undefined,
          ];
          if (db.runs.has(id)) throw new Error("UNIQUE constraint failed: runs.id");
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
            head_sha: head_sha ?? null,
          });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("UPDATE runs SET status = 'failed', stop_reason = 'dispatch_failed'")) {
          const [finished_at, id] = a as [string, string];
          const r = db.runs.get(id);
          if (!r) return { meta: { changes: 0 } };
          r.status = "failed";
          r.stop_reason = "dispatch_failed";
          r.finished_at = finished_at;
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("INSERT INTO webhook_payloads")) {
          const [run_id, source, subject, received_at, payload_json] = a as [string, string, string, string, string];
          if (db.webhookPayloads.has(run_id)) throw new Error("UNIQUE constraint failed: webhook_payloads.run_id");
          db.webhookPayloads.set(run_id, { run_id, source, subject, received_at, payload_json });
          return { meta: { changes: 1 } };
        }
        if (sql.startsWith("DELETE FROM webhook_payloads WHERE run_id = ?")) {
          const existed = db.webhookPayloads.delete(a[0] as string);
          return { meta: { changes: existed ? 1 : 0 } };
        }
        if (sql.startsWith("DELETE FROM webhook_payloads WHERE received_at < ?")) {
          const cutoff = a[0] as string;
          let changes = 0;
          for (const [k, v] of db.webhookPayloads.entries()) {
            if (v.received_at < cutoff) {
              db.webhookPayloads.delete(k);
              changes++;
            }
          }
          return { meta: { changes } };
        }
        if (sql.startsWith("INSERT INTO config (key, value) VALUES ('last_tick'")) {
          db.config.set("last_tick", a[0] as string);
          return { meta: { changes: 1 } };
        }
        return { meta: { changes: 0 } };
      },
      async first<T = unknown>(): Promise<T | null> {
        const a = exec.args;
        if (sql.startsWith("SELECT value FROM config WHERE key = 'paused'")) {
          const v = db.config.get("paused");
          return (v !== undefined ? { value: v } : null) as T | null;
        }
        if (sql.startsWith("SELECT value FROM config WHERE key = 'paid_blocked_month'")) {
          const v = db.config.get("paid_blocked_month");
          return (v !== undefined ? { value: v } : null) as T | null;
        }
        if (sql.includes("FROM tokens")) {
          const t = db.tokens.get(a[0] as string);
          return (t ?? null) as T | null;
        }
        if (sql.startsWith("SELECT run_id, source, subject, received_at, payload_json FROM webhook_payloads WHERE run_id = ?")) {
          const row = db.webhookPayloads.get(a[0] as string);
          return (row ?? null) as T | null;
        }
        return null;
      },
      async all<T = unknown>(): Promise<{ results: T[] }> {
        const a = exec.args;
        if (sql.startsWith("SELECT status, finished_at, model_calls, reserved_calls FROM runs")) {
          const dayStart = a[0] as string;
          const results = [...db.runs.values()].filter(
            (r) => r.status === "dispatched" || r.status === "started" || (r.finished_at !== null && r.finished_at >= dayStart),
          );
          return { results: results as T[] };
        }
        if (sql.startsWith("SELECT id, status, finished_at, stop_reason, paid_cost_usd, paid_reserved_usd FROM runs")) {
          const dayStart = a[0] as string;
          const results = [...db.runs.values()].filter(
            (r) => r.status === "dispatched" || r.status === "started" || (r.finished_at !== null && r.finished_at >= dayStart),
          );
          return { results: results as T[] };
        }
        if (sql.startsWith("SELECT status, finished_at") && sql.includes("FROM runs WHERE agent = ? AND subject = ?")) {
          const [agent, subject] = a as [string, string];
          const excludeDispatchFailed = sql.includes("stop_reason != 'dispatch_failed'");
          const results = [...db.runs.values()]
            .filter(
              (r) =>
                r.agent === agent &&
                r.subject === subject &&
                (!excludeDispatchFailed || r.stop_reason !== "dispatch_failed"),
            )
            .sort((x, y) => y.dispatched_at.localeCompare(x.dispatched_at))
            .slice(0, 5);
          return { results: results as T[] };
        }
        if (sql.startsWith("SELECT id, agent, subject, dispatched_at, reserved_calls FROM runs WHERE status IN")) {
          const results = [...db.runs.values()].filter((r) => r.status === "dispatched" || r.status === "started");
          return { results: results as T[] };
        }
        if (
          sql.startsWith("SELECT agent, subject, dispatched_at, status, stop_reason FROM runs WHERE dispatched_at >=") ||
          sql.startsWith("SELECT agent, subject, pr_number, dispatched_at, finished_at, status, stop_reason, head_sha FROM runs WHERE dispatched_at >=")
        ) {
          const since = a[0] as string;
          const results = [...db.runs.values()].filter((r) => r.dispatched_at >= since);
          return { results: results as T[] };
        }
        return { results: [] };
      },
    };
    return exec;
  }
}

function makeEnv(db: MemoryD1, overrides: Record<string, unknown> = {}): Env & Record<string, unknown> {
  return {
    DB: db as unknown as D1Database,
    TARGET_REPO: "o/target",
    FACTORY_REPO: "o/factory",
    TARGET_DEFAULT_BRANCH: "main",
    DEPLOY_WORKFLOW_NAME: "deploy",
    FACTORY_REF: "main",
    DAILY_MODEL_CALLS: "400",
    MAX_OPEN_FACTORY_PRS: "3",
    HONEYCOMB_DATASET: "factory",
    DAILY_PAID_CAP_USD: "0.5",
    RUN_PAID_CAP_USD: "0.5",
    FACTORY_APP_ID: "1",
    FACTORY_APP_PRIVATE_KEY: "unused",
    GITHUB_WEBHOOK_SECRET: "gh-secret",
    FACTORY_TOKEN: "factory-token",
    HONEYCOMB_API_KEY: "hc-key",
    HONEYCOMB_WEBHOOK_SECRET: "hook-secret",
    HMAC_SECRET: "hmac-secret",
    BEARER_SECRET: "bearer-secret",
    ...overrides,
  };
}

function makeSource(overrides: Partial<WebhookSourceConfig> = {}): WebhookSourceConfig {
  return {
    name: "honeycomb-trigger",
    enabled: true,
    auth: {
      mode: "header_token",
      header: "X-Honeycomb-Webhook-Token",
      secret_env: "HONEYCOMB_WEBHOOK_SECRET",
      signature_prefix: "",
    },
    delivery_id_header: "X-Honeycomb-Delivery-Id",
    target_agent: "incident-responder",
    subject_json_path: "trigger.id",
    debounce_minutes: 60,
    max_payload_bytes: 32768,
    match: { status: "TRIGGERED" },
    ...overrides,
  };
}

const ctx = { waitUntil() {} } as unknown as ExecutionContext;
const NOW = new Date("2026-12-29T12:00:00.000Z");

function mockFetchOk() {
  return vi.fn(async (url: string, _init?: RequestInit) => {
    if (String(url).includes("/actions/workflows/")) return new Response(null, { status: 204 });
    return new Response("{}", { status: 200 });
  });
}

describe("generic webhooks", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("returns 404 for unknown or disabled sources", async () => {
    const db = new MemoryD1();
    const env = makeEnv(db);
    const disabled = makeSource({ enabled: false });
    const req = new Request("https://x/webhooks/honeycomb-trigger", { method: "POST", body: "{}" });

    const r1 = await handleGenericWebhook(req, env, ctx, "missing", [disabled], NOW);
    expect(r1.status).toBe(404);

    const r2 = await handleGenericWebhook(req, env, ctx, "honeycomb-trigger", [disabled], NOW);
    expect(r2.status).toBe(404);
  });

  it("enforces max_payload_bytes via Content-Length and body byte length (413)", async () => {
    const db = new MemoryD1();
    const env = makeEnv(db);
    const src = makeSource({ max_payload_bytes: 256 });

    const rHeader = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "content-length": "999", "X-Honeycomb-Webhook-Token": "hook-secret" },
        body: "{}",
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(rHeader.status).toBe(413);

    // Multi-byte UTF-8 body exceeding 256 bytes even if char count <= 256
    const bigBody = JSON.stringify({ status: "TRIGGERED", pad: "é".repeat(140) });
    const rBody = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
        body: bigBody,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(rBody.status).toBe(413);
  });

  it("verifies header_token, bearer, and hmac_sha256 auth and fails closed when secret missing", async () => {
    vi.stubGlobal("fetch", mockFetchOk());
    const db = new MemoryD1();
    const body = JSON.stringify({ status: "TRIGGERED", trigger: { id: "t1" } });

    // 1. header_token
    const srcToken = makeSource();
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/honeycomb-trigger", {
            method: "POST",
            headers: { "X-Honeycomb-Webhook-Token": "wrong" },
            body,
          }),
          makeEnv(db),
          ctx,
          "honeycomb-trigger",
          [srcToken],
          NOW,
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/honeycomb-trigger", {
            method: "POST",
            headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
            body,
          }),
          makeEnv(db, { HONEYCOMB_WEBHOOK_SECRET: "" }),
          ctx,
          "honeycomb-trigger",
          [srcToken],
          NOW,
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/honeycomb-trigger", {
            method: "POST",
            headers: { "X-Honeycomb-Webhook-Token": " hook-secret ", "X-Honeycomb-Delivery-Id": "d-tok" },
            body,
          }),
          makeEnv(db),
          ctx,
          "honeycomb-trigger",
          [srcToken],
          NOW,
        )
      ).status,
    ).toBe(200);

    // 2. bearer
    const srcBearer = makeSource({
      name: "pager",
      auth: { mode: "bearer", header: "Authorization", secret_env: "BEARER_SECRET", signature_prefix: "" },
    });
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/pager", {
            method: "POST",
            headers: { Authorization: "Basic Zm9v" },
            body,
          }),
          makeEnv(db),
          ctx,
          "pager",
          [srcBearer],
          NOW,
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/pager", {
            method: "POST",
            headers: { Authorization: "bearer bearer-secret", "X-Honeycomb-Delivery-Id": "d-bear" },
            body,
          }),
          makeEnv(db),
          ctx,
          "pager",
          [srcBearer],
          NOW,
        )
      ).status,
    ).toBe(200);

    // 3. hmac_sha256 (with signature_prefix)
    const srcHmac = makeSource({
      name: "sentry",
      auth: { mode: "hmac_sha256", header: "X-Sig", secret_env: "HMAC_SECRET", signature_prefix: "sha256=" },
    });
    const sig = await hmacHex("hmac-secret", body);
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/sentry", {
            method: "POST",
            headers: { "X-Sig": sig },
            body,
          }),
          makeEnv(db),
          ctx,
          "sentry",
          [srcHmac],
          NOW,
        )
      ).status,
    ).toBe(401);
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/sentry", {
            method: "POST",
            headers: { "X-Sig": `sha256=${sig}`, "X-Honeycomb-Delivery-Id": "d-hmac" },
            body,
          }),
          makeEnv(db),
          ctx,
          "sentry",
          [srcHmac],
          NOW,
        )
      ).status,
    ).toBe(200);

    // Missing secret on env fails closed even if header matches empty string
    expect(
      (
        await handleGenericWebhook(
          new Request("https://x/webhooks/sentry", {
            method: "POST",
            headers: { "X-Sig": `sha256=${sig}` },
            body,
          }),
          makeEnv(db, { HMAC_SECRET: undefined }),
          ctx,
          "sentry",
          [srcHmac],
          NOW,
        )
      ).status,
    ).toBe(401);
  });

  it("rejects invalid JSON and non-object payloads with 400", async () => {
    const db = new MemoryD1();
    const env = makeEnv(db);
    const src = makeSource();

    for (const bad of ["{not json", "[]", '"str"', "123", "null"]) {
      const res = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
          body: bad,
        }),
        env,
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(res.status).toBe(400);
    }
  });

  it("evaluates match filters safely and rejects prototype-pollution paths", async () => {
    const fetchMock = mockFetchOk();
    vi.stubGlobal("fetch", fetchMock);
    const db = new MemoryD1();
    const env = makeEnv(db);

    const srcMismatch = makeSource({ match: { status: "TRIGGERED", "trigger.severity": ["high", "critical"] } });
    const resMismatch = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
        body: JSON.stringify({ status: "OK", trigger: { id: "t1", severity: "high" } }),
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [srcMismatch],
      NOW,
    );
    expect(resMismatch.status).toBe(200);
    expect(await resMismatch.json()).toEqual({ accepted: false, skipped: "match_filter" });
    expect(db.events.size).toBe(0);

    // Prototype-pollution keys are rejected (never match Object.prototype properties)
    for (const badPath of ["__proto__.polluted", "constructor.name", "prototype.toString"]) {
      const srcProto = makeSource({ match: { [badPath]: "Object" } });
      const resProto = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
          body: JSON.stringify({ status: "TRIGGERED", trigger: { id: "t1" } }),
        }),
        env,
        ctx,
        "honeycomb-trigger",
        [srcProto],
        NOW,
      );
      expect(await resProto.json()).toEqual({ accepted: false, skipped: "match_filter" });
    }

    const hcEvents = fetchMock.mock.calls.filter(([u]) => String(u).includes("honeycomb.io"));
    expect(hcEvents.length).toBe(4);
    expect(JSON.parse(String(hcEvents[0][1]!.body))).toMatchObject({
      name: "webhook.decision",
      event: "webhook:honeycomb-trigger",
      source: "honeycomb-trigger",
      agent: "incident-responder",
      skipped: "match_filter",
    });
  });

  it("deduplicates deliveries by delivery_id_header and SHA-256 fallback", async () => {
    vi.stubGlobal("fetch", mockFetchOk());
    const db = new MemoryD1();
    const env = makeEnv(db);
    const src = makeSource();
    const body = JSON.stringify({ status: "TRIGGERED", trigger: { id: "t-dedupe" } });

    const r1 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "del-1" },
        body,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(r1.status).toBe(200);
    expect(await r1.json()).toMatchObject({ ok: true, subject: "webhook:honeycomb-trigger:t-dedupe" });

    const r2 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "del-1" },
        body,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(await r2.json()).toEqual({ duplicate: true });

    // Without delivery_id_header, SHA-256 of raw body dedupes identical deliveries
    const srcNoHeader = makeSource({ delivery_id_header: null, debounce_minutes: 0 });
    const body2 = JSON.stringify({ status: "TRIGGERED", trigger: { id: "t-hash" } });
    const r3 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
        body: body2,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [srcNoHeader],
      NOW,
    );
    expect(await r3.json()).toMatchObject({ ok: true });
    const r4 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret" },
        body: body2,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [srcNoHeader],
      NOW,
    );
    expect(await r4.json()).toEqual({ duplicate: true });
  });

  it("enforces paused, paid_budget, quota, and per-(agent, subject) debounce gates", async () => {
    vi.stubGlobal("fetch", mockFetchOk());
    const src = makeSource();
    const body = JSON.stringify({ status: "TRIGGERED", trigger: { id: "t-gate" } });

    // Paused
    {
      const db = new MemoryD1();
      db.config.set("paused", "1");
      const r = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d1" },
          body,
        }),
        makeEnv(db),
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(await r.json()).toEqual({ accepted: false, skipped: "paused" });
    }

    // Paid budget exhausted
    {
      const db = new MemoryD1();
      db.runs.set("prev-paid", {
        id: "prev-paid",
        agent: "builder",
        phase: null,
        subject: "issue:1",
        trigger: "cron",
        issue_number: 1,
        pr_number: null,
        dispatched_at: "2026-12-29T08:00:00.000Z",
        started_at: "2026-12-29T08:01:00.000Z",
        finished_at: "2026-12-29T08:05:00.000Z",
        status: "failed",
        stop_reason: "paid_budget",
        model_calls: 1,
        reserved_calls: 1,
        workflow_run_url: null,
        paid_cost_usd: 0.5,
      });
      const r = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d2" },
          body,
        }),
        makeEnv(db),
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(await r.json()).toEqual({ accepted: false, skipped: "paid_budget" });
    }

    // Daily quota
    {
      const db = new MemoryD1();
      db.runs.set("prev-quota", {
        id: "prev-quota",
        agent: "builder",
        phase: null,
        subject: "issue:2",
        trigger: "cron",
        issue_number: 2,
        pr_number: null,
        dispatched_at: "2026-12-29T09:00:00.000Z",
        started_at: null,
        finished_at: "2026-12-29T09:10:00.000Z",
        status: "success",
        stop_reason: "end_turn",
        model_calls: 390,
        reserved_calls: 100,
        workflow_run_url: null,
      });
      const r = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d3" },
          body,
        }),
        makeEnv(db),
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(await r.json()).toEqual({ accepted: false, skipped: "quota" });
    }

    // Debounced for same (target_agent, subject), allowed for a different subject
    {
      const db = new MemoryD1();
      db.runs.set("recent-trig", {
        id: "recent-trig",
        agent: "incident-responder",
        phase: null,
        subject: "webhook:honeycomb-trigger:t-gate",
        trigger: "webhook:honeycomb-trigger",
        issue_number: null,
        pr_number: null,
        dispatched_at: "2026-12-29T11:30:00.000Z",
        started_at: "2026-12-29T11:30:10.000Z",
        finished_at: "2026-12-29T11:35:00.000Z",
        status: "success",
        stop_reason: "end_turn",
        model_calls: 5,
        reserved_calls: 25,
        workflow_run_url: null,
      });
      const rSame = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d4" },
          body,
        }),
        makeEnv(db),
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(await rSame.json()).toEqual({ accepted: false, skipped: "debounced" });

      const rOther = await handleGenericWebhook(
        new Request("https://x/webhooks/honeycomb-trigger", {
          method: "POST",
          headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d5" },
          body: JSON.stringify({ status: "TRIGGERED", trigger: { id: "t-other" } }),
        }),
        makeEnv(db),
        ctx,
        "honeycomb-trigger",
        [src],
        NOW,
      );
      expect(await rOther.json()).toMatchObject({ ok: true, subject: "webhook:honeycomb-trigger:t-other" });
    }
  });

  it("isolates locks per alert key and skips locked duplicates", async () => {
    vi.stubGlobal("fetch", mockFetchOk());
    const db = new MemoryD1();
    const env = makeEnv(db);
    const src = makeSource({ debounce_minutes: 0 });

    const r1 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-a" },
        body: JSON.stringify({ status: "TRIGGERED", trigger: { id: "alert-A" } }),
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    const r2 = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-b" },
        body: JSON.stringify({ status: "TRIGGERED", trigger: { id: "alert-B" } }),
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(await r1.json()).toMatchObject({ ok: true, subject: "webhook:honeycomb-trigger:alert-A" });
    expect(await r2.json()).toMatchObject({ ok: true, subject: "webhook:honeycomb-trigger:alert-B" });
    expect(db.locks.size).toBe(2);

    // Second delivery for alert-A while alert-A is still locked hits locked
    const rLocked = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-a-2" },
        body: JSON.stringify({ status: "TRIGGERED", trigger: { id: "alert-A" } }),
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(await rLocked.json()).toEqual({ accepted: false, skipped: "locked" });
  });

  it("caps stored payload at <= 8192 bytes, serves GET /runs/:id/webhook-payload, and rolls back on dispatch_failed", async () => {
    const db = new MemoryD1();
    const env = makeEnv(db);
    const src = makeSource();

    // 1. Oversized payload (> 8192 bytes, <= 32768 bytes) gets truncated cleanly
    vi.stubGlobal("fetch", mockFetchOk());
    const bigPayload = {
      status: "TRIGGERED",
      trigger: { id: "big-alert" },
      details: "x".repeat(12000),
    };
    const rBig = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-big" },
        body: JSON.stringify(bigPayload),
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(rBig.status).toBe(200);
    const bigJson = (await rBig.json()) as { ok: boolean; run_id: string; subject: string };
    const storedRow = db.webhookPayloads.get(bigJson.run_id)!;
    expect(storedRow).toBeDefined();
    expect(new TextEncoder().encode(storedRow.payload_json).byteLength).toBeLessThanOrEqual(MAX_STORED_PAYLOAD_BYTES);
    expect(JSON.parse(storedRow.payload_json)).toMatchObject({ truncated: true });

    // GET /runs/:id/webhook-payload auth + 404 + 200
    expect(
      (await handleGetWebhookPayload(new Request("https://x/runs/r/webhook-payload"), env, bigJson.run_id)).status,
    ).toBe(401);
    expect(
      (
        await handleGetWebhookPayload(
          new Request("https://x/runs/missing/webhook-payload", {
            headers: { Authorization: "Bearer factory-token" },
          }),
          env,
          "missing",
        )
      ).status,
    ).toBe(404);
    const rGet = await handleGetWebhookPayload(
      new Request(`https://x/runs/${bigJson.run_id}/webhook-payload`, {
        headers: { Authorization: "Bearer factory-token" },
      }),
      env,
      bigJson.run_id,
    );
    expect(rGet.status).toBe(200);
    expect(await rGet.json()).toEqual({
      run_id: bigJson.run_id,
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:big-alert",
      received_at: NOW.toISOString(),
      payload: JSON.parse(storedRow.payload_json),
    });

    // 2. dispatch_failed rolls back webhook_payloads and events, returns 502, and allows retry
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, _init?: RequestInit) => {
        if (String(url).includes("/actions/workflows/")) return new Response("boom", { status: 500 });
        return new Response("{}", { status: 200 });
      }),
    );
    const smallBody = JSON.stringify({ status: "TRIGGERED", trigger: { id: "retry-alert" } });
    const rFail = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-retry" },
        body: smallBody,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(rFail.status).toBe(502);
    expect(await rFail.json()).toEqual({ error: "dispatch_failed" });
    expect(db.events.has("honeycomb-trigger:d-retry")).toBe(false);
    expect([...db.webhookPayloads.values()].some((r) => r.subject.endsWith("retry-alert"))).toBe(false);

    // Redelivery with same delivery id succeeds once dispatch recovers
    vi.stubGlobal("fetch", mockFetchOk());
    const rRetry = await handleGenericWebhook(
      new Request("https://x/webhooks/honeycomb-trigger", {
        method: "POST",
        headers: { "X-Honeycomb-Webhook-Token": "hook-secret", "X-Honeycomb-Delivery-Id": "d-retry" },
        body: smallBody,
      }),
      env,
      ctx,
      "honeycomb-trigger",
      [src],
      NOW,
    );
    expect(rRetry.status).toBe(200);
    const retryBody = (await rRetry.json()) as { run_id: string };
    expect(db.webhookPayloads.get(retryBody.run_id)).toBeDefined();
    expect(db.runs.size).toBe(3);
    const retryRuns = [...db.runs.values()].filter((r) => r.subject.endsWith("retry-alert"));
    expect(retryRuns).toHaveLength(2);
    expect(retryRuns[0].id).not.toBe(retryRuns[1].id);
  });

  it("routes POST /webhooks/:source and GET /runs/:id/webhook-payload via worker index", async () => {
    const db = new MemoryD1();
    const env = makeEnv(db);
    // Built-in honeycomb-trigger is disabled by default -> 404 via worker router
    const rPost = await worker.fetch(
      new Request("https://x/webhooks/honeycomb-trigger", { method: "POST", body: "{}" }),
      env,
      ctx,
    );
    expect(rPost.status).toBe(404);

    db.webhookPayloads.set("run-123", {
      run_id: "run-123",
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:t1",
      received_at: NOW.toISOString(),
      payload_json: JSON.stringify({ status: "TRIGGERED" }),
    });
    const rGet = await worker.fetch(
      new Request("https://x/runs/run-123/webhook-payload", {
        headers: { Authorization: "Bearer factory-token" },
      }),
      env,
      ctx,
    );
    expect(rGet.status).toBe(200);
    expect(await rGet.json()).toEqual({
      run_id: "run-123",
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:t1",
      received_at: NOW.toISOString(),
      payload: { status: "TRIGGERED" },
    });
  });

  it("prunes webhook payloads older than 7 days and invokes pruning on scheduler tick", async () => {
    vi.stubGlobal("fetch", mockFetchOk());
    const db = new MemoryD1();
    db.config.set("paused", "1"); // runTick skips GitHub calls while still pruning expired payloads
    const env = makeEnv(db);

    db.webhookPayloads.set("old-run", {
      run_id: "old-run",
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:old",
      received_at: "2026-12-22T11:59:59.000Z", // > 7d before NOW
      payload_json: "{}",
    });
    db.webhookPayloads.set("fresh-run", {
      run_id: "fresh-run",
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:fresh",
      received_at: "2026-12-22T12:00:00.000Z", // exactly 7d cutoff -> kept
      payload_json: "{}",
    });

    await pruneExpiredWebhookPayloads(env, NOW);
    expect(db.webhookPayloads.has("old-run")).toBe(false);
    expect(db.webhookPayloads.has("fresh-run")).toBe(true);

    db.webhookPayloads.set("old-run-2", {
      run_id: "old-run-2",
      source: "honeycomb-trigger",
      subject: "webhook:honeycomb-trigger:old2",
      received_at: "2026-12-20T00:00:00.000Z",
      payload_json: "{}",
    });
    await runTick(env, ctx, NOW);
    expect(db.webhookPayloads.has("old-run-2")).toBe(false);
    expect(db.webhookPayloads.has("fresh-run")).toBe(true);
  });
});
