/**
 * Runs that keep going: the demo's small stand-in for the real system's durable workflows.
 *
 * A program (flow.ts, channels.ts) is a generator that yields what it wants done next. Each thing is done once and its
 * result is written to the job's log, so after a refresh the program is run again from the top, handed the results it
 * already has, and carries on where it stopped. Programs must therefore only read or change the world inside a step.
 */
import type { S } from "@/api/client";
import { STATE_KEY, db, emit, nowMs, now, openWorld, settle, skip, tell, uuid, type Job, type Json, type Run, type Span } from "./world";

export type Ask = Pick<S["ApprovalOut"], "step_id" | "kind" | "action_tool" | "action_args" | "options" | "description" | "risk_reasons" | "min_role"> & { asked_by?: string | null };
export type Decision = { approved: boolean; comment: string | null; response: Json | null; timed_out?: boolean };
export type Step = { ms?: number; do: () => unknown } | { ask: Ask } | { until: number } | { resumed: string };
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- each step hands back whatever it produced
export type Program<T = void> = Generator<Step, T, any>;
type Next = IteratorResult<Step, void>;

const programs: Record<string, (job: Job) => Program> = {};
export const program = (name: string, fn: (job: Job) => Program) => void (programs[name] = fn);

/** One step: `fn` happens once, `ms` from now. */
export function* act<T>(fn: () => T, ms = 0): Program<T> {
  return (yield { do: fn, ms }) as T;
}

/** What approvals.ts does when a program asks a person something, and when nobody answers in time. */
export const people = {
  request: (_job: Job, _ask: Ask): string => "",
  /** Null when it waits until someone answers. */
  dueAt: (_approvalId: string): number | null => null,
  /** Passes the request on to someone more senior, or gives up and returns the decision that stands. */
  overdue: (_job: Job, _approvalId: string): Decision | null => null,
  withdraw: (_approvalId: string, _why: string): void => {},
};

const live = new Map<string, { gen: Program; timer?: ReturnType<typeof setTimeout> }>();

/** This tab's own name, kept through a refresh. Another tab only takes over a job once its own tab has gone quiet. */
const TAB = (() => {
  try {
    const id = sessionStorage.getItem("oryn.tab") ?? crypto.randomUUID();
    sessionStorage.setItem("oryn.tab", id);
    return id;
  } catch {
    return crypto.randomUUID();
  }
})();
const PATIENCE_MS = 5000;
const LONGEST_TIMER = 2_147_483_647;

export function start(name: string, runId: string, input: Json): Job {
  const job = db.jobs.put({ id: uuid(), run_id: runId, program: name, input, log: [], approval_id: null, wake_at: null, waits_for: null, at: nowMs(), tab: TAB });
  drive(job);
  return job;
}

function drive(job: Job) {
  const gen = programs[job.program](job);
  live.set(job.id, { gen });
  guard(job, () => {
    let next = gen.next();
    for (const done of job.log) next = gen.next(structuredClone(done));
    follow(job, next);
  });
}

function follow(job: Job, next: Next) {
  if (next.done) {
    live.delete(job.id);
    db.jobs.remove(job.id);
    return;
  }
  const step = next.value;
  if ("ask" in step) {
    if (!job.approval_id) {
      job.approval_id = people.request(job, step.ask);
      db.jobs.put(job);
    }
    const id = job.approval_id;
    const due = people.dueAt(id);
    if (due === null) return;
    return arm(job, due, () => {
      const answer = people.overdue(job, id);
      if (answer) finish(job, answer);
      else follow(job, next);
    });
  }
  if ("until" in step) {
    if (!job.wake_at) {
      job.wake_at = new Date(step.until).toISOString();
      db.jobs.put(job);
    }
    return arm(job, step.until, () => finish(job, null));
  }
  if ("resumed" in step) {
    if (isBack(step.resumed)) return finish(job, null);
    job.waits_for = step.resumed;
    db.jobs.put(job);
    return;
  }
  const run = () => finish(job, step.do());
  if (!step.ms || skip(step.ms)) return run();
  arm(job, job.at + step.ms, run);
}

function finish(job: Job, result: unknown) {
  if (!live.has(job.id)) return; // the step itself ended the job (someone cancelled the run)
  job.log.push(structuredClone(result) ?? null);
  Object.assign(job, { approval_id: null, wake_at: null, waits_for: null, at: nowMs(), tab: TAB });
  db.jobs.put(job);
  follow(job, live.get(job.id)!.gen.next(result));
}

function arm(job: Job, due: number, fn: () => void) {
  const entry = live.get(job.id)!;
  clearTimeout(entry.timer);
  const wait = Math.max(0, due - Date.now()) + (job.tab === TAB ? 0 : PATIENCE_MS);
  entry.timer = setTimeout(
    () => {
      if (wait > LONGEST_TIMER) return arm(job, due, fn);
      guard(job, fn);
      settle();
    },
    Math.min(wait, LONGEST_TIMER),
  );
}

/** A mistake in the demo's own scripts must end the run visibly, not leave it running for ever. */
function guard(job: Job, fn: () => void) {
  try {
    fn();
  } catch (e) {
    console.error(e);
    const run = db.runs.get(job.run_id);
    stopJobs(job.run_id, "no longer needed");
    if (run) end(run, "failed", "The demo hit a problem and stopped this run.", e instanceof Error ? e.message : String(e));
  }
}

/** Hands a person's decision to the run waiting for it. */
export function decided(approvalId: string, d: Decision) {
  const job = db.jobs.all().find((j) => j.approval_id === approvalId);
  if (job) guard(job, () => finish(job, d));
}

/** Not paused, or not there any more. */
const isBack = (agentId: string) => !db.agents.get(agentId)?.paused_at;
/** Everything that waited for an agent who is back, or gone, carries on. */
export function wakeRuns() {
  for (const job of db.jobs.all()) if (job.waits_for && isBack(job.waits_for)) guard(job, () => finish(job, null));
}

/** Starts a program of a run over, in place of the one that was going. */
export function restart(name: string, runId: string, input: Json) {
  for (const job of jobsOf(runId)) if (job.program === name) forgetJob(job, "");
  start(name, runId, input);
}

/** Stops everything a run is doing: its timers, and the requests nobody needs to answer any more. */
export function stopJobs(runId: string, why: string) {
  for (const job of jobsOf(runId)) forgetJob(job, why);
}
const jobsOf = (runId: string) => db.jobs.all().filter((j) => j.run_id === runId);
function forgetJob(job: Job, why: string) {
  clearTimeout(live.get(job.id)?.timer);
  live.delete(job.id);
  if (job.approval_id) people.withdraw(job.approval_id, why);
  db.jobs.remove(job.id);
}

/** Stops a run by raising `why` where each of its programs stands, so that it can end the run in its own words. */
export function interrupt(runId: string, why: Error) {
  for (const job of jobsOf(runId)) {
    const { gen } = live.get(job.id)!;
    forgetJob(job, "run cancelled");
    let next = gen.throw(why);
    while (!next.done && "do" in next.value) next = gen.next(next.value.do());
  }
}

/** What a run is waiting for right now. */
export function waitingFor(runId: string): S["ApprovalOut"]["kind"] | "time" | "agent" | null {
  const job = jobsOf(runId).find((j) => j.approval_id || j.wake_at || j.waits_for);
  if (job?.waits_for) return "agent";
  return job ? (db.approvals.get(job.approval_id)?.kind ?? "time") : null;
}

// ---- the run row and its trace ----------------------------------------------------------------------

export const isLive = (r: Run) => r.detail.status === "running" || r.detail.status === "waiting_approval";
/** Not over yet: a chat that was handed to a person stays open for them. */
export const isOpen = (r: Run) => isLive(r) || (r.detail.status === "escalated" && !r.detail.ended_at);

export function openRun(d: Partial<S["RunDetail"]> & { title: string; kind: string }, extra: Partial<Run> = {}): Run {
  const id = uuid();
  const run: Run = {
    id,
    spans: [],
    trigger: null,
    started_by: null,
    schedule_id: null,
    ...extra,
    detail: {
      id,
      status: "running",
      workflow_id: null,
      started_at: now(),
      ended_at: null,
      duration_s: null,
      total_input_tokens: 0,
      total_output_tokens: 0,
      total_cost_usd: "0.000000",
      simulated_cost: true,
      outcome_summary: null,
      error: null,
      temporal_workflow_id: `demo:${id}`,
      route: [],
      rerunnable: d.kind === "workflow",
      blackboard: {},
      approvals: [],
      outcomes: [],
      live_state: null,
      ...d,
    },
  };
  db.runs.put(run);
  emit("run.started", id);
  return run;
}

export function setStatus(runId: string, status: S["RunStatus"]) {
  const run = db.runs.get(runId);
  if (!run) return;
  run.detail.status = status;
  db.runs.put(run);
  emit("run.updated", runId);
}

/** Closes a run. Whatever was still open in its trace is closed with it, and nobody is asked anything more for it. */
export function end(run: Run, status: S["RunStatus"], summary: string, error: string | null = null) {
  for (const a of db.approvals.all()) if (a.run_id === run.id) people.withdraw(a.id, "the run ended");
  const at = now();
  for (const s of run.spans) if (!s.ended_at) Object.assign(s, { ended_at: at, status: s.status === "running" ? "interrupted" : s.status });
  const d = run.detail;
  Object.assign(d, { status, error, outcome_summary: summary, ended_at: at, duration_s: (Date.parse(at) - Date.parse(d.started_at)) / 1000 });
  db.runs.put(run);
  emit("run.updated", run.id);
}

type SpanIn = Pick<Span, "kind" | "name"> & Partial<Span>;
/** Adds a line to the run's trace. One without an `ended_at` of null is over as soon as it's written. */
export function span(runId: string, s: SpanIn): string {
  const run = db.runs.get(runId)!;
  const at = now();
  const row: Span = { id: uuid(), parent_span_id: null, agent_id: null, status: "ok", input: null, output: null, input_tokens: 0, output_tokens: 0, cost_usd: "0.000000", simulated: false, attempt: 1, started_at: at, ended_at: at, ...s };
  run.spans.push(row);
  const d = run.detail;
  d.total_input_tokens += row.input_tokens;
  d.total_output_tokens += row.output_tokens;
  d.total_cost_usd = (Number(d.total_cost_usd) + Number(row.cost_usd)).toFixed(6);
  if (row.kind === "agent") {
    const who = row.name.split(" · ")[0];
    if (d.route[d.route.length - 1] !== who) d.route.push(who);
  }
  db.runs.put(run);
  emit("span.ended", runId);
  return row.id;
}
export function closeSpan(runId: string, id: string, output: Json, status = "ok") {
  const run = db.runs.get(runId)!;
  const s = run.spans.find((x) => x.id === id);
  if (s) Object.assign(s, { output, status, ended_at: now() });
  db.runs.put(run);
  emit("span.ended", runId);
}

// ---- opening the demo ---------------------------------------------------------------------------------

export function resumeAll() {
  for (const j of live.values()) clearTimeout(j.timer);
  live.clear();
  for (const job of db.jobs.all()) drive(job);
}
export function open() {
  openWorld();
  resumeAll();
}

// Another tab changed something: take its version, and tell the screens.
if (typeof window !== "undefined")
  window.addEventListener("storage", (e) => {
    if (e.key !== STATE_KEY) return;
    open();
    for (const t of ["run.updated", "approval.decided", "schedule.fired", "message.sent"]) emit(t);
    for (const j of db.runs.all()) if (isLive(j) || db.runs.isChanged(j.id)) emit("run.updated", j.id);
    tell(); // without saving: writing it back would only wake the other tab again
  });
