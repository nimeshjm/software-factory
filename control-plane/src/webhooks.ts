import { dispatchRun } from "./dispatch";
import { agentSpec, dailyPaidCap, dailyQuota, runPaidCap } from "./config";
import { closeEpicIfOpen, listIssues } from "./github";
import { sendEvent } from "./honeycomb";
import { makeRunId, parseParentEpics } from "./preflight";
import { isPaused, loadPaidBudget, loadQuota, paidExhausted } from "./quota";
import type { Env } from "./types";
import { json, safeEqual, toHex } from "./util";

const enc = new TextEncoder();
export const DEBOUNCE_MS = 5 * 60_000;
export const SECURITY_DEBOUNCE_MS = 60 * 60_000;

export async function hmacHex(secret: string, body: string): Promise<string> {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return toHex(await crypto.subtle.sign("HMAC", key, enc.encode(body)));
}

export async function verifySignature(secret: string, body: string, header: string | null): Promise<boolean> {
  if (!secret || !header || !header.startsWith("sha256=")) return false;
  return safeEqual(header.slice(7), await hmacHex(secret, body));
}

export function isDroppedSender(event: string, payload: any): boolean {
  if (event === "check_suite" || event === "workflow_run" || event === "code_scanning_alert" || event === "dependabot_alert") return false;
  return String(payload?.sender?.login ?? "").endsWith("[bot]");
}

/** A factory PR: bot author and a `feat|fix/<n>-` head (the `preflight.reviseCandidates` rule), else null. */
function factoryPr(pr: any): { author: string; issue_number: number; agent: string } | null {
  if (!pr) return null;
  const author = String(pr.user?.login ?? "");
  const m = /^(feat|fix)\/(\d+)-/.exec(String(pr.head?.ref ?? ""));
  if (!author.endsWith("[bot]") || !m) return null;
  return { author, issue_number: Number(m[2]), agent: m[1] === "feat" ? "builder" : "bug-fixer" };
}

/** Pure: the `pr.opened` Honeycomb event for an opened factory PR, else null. */
export function prOpenedEvent(payload: any): Record<string, unknown> | null {
  const pr = payload?.pull_request;
  const f = factoryPr(pr);
  if (!f) return null;
  return {
    name: "pr.opened",
    pr_number: typeof pr.number === "number" ? pr.number : null,
    issue_number: f.issue_number,
    agent: f.agent,
    draft: pr.draft === true,
    author: f.author,
  };
}

/** Pure: the `pr.closed` Honeycomb event for a closed factory PR, else null. */
export function prClosedEvent(payload: any): Record<string, unknown> | null {
  const pr = payload?.pull_request;
  const f = factoryPr(pr);
  if (!f) return null;
  const author = f.author;
  const labels = new Set<string>((pr.labels ?? []).map((l: any) => String(l?.name ?? "")));
  const autonomy = labels.has("autonomy:lit") ? "lit" : labels.has("autonomy:dark") ? "dark" : null;
  const merged = pr.merged === true;
  const revised = labels.has("revise:attempted");
  const open = (Date.parse(pr.closed_at) - Date.parse(pr.created_at)) / 1000;
  return {
    name: "pr.closed",
    pr_number: typeof pr.number === "number" ? pr.number : null,
    issue_number: f.issue_number,
    agent: f.agent,
    merged,
    outcome: merged ? (revised ? "merged_after_revise" : "merged_first_pass") : "closed_unmerged",
    revised,
    needs_human: labels.has("needs-human"),
    autonomy,
    author,
    merged_by: pr.merged_by?.login ?? null,
    open_s: Number.isFinite(open) ? Math.max(0, Math.floor(open)) : null,
  };
}

export interface Intent {
  agent: string;
  subject: string;
  phase: string;
  issue: string;
  pr: string;
  headSha?: string;
}

function nonEmptyStr(v: unknown): string | undefined {
  return typeof v === "string" && v.length > 0 ? v : undefined;
}

export interface DeployTrigger {
  workflowName: string;
  branch: string;
}

export function mapEvent(event: string, payload: any, targetRepo: string, deploy: DeployTrigger): Intent[] {
  const repo = String(payload?.repository?.full_name ?? "");
  if (repo.toLowerCase() !== targetRepo.toLowerCase()) return [];
  const action = payload?.action;
  if (event === "issues" && action === "opened" && payload.issue?.number) {
    const n = payload.issue.number;
    return [{ agent: "triage", subject: `issue:${n}`, phase: "triage", issue: String(n), pr: "" }];
  }
  if (event === "pull_request" && (action === "opened" || action === "synchronize") && payload.pull_request?.number) {
    const n = payload.pull_request.number;
    const headSha = nonEmptyStr(payload.pull_request?.head?.sha);
    return [{ agent: "reviewer", subject: `pr:${n}`, phase: "review", issue: "", pr: String(n), ...(headSha ? { headSha } : {}) }];
  }
  // A human approval is what makes a lit PR mergeable; nothing else re-runs the reviewer after it.
  // Bot approvals never reach here (isDroppedSender), matching the merge policy, which ignores them.
  if (event === "pull_request_review" && action === "submitted" && payload.pull_request?.number) {
    if (String(payload.review?.state ?? "").toLowerCase() !== "approved") return [];
    const n = payload.pull_request.number;
    const headSha = nonEmptyStr(payload.pull_request?.head?.sha);
    return [{ agent: "reviewer", subject: `pr:${n}`, phase: "review", issue: "", pr: String(n), ...(headSha ? { headSha } : {}) }];
  }
  if (event === "check_suite" && action === "completed") {
    const prs: any[] = payload.check_suite?.pull_requests ?? [];
    return prs.slice(0, 1).map((p) => {
      const headSha = nonEmptyStr(p?.head?.sha) ?? nonEmptyStr(payload.check_suite?.head_sha);
      return { agent: "reviewer", subject: `pr:${p.number}`, phase: "review", issue: "", pr: String(p.number), ...(headSha ? { headSha } : {}) };
    });
  }
  if (event === "workflow_run" && action === "completed") {
    const w = payload.workflow_run;
    if (w?.name === deploy.workflowName && w.head_branch === deploy.branch && w.conclusion === "success" && w.head_sha) {
      return [{ agent: "verifier", subject: `deploy:${w.head_sha}`, phase: "verify", issue: "", pr: "" }];
    }
  }
  // One constant subject: the per-(agent, subject) lock and the debounce cover every alert event together.
  if (
    (event === "code_scanning_alert" && (action === "created" || action === "appeared_in_branch")) ||
    (event === "dependabot_alert" && action === "created")
  ) {
    return [{ agent: "security-triage", subject: "security", phase: "triage", issue: "", pr: "" }];
  }
  return [];
}

/** The debounce window for an intent: reviewer 5 min, security-triage 60 min, and 0 for an approval (in-flight runs only), so a human approval is never dropped. */
export function debounceWindowMs(agent: string, event: string): number {
  if (agent === "reviewer") return event === "pull_request_review" ? 0 : DEBOUNCE_MS;
  return SECURITY_DEBOUNCE_MS;
}

/**
 * Pure: true when a run for the subject is in flight or finished within the window (reviewer 5 min, security-triage 60 min).
 * When both the incoming event and a prior finished run carry a headSha and they differ, that prior run does not debounce the new commit.
 */
export function isDebounced(
  rows: { status: string; finished_at: string | null; head_sha?: string | null; stop_reason?: string | null }[],
  now: Date,
  windowMs = DEBOUNCE_MS,
  headSha?: string | null,
): boolean {
  return rows.some((r) => {
    if (r.status === "dispatched" || r.status === "started") return true;
    if (r.stop_reason === "dispatch_failed") return false;
    if (windowMs <= 0) return false;
    if (!r.finished_at || now.getTime() - Date.parse(r.finished_at) >= windowMs) return false;
    if (headSha && r.head_sha && r.head_sha !== headSha) return false;
    return true;
  });
}

/** Auto-close parent epics referenced by `Part of #N` when no other open child issues remain. */
async function maybeCloseParentEpics(env: Env, payload: any, ctx: ExecutionContext): Promise<number[]> {
  const childNumber = typeof payload.issue?.number === "number" ? payload.issue.number : null;
  if (!childNumber) return [];
  const parents = parseParentEpics(payload.issue?.body ?? null).filter((n) => n !== childNumber);
  if (!parents.length) return [];
  if (await isPaused(env)) return [];

  const closedEpics: number[] = [];
  try {
    const openIssues = await listIssues(env, env.TARGET_REPO, { state: "open", maxPages: 5 });
    for (const parent of parents) {
      // Exclude the just-closed child in case GitHub's open-issues list still reflects pre-close state.
      const hasRemainingOpenChild = openIssues.some(
        (i) => i.number !== childNumber && i.number !== parent && parseParentEpics(i.body).includes(parent),
      );
      if (hasRemainingOpenChild) continue;
      const closed = await closeEpicIfOpen(env, env.TARGET_REPO, parent, {
        closedChildren: [childNumber],
        trigger: "webhook",
      });
      if (closed) {
        closedEpics.push(parent);
        void sendEvent(env, { name: "epic.closed", epic_number: parent, trigger: "webhook", trigger_issue: childNumber }, ctx);
      }
    }
  } catch (e) {
    const msg = e instanceof Error ? e.message : String(e);
    void sendEvent(env, { name: "webhook.decision", event: "issues", action: "close_epic", issue: childNumber, error: msg }, ctx);
  }
  return closedEpics;
}

export async function handleWebhook(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
  const body = await req.text();
  if (!(await verifySignature(env.GITHUB_WEBHOOK_SECRET, body, req.headers.get("x-hub-signature-256")))) {
    return json({ error: "bad signature" }, 401);
  }
  const event = req.headers.get("x-github-event") ?? "";
  const delivery = req.headers.get("x-github-delivery");
  if (!delivery) return json({ error: "missing delivery id" }, 400);
  let payload: any;
  try {
    payload = JSON.parse(body);
  } catch {
    return json({ error: "bad json" }, 400);
  }
  const now = new Date();
  const ins = await env.DB.prepare("INSERT OR IGNORE INTO events (delivery_id, received_at, event, action) VALUES (?, ?, ?, ?)")
    .bind(delivery, now.toISOString(), event, payload.action ?? null)
    .run();
  if (!ins.meta.changes) return json({ duplicate: true });
  if (event === "ping") return json({ pong: true });
  if (event === "pull_request" && (payload.action === "opened" || payload.action === "closed") && String(payload.repository?.full_name ?? "").toLowerCase() === env.TARGET_REPO.toLowerCase()) {
    const ev = payload.action === "opened" ? prOpenedEvent(payload) : prClosedEvent(payload);
    if (ev) void sendEvent(env, ev, ctx);
  }
  if (event === "issues" && payload.action === "closed" && String(payload.repository?.full_name ?? "").toLowerCase() === env.TARGET_REPO.toLowerCase()) {
    await maybeCloseParentEpics(env, payload, ctx);
  }
  if (isDroppedSender(event, payload)) return json({ ignored: "bot sender" });

  const intents = mapEvent(event, payload, env.TARGET_REPO, {
    workflowName: env.DEPLOY_WORKFLOW_NAME,
    branch: env.TARGET_DEFAULT_BRANCH,
  });
  const outcomes: Record<string, unknown>[] = [];
  let failed = false;
  for (const it of intents) {
    const o: Record<string, unknown> = { agent: it.agent, subject: it.subject };
    if (it.headSha) o.head_sha = it.headSha;
    if (payload.alert?.number !== undefined) o.alert = payload.alert.number;
    if (await isPaused(env)) o.skipped = "paused";
    else {
      const spec = agentSpec(it.agent);
      const q = await loadQuota(env, now);
      if (q.usedToday + q.reservedInFlight + spec.maxModelCalls > dailyQuota(env)) o.skipped = "quota";
      else if (paidExhausted(await loadPaidBudget(env, now, dailyPaidCap(env), runPaidCap(env)))) o.skipped = "paid_budget";
      else {
        let debounced = false;
        if (it.agent === "reviewer" || it.agent === "security-triage") {
          const prNum = Number(it.pr);
          const { results } =
            it.agent === "reviewer" && Number.isInteger(prNum) && prNum > 0
              ? await env.DB.prepare(
                  "SELECT status, finished_at, head_sha, stop_reason FROM runs WHERE agent = ? AND (subject = ? OR (pr_number = ? AND status IN ('dispatched','started'))) AND (stop_reason IS NULL OR stop_reason != 'dispatch_failed') ORDER BY dispatched_at DESC LIMIT 5",
                )
                  .bind(it.agent, it.subject, prNum)
                  .all<{ status: string; finished_at: string | null; head_sha: string | null; stop_reason: string | null }>()
              : await env.DB.prepare(
                  "SELECT status, finished_at, head_sha, stop_reason FROM runs WHERE agent = ? AND subject = ? AND (stop_reason IS NULL OR stop_reason != 'dispatch_failed') ORDER BY dispatched_at DESC LIMIT 5",
                )
                  .bind(it.agent, it.subject)
                  .all<{ status: string; finished_at: string | null; head_sha: string | null; stop_reason: string | null }>();
          debounced = isDebounced(results ?? [], now, debounceWindowMs(it.agent, event), it.headSha);
        }
        if (debounced) o.skipped = "debounced";
        else {
          const nonce = crypto.randomUUID().replace(/-/g, "").slice(0, 8);
          const runId = `${makeRunId(it.agent, it.subject, now)}-${nonce}`;
          const r = await dispatchRun(
            env,
            {
              agent: it.agent,
              subject: it.subject,
              reservedCalls: spec.maxModelCalls,
              trigger: `webhook:${event}`,
              headSha: it.headSha ?? null,
              inputs: { run_id: runId, issue: it.issue, pr: it.pr, phase: it.phase, dry_run: "false" },
            },
            ctx,
            now,
          );
          if (r.ok) o.run_id = r.runId;
          else {
            o.skipped = r.reason;
            if (r.reason === "dispatch_failed") failed = true;
          }
        }
      }
    }
    outcomes.push(o);
    void sendEvent(env, { name: "webhook.decision", event, ...o }, ctx);
  }
  if (failed) {
    // allow GitHub redelivery to retry
    await env.DB.prepare("DELETE FROM events WHERE delivery_id = ?").bind(delivery).run();
    return json({ outcomes }, 502);
  }
  return json({ outcomes }, 202);
}
