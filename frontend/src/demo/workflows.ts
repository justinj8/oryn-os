/** Workflows: reading, drafting, checking, previewing, and keeping every version of them. */
import type { S } from "@/api/client";
import type { Cadence } from "./cadence";
import { agentSteps, diff, failureOf, reachable, read, same, walk } from "./definitions";
import { wants, type Definition } from "./flow";
import { EXAMPLES, draft } from "./grammar";
import type { Req, Route } from "./router";
import { BUSINESS_TZ, schedule } from "./scheduling";
import { DemoError, audit, db, now, omit, rank, uuid, type Json, type Workflow } from "./world";

const runsOf = (id: string) => db.runs.all().filter((r) => r.detail.workflow_id === id).length;
const summary = (w: Workflow): S["WorkflowOut"] => ({ id: w.id, name: w.name, trigger_event: w.trigger_event, enabled: w.enabled, current_version: w.current_version, updated_at: w.updated_at, runs_total: runsOf(w.id) });
const detail = (w: Workflow): S["WorkflowDetail"] => ({ ...omit(w, "definitions"), runs_total: runsOf(w.id) });

function find(id: string): Workflow {
  const w = db.workflows.get(id);
  if (!w) throw new DemoError(404, "workflow not found");
  return w;
}
function definitionOf(w: Workflow, version: number): Json {
  const d = w.definitions[version];
  if (!d) throw new DemoError(404, `version ${version} not found`);
  return d;
}

// ---- saving --------------------------------------------------------------------------------------------------

function valid(body: Json): Definition {
  const { definition, errors } = read(body.definition);
  if (errors.length) throw new DemoError(422, errors.join("; "));
  return definition;
}

const CADENCES: Record<string, Cadence> = { "schedule.weekly": { kind: "weekly", weekdays: [0], times: ["09:00"] }, "schedule.daily": { kind: "daily", times: ["08:00"] } };
/** A workflow that says "Every Monday …" gets a task that runs it, unless it has one. */
function keepTime(w: Workflow) {
  const cadence = CADENCES[w.trigger_event];
  if (cadence && !db.schedules.all().some((s) => s.workflow_id === w.id)) db.schedules.put(schedule(w.name, cadence, { timezone: BUSINESS_TZ, target: "workflow", workflow_id: w.id }));
}

/** Adds a version and makes it current. Earlier ones are never rewritten, even by going back to one. */
function save(w: Workflow, d: Definition, source_text: string | null): Workflow {
  if (w.current_version && same(read(w.definition).definition, d)) throw new DemoError(409, "no changes: this is already the current version");
  const version = Math.max(0, ...w.versions.map((v) => v.version)) + 1;
  const definition = d as unknown as Json;
  const saved = db.workflows.put({ ...w, name: d.name, trigger_event: d.trigger.event, current_version: version, updated_at: now(), definition, source_text, versions: [{ id: uuid(), version, created_at: now(), source_text }, ...w.versions], definitions: { ...w.definitions, [version]: definition } });
  keepTime(saved);
  return saved;
}

function create({ body }: Req) {
  const d = valid(body);
  const w = save({ id: uuid(), name: d.name, trigger_event: d.trigger.event, enabled: true, current_version: null, updated_at: now(), definition: {}, source_text: null, versions: [], definitions: {} }, d, (body.source_text as string) ?? null);
  audit("workflow.created", "workflow", w.id, null, { name: d.name });
  return detail(w);
}
function addVersion({ id, body }: Req) {
  const w = save(find(id), valid(body), (body.source_text as string) ?? null);
  audit("workflow.versioned", "workflow", id, null, { version: w.current_version });
  return detail(w);
}
function rollback({ id, body }: Req) {
  const old = Number(body.version);
  const w = save(find(id), read(definitionOf(find(id), old)).definition, `Rolled back to version ${old}.`);
  audit("workflow.rolled_back", "workflow", id, null, { version: w.current_version, restored: old });
  return detail(w);
}
function toggle({ id, body }: Req) {
  const w = find(id);
  audit("workflow.toggled", "workflow", id, { enabled: w.enabled }, { enabled: !!body.enabled });
  return detail(db.workflows.put({ ...w, enabled: !!body.enabled, updated_at: now() }));
}

function version({ id, part }: Req): S["VersionDetail"] {
  const w = find(id);
  const definition = definitionOf(w, Number(part));
  const v = w.versions.find((x) => x.version === Number(part))!;
  return { version: v.version, created_at: v.created_at, source_text: v.source_text, definition };
}
function changes({ id, query }: Req): S["DiffOut"] {
  const w = find(id);
  const to = Number(query.to_version || w.current_version);
  const from = Number(query.from_version || Math.max(1, to - 1));
  return { from_version: from, to_version: to, changes: diff(definitionOf(w, from), definitionOf(w, to)) };
}

// ---- checking (backend/oryn/builder/check.py) ------------------------------------------------------------------

const usd = (n: number) => `$${n.toLocaleString("en-US", Number.isInteger(n) ? {} : { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const PEOPLE: Record<S["Role"], string> = { viewer: "a viewer", operator: "a manager", admin: "an admin", owner: "an owner" };

function findings(d: Definition, workflowId: unknown): S["Finding"][] {
  const out: S["Finding"][] = [];
  const warn = (message: string, step_id: string | null = null) => void out.push({ level: "warning", message, step_id });
  const used = reachable(d);
  for (const s of d.steps) if (!used.has(s.id)) warn(`Nothing leads to step '${s.id}', so it never runs.`, s.id);
  const { admin_refund_usd_over: admin = 500, refund_usd_over: manager = 200 } = d.policies?.approval ?? {};
  if (admin < manager) warn(`The admin refund threshold (${usd(admin)}) is below the manager one (${usd(manager)}), so every refund over ${usd(admin)} needs an admin.`);
  for (const s of d.steps) {
    const seen: Record<string, string> = {};
    for (const b of s.branches ?? []) {
      if (seen[b.role!]) warn(`Branches '${seen[b.role!]}' and '${b.id}' both use the ${b.role} agent. They share the run's facts, so one may overwrite the other's.`, s.id);
      seen[b.role!] ??= b.id;
    }
    if (s.type === "notify" && !s.to && d.trigger.event.startsWith("schedule.")) warn(`A scheduled run has no customer, so this ${s.channel === "email" ? "email" : "text"} has no one to go to. Say who it goes to.`, s.id);
    if (s.type === "approval" && s.min_role === "viewer") warn("Viewers can't decide approvals, so this one needs a manager (operator) or above.", s.id);
  }
  for (const s of agentSteps(d)) {
    const agent = db.agents.all().find((a) => a.key === s.role);
    if (!agent) warn(`There's no agent called '${s.role}', so step '${s.id}' will fail.`, s.id);
    else if (!agent.enabled) warn(`There's no enabled ${s.role} agent (it's turned off), so step '${s.id}' will fail.`, s.id);
  }
  const needed = [
    ...d.steps.filter((s) => s.type === "approval").map((s) => ({ role: s.min_role!, what: `'${s.description}'`, id: s.id })),
    ...agentSteps(d).flatMap((s) => (failureOf(d, s).then === "ask" ? [{ role: failureOf(d, s).ask_role ?? "operator", what: `what to do when '${s.id}' fails`, id: s.id }] : [])),
  ];
  for (const { role, what, id } of needed) {
    const least = rank(role) < rank("operator") ? "operator" : role;
    if (!db.members.all().some((m) => rank(m.role) >= rank(least))) warn(`No one in this workspace is ${PEOPLE[least]} or above, so ${what} can only time out.`, id);
  }
  for (const w of db.workflows.all())
    if (w.trigger_event === d.trigger.event && w.enabled && w.id !== workflowId) out.push({ level: "info", step_id: null, message: `'${w.name}' also starts on ${d.trigger.event}; both will run for every event.` });
  const limit = d.policies?.limits?.max_cost_usd;
  const recent = eventRuns(d.trigger.event).filter((r) => r.detail.status === "completed").slice(0, 50);
  const average = recent.reduce((sum, r) => sum + Number(r.detail.total_cost_usd), 0) / (recent.length || 1);
  if (limit && average > limit) warn(`Recent ${d.trigger.event} runs cost $${average.toFixed(4)} on average, so a ${usd(limit)} limit will pause most runs to ask for more.`);
  return out;
}

/** Runs an event of this kind started, newest first. */
function eventRuns(event: string) {
  const starts = new Set(db.workflows.all().filter((w) => w.trigger_event === event).map((w) => w.id));
  return db.runs.all().filter((r) => r.trigger && r.detail.workflow_id && starts.has(r.detail.workflow_id)).sort((a, b) => b.detail.started_at.localeCompare(a.detail.started_at));
}

function check({ body }: Req): S["CheckResult"] {
  const { definition, errors } = read(body.definition);
  return { errors, explanation: [], findings: errors.length ? [] : findings(definition, body.workflow_id) };
}

function compose({ body }: Req): S["DraftOut"] {
  const d = draft(String(body.text ?? ""), db.agents.all());
  return d.definition && !d.errors.length ? { ...d, findings: findings(d.definition as unknown as Definition, body.workflow_id) } : d;
}

/** Which way the latest real events would go (backend/oryn/builder/preview.py). Starts nothing. */
function preview({ body }: Req): S["PreviewResult"] {
  const d = valid(body);
  const { event } = d.trigger;
  const samples = eventRuns(event).slice(0, Number(body.limit ?? 20));
  if (!samples.length) return { sampled: 0, skipped_by_filter: 0, paths: [], message: `No ${event} events yet. Fire one from Simulators to preview this workflow.` };
  const taken = samples.filter((r) => wants(d, r.trigger!));
  const paths = new Map<string, S["PathGroup"]>();
  for (const r of taken) {
    const { steps, notes, guessed } = walk(d, r.trigger!, (r.detail.blackboard as Json) ?? {});
    const key = steps.join(" ");
    const g = paths.get(key) ?? { steps, count: 0, guessed: 0, examples: [], notes: [] };
    paths.set(key, { ...g, count: g.count + 1, guessed: g.guessed + Number(guessed), examples: [...g.examples, r.id].slice(0, 5), notes: [...new Set([...g.notes, ...notes])] });
  }
  const skipped = samples.length - taken.length;
  return {
    sampled: samples.length,
    skipped_by_filter: skipped,
    paths: [...paths.values()].sort((a, b) => b.count - a.count),
    message: taken.length ? null : `The trigger filter skips all ${skipped} recent events, so this workflow wouldn't have started.`,
  };
}

export const workflowRoutes: Route[] = [
  ["GET", "/api/workflows", null, () => db.workflows.all().sort((a, b) => a.name.localeCompare(b.name)).map(summary)],
  ["POST", "/api/workflows", "admin", create],
  ["GET", "/api/workflows/examples", null, () => EXAMPLES],
  ["POST", "/api/workflows/draft", "admin", compose],
  ["POST", "/api/workflows/check", null, check],
  ["POST", "/api/workflows/preview", null, preview],
  ["GET", "/api/workflows/:id", null, (r) => detail(find(r.id))],
  ["PATCH", "/api/workflows/:id", "admin", toggle],
  ["POST", "/api/workflows/:id/versions", "admin", addVersion],
  ["GET", "/api/workflows/:id/versions/:part", null, version],
  ["GET", "/api/workflows/:id/diff", null, changes],
  ["POST", "/api/workflows/:id/rollback", "admin", rollback],
];
