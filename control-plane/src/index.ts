import { handleDashboard } from "./dashboard";
import { handleGenericWebhook, handleGetWebhookPayload } from "./generic-webhooks";
import { handleFinished, handleStarted, handleStatus } from "./ledger";
import { runTick } from "./scheduler";
import type { Env } from "./types";
import { bearerOk, json } from "./util";
import { handleWebhook } from "./webhooks";

function safeDecode(raw: string): string | null {
  try {
    return decodeURIComponent(raw);
  } catch {
    return null;
  }
}

export default {
  async fetch(req: Request, env: Env, ctx: ExecutionContext): Promise<Response> {
    const url = new URL(req.url);
    const path = url.pathname;
    try {
      if (path === "/webhooks/github" && req.method === "POST") return await handleWebhook(req, env, ctx);
      const webhookSource = /^\/webhooks\/([^/]+)$/.exec(path);
      if (webhookSource && req.method === "POST") {
        const source = safeDecode(webhookSource[1]);
        if (source === null) return json({ error: "bad path" }, 400);
        if (source !== "github") return await handleGenericWebhook(req, env, ctx, source);
      }
      if (path === "/status" && req.method === "GET") return await handleStatus(req, env);
      if (path === "/dashboard" && req.method === "GET") return await handleDashboard(req, env);

      const webhookPayload = /^\/runs\/([^/]+)\/webhook-payload$/.exec(path);
      if (webhookPayload && req.method === "GET") {
        if (!(await bearerOk(req, env.FACTORY_TOKEN))) return json({ error: "unauthorized" }, 401);
        const id = safeDecode(webhookPayload[1]);
        if (id === null) return json({ error: "bad path" }, 400);
        return await handleGetWebhookPayload(req, env, id);
      }

      const run = /^\/runs\/([^/]+)\/(started|finished)$/.exec(path);
      if (run && req.method === "POST") {
        if (!(await bearerOk(req, env.FACTORY_TOKEN))) return json({ error: "unauthorized" }, 401);
        const id = safeDecode(run[1]);
        if (id === null) return json({ error: "bad path" }, 400);
        return run[2] === "started" ? await handleStarted(req, env, ctx, id) : await handleFinished(req, env, ctx, id);
      }
      if ((path === "/admin/pause" || path === "/admin/resume") && req.method === "POST") {
        if (!(await bearerOk(req, env.FACTORY_TOKEN))) return json({ error: "unauthorized" }, 401);
        const paused = path === "/admin/pause";
        await env.DB.prepare("INSERT INTO config (key, value) VALUES ('paused', ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value")
          .bind(paused ? "1" : "0")
          .run();
        // Resume also lifts a paid-key block (the owner topped up or raised the cap).
        if (!paused) await env.DB.prepare("DELETE FROM config WHERE key = 'paid_blocked_month'").run();
        return json({ paused });
      }
      return json({ error: "not found" }, 404);
    } catch (e) {
      console.error("unhandled", e instanceof Error ? e.message : "error");
      return json({ error: "internal" }, 500);
    }
  },

  async scheduled(_event: ScheduledController, env: Env, ctx: ExecutionContext): Promise<void> {
    await runTick(env, ctx);
  },
} satisfies ExportedHandler<Env>;
