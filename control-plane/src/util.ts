import type { Env } from "./types";

const enc = new TextEncoder();

export function toHex(buf: ArrayBuffer | Uint8Array): string {
  const b = buf instanceof Uint8Array ? buf : new Uint8Array(buf);
  return Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
}

export async function sha256Hex(text: string): Promise<string> {
  return toHex(await crypto.subtle.digest("SHA-256", enc.encode(text)));
}

const RESERVED_ENV_KEYS = new Set([
  "DB",
  "TARGET_REPO",
  "FACTORY_REPO",
  "TARGET_DEFAULT_BRANCH",
  "DEPLOY_WORKFLOW_NAME",
  "FACTORY_REF",
  "DAILY_MODEL_CALLS",
  "MAX_OPEN_FACTORY_PRS",
  "DAILY_PAID_CAP_USD",
  "RUN_PAID_CAP_USD",
  "HONEYCOMB_DATASET",
  "FACTORY_TOKEN",
  "FACTORY_APP_ID",
  "FACTORY_APP_PRIVATE_KEY",
  "GITHUB_WEBHOOK_SECRET",
  "HONEYCOMB_API_KEY",
  "ALERT_WEBHOOK_URL",
]);

export function readEnvSecret(env: Env, key: string): string | undefined {
  if (RESERVED_ENV_KEYS.has(key)) return undefined;
  const val = (env as unknown as Record<string, unknown>)[key];
  return typeof val === "string" && val.length > 0 ? val : undefined;
}

/** Constant-time string comparison (digests both sides so length does not leak). */
export async function safeEqual(a: string, b: string): Promise<boolean> {
  const [da, db] = await Promise.all([
    crypto.subtle.digest("SHA-256", enc.encode(a)),
    crypto.subtle.digest("SHA-256", enc.encode(b)),
  ]);
  const x = new Uint8Array(da);
  const y = new Uint8Array(db);
  let diff = 0;
  for (let i = 0; i < x.length; i++) diff |= x[i] ^ y[i];
  return diff === 0 && a.length === b.length;
}

export async function bearerOk(req: Request, token: string | undefined): Promise<boolean> {
  if (!token) return false;
  const h = req.headers.get("authorization") ?? "";
  const m = /^Bearer\s+(.+)$/i.exec(h);
  if (!m) return false;
  return safeEqual(m[1].trim(), token);
}

export function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

export function utcDay(d: Date): string {
  return d.toISOString().slice(0, 10);
}

export function startOfUtcDay(d: Date): string {
  return `${utcDay(d)}T00:00:00.000Z`;
}

export function toInt(s: string | number | null | undefined): number | null {
  if (s === null || s === undefined || s === "") return null;
  const n = Number(s);
  return Number.isInteger(n) ? n : null;
}
