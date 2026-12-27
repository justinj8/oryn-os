/** Workflows: reading, drafting, checking, previewing, and keeping every version of them. */
import type { S } from "@/api/client";
import { evaluate, parse, valueAt } from "./conditions";
import { agentSteps, diff, failureOf, isScheduled, nextOf, reachable, read, runsOn, same, targets, walk } from "./definitions";
import { ROLE_WORDS, dollars, explain } from "./explain";
import { wants, type Definition, type FlowStep } from "./flow";
import { EXAMPLES, draft } from "./grammar";
import { CUSTOMER, TEAM, readyMessages, recipientRole } from "./messages";
import type { Req, Route } from "./router";
import { followWorkflow } from "./scheduling";
import { BUSINESS_TZ } from "./times";
import { DemoError, audit, db, me, now, omit, rank, uuid, type Json, type Workflow } from "./world";

const runsOf = (id: string) => db.runs.all().filter((r) => r.detail.workflow_id === id).length;
const summary = (w: Workflow): S["WorkflowOut"] => ({ id: w.id, name: w.name, trigger_event: w.trigger_event, enabled: w.enabled, current_version: w.current_version, updated_at: w.updated_at, archived_at: w.archived_at ?? null, runs_total: runsOf(w.id) });
const detail = (w: Workflow): S["WorkflowDetail"] => ({ ...omit(w, "definitions"), runs_total: runsOf(w.id) });

export function find(id: string): Workflow {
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

export function valid(body: Json): Definition {
  const { definition, errors } = read(body.definition);
  if (errors.length) throw new DemoError(422, errors.join("; "));
  return definition;
}

const inUse = (w: Workflow) => {
  if (w.archived_at) throw new DemoError(409, "This workflow is archived. Bring it back first.");
};

/** Adds a version and makes it current. Earlier ones are never rewritten, even by going back to one. */
function save(w: Workflow, d: Definition, source_text: string | null): Workflow {
  inUse(w);
  if (w.current_version && same(read(w.definition).definition, d)) throw new DemoError(409, "no changes: this is already the current version");
  const version = Math.max(0, ...w.versions.map((v) => v.version)) + 1;
  const definition = d as unknown as Json;
  const saved = db.workflows.put({ ...w, name: d.name, trigger_event: d.trigger.event, current_version: version, updated_at: now(), definition, source_text, versions: [{ id: uuid(), version, created_at: now(), source_text }, ...w.versions], definitions: { ...w.definitions, [version]: definition } });
  followWorkflow(saved, w.current_version ? w : null);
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
/** Turns a workflow on or off, or puts it away. Bringing it back leaves it off, so nothing starts until someone says so. */
function update({ id, body }: Req) {
  let w = find(id);
  if (typeof body.archived === "boolean" && body.archived !== !!w.archived_at) {
    w = db.workflows.put({ ...w, archived_at: body.archived ? now() : null, enabled: false, updated_at: now() });
    audit(body.archived ? "workflow.archived" : "workflow.restored", "workflow", id, null, { name: w.name });
  }
  if (typeof body.enabled === "boolean" && body.enabled !== w.enabled) {
    if (body.enabled) {
      inUse(w);
      // "Didn't run: its workflow is off" stops being true now, not at the next run.
      for (const s of db.schedules.all()) if (s.workflow_id === id && s.last_outcome === "workflow_off") db.schedules.put({ ...s, last_outcome: null });
    }
    audit("workflow.toggled", "workflow", id, { enabled: w.enabled }, { enabled: body.enabled });
    w = db.workflows.put({ ...w, enabled: body.enabled, updated_at: now() });
  }
  return detail(w);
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

type Say = (message: string, step_id?: string | null, level?: S["Finding"]["level"]) => void;
const LOOK_BACK = 50; // recent events and finished runs read
const ENOUGH = 3; // fewer than this says nothing about what usually arrives

function findings(d: Definition, workflowId: unknown): S["Finding"][] {
  const out: S["Finding"][] = [];
  const say: Say = (message, step_id = null, level = "warning") => void out.push({ level, message, step_id });
  fromTheDefinition(d, say);
  fromTheWorkspace(d, say);
  if (Object.keys(d.trigger.filter ?? {}).length || d.steps.some((s) => s.type === "condition")) fromRecentWork(d, say);
  if (!isScheduled(d)) for (const w of db.workflows.all()) if (w.trigger_event === d.trigger.event && w.enabled && w.id !== workflowId) say(`'${w.name}' also starts on ${d.trigger.event}; both will run for every event.`, null, "info");
  const limit = d.policies?.limits?.max_cost_usd;
  const recent = eventRuns(d.trigger.event).filter((r) => r.detail.status === "completed").slice(0, LOOK_BACK);
  const average = recent.reduce((sum, r) => sum + Number(r.detail.total_cost_usd), 0) / (recent.length || 1);
  if (limit && average > limit) say(`Recent ${d.trigger.event} runs cost $${average.toFixed(4)} on average, so a ${dollars(limit)} limit will pause most runs to ask for more.`);
  return out;
}

function fromTheDefinition(d: Definition, say: Say) {
  const used = reachable(d);
  for (const s of d.steps) if (!used.has(s.id)) say(`Nothing leads to step '${s.id}', so it never runs.`, s.id);
  const { admin_refund_usd_over: admin = 500, refund_usd_over: manager = 200 } = d.policies?.approval ?? {};
  if (admin < manager) say(`The admin refund threshold (${dollars(admin)}) is below the manager one (${dollars(manager)}), so every refund over ${dollars(admin)} needs an admin.`);
  if (isScheduled(d) && !runsOn(d)) say("It doesn't say which days and times it runs, so it won't start by itself.");
  const early = beforeAnyAgent(d);
  for (const s of d.steps) if (s.type === "condition" && s.if!.includes("blackboard.") && early.has(s.id)) say("No agent has done anything by this point, so this check has nothing to go on. Move it after one.", s.id);
  for (const s of d.steps) {
    const seen: Record<string, string> = {};
    for (const b of s.branches ?? []) {
      if (seen[b.role!]) say(`Branches '${seen[b.role!]}' and '${b.id}' both use the ${b.role} agent. They share the run's facts, so one may overwrite the other's.`, s.id);
      seen[b.role!] ??= b.id;
    }
    const problem = s.type === "notify" && recipientProblem(d, s);
    if (problem) say(problem, s.id);
    if (s.type === "approval" && nextOf(d, s.id) === "end") say("Nothing happens after the yes: this approval is the last step on its path. Add what should happen next.", s.id);
    if (s.type === "approval" && s.min_role === "viewer") say("Viewers can't decide approvals, so this one needs a manager (operator) or above.", s.id);
  }
}

/** Why this message won't reach anyone, or would read wrong to whoever gets it. */
function recipientProblem(d: Definition, s: FlowStep): string | null {
  const ready = !s.message && s.template === TEAM;
  const toCustomer = !s.to || s.to === CUSTOMER;
  if (recipientRole(s.to)) {
    if (s.channel === "sms") return "People in the workspace have no phone number on file, so this text can't be sent. Email them instead.";
    return s.message || ready ? null : "This ready-made message is written to a customer, but it goes to your team. Write your own instead.";
  }
  if (isScheduled(d) && toCustomer) return `A scheduled run has no customer, so this ${s.channel === "email" ? "email" : "text"} has no one to go to. Say who it goes to.`;
  return ready && toCustomer ? "This sends the customer your team's summary, with what the agents did. Pick another message." : null;
}

/** Steps that are only ever reached before any agent has worked. */
function beforeAnyAgent(d: Definition): Set<string> {
  const works = (s: FlowStep) => s.type === "agent" || s.type === "parallel";
  const early = reachable(d, [d.steps[0].id], works);
  const late = reachable(d, d.steps.filter(works).flatMap((s) => targets(d, s)));
  return new Set([...early].filter((id) => !late.has(id)));
}

function fromTheWorkspace(d: Definition, say: Say) {
  const people = db.members.all().filter((m) => !m.left);
  for (const s of agentSteps(d)) {
    const agent = db.agents.all().find((a) => a.key === s.role);
    if (!agent) say(`There's no agent called '${s.role}', so step '${s.id}' will fail.`, s.id);
    else if (!agent.enabled) say(`There's no enabled ${s.role} agent (it's turned off), so step '${s.id}' will fail.`, s.id);
  }
  const { discount_role, refund_role } = agentSteps(d).length ? (d.policies?.approval ?? {}) : {};
  const needed: { role: S["Role"]; what: string; id?: string }[] = [
    ...d.steps.filter((s) => s.type === "approval").map((s) => ({ role: s.min_role!, what: `'${s.description}'`, id: s.id })),
    ...agentSteps(d).flatMap((s) => (failureOf(d, s).then === "ask" ? [{ role: failureOf(d, s).ask_role ?? "operator", what: `what to do when '${s.id}' fails`, id: s.id }] : [])),
    ...(discount_role ? [{ role: discount_role, what: "a discount that needs approval" }] : []),
    ...(refund_role ? [{ role: refund_role, what: "a refund that needs approval" }] : []),
  ];
  for (const { role, what, id } of needed) {
    const least = rank(role) < rank("operator") ? "operator" : role;
    if (!people.some((m) => rank(m.role) >= rank(least))) say(`No one in this workspace is ${ROLE_WORDS[least]} or above, so ${what} can only time out.`, id);
  }
  for (const s of d.steps) {
    const role = s.type === "notify" && s.channel === "email" ? recipientRole(s.to) : null;
    if (role && !people.some((m) => m.role === role)) say(`No one in this workspace is ${ROLE_WORDS[role]}, so this email has no one to go to.`, s.id);
  }
}

/** What recent events and finished runs say about the filter and the conditions. */
function fromRecentWork(d: Definition, say: Say) {
  const { event, filter = {} } = d.trigger;
  const events = eventRuns(event).slice(0, LOOK_BACK).map((r) => r.trigger!);
  const finished = db.runs.all().filter((r) => r.detail.status === "completed" && r.detail.kind === "workflow");
  const facts = finished.sort((a, b) => b.detail.started_at.localeCompare(a.detail.started_at)).slice(0, LOOK_BACK).map((r) => (r.detail.blackboard as Json) ?? {});
  const n = events.length;
  if (n >= ENOUGH && Object.keys(filter).length && !events.some((e) => wants(d, e))) say(`None of the last ${n} ${event} events pass its filter, so it may never start.`);
  for (const s of d.steps.filter((x) => x.type === "condition")) {
    const paths = parse(s.if!).flat().map((c) => c.path);
    const never = (where: string, rows: Json[]) => [...new Set(paths.filter((p) => p.startsWith(`${where}.`) && rows.every((r) => valueAt({ [where]: r }, p) === null)).map((p) => p.slice(where.length + 1)))].sort().map((x) => `'${x}'`);
    const [missing, unrecorded] = [never("trigger", events), never("blackboard", facts)];
    if (n >= ENOUGH && missing.length) say(`None of the last ${n} ${event} events had ${missing.join(" or ")}, so this check can't tell them apart.`, s.id);
    else if (n >= ENOUGH && paths.every((p) => p.startsWith("trigger.")) && !events.some((e) => evaluate(s.if!, { trigger: e }))) say(`This wasn't true for any of the last ${n} ${event} events.`, s.id, "info");
    if (facts.length >= ENOUGH && unrecorded.length) say(`No agent recorded ${unrecorded.join(" or ")} in the last ${facts.length} finished runs. Ask for it in the agent's goal.`, s.id, "info");
  }
}

/** Runs an event of this kind started, newest first. */
export function eventRuns(event: string) {
  const starts = new Set(db.workflows.all().filter((w) => w.trigger_event === event).map((w) => w.id));
  return db.runs.all().filter((r) => r.trigger && r.detail.workflow_id && starts.has(r.detail.workflow_id)).sort((a, b) => b.detail.started_at.localeCompare(a.detail.started_at));
}

export const agentNames = () => Object.fromEntries(db.agents.all().map((a) => [a.key, a.name]));
const readBack = (d: Definition, workflowId: unknown) => ({ findings: findings(d, workflowId), explanation: explain(d, agentNames(), BUSINESS_TZ) });

function check({ body }: Req): S["CheckResult"] {
  const { definition, errors } = read(body.definition);
  return errors.length ? { errors, findings: [], explanation: [] } : { errors, ...readBack(definition, body.workflow_id) };
}

function compose({ body }: Req): S["DraftOut"] {
  const text = String(body.text ?? "");
  if (text.length > 4000) throw new DemoError(422, "That's too long to read in one go. Keep it under 4,000 characters.");
  const d = draft(text, db.agents.all(), me().email);
  return d.definition && !d.errors.length ? { ...d, ...readBack(d.definition as unknown as Definition, body.workflow_id) } : d;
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
  ["GET", "/api/workflows", null, ({ query }) => db.workflows.all().filter((w) => !!w.archived_at === (String(query.archived) === "true")).sort((a, b) => a.name.localeCompare(b.name)).map(summary)],
  ["POST", "/api/workflows", "admin", create],
  ["GET", "/api/workflows/examples", null, () => EXAMPLES],
  ["GET", "/api/workflows/messages", null, readyMessages],
  ["POST", "/api/workflows/draft", "admin", compose],
  ["POST", "/api/workflows/check", null, check],
  ["POST", "/api/workflows/preview", null, preview],
  ["GET", "/api/workflows/:id", null, (r) => detail(find(r.id))],
  ["PATCH", "/api/workflows/:id", "admin", update],
  ["POST", "/api/workflows/:id/versions", "admin", addVersion],
  ["GET", "/api/workflows/:id/versions/:part", null, version],
  ["GET", "/api/workflows/:id/diff", null, changes],
  ["POST", "/api/workflows/:id/rollback", "admin", rollback],
];
