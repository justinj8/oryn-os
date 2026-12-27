/** Scheduled tasks (which really run while the demo is open) and the calendar. */
import type { S } from "@/api/client";
import { describe, filledIn, occurrences, plan, wall, windowOf, type Cadence } from "./cadence";
import { usage } from "./agents";
import { read, runsOn, same } from "./definitions";
import { isLive } from "./engine";
import { startFlow, type Definition, type FailurePolicy, type FlowStep } from "./flow";
import { isWaiting } from "./pausing";
import type { Req, Route } from "./router";
import { BUSINESS_TZ, said } from "./times";
import { DemoError, audit, db, emit, me, now, nowMs, omit, uuid, type Block, type Json, type Schedule, type Workflow } from "./world";

const DAY = 86_400_000;
const FAR = 5 * 366 * DAY;

// ---- the tasks ------------------------------------------------------------------------------------------

export function schedule(name: string, cadence: Cadence, extra: Partial<Schedule>): Schedule {
  return {
    id: uuid(),
    name,
    enabled: true,
    target: "agent_task",
    workflow_id: null,
    workflow_name: null,
    payload: {},
    agent_role: null,
    goal: null,
    model: null,
    on_failure: null,
    cadence: cadence as S["Cadence"],
    description: "",
    timezone: BUSINESS_TZ,
    starts_at: null,
    ends_at: null,
    max_runs: null,
    overlap: "skip",
    catch_up: true,
    jitter_seconds: 0,
    require_approval: false,
    approval_role: "operator",
    skip_occurrences: [],
    run_count: 0,
    last_fired_at: null,
    last_run_id: null,
    last_outcome: null,
    next_runs: [],
    created_at: now(),
    made_by: null,
    ...extra,
  };
}

const left = (s: Schedule) => (s.max_runs === null ? 400 : Math.max(0, s.max_runs - s.run_count));
const upcoming = (s: Schedule, after: number, until: number, limit = 400) => (s.enabled ? occurrences(s.cadence as Cadence, windowOf(s), after, until, Math.min(limit, left(s) + s.skip_occurrences.length)) : []);
/** Whether the workflow it runs is on; null for an agent's task, which has none. */
export function workflowState(s: Schedule): S["ScheduleOut"]["workflow_state"] {
  const w = s.target === "workflow" ? db.workflows.get(s.workflow_id) : undefined;
  return !w ? null : w.archived_at ? "archived" : w.enabled ? "on" : "off";
}
const isOff = (s: Schedule) => ["off", "archived"].includes(workflowState(s) ?? "");
/** The tasks a person sees: one is put away with its workflow, and back when that comes back. */
export const tasks = () => db.schedules.all().filter((s) => workflowState(s) !== "archived").sort((a, b) => a.name.localeCompare(b.name));

const out = (s: Schedule): S["ScheduleOut"] => ({
  ...omit(s, "made_by"),
  workflow_state: workflowState(s),
  workflow_name: db.workflows.get(s.workflow_id)?.name ?? null,
  description: describe(s.cadence as Cadence),
  next_runs: isOff(s) ? [] : upcoming(s, nowMs(), nowMs() + FAR, 3 + s.skip_occurrences.length).filter((t) => !s.skip_occurrences.includes(t)).slice(0, 3),
});
function find(id: string): Schedule {
  const s = db.schedules.get(id);
  if (!s) throw new DemoError(404, "scheduled task not found");
  return s;
}

type Window = Partial<Pick<Schedule, "timezone" | "starts_at" | "ends_at">>;
const planned = (c: Cadence, w: Window) => plan(c, { timezone: w.timezone || BUSINESS_TZ, anchor: nowMs(), starts_at: w.starts_at, ends_at: w.ends_at }, nowMs());
const refuse = (errors: string[]) => {
  if (errors.length) throw new DemoError(422, errors.join("; "));
};

function preview({ body }: Req): S["PreviewOut"] {
  const c = body.cadence as Cadence;
  const { next, errors } = planned(c, body as Window);
  return { description: describe(c), next_runs: next.slice(0, Number(body.count ?? 5)), errors };
}

function create({ body }: Req) {
  refuse(planned(body.cadence as Cadence, body as Window).errors);
  if (body.target === "workflow" && !db.workflows.get(String(body.workflow_id))) refuse(["that workflow doesn't exist"]);
  if (body.target === "agent_task" && !db.agents.all().some((a) => a.key === body.agent_role)) refuse([`there's no agent called '${body.agent_role}'`]);
  const s = db.schedules.put(schedule(String(body.name), body.cadence as Cadence, { ...(body as Partial<Schedule>), timezone: String(body.timezone || BUSINESS_TZ), made_by: me().id }));
  audit("schedule.created", "schedule", s.id, null, { name: s.name });
  tick();
  return out(s);
}

function update({ id, body }: Req) {
  const before = find(id);
  const s = { ...before, ...(body as Partial<Schedule>) };
  if (s.enabled) refuse(planned(s.cadence as Cadence, s).errors);
  const moved = s.timezone !== before.timezone || !same(filledIn(s.cadence as Cadence), filledIn(before.cadence as Cadence));
  if (moved) s.skip_occurrences = []; // skipped times belong to the old cadence
  audit("schedule.updated", "schedule", id, Object.fromEntries(Object.keys(body).map((k) => [k, String((before as Json)[k])])), Object.fromEntries(Object.entries(body).map(([k, v]) => [k, String(v)])));
  db.schedules.put(s);
  tick();
  return out(s);
}

const setEnabled = (enabled: boolean) => ({ id }: Req) => {
  const s = find(id);
  if (s.enabled === enabled) return out(s);
  if (enabled && !upcoming({ ...s, enabled }, nowMs(), nowMs() + FAR, 1).length) refuse(["this schedule has no runs left; change when it runs before resuming it"]);
  db.schedules.put({ ...s, enabled });
  audit(enabled ? "schedule.resumed" : "schedule.paused", "schedule", id);
  tick();
  return out(find(id));
};

function remove({ id }: Req) {
  const s = find(id);
  db.schedules.remove(id);
  audit("schedule.deleted", "schedule", id, { name: s.name });
  tick();
}

function skip({ id, body }: Req) {
  const s = find(id);
  const t = new Date(String(body.occurrence)).toISOString();
  if (!upcoming(s, nowMs(), Date.parse(t) + 1000).includes(t)) refuse(["that isn't an upcoming run of this task"]);
  const others = s.skip_occurrences.filter((x) => x !== t && x >= now());
  audit(body.skip === false ? "schedule.unskipped" : "schedule.skipped", "schedule", id, null, { occurrence: t });
  const kept = db.schedules.put({ ...s, skip_occurrences: body.skip === false ? others : [...others, t] });
  tick();
  return out(kept);
}

/**
 * A workflow that says "Every Monday …" gets a task that runs it, and that task follows what the workflow says from then
 * on. A task a person made, or whose days and times a person changed, is theirs.
 */
export function followWorkflow(w: Workflow, previous: Workflow | null) {
  const says = (x: Workflow | null) => (x ? runsOn(read(x.definition).definition) : null);
  const [before, now] = [says(previous), says(w)];
  const tasks = db.schedules.all().filter((s) => s.workflow_id === w.id);
  for (const s of tasks.filter((x) => !x.made_by)) {
    if (s.name === previous?.name) s.name = w.name;
    const theirs = before && !same(filledIn(s.cadence as Cadence), before);
    if (!same(before, now) && !theirs) {
      if (now) Object.assign(s, { cadence: now, skip_occurrences: [], enabled: s.enabled || !before });
      else s.enabled = false; // it starts on an event now
    }
    db.schedules.put(s);
  }
  if (now && !tasks.length) db.schedules.put(schedule(w.name, now, { target: "workflow", workflow_id: w.id }));
  tick();
}

// ---- running them ---------------------------------------------------------------------------------------------

/** Starts one run of a task: now, because someone asked, or for the time it was due. */
export function startScheduled(s: Schedule, due: string | null, by: string | null, more: { down?: string } = {}): string {
  const wf = s.target === "workflow" ? db.workflows.get(s.workflow_id) : undefined;
  if (s.target === "workflow" && !wf) throw new DemoError(409, "couldn't start it: its workflow no longer exists");
  const task: FlowStep = { id: "task", type: "agent", role: s.agent_role!, goal: s.goal || s.name, model: s.model, on_failure: s.on_failure as FailurePolicy | null };
  const definition = structuredClone((wf?.definition as Definition | undefined) ?? { name: s.name, trigger: { event: "schedule.task" }, steps: [task] });
  const at = due ?? now();
  if (s.require_approval) definition.steps.unshift({ id: "scheduled_run_ok", type: "approval", description: `Go ahead with the scheduled '${s.name}' (${said(at, s.timezone)})?`, min_role: s.approval_role });
  const run = startFlow(definition, `${s.name} · ${due ? said(due, s.timezone) : "run now"}`, { ...s.payload, scheduled_for: at, schedule: s.name }, { kind: wf ? "workflow" : "task", workflow_id: wf?.id ?? null, run: { started_by: by, schedule_id: s.id }, ...more });
  db.schedules.put({ ...s, last_run_id: run.id, ...(due && { run_count: s.run_count + 1, last_fired_at: due, last_outcome: "started" }) });
  emit("schedule.fired", run.id);
  return run.id;
}

function runNow({ id }: Req): S["RunNowOut"] {
  const s = find(id);
  if (isOff(s)) throw new DemoError(409, `couldn't start it: its workflow is ${workflowState(s) === "off" ? "off; turn the workflow on first" : "archived; bring the workflow back first"}`);
  const run_id = startScheduled(s, null, me().id);
  audit("schedule.run_now", "schedule", id);
  return { run_id, outcome: "started" };
}

let timer: ReturnType<typeof setTimeout> | undefined;
let done = () => {};
/** Waits for the next task that is due, and runs it. A background tab waits a little, so that only one tab does. */
export function tick(after?: () => void) {
  if (after) done = after;
  clearTimeout(timer);
  const from = nowMs();
  const next = db.schedules
    .all()
    .flatMap((s) => upcoming(s, from, from + DAY, 1 + s.skip_occurrences.length).map((t) => ({ id: s.id, t })))
    .sort((a, b) => a.t.localeCompare(b.t))[0];
  if (!next) return void (timer = setTimeout(tick, DAY / 2));
  const wait = Date.parse(next.t) - from + (document.visibilityState === "visible" ? 0 : 3000);
  timer = setTimeout(() => {
    for (const s of db.schedules.all()) if (upcoming(s, from, nowMs(), 50).includes(next.t)) fire(s, next.t);
    done();
    tick();
  }, wait);
}

function fire(s: Schedule, due: string) {
  if (s.last_fired_at && s.last_fired_at >= due) return; // another tab got there first
  if (s.skip_occurrences.includes(due)) return;
  if (isOff(s)) return void db.schedules.put({ ...s, last_outcome: "workflow_off" }); // the timer keeps going, so turning it on picks up at the next time
  const last = db.runs.get(s.last_run_id);
  if (s.overlap === "skip" && last && isLive(last)) return void db.schedules.put({ ...s, last_outcome: "skipped_overlap" });
  // One run waiting for a paused agent is enough, whatever the overlap.
  if (db.runs.all().some((r) => r.schedule_id === s.id && isWaiting(r))) return void db.schedules.put({ ...s, last_outcome: "agent_paused" });
  startScheduled(s, due, null);
}

// ---- the calendar -------------------------------------------------------------------------------------------------

function block({ body }: Req): S["BlockOut"] {
  const b: Block = { id: uuid(), title: String(body.title || "Blocked"), starts_at: new Date(String(body.starts_at)).toISOString(), ends_at: new Date(String(body.ends_at)).toISOString() };
  if (b.ends_at <= b.starts_at) refuse(["a block must end after it starts"]);
  if (Date.parse(b.ends_at) - Date.parse(b.starts_at) > 14 * DAY) refuse(["a block can be at most 14 days long"]);
  db.blocks.put(b);
  audit("calendar.blocked", "calendar_event", b.id, null, { title: b.title });
  return { ...b, overlaps: db.calendar.all().filter((x) => x.status === "confirmed" && x.starts_at < b.ends_at && x.ends_at > b.starts_at).length };
}

function unblock({ id }: Req) {
  const b = db.blocks.get(id);
  if (!b) throw new DemoError(404, "block not found (bookings can't be removed here)");
  db.blocks.remove(id);
  audit("calendar.unblocked", "calendar_event", id, { title: b.title });
}

/** The paused agents that a task, or the workflow it runs, calls. */
const pausedFor = (s: Schedule) => db.agents.all().filter((a) => a.paused_at && a.enabled && usage(a).some((u) => u.id === (s.workflow_id ?? s.id))).map((a) => a.name).sort();

const LAYERS = ["scheduled", "runs", "bookings", "timers", "deadlines"];

function calendar({ query }: Req): S["CalendarOut"] {
  const [start, end] = [new Date(String(query.start)).toISOString(), new Date(String(query.end)).toISOString()];
  const timezone = String(query.tz || BUSINESS_TZ);
  const layers = query.layers ? String(query.layers).split(",") : LAYERS;
  const items: S["CalendarItem"][] = [];
  const put = (i: Pick<S["CalendarItem"], "id" | "kind" | "title" | "starts_at" | "status"> & Partial<S["CalendarItem"]>) =>
    items.push({ subtitle: "", ends_at: null, href: null, schedule_id: null, run_id: null, approval_id: null, skipped: false, ...i });
  const within = (iso: string | null | undefined): iso is string => !!iso && iso >= start && iso < end;
  const runs = db.runs.all().filter((r) => within(r.detail.started_at) && r.detail.kind !== "practice");

  if (layers.includes("scheduled"))
    for (const s of db.schedules.all().filter((x) => !isOff(x))) {
      const names = pausedFor(s);
      const subtitle = describe(s.cadence as Cadence) + (names.length ? ` · ${names.join(" and ")} ${names.length === 1 ? "is" : "are"} paused` : "");
      for (const t of upcoming(s, Math.max(Date.parse(start) - 1, nowMs()), Date.parse(end) - 1, 200)) {
        const skipped = s.skip_occurrences.includes(t);
        put({ id: `scheduled:${s.id}:${t}`, kind: "scheduled", title: s.name, subtitle, starts_at: t, status: skipped ? "skipped" : "upcoming", href: `/schedules/${s.id}`, schedule_id: s.id, skipped });
      }
    }
  if (layers.includes("runs"))
    for (const { id, detail: d, schedule_id } of runs) if (schedule_id) put({ id: `run:${id}`, kind: "run", title: d.title, starts_at: d.started_at, ends_at: d.ended_at, status: d.status, href: `/runs/${id}`, schedule_id, run_id: id });
  if (layers.includes("bookings")) {
    for (const b of db.calendar.all()) if (b.status === "confirmed" && b.starts_at < end && b.ends_at > start) put({ id: `booking:${b.id}`, kind: "booking", title: b.title, subtitle: "Booked by an agent", starts_at: b.starts_at, ends_at: b.ends_at, status: b.status });
    for (const b of db.blocks.all()) if (b.starts_at < end && b.ends_at > start) put({ id: `block:${b.id}`, kind: "block", title: b.title, subtitle: "Agents won't book here", starts_at: b.starts_at, ends_at: b.ends_at, status: "confirmed" });
  }
  if (layers.includes("timers"))
    for (const j of db.jobs.all()) {
      const run = db.runs.get(j.run_id);
      if (run && within(j.wake_at) && run.detail.kind !== "conversation") put({ id: `timer:${run.id}`, kind: "timer", title: `${run.detail.title} resumes`, subtitle: "Waiting in a wait step", starts_at: j.wake_at, status: run.detail.status, href: `/runs/${run.id}`, run_id: run.id });
    }
  if (layers.includes("deadlines"))
    for (const a of db.approvals.all())
      if (a.status === "pending" && within(a.expires_at)) {
        const final = a.escalation_level >= 2 || a.min_role === "owner";
        put({ id: `deadline:${a.id}`, kind: "deadline", title: a.description, subtitle: final ? "Resolves to its safe default if nobody decides" : "Escalates to a more senior person if nobody decides", starts_at: a.expires_at, status: a.kind, href: `/approvals/${a.id}`, run_id: a.run_id, approval_id: a.id });
      }
  items.sort((a, b) => a.starts_at.localeCompare(b.starts_at) || a.title.localeCompare(b.title));

  const days = new Map<string, S["DaySummary"]>();
  for (const { detail: d } of runs) {
    const date = new Date(wall(Date.parse(d.started_at), timezone)).toISOString().slice(0, 10);
    const day = days.get(date) ?? { date, runs: 0, failed: 0 };
    days.set(date, { date, runs: day.runs + 1, failed: day.failed + Number(d.status === "failed" || d.status === "escalated") });
  }
  return { start, end, timezone, items, days: [...days.values()].sort((a, b) => a.date.localeCompare(b.date)) };
}

export const scheduleRoutes: Route[] = [
  ["GET", "/api/schedules", null, () => tasks().map(out)],
  ["GET", "/api/schedules/defaults", null, () => ({ timezone: BUSINESS_TZ })],
  ["POST", "/api/schedules/preview", null, preview],
  ["POST", "/api/schedules", "admin", create],
  ["GET", "/api/schedules/:id", null, (r) => out(find(r.id))],
  ["PATCH", "/api/schedules/:id", "admin", update],
  ["DELETE", "/api/schedules/:id", "admin", remove],
  ["POST", "/api/schedules/:id/skip", "operator", skip],
  ["POST", "/api/schedules/:id/run-now", "operator", runNow],
  ["POST", "/api/schedules/:id/pause", "operator", setEnabled(false)],
  ["POST", "/api/schedules/:id/resume", "operator", setEnabled(true)],
  ["GET", "/api/calendar", null, calendar],
  ["POST", "/api/calendar/blocks", "operator", block],
  ["DELETE", "/api/calendar/blocks/:id", "operator", unblock],
];
