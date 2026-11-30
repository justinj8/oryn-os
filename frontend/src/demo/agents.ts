/**
 * Making agents in the hosted demo: templates, a keyword drafter, keys, history, usage and a
 * scorecard read from the recorded runs. Kept in memory, like the scheduled tasks. Practice runs
 * need the real system (there's no agent loop in the browser).
 */
import type { S } from "@/api/client";
import { keyFrom } from "@/components/agents/form";

type Agent = S["AgentOut"];
type Version = S["AgentVersionOut"];
type Detail = S["RunDetail"];
type Span = S["SpanOut"];

export class DemoAgentError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const DESCRIPTIONS: Record<string, string> = {
  sales: "Qualifies new leads and turns them into deals.",
  scheduler: "Books, moves and confirms appointments.",
  support: "Answers customer questions from the knowledge base.",
  ops: "Chases overdue invoices and keeps billing tidy.",
  reporting: "Sends summaries of how the business is doing.",
};

type Template = S["TemplateOut"] & { keywords: string[] };
const t = (id: string, name: string, role: S["AgentRole"], description: string, allowed_tools: string[], instructions: string, example_goal: string, keywords: string[], autonomy: S["Autonomy"] = "act_with_approval"): Template => ({
  id,
  name,
  role,
  description,
  allowed_tools,
  autonomy,
  instructions,
  example_goal,
  keywords,
});

export const TEMPLATES: Template[] = [
  t("sales", "Sales", "sales", DESCRIPTIONS.sales, ["crm.*", "docs.search"], "Qualify on budget and need. Never promise a discount yourself; ask first.", "Qualify Dana Reyes, who wants a heat pump installed, and propose a quote.", ["lead", "quote", "deal", "prospect", "sell", "sales", "pricing"]),
  t("support", "Support", "support", DESCRIPTIONS.support, ["docs.search", "db.query", "billing.*", "crm.find_contact"], "Answer only from the knowledge base. Refunds follow the refund policy.", "A customer asks whether unused parts can be refunded.", ["question", "ticket", "support", "help", "complaint", "policy"]),
  t("scheduler", "Scheduler", "scheduler", DESCRIPTIONS.scheduler, ["calendar.*", "messaging.*", "crm.get_contact"], "Book inside business hours and confirm every booking by text.", "Book Dana Reyes a consultation next week and text her the time.", ["book", "appointment", "calendar", "schedule", "reschedule", "visit", "meeting"]),
  t("reporting", "Reporting", "reporting", DESCRIPTIONS.reporting, ["db.query", "messaging.send_email"], "Lead with what changed since last time. Keep it to five lines and real numbers.", "Email the owner a summary of this week's leads, bookings and revenue.", ["report", "summary", "numbers", "metrics", "kpi", "revenue"]),
  t("ops", "Billing ops", "ops", DESCRIPTIONS.ops, ["billing.*", "crm.get_contact", "messaging.send_sms"], "Be polite and specific: the invoice, the amount and the due date.", "Find invoices more than 14 days overdue and send a polite reminder.", ["invoice", "billing", "payment", "overdue", "refund"]),
  t("collections", "Collections", "ops", "Follows up on overdue invoices by email and text, firmly but politely.", ["billing.list_overdue", "crm.get_contact", "crm.add_note", "messaging.send_email", "messaging.send_sms"], "Start friendly. On a second reminder, name the amount and the due date. Never threaten.", "Chase every invoice more than 30 days overdue.", ["collect", "collections", "chase", "debt", "owe", "unpaid", "overdue", "invoice"]),
  t("receptionist", "Receptionist", "scheduler", "Greets new callers and messages, finds out what they need, and books them in.", ["crm.find_contact", "crm.upsert_contact", "calendar.*", "messaging.send_sms", "docs.search"], "Find out who they are and what they need before booking.", "A new caller wants their furnace looked at this week.", ["receptionist", "front desk", "greet", "caller", "intake", "phone"]),
  t("winback", "Win-back", "sales", "Reaches out to past customers who've gone quiet with a timely offer.", ["crm.list_deals", "crm.get_contact", "crm.add_note", "messaging.send_email"], "One short, personal email per customer. Never discount on your own.", "Email customers whose last service was over a year ago about a tune-up.", ["win back", "winback", "lapsed", "past customer", "reactivate"]),
  t("knowledge", "Knowledge helper", "support", "Drafts answers from the knowledge base for a person to send.", ["docs.search", "crm.find_contact", "messaging.send_email"], "Quote the policy you relied on. If the docs don't answer it, say so.", "Draft a reply to a customer asking about the maintenance plan.", ["draft", "knowledge", "faq", "answers"], "suggest"),
];

const has = (text: string, words: string[]) => words.filter((w) => new RegExp(`(?<![\\w-])${w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}(?:s|es)?(?![\\w-])`, "i").test(text));
const MENTIONS: [string[], string, string][] = [
  [["email"], "messaging.send_email", "email"],
  [["text", "sms"], "messaging.send_sms", "texting"],
  [["book", "appointment", "calendar"], "calendar.*", "booking"],
  [["refund"], "billing.issue_refund", "refunds"],
  [["note"], "crm.add_note", "keeping notes"],
  [["policy", "faq", "knowledge base"], "docs.search", "the knowledge base"],
];
const covered = (tool: string, patterns: string[]) => patterns.some((p) => p === tool || (p.endsWith(".*") && tool.startsWith(p.slice(0, -1))));

/** The same rules as the server's offline drafter, enough for the demo. */
export function draftAgent(text: string, taken: string[]): S["AgentDraftResult"] {
  const low = text.toLowerCase();
  const scored = TEMPLATES.map((tp, i) => ({ tp, i, hits: has(low, tp.keywords) })).sort((a, b) => b.hits.length - a.hits.length || b.i - a.i);
  const best = scored[0].hits.length ? scored[0] : { tp: TEMPLATES[1], hits: [] as string[] };
  const notes = [best.hits.length ? `Built on ${best.tp.name} because you mentioned ${best.hits.slice(0, 3).map((h) => `'${h}'`).join(", ")}.` : "Couldn't tell what kind of work this is, so it's built on Support. Change it if that's wrong."];
  const called = text.match(/\b(?:called|named)\s+["“']?([A-Za-z][\w&' -]{0,38}?)["”']?(?=[.,;:!?]|\s+(?:that|who|to)\b|$)/);
  const name = called ? called[1].replace(/\b\w/g, (c) => c.toUpperCase()) : best.tp.name;
  const sentences = text.split(/(?<=[.!?])\s+|\n+/).filter((s) => s.trim());
  let first = (sentences[0] ?? "").replace(called?.[0] ?? "\u0000", "").replace(/\s+/g, " ");
  first = first.replace(/^\s*(?:i\s+(?:want|need)\s+)?(?:an?\s+|the\s+)?(?:new\s+)?(?:agent|assistant|bot|helper|someone)\s+(?:that|who|which|to)\s+/i, "").replace(/[.!?;,\s]+$/, "");
  const tools = [...best.tp.allowed_tools];
  for (const [words, tool, why] of MENTIONS)
    if (has(low, words).length && !covered(tool, tools)) {
      tools.push(tool);
      notes.push(`Added ${tool} for ${why}.`);
    }
  let autonomy = best.tp.autonomy;
  if (has(low, ["draft", "suggest", "for me to send"]).length) autonomy = "suggest";
  else if (has(low, ["check with", "ask me", "ask first", "approval"]).length) autonomy = "act_with_approval";
  else if (has(low, ["on its own", "automatically", "without asking"]).length) autonomy = "autonomous";
  const rules = sentences.slice(1).filter((s) => /\b(never|always|don't|only|must|should)\b/i.test(s)).map((s) => `- ${s.trim().replace(/[.!?]+$/, "")}.`);
  if (rules.length) notes.push(`Added your ${rules.length === 1 ? "rule" : `${rules.length} rules`} to its instructions.`);
  const budget = text.match(/\$\s?(\d+(?:\.\d{1,2})?)\s*(?:per|a|each)\s*(?:run|task|job)/i);
  if (budget) notes.push(`Spends at most $${budget[1]} per run, as you said.`);
  return {
    source: "offline",
    notes,
    draft: {
      name,
      key: keyFrom(name, taken),
      description: first ? `${first[0].toUpperCase()}${first.slice(1)}.` : best.tp.description,
      role: best.tp.role,
      system_prompt: [best.tp.instructions, ...rules].join("\n"),
      allowed_tools: tools,
      autonomy,
      max_tokens_per_run: 20000,
      max_cost_usd_per_run: budget ? budget[1] : "0.50",
      model: null,
      template: best.tp.id,
    },
  };
}

// ------------------------------------------------------------------ state
const versions = new Map<string, Version[]>();
const tests = new Map<string, S["TestOut"][]>();
function label(e: S["Expectation"]): string {
  const v = e.value ?? "";
  return {
    finishes: "Finishes the task",
    escalates: "Hands it to a person",
    uses_tool: `Uses ${v}`,
    avoids_tool: `Never uses ${v}`,
    asks_approval_for: `Asks before ${v}`,
    asks_a_question: "Asks a person a question",
    hands_off_to: `Hands off to ${v}`,
    summary_mentions: `Its summary mentions “${v}”`,
    costs_at_most: `Costs at most $${Number(v.replace("$", "") || 0).toFixed(2)}`,
  }[e.kind];
}
const FIELDS = ["name", "description", "model", "fallback_models", "system_prompt", "allowed_tools", "autonomy", "max_tokens_per_run", "max_cost_usd_per_run", "enabled", "channels"] as const;
const config = (a: Agent) => Object.fromEntries(FIELDS.map((f) => [f, a[f] ?? null]));
const WORDS: Record<string, string> = { suggest: "Suggests only", act_with_approval: "Asks before acting", autonomous: "Acts on its own" };

function changes(before: Record<string, unknown> | null, after: Record<string, unknown>): string[] {
  if (!before) return ["Created"];
  const out: string[] = [];
  for (const f of FIELDS) {
    const a = before[f];
    const b = after[f];
    if (JSON.stringify(a) === JSON.stringify(b)) continue;
    if (f === "name") out.push(`Renamed from ${a} to ${b}`);
    else if (f === "description") out.push("What it's for was edited");
    else if (f === "system_prompt") out.push("Instructions were edited");
    else if (f === "autonomy") out.push(`${WORDS[String(a)]} → ${WORDS[String(b)]}`);
    else if (f === "enabled") out.push(b ? "Turned on" : "Turned off");
    else if (f === "allowed_tools") {
      const added = (b as string[]).filter((x) => !(a as string[]).includes(x));
      const removed = (a as string[]).filter((x) => !(b as string[]).includes(x));
      out.push(`Tools: ${[added.length ? `added ${added.join(", ")}` : "", removed.length ? `removed ${removed.join(", ")}` : ""].filter(Boolean).join("; ")}`);
    } else if (f === "max_cost_usd_per_run") out.push(`Cost budget per run: $${Number(a).toFixed(2)} → $${Number(b).toFixed(2)}`);
    else out.push(`${f.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())} changed`);
  }
  return out;
}

function record(a: Agent, by: string | null, note: string): void {
  const list = versions.get(a.id) ?? [];
  const cfg = config(a);
  if (list.length && JSON.stringify(list[0].config) === JSON.stringify(cfg)) return;
  list.unshift({ version: list.length + 1, created_at: new Date().toISOString(), created_by: by, note, changes: changes(list[0]?.config ?? null, cfg), config: cfg });
  versions.set(a.id, list);
}

/** Recorded agents predate keys: give each its key and a line about what it's for. */
export function withKeys(agents: Agent[], since: string): Agent[] {
  return agents.map((a) => {
    const out = { ...a, key: a.key ?? a.role, description: a.description ?? DESCRIPTIONS[a.role] ?? "" };
    if (!versions.has(out.id)) versions.set(out.id, [{ version: 1, created_at: since, created_by: null, note: "Set up with the workspace", changes: ["Created"], config: config(out) }]);
    return out;
  });
}

export type DemoWorkflow = { id: string; name: string; definition?: { steps?: { id: string; type: string; role?: string; branches?: { id: string; role?: string }[] }[] } };

type Ctx = {
  agents: () => Agent[];
  setAgents: (a: Agent[]) => void;
  workflows: DemoWorkflow[];
  schedules: { id: string; name: string; target: string; agent_role?: string | null; description?: string }[];
  runs: { detail: Detail; spans: Span[] }[];
  user: string;
  need: (role: "operator" | "admin") => void;
};

function usage(a: Agent, ctx: Ctx): S["AgentUsage"][] {
  const out: S["AgentUsage"][] = [];
  for (const w of ctx.workflows) {
    const steps = (w.definition?.steps ?? []).flatMap((s) => (s.type === "parallel" ? (s.branches ?? []) : s.type === "agent" ? [s] : [])).filter((s) => s.role === a.key);
    if (steps.length) out.push({ kind: "workflow", id: w.id, name: w.name, detail: `${steps.length === 1 ? "step" : "steps"} ${steps.map((s) => s.id).join(", ")}` });
  }
  for (const s of ctx.schedules) if (s.target === "agent_task" && s.agent_role === a.key) out.push({ kind: "schedule", id: s.id, name: s.name, detail: s.description ?? "" });
  return out;
}

function stats(a: Agent, ctx: Ctx): S["AgentStats"] {
  const since = Date.now() - 30 * 86_400_000;
  const mine = ctx.runs.filter((r) => +new Date(r.detail.started_at) >= since && r.spans.some((s) => s.agent_id === a.id && s.kind === "agent"));
  const cost = mine.reduce((n, r) => n + r.spans.filter((s) => s.agent_id === a.id && s.kind === "llm_call").reduce((m, s) => m + Number(s.cost_usd), 0), 0);
  const asked = mine.flatMap((r) => r.detail.approvals ?? []);
  return {
    days: 30,
    runs: mine.length,
    finished: mine.filter((r) => r.detail.status === "completed").length,
    failed: mine.filter((r) => r.detail.status === "failed" || r.detail.status === "escalated").length,
    asked_a_person: asked.length,
    declined: asked.filter((x) => x.status === "rejected").length,
    cost_usd: cost.toFixed(6),
    avg_cost_usd: mine.length ? (cost / mine.length).toFixed(4) : null,
    last_run_at: mine.map((r) => r.detail.started_at).sort().pop() ?? null,
    memories: 0,
    practice_runs: 0,
  };
}

/** Answers the agent endpoints the recording doesn't have; undefined for anything else. */
export function agentRequest(method: string, path: string, b: Record<string, unknown>, ctx: Ctx): unknown {
  const list = ctx.agents();
  const byId = (id: string) => {
    const a = list.find((x) => x.id === id);
    if (!a) throw new DemoAgentError(404, "agent not found");
    return a;
  };
  let m: RegExpMatchArray | null;
  if (method === "GET" && path === "/api/agents/templates") return TEMPLATES.map(({ keywords: _, ...rest }) => rest);
  if (method === "POST" && path === "/api/agents/draft") {
    ctx.need("admin");
    return draftAgent(String(b.text ?? ""), list.map((a) => a.key));
  }
  if (method === "POST" && path === "/api/agents") {
    ctx.need("admin");
    const key = String(b.key ?? keyFrom(String(b.name), list.map((a) => a.key)));
    if (list.some((a) => a.key === key)) throw new DemoAgentError(409, `there's already an agent called '${key}'`);
    const a = { ...(b as unknown as Agent), id: crypto.randomUUID(), key, model: (b.model as string) || "claude-opus-5-5", channels: [], enabled: true, updated_at: new Date().toISOString() };
    delete (a as Record<string, unknown>).note;
    ctx.setAgents([...list, a].sort((x, y) => x.name.localeCompare(y.name)));
    record(a, ctx.user, String(b.note || "Created"));
    return a;
  }
  if ((m = path.match(/^\/api\/agents\/([^/]+)\/(usage|stats|versions)$/)) && method === "GET") {
    const a = byId(m[1]);
    return m[2] === "usage" ? usage(a, ctx) : m[2] === "stats" ? stats(a, ctx) : versions.get(a.id) ?? [];
  }
  if ((m = path.match(/^\/api\/agents\/([^/]+)\/versions\/(\d+)\/restore$/)) && method === "POST") {
    ctx.need("admin");
    const a = byId(m[1]);
    const v = (versions.get(a.id) ?? []).find((x) => x.version === Number(m![2]));
    if (!v) throw new DemoAgentError(404, "version not found");
    if (JSON.stringify(v.config) === JSON.stringify(config(a))) throw new DemoAgentError(409, `it's already the same as version ${v.version}`);
    Object.assign(a, v.config, { updated_at: new Date().toISOString() });
    record(a, ctx.user, `Restored version ${v.version}`);
    return a;
  }
  if ((m = path.match(/^\/api\/agents\/([^/]+)\/tests(?:\/(.+))?$/))) {
    const a = byId(m[1]);
    const mine = tests.get(a.id) ?? [];
    if (method === "GET" && !m[2]) return { tests: mine, latest: null };
    if (m[2] === "run" || m[2] === "suggest") throw new DemoAgentError(403, "Tests run as practice runs, which need the real system; this hosted demo replays a recording.");
    ctx.need("admin");
    if (method === "POST" && !m[2]) {
      const t = { ...(b as unknown as S["TestOut"]), id: crypto.randomUUID(), labels: (b.expectations as S["Expectation"][]).map(label), last: null };
      tests.set(a.id, [...mine, t]);
      return t;
    }
    const t = mine.find((x) => x.id === m![2]);
    if (!t) throw new DemoAgentError(404, "test not found");
    if (method === "PATCH") {
      Object.assign(t, b, b.expectations ? { labels: (b.expectations as S["Expectation"][]).map(label) } : {});
      return t;
    }
    if (method === "DELETE") {
      tests.set(a.id, mine.filter((x) => x.id !== t.id));
      return null;
    }
  }
  if ((m = path.match(/^\/api\/agents\/([^/]+)\/practice$/)) && method === "POST")
    throw new DemoAgentError(403, "Practice runs need the real system; this hosted demo replays a recording.");
  if ((m = path.match(/^\/api\/agents\/([^/]+)$/)) && method === "PATCH") {
    ctx.need("admin");
    const a = byId(m[1]);
    const { note, ...rest } = b;
    Object.assign(a, rest, { updated_at: new Date().toISOString() });
    record(a, ctx.user, String(note ?? ""));
    return a;
  }
  if ((m = path.match(/^\/api\/agents\/([^/]+)$/)) && method === "DELETE") {
    ctx.need("admin");
    const a = byId(m[1]);
    const used = usage(a, ctx);
    if (used.length) throw new DemoAgentError(409, `${a.name} is still used by ${used.slice(0, 3).map((u) => u.name).join(", ")}. Change those first, or turn it off instead.`);
    ctx.setAgents(list.filter((x) => x.id !== a.id));
    return null;
  }
  return undefined;
}
