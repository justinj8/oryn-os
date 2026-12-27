/** Making and changing agents: history, what uses them, and a scorecard from their runs. */
import type { S } from "@/api/client";
import { keyFrom } from "@/components/agents/form";
import { describe, type Cadence } from "./cadence";
import { TEMPLATES, draftAgent } from "./drafting";
import { isLive, wakeRuns } from "./engine";
import type { FlowStep } from "./flow";
import { copyLessons, lessonsOf } from "./lessons";
import { pause, resume, seen } from "./pausing";
import type { Req, Route } from "./router";
import { DemoError, audit, db, me, now, nowMs, uuid, type Agent, type Json, type Run } from "./world";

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
  for (const a of db.agents.all()) record(db.agents.put({ ...WORKING, ...a, key: a.key ?? a.role, fallback_models: a.fallback_models ?? [], description: a.description || TEMPLATES.find((t) => t.id === a.role)?.description || "" }), null, "Set up with the workspace");
}

// ---- where it's used and how it's doing -----------------------------------------------------------------

/** Workflows, and agents' scheduled tasks, that call this agent. */
export function usage(a: Agent): S["AgentUsage"][] {
  const out: S["AgentUsage"][] = [];
  for (const w of db.workflows.all()) {
    const steps = ((w.definition.steps as FlowStep[]) ?? []).flatMap((s) => (s.type === "parallel" ? (s.branches ?? []) : s.type === "agent" ? [s] : [])).filter((s) => s.role === a.key);
    if (steps.length) out.push({ kind: "workflow", id: w.id, name: w.name, detail: `${steps.length === 1 ? "step" : "steps"} ${steps.map((s) => s.id).join(", ")}` });
  }
  for (const s of db.schedules.all()) if (s.target === "agent_task" && s.agent_role === a.key) out.push({ kind: "schedule", id: s.id, name: s.name, detail: describe(s.cadence as Cadence) });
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
