import type { Blocker, DashboardDoc, OpenPRSummary } from "./dashboard";
import { queueHint } from "./dashboard";

export const AUTO_REFRESH_SECONDS = 60;
/** localStorage / sessionStorage key prefix for the page's per-viewer settings. */
export const STORAGE_PREFIX = "factory-dash:";

export const esc = (s: unknown): string =>
  String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]!);

export function fmtMin(min: number): string {
  if (min < 60) return `${min} min`;
  if (min < 48 * 60) return `${Math.floor(min / 60)} h ${min % 60} min`;
  return `${Math.floor(min / 1440)} d`;
}

export function ago(iso: string | null, now: Date): string {
  if (!iso) return "";
  const min = Math.round((now.getTime() - Date.parse(iso)) / 60_000);
  if (!Number.isFinite(min)) return "";
  if (min < -1) return `in ${fmtMin(-min)}`;
  if (min < 1) return "now";
  return `${fmtMin(min)} ago`;
}

export function clock(iso: string | null): string {
  return iso ? iso.slice(5, 16).replace("T", " ") : "";
}

export function issueUrl(repo: string, n: number): string {
  return `https://github.com/${repo}/issues/${n}`;
}

export function prUrl(repo: string, n: number): string {
  return `https://github.com/${repo}/pull/${n}`;
}

export function link(url: string | null, text: string): string {
  return url ? `<a href="${esc(url)}">${esc(text)}</a>` : esc(text);
}

export function subjectLink(repo: string, subject: string, issue: number | null, pr: number | null): string {
  const m = /^(issue|pr):(\d+)$/.exec(subject);
  if (m) return link(m[1] === "pr" ? prUrl(repo, Number(m[2])) : issueUrl(repo, Number(m[2])), subject);
  const extra = pr ? ` ${link(prUrl(repo, pr), `pr:${pr}`)}` : issue ? ` ${link(issueUrl(repo, issue), `issue:${issue}`)}` : "";
  return esc(subject) + extra;
}

/** Estimated USD: 2 decimals, or 4 below one cent so small paid spend still shows; 0 is "$0". */
export function money(n: number): string {
  if (!Number.isFinite(n) || n <= 0) return "$0";
  return n < 0.01 ? `$${n.toFixed(4)}` : `$${n.toFixed(2)}`;
}

/** A long title, cut to one line with the full text on hover. */
export const trunc = (s: string): string => `<span class="trunc" title="${esc(s)}">${esc(s)}</span>`;

/** UTC clock time with the relative time beside it. */
export const when = (iso: string | null, now: Date): string =>
  iso ? `<time datetime="${esc(iso)}">${clock(iso)}</time> <span class="dim">(${ago(iso, now)})</span>` : "";

export const tokens = (t: Record<string, string>): string =>
  Object.entries(t)
    .map(([k, v]) => `--${k}:${v}`)
    .join(";");

/** Colour tokens per theme. Text tokens (fg, fg2, accent and the four status colours) pass WCAG AA (4.5:1) on bg and card; a test checks it. */
export const THEMES = {
  light: { bg: "#fcfcfb", fg: "#0b0b0b", fg2: "#52514e", line: "#dedcd6", card: "#f4f3ef", accent: "#1f63b8", good: "#137a13", warn: "#8a5a00", bad: "#b42a2a", mute: "#696864" },
  dark: { bg: "#1a1a19", fg: "#f0efec", fg2: "#c3c2b7", line: "#3a3936", card: "#242422", accent: "#6aa6ef", good: "#3fbf3f", warn: "#fab219", bad: "#f07070", mute: "#a3a29c" },
} as const;

/** Runs before first paint so a stored light/dark choice does not flash. */
const THEME_BOOT = `<script>(function(){var R=document.documentElement;try{var t=localStorage.getItem("${STORAGE_PREFIX}theme");if(t==="light"||t==="dark")R.setAttribute("data-theme",t)}catch(e){}})();</script>`;

/**
 * Theme, panel state, flow filter, copy buttons, scroll position and auto-refresh.
 * Every storage access is in try/catch: with storage blocked the theme follows the OS,
 * panels use their defaults and auto-refresh is on. Without JavaScript the controls stay hidden.
 */
const PAGE_SCRIPT = `<script>(function(){
var K="${STORAGE_PREFIX}",N=${AUTO_REFRESH_SECONDS},D=document,R=D.documentElement;
R.classList.add("js");
function get(k){try{return localStorage.getItem(K+k)}catch(e){return null}}
function set(k,v){try{localStorage.setItem(K+k,v)}catch(e){}}
D.getElementById("ctl").hidden=false;
var th=D.getElementById("theme");th.value=R.getAttribute("data-theme")||"system";
th.onchange=function(){if(th.value==="system")R.removeAttribute("data-theme");else R.setAttribute("data-theme",th.value);set("theme",th.value)};
var ps={};try{ps=JSON.parse(get("panels")||"{}")||{}}catch(e){ps={}}
var all=D.querySelectorAll("details[id]");
for(var i=0;i<all.length;i++){if(typeof ps[all[i].id]==="boolean")all[i].open=ps[all[i].id]}
D.addEventListener("toggle",function(e){var t=e.target;if(t&&t.tagName==="DETAILS"&&t.id){ps[t.id]=t.open;set("panels",JSON.stringify(ps))}},true);
function setAll(o){for(var i=0;i<all.length;i++)all[i].open=o}
D.getElementById("expand").onclick=function(){setAll(true)};
D.getElementById("collapse").onclick=function(){setAll(false)};
var fc=D.getElementById("flow-ctl"),fb=D.getElementById("flow-board");
if(fc&&fb){
fc.hidden=false;
var fbtns=fc.querySelectorAll("button[data-f]");
function applyFilter(v){
if(v!=="you"&&v!=="active")v="all";
fb.setAttribute("data-filter",v);
for(var i=0;i<fbtns.length;i++){var on=fbtns[i].getAttribute("data-f")===v;fbtns[i].classList.toggle("active",on);fbtns[i].setAttribute("aria-pressed",on?"true":"false")}
}
applyFilter(get("filter")||"all");
fc.addEventListener("click",function(e){var b=e.target.closest("button[data-f]");if(!b)return;var v=b.getAttribute("data-f");set("filter",v);applyFilter(v)});
}
D.addEventListener("click",function(e){
var btn=e.target.closest(".copy-btn");
if(!btn)return;
var txt=btn.getAttribute("data-copy")||"";
function ack(){btn.textContent="Copied";setTimeout(function(){btn.textContent="Copy"},1500)}
if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(txt).then(ack,function(){})}
else{try{var ta=D.createElement("textarea");ta.value=txt;ta.style.position="fixed";ta.style.opacity="0";D.body.appendChild(ta);ta.select();D.execCommand("copy");D.body.removeChild(ta);ack()}catch(err){}}
});
try{if("scrollRestoration" in history)history.scrollRestoration="manual";var sv=JSON.parse(sessionStorage.getItem(K+"scroll")||"null");if(sv&&sv.href===location.href)window.scrollTo(0,sv.y)}catch(e){}
addEventListener("pagehide",function(){try{sessionStorage.setItem(K+"scroll",JSON.stringify({href:location.href,y:window.scrollY}))}catch(e){}});
var ar=D.getElementById("ar"),arc=D.getElementById("arc"),due=Date.now()+N*1000,timer=null;
ar.checked=get("autorefresh")!=="off";
function tick(){if(!ar.checked){arc.textContent="";return}var s=Math.ceil((due-Date.now())/1000);if(s<=0){stop();location.reload();return}arc.textContent="next refresh in "+s+" s"}
function stop(){if(timer){clearInterval(timer);timer=null}}
function start(){stop();tick();if(ar.checked&&!D.hidden&&timer===null)timer=setInterval(tick,1000)}
ar.onchange=function(){set("autorefresh",ar.checked?"on":"off");due=Date.now()+N*1000;start()};
D.addEventListener("visibilitychange",function(){if(D.hidden)stop();else start()});
start();
})();</script>`;

function pill(status: string): string {
  const cls = ["success"].includes(status) ? "good" : ["failed", "timeout", "lost", "overdue"].includes(status) ? "bad" : ["dispatched", "started", "in_flight"].includes(status) ? "warn" : "mute";
  const icon = cls === "good" ? "&#10003;" : cls === "bad" ? "&#10007;" : cls === "warn" ? "&#8230;" : "&#8211;";
  return `<span class="pill ${cls}">${icon} ${esc(status)}</span>`;
}

/** `num` lists the column indexes that hold numbers: right-aligned, tabular figures. */
const table = (head: string[], rows: string[][], num: number[] = []) => {
  const cls = (i: number) => (num.includes(i) ? ' class="num"' : "");
  return rows.length
    ? `<table><thead><tr>${head.map((h, i) => `<th${cls(i)}>${h}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${r.map((c, i) => `<td${cls(i)}>${c}</td>`).join("")}</tr>`).join("")}</tbody></table>`
    : `<p class="empty">none</p>`;
};

/** A collapsible section: native <details>, so it works without JavaScript; the inline script remembers its state by `id`. */
function panel(id: string, level: 2 | 3, title: string, count: number | null, open: boolean, body: string): string {
  const n = count === null ? "" : ` <span class="count">(${count})</span>`;
  return `<details class="panel p${level}" id="${id}"${open ? " open" : ""}><summary><h${level}>${title}${n}</h${level}></summary><div class="pbody">${body}</div></details>`;
}

/** Paid spend panel: per day as bars (with the daily cap), per agent as a table. Estimates from token usage. */
function costsBody(d: DashboardDoc): string {
  const c = d.costs;
  const max = Math.max(c.today.cap_usd, ...c.by_day.map((x) => x.usd), 0.0001);
  const bars = c.by_day
    .map((x) => `<div class="bar1" title="${x.day}: ${money(x.usd)}"><div style="height:${Math.round((x.usd / max) * 100)}%"></div><span>${x.day.slice(5)}</span><b>${money(x.usd)}</b></div>`)
    .join("");
  const rows = c.by_agent.map((a) => [esc(a.agent), money(a.usd), String(a.paid_runs), String(a.runs)]);
  return `<p class="dim">Estimated from token usage and billing.prices_usd_per_m; runs on the free key cost nothing. Daily cap ${money(c.today.cap_usd)}, per run ${money(c.today.run_cap_usd)}, resets ${clock(c.today.resets_at)} UTC.</p>
<div class="bars">${bars}</div><div class="wrap">${table(["agent", "paid", "paid runs", "runs"], rows, [1, 2, 3])}</div>`;
}

type FlightItem = DashboardDoc["in_flight"][number];

const GATE_KINDS = new Set(["paused", "bugs-first", "backpressure", "quota", "paid-blocked", "paid-budget"]);
const INTAKE_KINDS = new Set(["awaiting-risk", "author-not-trusted", "blocked-by"]);
const BUILD_KINDS = new Set(["stuck-in-progress", "failure-cap", "plan-review", "needs-human", "backoff"]);
const REVIEW_KINDS = new Set(["needs-human-pr", "merge-blocked", "lit-pr", "orphan-in-review"]);
/** Kinds whose `reason` carries non-boilerplate details beyond `todo` (exact times, blockers, dependencies, errors). */
const INFORMATIVE_REASONS = new Set(["merge-blocked", "blocked-by", "backoff", "failure-cap", "failed-run", "overdue-run"]);

function runAgentOf(b: Blocker): string {
  const m = /^(\S+)\s/.exec(b.title);
  return m ? m[1] : "";
}

function stageOfBlocker(b: Blocker): "gate" | "intake" | "build" | "review" | "system" {
  if (GATE_KINDS.has(b.kind)) return "gate";
  if (INTAKE_KINDS.has(b.kind)) return "intake";
  if (BUILD_KINDS.has(b.kind)) return "build";
  if (REVIEW_KINDS.has(b.kind)) return "review";
  if (b.kind === "failed-run" || b.kind === "overdue-run") {
    if (b.linked_pr !== undefined) return "review";
    const a = runAgentOf(b);
    if (a === "builder" || a === "bug-fixer" || a === "triage") return "build";
    if (a === "reviewer" || a === "verifier") return "review";
  }
  return "system";
}

function sortStageBlockers(items: Blocker[]): Blocker[] {
  return [...items].sort((a, b) =>
    (a.needs_human === b.needs_human ? 0 : a.needs_human ? -1 : 1)
    || (a.blocks_factory ? 0 : 1) - (b.blocks_factory ? 0 : 1)
    || (a.priority ?? 9) - (b.priority ?? 9),
  );
}

function entityKeyOfBlocker(b: Blocker): string {
  if (/^(?:pr|issue):\d+$/.test(b.subject)) return b.subject;
  if ((b.kind === "failed-run" || b.kind === "overdue-run") && b.linked_pr !== undefined) return `pr:${b.linked_pr}`;
  if ((b.kind === "failed-run" || b.kind === "overdue-run") && b.linked_issue !== undefined) return `issue:${b.linked_issue}`;
  return `${b.kind}:${b.subject}`;
}

function flightTarget(f: FlightItem): { kind: "issue" | "pr" | "other"; num?: number } {
  if (f.pr_number != null) return { kind: "pr", num: f.pr_number };
  const im = /^(?:issue|revise):(\d+)$/.exec(f.subject);
  if (im) return { kind: "issue", num: Number(im[1]) };
  const pm = /^pr:(\d+)$/.exec(f.subject);
  if (pm) return { kind: "pr", num: Number(pm[1]) };
  return { kind: "other" };
}

function renderCmd(cmd?: string, fallbackAction?: string): string {
  if (cmd) {
    return `<div class="cmd-bar"><code class="cmd">${esc(cmd)}</code><button type="button" class="copy-btn" data-copy="${esc(cmd)}" aria-label="Copy command">Copy</button></div>`;
  }
  if (fallbackAction) {
    return `<div class="card-note dim">${esc(fallbackAction)}</div>`;
  }
  return "";
}

function renderFlightStrip(f: FlightItem, now: Date): string {
  const logHtml = f.workflow_run_url ? ` · ${link(f.workflow_run_url, "run log")}` : "";
  const over = f.overdue ? ` <span class="pill bad">&#9888; overdue</span>` : "";
  return `<div class="run-strip">${pill(f.status)}${over} <span class="pill warn">${esc(f.agent)}</span> <span class="dim">${ago(f.dispatched_at, now)}${logHtml}</span></div>`;
}

function renderFoldedRunStrip(rb: Blocker, now: Date): string {
  const rm = rb.run;
  const status = rm ? rm.status : rb.kind === "overdue-run" ? "overdue" : "failed";
  const agent = rm ? rm.agent : runAgentOf(rb);
  const logHtml = rb.url ? ` · ${link(rb.url, "run log")}` : "";
  const timeHtml = rm?.finished_at ? ` · ${when(rm.finished_at, now)}` : "";
  const rawDetail = rb.detail ?? rm?.error ?? null;
  const stopText = rawDetail || (rm?.stop_reason && rm.stop_reason !== status ? rm.stop_reason : "") || "";
  const shortStop = stopText.length > 80 ? `${stopText.slice(0, 77)}...` : stopText;
  const stopHtml = shortStop ? ` <span class="dim">${esc(shortStop)}</span>` : "";
  const detailBox = rawDetail && rawDetail.length > 80
    ? `<details class="run-detail"><summary>error detail</summary><code class="act">${esc(rawDetail)}</code></details>`
    : "";
  return `<div class="run-strip">${pill(status)} <span class="pill mute">${esc(agent)}</span>${stopHtml}<span class="dim">${timeHtml}${logHtml}</span>${detailBox}</div>`;
}

function shouldShowReason(b: Blocker): boolean {
  if (INFORMATIVE_REASONS.has(b.kind)) return true;
  if (b.kind === "needs-human-pr" && b.reason.startsWith("revise attempted")) return true;
  return false;
}

function renderBlockerCard(
  b: Blocker,
  repo: string,
  now: Date,
  opts: { showReason?: boolean; flights?: FlightItem[]; foldedRuns?: Blocker[]; extraBadges?: string[] } = {},
): string {
  const { showReason = true, flights = [], foldedRuns = [], extraBadges = [] } = opts;
  const attn = b.needs_human ? "you" : flights.length ? "active" : "wait";
  const cardCls = attn === "you" ? "card-you" : attn === "active" ? "card-active" : "card-wait";
  const activeAttr = flights.length ? ' data-active="1"' : "";
  const attnBadge = b.needs_human
    ? `<span class="pill bad">&#9679; you</span>`
    : flights.length
      ? `<span class="pill warn">&#8230; running</span>`
      : `<span class="pill mute">&#9675; waits</span>`;
  const badges = [
    attnBadge,
    `<span class="pill mute">${esc(b.kind)}</span>`,
    ...extraBadges,
    b.blocks_factory ? `<span class="pill bad">blocks factory</span>` : "",
    b.priority !== undefined && b.priority <= 2 ? `<span class="pill warn">P${b.priority}</span>` : "",
    b.also_lit ? `<span class="pill warn">lit</span>` : "",
  ].filter(Boolean).join(" ");
  const linked = b.linked_issue && !b.subject.startsWith("issue:")
    ? ` <span class="dim">&rarr; ${link(issueUrl(repo, b.linked_issue), `#${b.linked_issue}`)}</span>`
    : "";
  const reasonHtml = showReason && shouldShowReason(b) ? `<div class="card-reason dim">${esc(b.reason)}</div>` : "";
  const cmdHtml = b.cmd
    ? renderCmd(b.cmd)
    : b.action && !b.action.startsWith("Nothing to do")
      ? renderCmd(undefined, b.action)
      : "";
  const flightHtml = flights.map((f) => renderFlightStrip(f, now)).join("");
  const runHtml = foldedRuns.map((rb) => renderFoldedRunStrip(rb, now)).join("");
  return `<div class="card ${cardCls}" data-attn="${attn}"${activeAttr}>
<div class="item-badges">${badges}</div>
<div class="item-head">${link(b.url, b.subject)}${linked}</div>
<div class="card-title" title="${esc(b.title)}">${esc(b.title)}</div>
<div class="todo"><b>${b.needs_human ? "To do:" : "Waiting:"}</b> ${esc(b.todo)}</div>
${reasonHtml}${cmdHtml}${flightHtml}${runHtml}
</div>`;
}

function renderOpenPRCard(p: OpenPRSummary, repo: string, now: Date, flights: FlightItem[]): string {
  const attn = flights.length ? "active" : "wait";
  const cardCls = attn === "active" ? "card-active" : "card-wait";
  const activeAttr = flights.length ? ' data-active="1"' : "";
  const badges = [
    flights.length ? `<span class="pill warn">&#8230; running</span>` : `<span class="pill mute">&#9675; waits</span>`,
    `<span class="pill mute">${esc(p.state)}</span>`,
    p.is_draft ? `<span class="pill mute">draft</span>` : "",
    p.priority !== undefined && p.priority <= 2 ? `<span class="pill warn">P${p.priority}</span>` : "",
  ].filter(Boolean).join(" ");
  const linked = p.linked_issue ? ` <span class="dim">&rarr; ${link(issueUrl(repo, p.linked_issue), `#${p.linked_issue}`)}</span>` : "";
  const msg = p.state === "revise-queued"
    ? "Queued for agent revise on the next eligible tick."
    : "Open PR awaiting CI checks or reviewer completion.";
  const flightHtml = flights.map((f) => renderFlightStrip(f, now)).join("");
  return `<div class="card ${cardCls}" data-attn="${attn}"${activeAttr}>
<div class="item-badges">${badges}</div>
<div class="item-head">${link(p.url, `pr:${p.number}`)}${linked}</div>
<div class="card-title" title="${esc(p.title)}">${esc(p.title)}</div>
<div class="todo dim">${msg}</div>
${flightHtml}
</div>`;
}

function renderFlightCard(f: FlightItem, repo: string, now: Date): string {
  const linkHtml = f.workflow_run_url ? ` · ${link(f.workflow_run_url, "run log")}` : "";
  const over = f.overdue ? ` <span class="pill bad">&#9888; overdue</span>` : "";
  return `<div class="card card-active" data-attn="active" data-active="1"><div class="item-badges">${pill(f.status)}${over} <span class="pill warn">${esc(f.agent)}</span></div><div>${subjectLink(repo, f.subject, null, null)} <span class="dim">${ago(f.dispatched_at, now)}${linkHtml}</span></div></div>`;
}

function renderIntakeList(items: Blocker[], repo: string, now: Date): string {
  if (!items.length) return "";
  // Collapse bulk author-not-trusted items so bot-filed epic children do not drown out active work.
  const untrusted = items.filter((b) => b.kind === "author-not-trusted");
  if (untrusted.length <= 2) return sortStageBlockers(items).map((b) => renderBlockerCard(b, repo, now)).join("");
  const rest = sortStageBlockers(items.filter((b) => b.kind !== "author-not-trusted"));
  const parts = rest.map((b) => renderBlockerCard(b, repo, now));
  const inner = untrusted.map((b) => renderBlockerCard(b, repo, now, { showReason: false })).join("");
  parts.push(`<details class="sub-blk" id="p-intake-untrusted"><summary><span class="pill bad">&#9679; you</span> author-not-trusted <span class="dim">(${untrusted.length} awaiting factory:accepted)</span></summary><p class="dim sub-reason">${esc(untrusted[0].reason)}</p>${inner}</details>`);
  return parts.join("");
}

function renderBuildColumn(blockers: Blocker[], flights: FlightItem[], repo: string, now: Date): { count: number; html: string } {
  const cards: string[] = [];
  const runByIssue = new Map<number, Blocker[]>();
  const primary: Blocker[] = [];
  for (const b of blockers) {
    if ((b.kind === "failed-run" || b.kind === "overdue-run") && b.linked_issue !== undefined) {
      const list = runByIssue.get(b.linked_issue) ?? [];
      list.push(b);
      runByIssue.set(b.linked_issue, list);
    } else {
      primary.push(b);
    }
  }
  const flightByIssue = new Map<number, FlightItem[]>();
  const ungroupedFlights: FlightItem[] = [];
  for (const f of flights) {
    const t = flightTarget(f);
    if (t.kind === "issue" && t.num !== undefined) {
      const list = flightByIssue.get(t.num) ?? [];
      list.push(f);
      flightByIssue.set(t.num, list);
    } else {
      ungroupedFlights.push(f);
    }
  }
  const consumedRuns = new Set<number>();
  const consumedFlights = new Set<number>();

  for (const f of ungroupedFlights) cards.push(renderFlightCard(f, repo, now));

  for (const b of sortStageBlockers(primary)) {
    const m = /^issue:(\d+)$/.exec(b.subject);
    const num = m ? Number(m[1]) : undefined;
    const fl = num !== undefined && !consumedFlights.has(num) ? (flightByIssue.get(num) ?? []) : [];
    const runs = num !== undefined && !consumedRuns.has(num) ? (runByIssue.get(num) ?? []) : [];
    if (num !== undefined) {
      consumedFlights.add(num);
      consumedRuns.add(num);
    }
    cards.push(renderBlockerCard(b, repo, now, { flights: fl, foldedRuns: runs }));
  }

  for (const [num, runs] of runByIssue.entries()) {
    if (consumedRuns.has(num)) continue;
    const fl = flightByIssue.get(num) ?? [];
    consumedFlights.add(num);
    cards.push(renderBlockerCard(runs[0], repo, now, { flights: fl, foldedRuns: runs.slice(1) }));
  }

  for (const [num, fl] of flightByIssue.entries()) {
    if (consumedFlights.has(num)) continue;
    for (const f of fl) cards.push(renderFlightCard(f, repo, now));
  }

  return {
    count: cards.length,
    html: cards.length ? cards.join("") : `<p class="empty">nothing in planning or build</p>`,
  };
}

function renderReviewColumn(
  openPRs: OpenPRSummary[],
  blockers: Blocker[],
  flights: FlightItem[],
  repo: string,
  now: Date,
): { count: number; html: string } {
  const cards: string[] = [];
  const primaryByPr = new Map<number, Blocker>();
  const runsByPr = new Map<number, Blocker[]>();
  const otherBlockers: Blocker[] = [];

  for (const b of blockers) {
    const pm = /^pr:(\d+)$/.exec(b.subject);
    if (pm) {
      primaryByPr.set(Number(pm[1]), b);
    } else if ((b.kind === "failed-run" || b.kind === "overdue-run") && b.linked_pr !== undefined) {
      const list = runsByPr.get(b.linked_pr) ?? [];
      list.push(b);
      runsByPr.set(b.linked_pr, list);
    } else {
      otherBlockers.push(b);
    }
  }

  const flightsByPr = new Map<number, FlightItem[]>();
  const ungroupedFlights: FlightItem[] = [];
  for (const f of flights) {
    const t = flightTarget(f);
    if (t.kind === "pr" && t.num !== undefined) {
      const list = flightsByPr.get(t.num) ?? [];
      list.push(f);
      flightsByPr.set(t.num, list);
    } else {
      ungroupedFlights.push(f);
    }
  }

  const consumedPrimary = new Set<number>();
  const consumedRuns = new Set<number>();
  const consumedFlights = new Set<number>();

  for (const p of openPRs) {
    const primary = primaryByPr.get(p.number);
    const fl = flightsByPr.get(p.number) ?? [];
    const runs = runsByPr.get(p.number) ?? [];
    consumedPrimary.add(p.number);
    consumedFlights.add(p.number);
    consumedRuns.add(p.number);
    const extraBadges: string[] = [];
    if (p.labels.includes("revise:requested") && !p.labels.includes("revise:attempted") && (primary || runs.length)) {
      extraBadges.push(`<span class="pill warn">revise-queued</span>`);
    }
    if (p.is_draft && (primary || runs.length)) extraBadges.push(`<span class="pill mute">draft</span>`);
    if (primary) {
      cards.push(renderBlockerCard(primary, repo, now, { flights: fl, foldedRuns: runs, extraBadges }));
    } else if (runs.length) {
      cards.push(renderBlockerCard(runs[0], repo, now, { flights: fl, foldedRuns: runs.slice(1), extraBadges }));
    } else {
      cards.push(renderOpenPRCard(p, repo, now, fl));
    }
  }

  for (const [num, b] of primaryByPr.entries()) {
    if (consumedPrimary.has(num)) continue;
    const fl = flightsByPr.get(num) ?? [];
    const runs = runsByPr.get(num) ?? [];
    consumedFlights.add(num);
    consumedRuns.add(num);
    cards.push(renderBlockerCard(b, repo, now, { flights: fl, foldedRuns: runs }));
  }

  for (const [num, runs] of runsByPr.entries()) {
    if (consumedRuns.has(num)) continue;
    const fl = flightsByPr.get(num) ?? [];
    consumedFlights.add(num);
    cards.push(renderBlockerCard(runs[0], repo, now, { flights: fl, foldedRuns: runs.slice(1) }));
  }

  for (const [num, fl] of flightsByPr.entries()) {
    if (consumedFlights.has(num)) continue;
    for (const f of fl) cards.push(renderFlightCard(f, repo, now));
  }

  for (const f of ungroupedFlights) cards.push(renderFlightCard(f, repo, now));
  for (const b of sortStageBlockers(otherBlockers)) cards.push(renderBlockerCard(b, repo, now));

  return {
    count: cards.length,
    html: cards.length ? cards.join("") : `<p class="empty">nothing in review</p>`,
  };
}

function renderGateBanner(d: DashboardDoc): string {
  const gates = sortStageBlockers(d.blocked.filter((b) => GATE_KINDS.has(b.kind)));
  if (!gates.length) return "";
  const repo = d.target_repo;
  const rootCauses = sortStageBlockers(d.blocked.filter((b) => b.blocks_factory));
  const gateHtml = gates
    .map((g) => `<div class="gate-row"><span class="pill ${g.needs_human ? "bad" : "mute"}">${g.needs_human ? "&#9679; you" : "&#9675; waits"}</span> <b>${esc(g.kind)}</b>: ${esc(g.title)}<div class="todo"><b>${g.needs_human ? "To do:" : "Waiting:"}</b> ${esc(g.todo)}</div>${renderCmd(g.cmd, g.cmd ? undefined : g.action)}</div>`)
    .join("");
  const rootHtml = rootCauses.length
    ? `<div class="gate-roots"><b>Unblock directly:</b><ul>${rootCauses
        .map((b) => {
          const linked = b.linked_issue ? ` (${link(issueUrl(repo, b.linked_issue), `#${b.linked_issue}`)})` : "";
          return `<li>${link(b.url, b.subject)}${linked} <span class="pill mute">${esc(b.kind)}</span> — ${esc(b.todo)} <code class="act-inline">${esc(b.cmd ?? b.action)}</code></li>`;
        })
        .join("")}</ul></div>`
    : "";
  const hasHuman = gates.some((g) => g.needs_human);
  return `<section class="gate-banner${hasHuman ? " gate-you" : ""}" aria-label="Unblocking the factory">${gateHtml}${rootHtml}</section>`;
}

function renderSystemBanner(sysFlight: FlightItem[], sysBlockers: Blocker[], now: Date): string {
  if (!sysFlight.length && !sysBlockers.length) return "";
  const flightRows = sysFlight.map((f) => {
    const logHtml = f.workflow_run_url ? ` · ${link(f.workflow_run_url, "run log")}` : "";
    const over = f.overdue ? ` <span class="pill bad">&#9888; overdue</span>` : "";
    return `<div class="sys-row">${pill(f.status)}${over} <span class="pill warn">${esc(f.agent)}</span> <span>${esc(f.subject)}</span> <span class="dim">${ago(f.dispatched_at, now)}${logHtml}</span></div>`;
  });
  const blkRows = sortStageBlockers(sysBlockers).map((b) => {
    const rm = b.run;
    const status = rm ? rm.status : b.kind === "overdue-run" ? "overdue" : "failed";
    const logHtml = b.url ? ` · ${link(b.url, "run log")}` : "";
    const timeHtml = rm?.finished_at ? ` · ${when(rm.finished_at, now)}` : "";
    const summary = b.detail || b.reason;
    const cmdHtml = b.cmd ? ` <code class="act-inline">${esc(b.cmd)}</code>` : "";
    return `<div class="sys-row">${pill(status)} <span class="pill mute">${esc(b.title)}</span> <span class="dim">${esc(summary)}${timeHtml}${logHtml}</span>${cmdHtml}</div>`;
  });
  const total = sysFlight.length + sysBlockers.length;
  return `<section class="sys-banner" aria-label="System and background runs"><div class="sys-head"><b>System &amp; background</b> <span class="count">(${total})</span></div>${flightRows.join("")}${blkRows.join("")}</section>`;
}

export function dashboardHtml(d: DashboardDoc): string {
  const now = new Date(d.generated_at);
  const repo = d.target_repo;
  const humanEntities = new Set(d.blocked.filter((b) => b.needs_human).map(entityKeyOfBlocker)).size;
  const failed = d.happened.runs.filter((r) => ["failed", "timeout", "lost"].includes(r.status)).length;
  const used = d.today.model_calls + d.today.reserved;
  const pct = Math.min(100, Math.round((used / Math.max(1, d.today.quota)) * 100));
  const maxCalls = Math.max(1, ...d.happened.calls_by_day.map((x) => x.calls));
  const windowLinks = [24, 48, 168].map((h) => (h === d.window_hours ? `<b>${h} h</b>` : `<a href="?hours=${h}">${h} h</a>`)).join(" · ");

  const tiles = [
    ["Factory", d.paused ? `<span class="pill bad">&#10007; paused</span>` : `<span class="pill good">&#10003; running</span>`, `next tick ${ago(d.next.next_tick_at, now)}`],
    ["Needs you", String(humanEntities), humanEntities ? `${d.blocked.length} blockers across ${humanEntities} items` : "nothing waiting on a human"],
    ["In flight", String(d.in_flight.length), d.in_flight.some((f) => f.overdue) ? "one or more overdue" : d.in_flight.map((f) => esc(f.agent)).join(", ") || "idle"],
    [`Runs, last ${d.window_hours} h`, String(d.happened.runs.length), failed ? `${failed} failed` : "no failures"],
    ["Model calls today", `${used} <span class="dim">/ ${d.today.quota}</span>`, `<div class="meter"><div style="width:${pct}%"></div></div>${d.today.model_calls} used, ${d.today.reserved} reserved, ${d.today.remaining} left`],
    ["Paid spend today", `${money(d.costs.today.spent_usd + d.costs.today.reserved_usd)} <span class="dim">/ ${money(d.costs.today.cap_usd)}</span>`, d.costs.today.cap_usd > 0
      ? `<div class="meter"><div style="width:${Math.min(100, Math.round(((d.costs.today.spent_usd + d.costs.today.reserved_usd) / d.costs.today.cap_usd) * 100))}%"></div></div>${money(d.costs.today.spent_usd)} spent, ${money(d.costs.today.reserved_usd)} reserved${d.costs.today.blocked ? `, <span class="pill bad">paid key blocked</span>` : ""}`
      : "no paid key"],
    ["Shipped", String(d.happened.target.merged_prs.length + d.happened.target.closed_issues.length), `${d.happened.target.merged_prs.length} PRs merged, ${d.happened.target.closed_issues.length} issues closed`],
  ]
    .map(([l, v, s]) => `<div class="tile"><div class="label">${l}</div><div class="value">${v}</div><div class="sub">${s}</div></div>`)
    .join("");

  // ---- Flow columns
  const intakeBlockers = d.blocked.filter((b) => stageOfBlocker(b) === "intake");
  const buildBlockers = d.blocked.filter((b) => stageOfBlocker(b) === "build");
  const reviewBlockers = d.blocked.filter((b) => stageOfBlocker(b) === "review");
  const systemBlockers = d.blocked.filter((b) => stageOfBlocker(b) === "system");

  const intakeFlight = d.in_flight.filter((f) => f.agent === "triage");
  const buildFlight = d.in_flight.filter((f) => (f.agent === "builder" || f.agent === "bug-fixer") && f.pr_number == null);
  const reviewFlight = d.in_flight.filter(
    (f) => f.agent === "reviewer" || f.agent === "verifier" || ((f.agent === "builder" || f.agent === "bug-fixer") && f.pr_number != null),
  );
  const otherFlight = d.in_flight.filter((f) => !["triage", "builder", "bug-fixer", "reviewer", "verifier"].includes(f.agent));

  const queueHtml = d.next.queue
    .map(({ agent, gate, items }) => {
      const gateText = gate ? `<span class="pill ${gate === "in_flight" ? "warn" : "mute"}">${esc(gate)}</span>` : "";
      const first = items.find((i) => i.eligible);
      const lead = !items.length
        ? `<p class="empty">nothing in its backlog</p>`
        : gate === "in_flight"
          ? `<p class="q-lead">busy now; ${first ? `then #${first.number}` : "nothing eligible after that"}</p>`
          : gate
            ? `<p class="q-lead">held (${esc(gate)}); first eligible would be ${first ? `#${first.number}` : "none"}</p>`
            : first
              ? `<p class="q-lead q-lead-go"><span class="pill good">next tick</span> <b>${link(first.url, `#${first.number}`)}</b> ${trunc(first.title)}</p>`
              : `<p class="q-lead">every candidate is blocked</p>`;
      const list = items.length
        ? `<ol>${items.map((i) => `<li class="${i.eligible ? "ok" : "held"}">${link(i.url, `#${i.number}`)} ${trunc(i.title)} ${i.eligible ? (i.reason === "revise" ? `<span class="pill warn">revise</span>` : (i.reason === "needs-split" || i.reason === "awaiting-size") ? `<span class="pill mute">${esc(i.reason)}</span>` : "") : `<span class="pill mute">${esc(i.reason ?? "")}</span>${queueHint(i.reason) ? ` <span class="hint">${esc(queueHint(i.reason))}</span>` : ""}`}</li>`).join("")}</ol>`
        : "";
      return `<div class="q"><h4>${esc(agent)} ${gateText}</h4>${lead}${list}</div>`;
    })
    .join("");

  const intakeCount = intakeFlight.length + intakeBlockers.length + d.next.queue.reduce((n, q) => n + q.items.length, 0);
  const intakeBody = `${intakeFlight.map((f) => renderFlightCard(f, repo, now)).join("")}<div class="queues">${queueHtml}</div>${renderIntakeList(intakeBlockers, repo, now)}`;

  const buildCol = renderBuildColumn(buildBlockers, buildFlight, repo, now);
  const depNote = d.next.scheduled.find((s) => s.agent === "reviewer" && s.subject === "dependabot");
  const reviewCol = renderReviewColumn(d.open_prs, reviewBlockers, reviewFlight, repo, now);
  const reviewBody = `${reviewCol.html}${depNote ? `<p class="dim stage-note">Dependabot: ${when(depNote.at, now)} — ${esc(depNote.note)}</p>` : ""}`;

  const t = d.happened.target;
  const movement = [
    ...t.merged_prs.map((p) => ({ at: p.merged_at, pill: '<span class="pill good">&#10003; merged</span>', ref: link(p.url, `PR #${p.number}`), title: p.title, extra: esc(p.author) })),
    ...t.closed_issues.map((i) => ({ at: i.closed_at, pill: '<span class="pill good">&#10003; closed</span>', ref: link(i.url, `#${i.number}`), title: i.title, extra: esc(i.labels.filter((l) => l.startsWith("status:")).join(" ")) })),
    ...t.closed_prs.map((p) => ({ at: p.closed_at, pill: '<span class="pill mute">&#8211; closed unmerged</span>', ref: link(p.url, `PR #${p.number}`), title: p.title, extra: esc(p.author) })),
  ].sort((a, b) => b.at.localeCompare(a.at));
  const movementCards = movement.length
    ? movement
        .map((m) => `<div class="card card-good" data-attn="shipped"><div class="item-badges">${m.pill} <span class="dim">${when(m.at, now)}</span></div><div class="item-head">${m.ref}</div><div class="card-title" title="${esc(m.title)}">${esc(m.title)}</div>${m.extra ? `<div class="dim">${m.extra}</div>` : ""}</div>`)
        .join("")
    : `<p class="empty">nothing shipped in the last ${d.window_hours} h</p>`;

  const agents = Object.keys(d.happened.counts).sort();
  const countSummary = agents.length
    ? `<p class="dim stage-note">Runs (${d.window_hours} h): ${agents.map((a) => `${esc(a)} ${Object.values(d.happened.counts[a]).reduce((x, y) => x + y, 0)}`).join(" · ")}</p>`
    : "";
  const shippedBody = `${movementCards}${countSummary}`;

  const flowFilter = `<div class="flow-ctl" id="flow-ctl" hidden role="group" aria-label="Filter flow cards"><span>Show:</span><button type="button" data-f="all" class="active" aria-pressed="true">All</button><button type="button" data-f="you" aria-pressed="false">Needs you (${humanEntities})</button><button type="button" data-f="active" aria-pressed="false">In flight (${d.in_flight.length})</button></div>`;
  const sysBanner = renderSystemBanner(otherFlight, systemBlockers, now);
  const flowBoard = `${flowFilter}<div class="flow" id="flow-board" data-filter="all">
<section class="stage" aria-label="Stage 1: Intake and Queue"><header class="stage-head"><h3>1. Intake &amp; Queue <span class="count">(${intakeCount})</span></h3><span class="stage-arrow" aria-hidden="true">&rarr;</span></header><div class="stage-body">${intakeBody}</div></section>
<section class="stage" aria-label="Stage 2: Plan and Build"><header class="stage-head"><h3>2. Plan &amp; Build <span class="count">(${buildCol.count})</span></h3><span class="stage-arrow" aria-hidden="true">&rarr;</span></header><div class="stage-body">${buildCol.html}</div></section>
<section class="stage" aria-label="Stage 3: Review and Merge"><header class="stage-head"><h3>3. Review &amp; Merge <span class="count">(${reviewCol.count})</span></h3><span class="stage-arrow" aria-hidden="true">&rarr;</span></header><div class="stage-body">${reviewBody}</div></section>
<section class="stage" aria-label="Stage 4: Shipped"><header class="stage-head"><h3>4. Shipped (${d.window_hours} h) <span class="count">(${movement.length})</span></h3></header><div class="stage-body">${shippedBody}</div></section>
</div>`;

  // ---- Tier 3: Schedule & Telemetry
  const schedRows = d.next.scheduled.map((s) => [esc(s.agent), s.at ? when(s.at, now) : "event-driven", esc(s.note)]);
  const decisions = (d.next.last_tick?.decisions ?? []).map((x) => `<li><code>${esc(JSON.stringify(x))}</code></li>`).join("");
  const schedBody = `<p class="dim">Next tick ${clock(d.next.next_tick_at)} UTC (${ago(d.next.next_tick_at, now)}).</p>
<div class="wrap">${table(["agent", "when (UTC)", "what"], schedRows)}</div>
<details id="p-decisions"><summary>Last tick ${d.next.last_tick ? when(d.next.last_tick.at, now) : "never"}: ${(d.next.last_tick?.decisions ?? []).length} decisions</summary><ul>${decisions || "<li>none</li>"}</ul></details>`;

  const runRows = d.happened.runs.map((r) => [
    when(r.dispatched_at, now),
    esc(r.agent),
    subjectLink(repo, r.subject, r.issue_number, r.pr_number),
    esc(r.trigger ?? ""),
    pill(r.status) + (r.stop_reason && r.stop_reason !== "end_turn" ? ` <span class="dim">${esc(r.stop_reason)}</span>` : ""),
    r.duration_min === null ? "" : `${r.duration_min} min`,
    String(r.model_calls),
    r.paid_cost_usd > 0 ? money(r.paid_cost_usd) : "",
    link(r.workflow_run_url, r.workflow_run_url ? "log" : ""),
  ]);
  const statuses = ["success", "failed", "timeout", "lost", "denied", "in_flight"];
  const countRows = agents.map((a) => [esc(a), ...statuses.map((s) => String(d.happened.counts[a][s] ?? ""))]);
  const bars = d.happened.calls_by_day
    .map((x) => `<div class="bar1" title="${x.day}: ${x.calls} calls"><div style="height:${Math.round((x.calls / maxCalls) * 100)}%"></div><span>${x.day.slice(5)}</span><b>${x.calls}</b></div>`)
    .join("");

  const nav = [["p-flow", "Flow"], ["p-scheduled", "Scheduled"], ["p-calls", "Calls"], ["p-costs", "Costs"], ["p-runs", "Runs"]]
    .map(([id, text]) => `<a href="#${id}">${text}</a>`)
    .join("");
  const controls = `<div class="ctl" id="ctl" hidden><label>theme <select id="theme" aria-label="Colour theme"><option value="system">system</option><option value="light">light</option><option value="dark">dark</option></select></label><label><input type="checkbox" id="ar"> auto-refresh (${AUTO_REFRESH_SECONDS} s)</label><span id="arc" class="dim"></span><button type="button" id="expand">expand all</button><button type="button" id="collapse">collapse all</button></div>`;

  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Factory dashboard</title>
${THEME_BOOT}
<style>
:root{color-scheme:light;${tokens(THEMES.light)}}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){color-scheme:dark;${tokens(THEMES.dark)}}}
:root[data-theme="dark"]{color-scheme:dark;${tokens(THEMES.dark)}}
*{box-sizing:border-box}body{margin:0;padding:0 16px 16px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,Segoe UI,sans-serif}
a{color:var(--accent)}h1{font-size:20px;line-height:1.3;margin:0}h2{font-size:16px;margin:0}h3{font-size:14px;margin:0}h4{font-size:13px;margin:0 0 4px}
.bar{position:sticky;top:0;z-index:3;background:var(--bg);border-bottom:1px solid var(--line);padding:10px 0 8px;display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center}
@media (max-width:700px){.bar{position:static}}
.bar nav{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:13px}
.ctl{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center;font-size:13px;color:var(--fg2);margin-left:auto}.ctl[hidden]{display:none}
.ctl select,.ctl button,.flow-ctl button,.copy-btn{font:inherit;color:var(--fg);background:var(--card);border:1px solid var(--line);border-radius:6px;padding:1px 8px;cursor:pointer}
.top{display:flex;flex-wrap:wrap;gap:4px 16px;align-items:baseline;color:var(--fg2);font-size:13px;margin:8px 0 0}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:8px;margin:12px 0}
.tile{background:var(--card);border-radius:8px;padding:10px 12px}.tile .label{color:var(--fg2);font-size:12px}.tile .value{font-size:22px;font-weight:600;margin:2px 0;font-variant-numeric:tabular-nums}.tile .sub{color:var(--fg2);font-size:12px}
.meter{height:6px;border-radius:3px;background:var(--line);margin:4px 0}.meter div{height:6px;border-radius:3px;background:var(--accent)}
.gate-banner,.sys-banner{background:var(--card);border:1px solid var(--line);border-left:4px solid var(--mute);border-radius:8px;padding:10px 12px;margin:0 0 12px}
.gate-banner.gate-you{border-color:var(--bad)}
.gate-row+.gate-row{margin-top:8px;padding-top:8px;border-top:1px solid var(--line)}
.gate-roots{margin-top:8px;padding-top:8px;border-top:1px solid var(--line);font-size:13px}.gate-roots ul{margin:4px 0 0;padding-left:18px}.gate-roots li{margin:4px 0}
.sys-banner{border-left-color:var(--warn);padding:8px 12px}.sys-head{margin-bottom:4px;font-size:13px}.sys-row{display:flex;flex-wrap:wrap;gap:4px 8px;align-items:center;font-size:13px;padding:3px 0}
.flow-ctl{display:flex;flex-wrap:wrap;gap:6px;align-items:center;font-size:13px;color:var(--fg2);margin:0 0 10px}.flow-ctl[hidden]{display:none}
.flow-ctl button.active{background:var(--bg);border-color:var(--accent);color:var(--accent);font-weight:600}
.flow[data-filter="you"] .card:not([data-attn="you"]){display:none}
.flow[data-filter="active"] .card:not([data-active="1"]):not([data-attn="active"]){display:none}
.flow{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;align-items:start}
@media (max-width:1099px){.flow{grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:699px){.flow{grid-template-columns:1fr}.stage-arrow{display:none}}
.stage{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px;min-width:0}
.stage-head{display:flex;align-items:center;justify-content:space-between;gap:8px;padding-bottom:8px;margin-bottom:8px;border-bottom:1px solid var(--line)}
.stage-arrow{color:var(--fg2);font-weight:600}
.stage-body{display:flex;flex-direction:column;gap:8px}
.stage-note{font-size:12px;margin:4px 0 0}
.card,.q{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 10px;min-width:0}
.card-you{border-left:3px solid var(--bad)}.card-active{border-left:3px solid var(--warn)}.card-good{border-left:3px solid var(--good)}
.item-badges{display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin-bottom:4px}
.item-head{font-weight:600;font-size:13px}
.card-title{font-weight:500;margin:2px 0 4px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
.todo{margin:2px 0;font-size:13px}.card-reason,.card-note{margin:3px 0;font-size:12px}
.cmd-bar{display:flex;align-items:flex-start;gap:6px;margin-top:5px;background:var(--card);border:1px solid var(--line);border-radius:5px;padding:4px 6px}
.cmd{flex:1;min-width:0;white-space:pre-wrap;word-break:break-word;font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:var(--fg)}
.copy-btn{font-size:11px;padding:1px 6px;flex-shrink:0}:root:not(.js) .copy-btn{display:none}
.run-strip{margin-top:6px;padding-top:6px;border-top:1px dashed var(--line);font-size:12px;display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center}
.run-detail{width:100%;margin-top:2px}.run-detail>summary{cursor:pointer;color:var(--fg2);font-size:12px}
.queues{display:flex;flex-direction:column;gap:8px}
.q-lead{margin:2px 0 4px;font-size:13px}.q-lead-go{border-left:3px solid var(--good);padding-left:6px}
.q ol{margin:4px 0 0;padding-left:18px}.q li{margin:2px 0}.q li.held{color:var(--fg2)}
.sub-blk{background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:8px 10px}
.sub-blk>summary{cursor:pointer;font-weight:500}.sub-blk .card{margin-top:6px}.sub-reason{margin:6px 0 2px;font-size:12px}
details.panel{margin:0}details.p2{border-top:1px solid var(--line);padding:12px 0 4px;scroll-margin-top:56px}
details.panel>summary{cursor:pointer;list-style-position:outside;margin-left:16px}details.panel>summary h2{display:inline}
.count{color:var(--fg2);font-weight:400}.pbody{padding:8px 0 4px}
.wrap{overflow:auto;max-height:70vh;border:1px solid var(--line);border-radius:6px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{text-align:left;vertical-align:top;padding:4px 8px;border-bottom:1px solid var(--line)}
th{color:var(--fg2);font-weight:500;font-size:12px;position:sticky;top:0;z-index:1;background:var(--card)}
.num{text-align:right;font-variant-numeric:tabular-nums}
.trunc{display:inline-block;max-width:min(36ch,100%);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;vertical-align:bottom}
.pill{display:inline-block;padding:0 7px;border-radius:9px;font-size:12px;white-space:nowrap;border:1px solid}.good{color:var(--good);border-color:var(--good)}.bad{color:var(--bad);border-color:var(--bad)}.warn{color:var(--warn);border-color:var(--warn)}.mute{color:var(--mute);border-color:var(--mute)}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace}code.act{white-space:pre-wrap;word-break:break-all;display:block;color:var(--fg2);margin-top:2px}code.act-inline{white-space:pre-wrap;word-break:break-all;color:var(--fg2)}
.dim{color:var(--fg2)}.hint{font-size:12px;color:var(--fg2);font-style:italic}.empty{color:var(--fg2);font-style:italic;margin:4px 0}p{margin:0 0 8px}
.bars{display:flex;gap:6px;align-items:flex-end;height:110px;margin:24px 0 28px}.bar1{flex:1;max-width:60px;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;position:relative}.bar1 div{width:100%;background:var(--accent);border-radius:4px 4px 0 0;min-height:1px}.bar1 span{font-size:11px;color:var(--fg2);position:absolute;bottom:-18px}.bar1 b{font-size:11px;font-weight:500;position:absolute;top:-16px}
#p-decisions{margin:12px 0}#p-decisions>summary{cursor:pointer;color:var(--fg2)}
footer{margin-top:20px;font-size:12px}
</style></head><body>
<div class="bar"><h1>Factory dashboard${d.paused ? ' <span class="pill bad">&#10007; PAUSED</span>' : ""}</h1><nav aria-label="Sections">${nav}</nav>${controls}</div>
<div class="top"><span>target ${link(`https://github.com/${repo}`, repo)}</span><span>generated ${esc(d.generated_at.slice(0, 19).replace("T", " "))} UTC</span><span>window ${windowLinks}</span><span><a href="?format=json&hours=${d.window_hours}">json</a> · <a href="/status">status</a></span></div>
${d.github_error ? `<p class="pill bad">&#9888; GitHub unreachable: ${esc(d.github_error)}. Issue, PR and queue sections are empty; the run ledger is still live.</p>` : ""}
<div class="tiles">${tiles}</div>
${renderGateBanner(d)}
${sysBanner}
${panel("p-flow", 2, "Flow: intake &rarr; build &rarr; merge &rarr; shipped", null, true, flowBoard)}
${panel("p-scheduled", 2, "Scheduled", d.next.scheduled.length, false, schedBody)}
${panel("p-calls", 2, "Model calls per day", d.happened.calls_by_day.length, false, `<div class="bars">${bars}</div>`)}
${panel("p-costs", 2, `Paid spend: ${money(d.costs.window_usd)} in ${d.window_hours} h`, d.costs.by_agent.filter((a) => a.usd > 0).length, false, costsBody(d))}
${panel("p-counts", 2, "Runs by agent", agents.length, false, `<div class="wrap">${table(["agent", ...statuses], countRows, statuses.map((_, i) => i + 1))}</div>`)}
${panel("p-runs", 2, "Runs", d.happened.runs.length, false, `<div class="wrap">${table(["dispatched (UTC)", "agent", "subject", "trigger", "outcome", "took", "calls", "paid", ""], runRows, [5, 6, 7])}</div>`)}
<footer class="dim">Read-only. Times are UTC. With JavaScript on, the page reloads every ${AUTO_REFRESH_SECONDS} s while auto-refresh is ticked (the default; your choice, the theme and which panels are open are kept in this browser); without it, reload by hand.</footer>
${PAGE_SCRIPT}
</body></html>`;
}
