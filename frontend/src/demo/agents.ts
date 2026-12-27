/** Making and changing agents: templates, a keyword drafter, history, what uses them, and a scorecard from their runs. */
import type { S } from "@/api/client";
import { keyFrom } from "@/components/agents/form";
import { isLive, wakeRuns } from "./engine";
import type { FlowStep } from "./flow";
import { copyLessons, lessonsOf } from "./lessons";
import { pause, resume, seen } from "./pausing";
import type { Req, Route } from "./router";
import { DemoError, audit, db, me, now, nowMs, uuid, type Agent, type Json, type Run } from "./world";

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
  t("support", "Support", "support", DESCRIPTIONS.support, ["docs.search", "db.query", "billing.*", "crm.find_contact", "messaging.send_email"], "Answer only from the knowledge base. Refunds follow the refund policy.", "A customer asks whether unused parts can be refunded.", ["question", "ticket", "support", "help", "complaint", "policy"]),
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

const READS = ["crm.find_contact", "crm.get_contact", "crm.list_deals", "calendar.find_slots", "billing.list_overdue", "db.query", "docs.search"];
const TOOLS = [...READS, "crm.upsert_contact", "crm.add_note", "crm.create_deal", "crm.apply_discount", "calendar.book", "calendar.cancel", "messaging.send_email", "messaging.send_sms", "billing.create_invoice", "billing.issue_refund"];
const NEVER = /\b(?:never|(?:do|does|should|must|can|will|may)(?:n't| not)|won't|cannot|not (?:to|allowed to)|avoid|no(?=\s+(?:refund|discount|e-?mail|text|sms|cancel)\w*)|without(?=\s+(?:giv|offer|issu|send|text|email|touch|chang|book|cancel|refund|discount)\w*ing\b))(?!\w)/i;
/** A limit on when, who or how much is a rule to follow; it doesn't take the tool away. */
const LIMIT = /\b(?:over|above|under|below|more than|less than|at least|before|after|without|unless|until|if|when|except|during|outside|twice|again|at night|on (?:the )?(?:week\w*|holidays?|\w+days?))\b|\d/i;
const RULED_OUT: [RegExp, string[]][] = [
  [/\brefund|money back/i, ["billing.issue_refund"]],
  [/\bdiscount|money off|%\s*off/i, ["crm.apply_discount"]],
  [/\be-?mail/i, ["messaging.send_email"]],
  [/\b(?:text|sms)/i, ["messaging.send_sms"]],
  [/\b(?:contact|messag|write to|reach out to)\w*\s+(?:the\s+|our\s+|any\s+)?(?:customer|client|people|person|anyone|anybody|them|lead)|\bsend(?:ing|s)?\s+(?:anything|messages?)\b/i, ["messaging.*"]],
  [/\bcancel/i, ["calendar.cancel"]],
  [/\b(?:re)?(?:book|schedul)/i, ["calendar.book"]],
  [/\b(?:creat|send|issu|mak)\w*\s+(?:\w+\s+)?(?:invoice|bill)|\bcharg(?:e|ing)\b/i, ["billing.create_invoice"]],
  [/\bnotes?\b/i, ["crm.add_note"]],
  [/\bcrm\b/i, ["crm.*"]],
];

/** What a description asks for, the rules it sets, and the tools it rules out ("never issue refunds"). */
function read(text: string) {
  const asked: string[] = [];
  const rules: string[] = [];
  const banned = new Map<string, string>();
  const tidy = (s: string) => (s = s.trim().replace(/[.!?;,]+$/, "")) && `- ${s[0].toUpperCase()}${s.slice(1)}.`;
  text.replace(/\u2019/g, "'").split(/(?<=[.!?])\s+|\n+/).filter((s) => s.trim()).forEach((sentence, n) => {
    const parts = sentence.split(/[,;]\s*|\s+(?=(?:but|however)\s)/).filter((p) => p.trim());
    let never = false;
    for (let i = 0; i < parts.length; i++) {
      const m = NEVER.exec(parts[i]);
      if (!m) {
        asked.push(parts[i]);
        const said = n === 0 && /\b(?:always|only|make sure|asks? me|asks? first|checks? with)\b.*$/i.exec(parts[i]);
        if (said) rules.push(tidy(said[0]));
        continue;
      }
      asked.push(parts[i].slice(0, m.index));
      let scope = parts[i].slice(m.index);
      const turn = /\s+and\s+(?=(?:always|only|just)\b)/i.exec(scope);
      if (turn) {
        parts.splice(i + 1, 0, scope.slice(turn.index + turn[0].length));
        scope = scope.slice(0, turn.index);
      }
      // "never issue refunds, give discounts or cancel appointments"
      while (!turn && parts[i + 1] && !/^(?:but|however|always|only|just)\b/i.test(parts[i + 1]) && /\b(?:or|nor|refund\w*|discount\w*)\b/i.test(parts[i + 1]) && !NEVER.test(parts[i + 1])) scope += `, ${parts[++i]}`;
      const theirs = /\b(?:who|they|customers|clients|people|leads)\s+(?:do|can|will|may)(?:n't| not)$/i.test(parts[i].slice(0, m.index + m[0].length)) && !/^\s+(?:get|receive|have)\b/i.test(scope.slice(m[0].length));
      if (theirs) continue;
      never = true;
      const clause = scope.trim().replace(/[.!?]+$/, "");
      if (n === 0) rules.push(tidy(clause));
      if (LIMIT.test(scope.slice(m[0].length))) continue;
      const cancels = /\bcancel/i.test(clause);
      for (const [words, tools] of RULED_OUT)
        if (words.test(clause) && !(cancels && tools[0] === "calendar.book"))
          for (const tool of TOOLS) if (covered(tool, tools) && !banned.has(tool)) banned.set(tool, clause);
    }
    if (n > 0 && (never || /\b(never|always|don't|do not|only|must|should|avoid|make sure)\b/i.test(sentence))) rules.push(tidy(sentence));
  });
  return { asked: asked.join(", ").toLowerCase(), rules: [...new Set(rules)], banned };
}

/** The same rules as the server's offline drafter, enough for the demo. */
export function draftAgent(text: string, taken: string[]): S["AgentDraftResult"] {
  const low = text.toLowerCase().replace(/\u2019/g, "'");
  const { asked, rules, banned } = read(text);
  const work = asked.replace(/\bhelp\s+(?:me|us|with)\b/g, "");
  const scored = TEMPLATES.map((tp, i) => ({ tp, i, hits: has(work, tp.keywords), all: has(low, tp.keywords).length })).sort((a, b) => b.hits.length - a.hits.length || b.all - a.all || b.i - a.i);
  const best = scored[0].hits.length ? scored[0] : { tp: TEMPLATES[1], hits: [] as string[] };
  const known = best.hits.length > 0;
  const notes = [known ? `Built on ${best.tp.name} because you mentioned ${best.hits.slice(0, 3).map((h) => `'${h}'`).join(", ")}.` : "Couldn't tell what kind of work this is, so it's built on Support and can only look things up. Change that if it's wrong, and add the tools it needs."];
  const called = text.match(/\b(?:called|named)\s+["“']?([A-Za-z][\w&' -]{0,38}?)["”']?(?=[.,;:!?]|\s+(?:that|who|to)\b|$)/);
  const name = called ? called[1].replace(/\b\w/g, (c) => c.toUpperCase()) : best.tp.name;
  const sentences = text.split(/(?<=[.!?])\s+|\n+/).filter((s) => s.trim());
  let first = (sentences[0] ?? "").replace(called?.[0] ?? "\u0000", "").replace(/\s+/g, " ");
  first = first.replace(/^\s*(?:i\s+(?:want|need)\s+)?(?:an?\s+|the\s+)?(?:new\s+)?(?:agent|assistant|bot|helper|someone)\s+(?:that|who|which|to)\s+/i, "").replace(/[.!?;,\s]+$/, "");
  // A guess doesn't get to change anything, and nothing gets a tool the words rule out.
  const dropped = new Map<string, string[]>();
  const without = (patterns: string[], note = true) =>
    patterns.flatMap((p) => {
      const covers = TOOLS.filter((t) => covered(t, [p]));
      const out = covers.filter((t) => banned.has(t));
      if (note) for (const t of out) dropped.set(banned.get(t)!, [...(dropped.get(banned.get(t)!) ?? []), t]);
      return out.length ? covers.filter((t) => !banned.has(t)) : [p];
    });
  const tools = without(known ? best.tp.allowed_tools : best.tp.allowed_tools.flatMap((p) => READS.filter((t) => covered(t, [p]))));
  for (const [why, list] of dropped) notes.push(`Left out ${list.join(", ")} because you said '${why}'.`);
  for (const [words, tool, why] of MENTIONS) {
    const more = without([tool], false).filter((t) => !covered(t, tools));
    if (more.length && has(asked, words).length) {
      tools.push(...more);
      notes.push(`Added ${more.join(", ")} for ${why}.`);
    }
  }
  let autonomy = best.tp.autonomy;
  if (has(low, ["draft", "suggest", "for me to send"]).length) autonomy = "suggest";
  else if (/\b(?:never|not|don't|doesn't|shouldn't|mustn't|can't|cannot)\b[^.;!?]*?\b(?:on its own|automatically|without (?:asking|checking|approval))\b/.test(low)) autonomy = "act_with_approval";
  else if (has(low, ["check with", "checks with", "ask me", "asks me", "ask first", "asks first", "approval"]).length) autonomy = "act_with_approval";
  else if (has(low, ["on its own", "automatically", "without asking"]).length) autonomy = "autonomous";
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

// ---- history ------------------------------------------------------------------------------------------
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

/** Writes down a change to an agent, unless nothing changed. */
export function record(a: Agent, by: string | null, note: string): boolean {
  const list = db.agentVersions.get(a.id)?.list ?? [];
  const cfg = config(a);
  if (list.length && JSON.stringify(list[0].config) === JSON.stringify(cfg)) return false;
  db.agentVersions.put({ id: a.id, list: [{ version: list.length + 1, created_at: now(), created_by: by, note, changes: changes(list[0]?.config ?? null, cfg), config: cfg }, ...list] });
  return true;
}

const WORKING = { paused_at: null, paused_by: null, paused_reason: "", waiting_runs: 0 };
/** Recorded agents predate keys and pauses: give each its key, a line about what it's for, and a first version. */
export function seedAgents() {
  for (const a of db.agents.all()) record(db.agents.put({ ...WORKING, ...a, key: a.key ?? a.role, fallback_models: a.fallback_models ?? [], description: a.description || DESCRIPTIONS[a.role] || "" }), null, "Set up with the workspace");
}

// ---- where it's used and how it's doing -----------------------------------------------------------------

function usage(a: Agent): S["AgentUsage"][] {
  const out: S["AgentUsage"][] = [];
  for (const w of db.workflows.all()) {
    const steps = ((w.definition.steps as FlowStep[]) ?? []).flatMap((s) => (s.type === "parallel" ? (s.branches ?? []) : s.type === "agent" ? [s] : [])).filter((s) => s.role === a.key);
    if (steps.length) out.push({ kind: "workflow", id: w.id, name: w.name, detail: `${steps.length === 1 ? "step" : "steps"} ${steps.map((s) => s.id).join(", ")}` });
  }
  for (const s of db.schedules.all()) if (s.target === "agent_task" && s.agent_role === a.key) out.push({ kind: "schedule", id: s.id, name: s.name, detail: s.description });
  return out;
}

/** Marked by its address, as on the real system: a rehearsal practises a workflow, not one agent. */
export const isRehearsal = (r: Run) => r.detail.temporal_workflow_id.includes(":rehearsal:");
const worked = (a: Agent, r: Run) => r.spans.some((s) => s.agent_id === a.id && s.kind === "agent");
/** The runs in which it was this agent that chose to remember something. */
const taught = (a: Agent) =>
  new Set(db.runs.all().filter((r) => r.spans.some((s) => s.agent_id === a.id && s.kind === "llm_call" && ((s.output?.tool_calls as Json[]) ?? []).some((c) => c.name === "control.remember"))).map((r) => r.id));

function stats(a: Agent, days: number): S["AgentStats"] {
  const since = new Date(nowMs() - days * 86_400_000).toISOString();
  const all = db.runs.all().filter((r) => r.detail.started_at >= since && worked(a, r));
  const mine = all.filter((r) => r.detail.kind !== "practice");
  const cost = mine.reduce((n, r) => n + r.spans.filter((s) => s.agent_id === a.id && s.kind === "llm_call").reduce((m, s) => m + Number(s.cost_usd), 0), 0);
  // A request belongs to the agent that was working on that step.
  const asked = db.approvals.all().filter((x) => mine.some((r) => r.id === x.run_id && r.spans.some((s) => s.kind === "agent" && s.agent_id === a.id && s.name.endsWith(` · ${x.step_id}`))));
  const runs = taught(a);
  return {
    days,
    runs: mine.length,
    finished: mine.filter((r) => r.detail.status === "completed").length,
    failed: mine.filter((r) => r.detail.status === "failed" || r.detail.status === "escalated").length,
    asked_a_person: asked.length,
    declined: asked.filter((x) => x.status === "rejected").length,
    cost_usd: cost.toFixed(6),
    avg_cost_usd: mine.length ? (cost / mine.length).toFixed(4) : null,
    last_run_at: mine.map((r) => r.detail.started_at).sort().pop() ?? null,
    memories: db.memories.all().filter((m) => m.subject_key === `agent:${a.key}` || (m.source_run_id && runs.has(m.source_run_id))).length,
    practice_runs: all.filter((r) => r.detail.kind === "practice" && !isLive(r) && !isRehearsal(r)).length,
  };
}

// ---- the API ----------------------------------------------------------------------------------------------

export function agent(id: string): Agent {
  const a = db.agents.get(id);
  if (!a) throw new DemoError(404, "agent not found");
  return a;
}
const taken = () => db.agents.all().map((a) => a.key);

function create({ body: { note, copied_from, ...b } }: Req): Agent {
  const key = String(b.key || keyFrom(String(b.name), taken()));
  if (taken().includes(key)) throw new DemoError(409, `there's already an agent called '${key}'`);
  const a = db.agents.put({ ...(b as unknown as Agent), id: uuid(), key, model: (b.model as string) || "claude-opus-5-5", channels: [], enabled: true, updated_at: now(), ...WORKING });
  record(a, me().name, String(note || "Created"));
  audit("agent.created", "agent", a.id, null, { name: a.name, key, role: a.role });
  if (copied_from) copyLessons(agent(String(copied_from)).key, key);
  return a;
}

function update({ id, body: { note, ...b } }: Req): Agent {
  const before = agent(id);
  const a = db.agents.put({ ...before, ...(b as Partial<Agent>), updated_at: now() });
  audit("agent.updated", "agent", id, Object.fromEntries(Object.keys(b).map((k) => [k, String((before as Json)[k])])), Object.fromEntries(Object.entries(b).map(([k, v]) => [k, String(v)])));
  record(a, me().name, String(note ?? ""));
  return a;
}

function restore({ id, part }: Req): Agent {
  const a = agent(id);
  const v = db.agentVersions.get(id)?.list.find((x) => x.version === Number(part));
  if (!v) throw new DemoError(404, "version not found");
  const back = { ...a, ...(v.config as Partial<Agent>), updated_at: now() };
  if (!record(back, me().name, `Restored version ${v.version}`)) throw new DemoError(409, `it's already the same as version ${v.version}`);
  audit("agent.restored", "agent", id, null, { version: v.version });
  return db.agents.put(back);
}

function remove({ id }: Req) {
  const a = agent(id);
  const used = usage(a);
  if (used.length) throw new DemoError(409, `${a.name} is still used by ${used.slice(0, 3).map((u) => u.name).join(", ")}${used.length > 3 ? " and more" : ""}. Change those first, or turn it off instead.`);
  for (const l of lessonsOf(a.key)) db.lessons.remove(l.id); // a new agent with the same key starts from nothing
  db.agents.remove(id);
  wakeRuns();
  audit("agent.deleted", "agent", id, { name: a.name, key: a.key });
}

const byName = () => db.agents.all().sort((a, b) => a.name.localeCompare(b.name));
const reasonIn = ({ body }: Req) => {
  const reason = String(body.reason ?? "").trim();
  if (reason.length > 300) throw new DemoError(422, "Give the reason in 300 characters or fewer.");
  return reason;
};
/** Does something to agents, and returns them as they are now. */
const each = (list: Agent[], fn: (a: Agent) => void) => {
  list.forEach(fn);
  return list.map((a) => seen(agent(a.id)));
};

export const agentRoutes: Route[] = [
  ["GET", "/api/agents", null, () => byName().map(seen)],
  ["POST", "/api/agents", "admin", create],
  ["POST", "/api/agents/pause", "admin", (r) => each(byName().filter((a) => a.enabled), (a) => pause(a, reasonIn(r)))],
  ["POST", "/api/agents/resume", "admin", () => each(byName().filter((a) => a.paused_at), resume)],
  ["POST", "/api/agents/:id/pause", "operator", (r) => each([agent(r.id)], (a) => pause(a, reasonIn(r)))[0]],
  ["POST", "/api/agents/:id/resume", "operator", (r) => each([agent(r.id)], resume)[0]],
  ["GET", "/api/agents/templates", null, () => TEMPLATES.map(({ keywords: _, ...rest }) => rest)],
  ["POST", "/api/agents/draft", "admin", (r) => draftAgent(String(r.body.text ?? ""), taken())],
  ["GET", "/api/agents/:id", null, (r) => seen(agent(r.id))],
  ["PATCH", "/api/agents/:id", "admin", (r) => seen(update(r))],
  ["DELETE", "/api/agents/:id", "admin", remove],
  ["GET", "/api/agents/:id/usage", null, (r) => usage(agent(r.id))],
  ["GET", "/api/agents/:id/stats", null, (r) => stats(agent(r.id), Number(r.query.days ?? 30))],
  ["GET", "/api/agents/:id/versions", null, (r) => db.agentVersions.get(agent(r.id).id)?.list ?? []],
  ["POST", "/api/agents/:id/versions/:part/restore", "admin", (r) => seen(restore(r))],
];
