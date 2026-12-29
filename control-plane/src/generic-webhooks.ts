import { agentSpec, dailyPaidCap, dailyQuota, runPaidCap } from "./config";
import { dispatchRun } from "./dispatch";
import { sendEvent } from "./honeycomb";
import { makeRunId } from "./preflight";
import { isPaused, loadPaidBudget, loadQuota, paidExhausted } from "./quota";
import type { Env } from "./types";
import { bearerOk, json, readEnvSecret, safeEqual, sha256Hex } from "./util";
import { WEBHOOK_SOURCES } from "./webhook-registry.generated";
import { hmacHex, isDebounced } from "./webhooks";

const enc = new TextEncoder();

export const MAX_STORED_PAYLOAD_BYTES = 8192;
export const WEBHOOK_PAYLOAD_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const FORBIDDEN_PATH_SEGMENTS = new Set(["__proto__", "constructor", "prototype"]);

export type WebhookAuthMode = "hmac_sha256" | "bearer" | "header_token";

export interface WebhookAuthConfig {
  mode: WebhookAuthMode;
  header: string;
  secret_env: string;
  signature_prefix: string;
}

export interface WebhookSourceConfig {
  name: string;
  enabled: boolean;
  auth: WebhookAuthConfig;
  delivery_id_header: string | null;
  target_agent: "incident-responder";
  subject_json_path: string;
  debounce_minutes: number;
  max_payload_bytes: number;
  match: Record<string, string | string[]>;
}

function utf8ByteLength(text: string): number {
  return enc.encode(text).byteLength;
}

function getJsonPath(root: unknown, path: string): unknown {
  if (!path) return undefined;
  const parts = path.split(".");
  let cur: unknown = root;
  for (const part of parts) {
    if (!part || FORBIDDEN_PATH_SEGMENTS.has(part)) return undefined;
    if (typeof cur !== "object" || cur === null || Array.isArray(cur)) return undefined;
    if (!Object.prototype.hasOwnProperty.call(cur, part)) return undefined;
    cur = (cur as Record<string, unknown>)[part];
  }
  return cur;
}

function matchesFilters(payload: Record<string, unknown>, filters: Record<string, string | string[]>): boolean {
  for (const [path, expected] of Object.entries(filters)) {
    const val = getJsonPath(payload, path);
    if (val === undefined || val === null || typeof val === "object") return false;
    const actual = String(val);
    if (Array.isArray(expected)) {
      if (!expected.includes(actual)) return false;
    } else if (actual !== expected) {
      return false;
    }
  }
  return true;
}

async function verifySourceAuth(req: Request, env: Env, auth: WebhookAuthConfig, rawBody: string): Promise<boolean> {
  const secret = readEnvSecret(env, auth.secret_env);
  const headerVal = req.headers.get(auth.header);
  if (!secret || headerVal === null) return false;

  if (auth.mode === "hmac_sha256") {
    const prefix = auth.signature_prefix;
    if (prefix && !headerVal.startsWith(prefix)) return false;
    const sig = prefix ? headerVal.slice(prefix.length) : headerVal;
    return safeEqual(sig, await hmacHex(secret, rawBody));
  }
  if (auth.mode === "bearer") {
    const m = /^Bearer\s+(.+)$/i.exec(headerVal.trim());
    if (!m) return false;
    return safeEqual(m[1].trim(), secret);
  }
  return safeEqual(headerVal.trim(), secret);
}

function sanitizeAlertKey(rawVal: unknown, fallbackHex: string): string {
  const raw = rawVal !== undefined && rawVal !== null && typeof rawVal !== "object" ? String(rawVal).trim() : "";
  const cleaned = raw
    .replace(/[^a-zA-Z0-9._-]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 64)
    .replace(/-+$/g, "");
  return cleaned || fallbackHex.slice(0, 12);
}

function capStoredPayload(runId: string, sourceName: string, subject: string, receivedAt: string, parsed: Record<string, unknown>, rawBody: string): string {
  const payloadJson = JSON.stringify(parsed);
  const envelopeJson = JSON.stringify({ run_id: runId, source: sourceName, subject, received_at: receivedAt, payload: parsed });
  if (utf8ByteLength(envelopeJson) <= MAX_STORED_PAYLOAD_BYTES && utf8ByteLength(payloadJson) <= MAX_STORED_PAYLOAD_BYTES) {
    return payloadJson;
  }
  let excerptLen = 6000;
  let candidate = JSON.stringify({ truncated: true, payload_excerpt: rawBody.slice(0, excerptLen) });
  while (utf8ByteLength(candidate) > MAX_STORED_PAYLOAD_BYTES && excerptLen > 0) {
    excerptLen = Math.floor(excerptLen * 0.7);
    candidate = JSON.stringify({ truncated: true, payload_excerpt: rawBody.slice(0, excerptLen) });
  }
  return candidate;
}

export async function handleGenericWebhook(
  req: Request,
  env: Env,
  ctx: ExecutionContext,
  sourceName: string,
  sources: readonly WebhookSourceConfig[] = WEBHOOK_SOURCES,
  now: Date = new Date(),
): Promise<Response> {
  const source = sources.find((s) => s.name === sourceName);
  if (!source || !source.enabled) {
    return json({ error: "not found" }, 404);
  }

  const contentLength = req.headers.get("content-length");
  if (contentLength !== null) {
    const trimmed = contentLength.trim();
    if (/^\d+$/.test(trimmed) && Number(trimmed) > source.max_payload_bytes) {
      return json({ error: "payload too large" }, 413);
    }
  }

  const rawBody = await req.text();
  if (utf8ByteLength(rawBody) > source.max_payload_bytes) {
    return json({ error: "payload too large" }, 413);
  }

  if (!(await verifySourceAuth(req, env, source.auth, rawBody))) {
    return json({ error: "unauthorized" }, 401);
  }

  let parsedUnknown: unknown;
  try {
    parsedUnknown = JSON.parse(rawBody);
  } catch {
    return json({ error: "bad json" }, 400);
  }
  if (typeof parsedUnknown !== "object" || parsedUnknown === null || Array.isArray(parsedUnknown)) {
    return json({ error: "bad json" }, 400);
  }
  const parsed = parsedUnknown as Record<string, unknown>;

  const eventName = `webhook:${source.name}`;
  const emitDecision = (fields: Record<string, unknown>) => {
    void sendEvent(
      env,
      { name: "webhook.decision", event: eventName, source: source.name, agent: source.target_agent, ...fields },
      ctx,
    );
  };

  if (!matchesFilters(parsed, source.match)) {
    emitDecision({ skipped: "match_filter" });
    return json({ accepted: false, skipped: "match_filter" }, 200);
  }

  const deliveryHeaderVal = source.delivery_id_header ? (req.headers.get(source.delivery_id_header)?.trim() ?? "") : "";
  const bodyHash = await sha256Hex(rawBody);
  const deliveryKey = `${source.name}:${deliveryHeaderVal || bodyHash}`;
  const receivedAt = now.toISOString();

  const ins = await env.DB.prepare(
    "INSERT OR IGNORE INTO events (delivery_id, received_at, event, action) VALUES (?, ?, ?, ?)",
  )
    .bind(deliveryKey, receivedAt, eventName, null)
    .run();
  if (!ins.meta.changes) {
    return json({ duplicate: true }, 200);
  }

  const alertKey = sanitizeAlertKey(getJsonPath(parsed, source.subject_json_path), bodyHash);
  const subject = `webhook:${source.name}:${alertKey}`;
  const trigger = eventName;

  if (await isPaused(env)) {
    emitDecision({ subject, skipped: "paused" });
    return json({ accepted: false, skipped: "paused" }, 200);
  }
  if (paidExhausted(await loadPaidBudget(env, now, dailyPaidCap(env), runPaidCap(env)))) {
    emitDecision({ subject, skipped: "paid_budget" });
    return json({ accepted: false, skipped: "paid_budget" }, 200);
  }

  const spec = agentSpec(source.target_agent);
  const q = await loadQuota(env, now);
  if (q.usedToday + q.reservedInFlight + spec.maxModelCalls > dailyQuota(env)) {
    emitDecision({ subject, skipped: "quota" });
    return json({ accepted: false, skipped: "quota" }, 200);
  }

  if (source.debounce_minutes > 0) {
    const { results } = await env.DB.prepare(
      "SELECT status, finished_at FROM runs WHERE agent = ? AND subject = ? AND (stop_reason IS NULL OR stop_reason != 'dispatch_failed') ORDER BY dispatched_at DESC LIMIT 5",
    )
      .bind(source.target_agent, subject)
      .all<{ status: string; finished_at: string | null }>();
    if (isDebounced(results ?? [], now, source.debounce_minutes * 60_000)) {
      emitDecision({ subject, skipped: "debounced" });
      return json({ accepted: false, skipped: "debounced" }, 200);
    }
  }

  const nonce = crypto.randomUUID().replace(/-/g, "").slice(0, 8);
  const runId = `${makeRunId(source.target_agent, subject, now)}-${nonce}`;
  const payloadJson = capStoredPayload(runId, source.name, subject, receivedAt, parsed, rawBody);

  await env.DB.prepare(
    "INSERT INTO webhook_payloads (run_id, source, subject, received_at, payload_json) VALUES (?, ?, ?, ?, ?)",
  )
    .bind(runId, source.name, subject, receivedAt, payloadJson)
    .run();

  const res = await dispatchRun(
    env,
    {
      agent: source.target_agent,
      subject,
      inputs: { run_id: runId, issue: "", pr: "", phase: "", dry_run: "false" },
      reservedCalls: spec.maxModelCalls,
      trigger,
    },
    ctx,
    now,
  );

  if (!res.ok) {
    await env.DB.prepare("DELETE FROM webhook_payloads WHERE run_id = ?").bind(runId).run();
    if (res.reason === "dispatch_failed") {
      await env.DB.prepare("DELETE FROM events WHERE delivery_id = ?").bind(deliveryKey).run();
      emitDecision({ subject, skipped: "dispatch_failed" });
      return json({ error: "dispatch_failed" }, 502);
    }
    emitDecision({ subject, skipped: "locked" });
    return json({ accepted: false, skipped: "locked" }, 200);
  }

  emitDecision({ subject, run_id: res.runId });
  return json({ ok: true, run_id: res.runId, subject }, 200);
}

export async function handleGetWebhookPayload(req: Request, env: Env, runId: string): Promise<Response> {
  if (!(await bearerOk(req, env.FACTORY_TOKEN))) {
    return json({ error: "unauthorized" }, 401);
  }
  const row = await env.DB.prepare(
    "SELECT run_id, source, subject, received_at, payload_json FROM webhook_payloads WHERE run_id = ?",
  )
    .bind(runId)
    .first<{ run_id: string; source: string; subject: string; received_at: string; payload_json: string }>();
  if (!row) {
    return json({ error: "not found" }, 404);
  }
  let payload: unknown;
  try {
    payload = JSON.parse(row.payload_json);
  } catch {
    payload = null;
  }
  return json(
    {
      run_id: row.run_id,
      source: row.source,
      subject: row.subject,
      received_at: row.received_at,
      payload,
    },
    200,
  );
}

export async function pruneExpiredWebhookPayloads(env: Env, now: Date = new Date()): Promise<void> {
  const cutoff = new Date(now.getTime() - WEBHOOK_PAYLOAD_TTL_MS).toISOString();
  await env.DB.prepare("DELETE FROM webhook_payloads WHERE received_at < ?").bind(cutoff).run();
}
