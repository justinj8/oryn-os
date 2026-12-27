/** Runs and the requests waiting for a person: reading them, starting them, stopping them and deciding. */
import type { S } from "@/api/client";
import { decide, request } from "./approvals";
import { closeChat } from "./channels";
import { shown } from "./context";
import { isLive, isOpen, waitingFor } from "./engine";
import { startFlow, stopFlow, wants, type Definition } from "./flow";
import type { Query, Req, Route } from "./router";
import { startScheduled } from "./scheduling";
import { DemoError, audit, db, me, omit, uuid, type Json, type Run } from "./world";

const words = (status: string) => status.replace(/_/g, " ");
const cursor = ({ detail: d }: Run) => `${d.started_at}~${d.id}`;
/** Real runs. Practice and rehearsals are only on the pages that started them. */
const real = () => db.runs.all().filter((r) => r.detail.kind !== "practice");
export const newest = () => real().sort((a, b) => cursor(b).localeCompare(cursor(a)));
export const matches = (title: unknown, q: unknown) => String(title ?? "").toLowerCase().includes(String(q ?? "").trim().toLowerCase());

const digits = (v: unknown) => String(v ?? "").replace(/\D/g, "");
/** Whether a run is titled like this, or was for a customer with this name, company, email or phone: whoever the event
 * or the chat names, or the contact with that address (backend/oryn/services/run_search.py). */
export function about(q: unknown): (r: Run) => boolean {
  const typed = String(q ?? "").trim();
  if (!typed) return () => true;
  const phone = /^[\d\s()+.-]+$/.test(typed) && digits(typed).length >= 4 ? digits(typed) : null;
  const says = (who: Json) => ["name", "company", "email", "phone"].some((k) => who[k] && matches(who[k], typed)) || (!!phone && digits(who.phone).includes(phone));
  const people = db.contacts.all().filter((c) => says(c));
  const emails = new Set(people.map((c) => c.email?.toLowerCase()));
  const phones = new Set(people.map((c) => digits(c.phone)));
  const theirs = (who: Json) => says(who) || (!!who.email && emails.has(String(who.email).toLowerCase())) || (!!who.phone && phones.has(digits(who.phone)));
  const chats = new Map(db.chats.all().map((c) => [c.run_id, c.contact]));
  return (r) => matches(r.detail.title, typed) || theirs(r.trigger ?? {}) || theirs(chats.get(r.id) ?? {});
}
export const requests = () => db.approvals.all().sort((a, b) => b.requested_at.localeCompare(a.requested_at));

function find(id: string): Run {
  const run = db.runs.get(id);
  if (!run) throw new DemoError(404, "run not found");
  return run;
}

/** A run that a schedule started needs that schedule to be run again. */
const rerunnable = ({ detail, schedule_id }: Run) => detail.rerunnable && (!schedule_id || !!db.schedules.get(schedule_id));
const summary = (r: Run): S["RunOut"] => ({ ...omit(r.detail, "blackboard", "approvals", "outcomes", "live_state"), rerunnable: rerunnable(r) });

function list(q: Query): S["RunPage"] {
  const before = q.before ? String(q.before) : null;
  if (before && Number.isNaN(Date.parse(before.split("~")[0]))) throw new DemoError(422, "that page can't be found; start again from the first page");
  const wanted = newest().filter((r) => (!q.status || r.detail.status === q.status) && (!before || cursor(r) < before)).filter(about(q.q));
  const page = wanted.slice(0, Math.min(Number(q.limit ?? 50), 200));
  return { items: page.map(summary), next_cursor: wanted.length > page.length ? cursor(page[page.length - 1]) : null };
}

const STATUSES = ["running", "waiting_approval", "completed", "failed", "escalated", "cancelled"];
function counts(q: Query) {
  const all = real().filter(about(q.q));
  return { all: all.length, ...Object.fromEntries(STATUSES.map((s) => [s, all.filter((r) => r.detail.status === s).length])) };
}

/** Those still waiting come longest first, so that a long list never leaves them out. */
function listed({ query: { status, limit } }: Req) {
  const some = requests().filter((a) => !status || a.status === status);
  return (status === "pending" ? some.reverse() : some).slice(0, Math.min(Number(limit ?? 100), 500)).map(shown);
}

/** Who an event is from. */
export const whoFrom = (p: Json) => String(p.name || p.company || p.email || p.subject || "");
export const titleFor = (name: string, p: Json) => (whoFrom(p) ? `${name} for ${whoFrom(p)}` : name);
/** Something happened: every workflow that is on and wants it starts a run about it. */
export function fire(type: string, payload: Json, by: string | null): S["IngestOut"] {
  const listening = db.workflows.all().filter((w) => w.enabled && w.trigger_event === type);
  const wanted = listening.filter((w) => wants(w.definition as Definition, payload));
  const run_ids = wanted.map((w) => startFlow(w.definition as Definition, titleFor(w.name, payload), payload, { run: { started_by: by }, workflow_id: w.id }).id);
  return { event_id: uuid(), created: true, run_ids, listening: listening.length };
}

const WAITING: Record<string, string> = { action: " for approval", gate: " for approval", question: " for an answer", budget: " for a budget decision", failure: " for a decision", agent: " for a paused agent", time: "" };
function cancel(id: string) {
  const run = find(id);
  if (!isOpen(run)) throw new DemoError(409, `run is already ${words(run.detail.status)}`);
  audit("run.cancel_requested", "run", id);
  if (run.detail.kind === "conversation") closeChat(run);
  else {
    const kind = waitingFor(id);
    stopFlow(id, kind ? `Run cancelled while waiting${WAITING[kind]}.` : "Run cancelled.");
  }
  return { status: "cancel_requested" };
}

function rerun(id: string): S["IngestOut"] {
  const run = find(id);
  if (isLive(run)) throw new DemoError(409, `run is still ${words(run.detail.status)}`);
  const w = db.workflows.get(run.detail.workflow_id);
  if (run.detail.kind !== "workflow" || !run.trigger || !w) throw new DemoError(422, "this run has no triggering event to replay");
  const d = w.definition as Definition;
  if (run.schedule_id && !db.schedules.get(run.schedule_id)) throw new DemoError(409, "the schedule that started this run has been deleted");
  if (!w.enabled || w.archived_at || (!run.schedule_id && !wants(d, run.trigger))) throw new DemoError(409, "the workflow is turned off or no longer matches this event");
  // A scheduled run goes back through its schedule, so if that asks a person before each run, it asks again.
  const again = run.schedule_id ? startScheduled(db.schedules.get(run.schedule_id)!, null, me().id) : startFlow(d, titleFor(w.name, run.trigger), run.trigger, { run: { started_by: me().id }, workflow_id: w.id }).id;
  audit("run.rerun", "run", id, null, { new_run_ids: [again] });
  return { event_id: uuid(), created: true, run_ids: [again], listening: 1 };
}

// ---- live traffic: when switched on, new work keeps arriving as it would from real customers --------

const SAMPLE: { type: string; payload: Json }[] = [
  { type: "lead.created", payload: { name: "Ari Patel", email: "ari.patel@example.com", phone: "+12025550161", source: "website", need: "heat pump installation", budget_usd: 9200, preferred_time: "morning" } },
  { type: "lead.created", payload: { name: "Noah Kim", email: "noah.kim@example.com", source: "referral", need: "thermostat replacement", budget_usd: 700 } },
  { type: "ticket.created", payload: { name: "Lena Ortiz", email: "lena.ortiz@example.com", subject: "Furnace noise", body: "My furnace is making a rattling noise. Is that a problem?" } },
  { type: "ticket.created", payload: { name: "Marco Silva", email: "marco.silva@example.com", subject: "Opening hours", body: "What are your hours on Saturday?" } },
  { type: "lead.created", payload: { name: "Ivy Chen", email: "ivy.chen@example.com", phone: "+12025550164", source: "website", need: "duct cleaning", budget_usd: 3400, preferred_time: "afternoon" } },
];
type Traffic = { id: string; enabled: boolean; rate_per_min: number };
const traffic = () => (db.settings.get("traffic") as Traffic | undefined) ?? { id: "traffic", enabled: false, rate_per_min: 4 };
let next: ReturnType<typeof setTimeout> | undefined;
/** Live traffic belongs to the tab that has it on screen, so two tabs don't send twice as much. */
export function flow(done: () => void) {
  clearTimeout(next);
  const { enabled, rate_per_min } = traffic();
  if (!enabled) return;
  next = setTimeout(() => {
    const s = SAMPLE[Math.floor(Math.random() * SAMPLE.length)];
    if (document.visibilityState === "visible") fire(s.type, s.payload, null);
    done();
    flow(done);
  }, 60_000 / rate_per_min);
}

export const runRoutes = (done: () => void): Route[] => [
  ["GET", "/api/runs", null, (r) => list(r.query)],
  ["GET", "/api/runs/counts", null, (r) => counts(r.query)],
  ["GET", "/api/runs/:id", null, (r) => ({ ...find(r.id).detail, rerunnable: rerunnable(find(r.id)), approvals: requests().filter((a) => a.run_id === r.id).reverse().map(shown) })],
  ["GET", "/api/runs/:id/spans", null, (r) => find(r.id).spans.slice().sort((a, b) => a.started_at.localeCompare(b.started_at))],
  ["POST", "/api/runs/:id/cancel", "operator", (r) => cancel(r.id)],
  ["POST", "/api/runs/:id/rerun", "operator", (r) => rerun(r.id)],
  ["GET", "/api/approvals", null, listed],
  ["GET", "/api/approvals/:id", null, (r) => shown(request(r.id))],
  ["POST", "/api/approvals/:id/decision", "operator", (r) => shown(decide(r.id, r.body))],
  ["POST", "/api/simulate/events", "operator", (r) => fire(String(r.body.type), (r.body.payload as Json) ?? {}, me().id)],
  ["GET", "/api/simulate/traffic", null, () => ({ enabled: traffic().enabled, rate_per_min: traffic().rate_per_min })],
  [
    "POST",
    "/api/simulate/traffic",
    "operator",
    (r) => {
      db.settings.put({ id: "traffic", enabled: !!r.body.enabled, rate_per_min: Number(r.body.rate_per_min ?? 4) });
      flow(done);
      return { enabled: traffic().enabled, rate_per_min: traffic().rate_per_min };
    },
  ],
];
