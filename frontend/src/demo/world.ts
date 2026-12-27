/**
 * What the hosted demo knows: the recording moved to today, plus everything this visitor has changed.
 *
 * Only the changes are saved (localStorage, one versioned key), so a refresh or signing in as someone else keeps them,
 * and the recording itself stays fresh. The copy embedded on the website keeps its changes in memory (auth/storage.ts).
 */
import type { S } from "@/api/client";
import { load, save } from "@/auth/storage";
import { shift, weeksBetween } from "./shift";
import raw from "./snapshot.json";

export type Json = Record<string, unknown>;
export type Role = S["Role"];
export type Span = S["SpanOut"];
/** A request as it's kept. What a person needs to see to decide it is gathered each time it's read (context.ts).
 * `asked_by`: the agent that couldn't go on with a customer. */
export type Approval = Omit<S["ApprovalOut"], keyof Context> & { asked_by?: string | null };
export type Context = Pick<S["ApprovalOut"], "can_decide" | "blocked_reason" | "customer" | "customer_message" | "about" | "agent_id" | "agent_name" | "agent_note" | "decided_by_name" | "escalates_to">;
export type Agent = S["AgentOut"];
/** `made_by`: who made it, or null when the workflow builder did (then it follows the workflow's timetable). */
export type Schedule = S["ScheduleOut"] & { made_by: string | null };
export type Workflow = Omit<S["WorkflowDetail"], "runs_total" | "definition"> & { definition: Json; definitions: Record<string, Json> };
/** A run and its trace, with what the API keeps to itself: the event that started it, who sent it and its schedule. */
export type Run = { id: string; detail: S["RunDetail"]; spans: Span[]; trigger: Json | null; started_by: string | null; schedule_id: string | null };
export type Contact = { id: string; created_at: string; name: string; email: string | null; phone: string | null; company: string | null; status: string; source: string | null; attributes: Json };
export type Deal = { id: string; created_at: string; contact_id: string | null; title: string; amount_usd: string; stage: string; discount_pct: string };
export type Invoice = { id: string; created_at: string; contact_id: string; number: string; amount_usd: string; status: string; due_date: string; refunded_usd: string };
export type Booking = { id: string; created_at: string; title: string; contact_id: string | null; starts_at: string; ends_at: string; status: string };
/** `person`: who wrote it, when it wasn't the agent, and the page's own id for it. */
export type Message = { id: string; created_at: string; channel: string; direction: string; to_addr: string | null; from_addr: string | null; subject: string | null; body: string; conversation_id: string | null; sent_at: string; person?: { name: string; reply_id: string } };
export type Ticket = { id: string; created_at: string; contact_id: string | null; subject: string; body: string; status: string; resolution: string | null };
export type Doc = { id: string; created_at: string; title: string; body: string };
export type Block = { id: string; title: string; starts_at: string; ends_at: string };
/** Someone with an account. Those who were removed stay, so the log can still say who they were. */
export type Member = S["MemberOut"] & { id: string; left?: boolean; password?: string };
export type Invite = { id: string; token: string; email: string; role: Role; created_by: string; created_at: string; expires_at: string; accepted_at: string | null; revoked_at: string | null };
export type Lesson = { id: string; agent_key: string; content: string; created_by: string; created_at: string; source_run_id: string | null };
/** What was done, before audit.ts puts it into words. */
export type Entry = { id: string; actor_user_id: string | null; action: string; target_type: string; target_id: string | null; before: Json | null; after: Json | null; created_at: string };

type Snapshot = { capturedAt: string; tenant: S["MembershipOut"]; get: Record<string, unknown>; runs: Record<string, { detail: S["RunDetail"]; spans: Span[]; trigger?: Json }> };

export class DemoError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
  }
}

// ---- tables ---------------------------------------------------------------------------------------

type Saved = { rows: { id: string }[]; gone: string[] };

/** Rows by id. Remembers which ones differ from the recording, because only those are saved. */
class Table<T extends { id: string }> {
  private rows = new Map<string, T>();
  private changed = new Set<string>();
  private gone = new Set<string>();

  reset(rows: T[]) {
    this.rows = new Map(rows.map((r) => [r.id, r]));
    this.changed.clear();
    this.gone.clear();
  }
  all = () => [...this.rows.values()];
  get = (id: string | null | undefined) => (id ? this.rows.get(id) : undefined);
  isChanged = (id: string) => this.changed.has(id);
  put(row: T): T {
    this.rows.set(row.id, row);
    if (!pretending) {
      this.changed.add(row.id);
      this.gone.delete(row.id);
    }
    return row;
  }
  remove(id: string) {
    this.rows.delete(id);
    this.changed.delete(id);
    if (!pretending) this.gone.add(id);
  }
  toSave = (keep: (id: string) => boolean = () => true): Saved => ({ rows: [...this.changed].filter(keep).map((id) => this.rows.get(id)!), gone: [...this.gone] });
  restore(saved: Saved | undefined) {
    for (const id of saved?.gone ?? []) this.remove(id);
    for (const row of (saved?.rows ?? []) as T[]) this.put(row);
  }
}

const table = <T extends { id: string }>() => new Table<T>();
export const db = {
  runs: table<Run>(),
  jobs: table<Job>(),
  approvals: table<Approval>(),
  agents: table<Agent>(),
  agentVersions: table<{ id: string; list: S["AgentVersionOut"][] }>(),
  tests: table<S["TestOut"] & { agent_id: string; updated_at: string }>(),
  suites: table<Suite>(),
  workflows: table<Workflow>(),
  schedules: table<Schedule>(),
  blocks: table<Block>(),
  chats: table<Chat>(),
  contacts: table<Contact>(),
  deals: table<Deal>(),
  invoices: table<Invoice>(),
  calendar: table<Booking>(),
  messages: table<Message>(),
  tickets: table<Ticket>(),
  documents: table<Doc>(),
  memories: table<S["MemoryOut"]>(),
  connectors: table<S["ConnectorOut"]>(),
  lessons: table<Lesson>(),
  members: table<Member>(),
  invites: table<Invite>(),
  keys: table<S["ApiKeyOut"]>(),
  audit: table<Entry>(),
  settings: table<{ id: string } & Json>(),
};

/** A piece of work that takes time or waits for someone (engine.ts): a person, a time, or the paused agent it `waits_for`. */
export type Job = { id: string; run_id: string; program: string; input: Json; log: unknown[]; approval_id: string | null; wake_at: string | null; waits_for: string | null; at: number; tab: string };
export type Suite = { id: string; agent_id: string; draft: boolean; version: number | null; created_at: string; results: S["ResultOut"][] };
export type Call = { id: string; name: string; args: Json; result: Json | null };
/** `helped`: how many of the times a person had this chat the agent has been told about, and `news` whether that came just
 * before the customer's latest message, or is all that's new. */
export type Thread = { calls: Call[]; texts: string[]; turn: number; tokens: number; cost: number; extensions: number; helped?: number; news?: "before" | "only" };
/** A person has a chat, and the agent is quiet until they hand it back. `told`: the customer knows a person will reply. */
export type Held = { request_id: string; unanswered: string[]; owes_reply: boolean; told: boolean; level: number; tell_more_at: string | null; unread_since?: string | null };
export type Chat = { id: string; key: string; run_id: string; channel: string; address: string | null; contact: Json; role: string; blackboard: Json; threads: Record<string, Thread>; turns: number; last_at: string; escalated: string | null; held: Held | null; handed_back: boolean; helped: number; resolved_at: string | null };

export function omit<T extends object, K extends keyof T>(row: T, ...keys: K[]): Omit<T, K> {
  const out = { ...row };
  for (const k of keys) delete out[k];
  return out;
}

export const newestFirst = <T extends { created_at: string }>(rows: T[]) => rows.sort((a, b) => b.created_at.localeCompare(a.created_at));

// ---- time and ids ---------------------------------------------------------------------------------

let clock: number | null = null;
let pretending = false;
let ids: (() => number) | null = null;

export const nowMs = () => clock ?? Date.now();
export const now = () => new Date(nowMs()).toISOString();
export const ago = (ms: number) => new Date(nowMs() - ms).toISOString();
/** Moves the pretend clock on; returns false when time is real and has to be waited for. */
export function skip(ms: number): boolean {
  if (clock === null) return false;
  clock += ms;
  return true;
}

/** Runs `fn` as if it happened at `at`, as part of the recording: no waiting, nothing saved, the same ids every time. */
export function pretend(at: number, seed: number, fn: () => void) {
  [clock, pretending, ids] = [at, true, random(seed)];
  try {
    fn();
  } finally {
    [clock, pretending, ids] = [null, false, null];
  }
}
/** Changes rows without saving them, for what happens to the recording by itself while someone is looking. */
export function quietly(fn: () => void) {
  const before = pretending;
  pretending = true;
  try {
    fn();
  } finally {
    pretending = before;
  }
}

function random(seed: number) {
  let a = seed;
  return () => {
    a = (a + 0x6d2b79f5) | 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
export function uuid(): string {
  if (!ids) return crypto.randomUUID();
  const next = ids;
  return "xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx".replace(/x/g, () => Math.floor(next() * 16).toString(16));
}

// ---- the recording --------------------------------------------------------------------------------

const snap = raw as unknown as Snapshot;
export const TENANT = snap.tenant;
export const TOOLS = snap.get["/api/tools"] as S["ToolOut"][];
const listOf = <T>(key: string): T[] => {
  const v = snap.get[key];
  return (Array.isArray(v) ? v : ((v as { items?: T[] } | undefined)?.items ?? [])) as T[];
};

/** Fills every table from the recording. Anything that would be in the future (but for bookings) hasn't happened yet. */
function record() {
  const t = Date.now();
  const recorded = new Date(snap.capturedAt).getTime();
  const [ms, year] = [weeksBetween(recorded, t), new Date(recorded).getUTCFullYear()];
  const nowIso = new Date(t).toISOString();
  const moved = <T>(v: T) => shift(v, ms, year);
  const rows = <T extends { id: string }>(key: string) => moved(listOf<T>(key)).filter((r) => String((r as Json).created_at ?? "") <= nowIso);

  const runs = Object.values(snap.runs)
    .map((r) => moved(r))
    .filter((r) => r.detail.ended_at && r.detail.ended_at <= nowIso) // one that was still going can't be carried on
    .map((r): Run => ({ id: r.detail.id, detail: r.detail, spans: r.spans, trigger: r.trigger ?? null, started_by: null, schedule_id: null }));
  db.runs.reset(runs);
  db.approvals.reset(runs.flatMap((r) => r.detail.approvals));
  for (const k of ["jobs", "agentVersions", "tests", "suites", "schedules", "blocks", "chats", "lessons", "invites", "settings"] as const) db[k].reset([]);
  db.agents.reset(rows("/api/agents"));
  db.workflows.reset(
    rows<S["WorkflowOut"]>("/api/workflows").map((w) => {
      const d = moved(snap.get[`/api/workflows/${w.id}`] as S["WorkflowDetail"]);
      const definition = d.definition as Json;
      return { ...d, definition, definitions: { [String(d.current_version)]: definition } };
    }),
  );
  db.contacts.reset(rows("/api/sandbox/contacts"));
  db.deals.reset(rows("/api/sandbox/deals"));
  db.invoices.reset(rows("/api/sandbox/invoices"));
  db.calendar.reset(rows("/api/sandbox/calendar"));
  db.messages.reset(rows("/api/sandbox/messages"));
  db.tickets.reset(rows("/api/sandbox/tickets"));
  db.documents.reset(rows("/api/sandbox/documents"));
  db.memories.reset(rows("/api/memories"));
  db.connectors.reset(rows("/api/connectors"));
  db.members.reset(listOf<S["MemberOut"]>("/api/members").map((m) => ({ ...m, id: m.user_id })));
  db.keys.reset(rows("/api/api-keys"));
  db.audit.reset(rows("/api/audit"));
}

// ---- saving ---------------------------------------------------------------------------------------

export const STATE_KEY = "oryn.demo";
/** Raise this when the shape of a saved row changes: older saved states are then dropped, not misread. */
const VERSION = 7;
const MAX_CHARS = 2_000_000; // browsers allow about 5 MB for the whole site; leave room for uploaded pictures

type State = { v: number; tables: Partial<Record<keyof typeof db, Saved>> };

export function persist() {
  const live = new Set(db.jobs.all().map((j) => j.run_id));
  const mine = db.runs.toSave().rows as Run[];
  mine.sort((a, b) => b.detail.started_at.localeCompare(a.detail.started_at));
  for (let keep = mine.length; ; keep = Math.floor(keep / 2)) {
    // Too much to save: let go of the oldest finished runs first.
    const kept = new Set(mine.slice(0, keep).map((r) => r.id));
    const tables = Object.fromEntries(Object.entries(db).map(([k, t]) => [k, k === "runs" ? t.toSave((id) => kept.has(id) || live.has(id)) : t.toSave()]));
    const json = JSON.stringify({ v: VERSION, tables } as State);
    if (json.length <= MAX_CHARS || keep === 0) return save(STATE_KEY, json);
  }
}

function restore() {
  try {
    const state = JSON.parse(load(STATE_KEY) ?? "null") as State | null;
    if (state?.v !== VERSION) return;
    for (const [k, t] of Object.entries(db)) (t as Table<{ id: string }>).restore(state.tables[k as keyof typeof db]);
  } catch {
    /* unreadable: start from the recording */
  }
}

const seeds: (() => void)[] = [];
/** Adds to what every visitor starts with, on top of the recording. */
export const onSeed = (fn: () => void) => void seeds.push(fn);

export function openWorld() {
  record();
  seeds.forEach((fn) => fn());
  restore();
}
export function forget() {
  save(STATE_KEY, null);
}

// ---- who is signed in -----------------------------------------------------------------------------

const ROLES = ["viewer", "operator", "admin", "owner"] as const;
export const rank = (r: string) => ROLES.indexOf(r as Role);
export type Person = { id: string; name: string; email: string; role: Role };
let person: Person | null = null;

export const signIn = (p: Person) => (person = p);
/** Whoever the browser says is signed in; a reload, or signing in from another tab, only leaves that behind. */
export function me(): Person {
  try {
    const s = JSON.parse(load("oryn.session") ?? "null") as { user?: { id: string; email: string; name: string }; memberships?: { role: Role }[] } | null;
    if (s?.user && s.memberships?.[0]) return (person = { ...s.user, role: s.memberships[0].role });
  } catch {
    /* fall through */
  }
  return person ?? { id: "", name: "", email: "", role: "viewer" };
}
/** The session is for someone this workspace doesn't know: they joined in a demo that has since been reset. */
export const isStranger = () => !!me().id && !db.members.all().some((m) => m.id === me().id && !m.left);
export function need(role: Role) {
  if (rank(me().role) < rank(role)) throw new DemoError(403, `this needs the ${role} role or higher`);
}

export function audit(action: string, target_type: string, target_id: string | null, before: Json | null = null, after: Json | null = null, by = pretending ? null : me().id) {
  db.audit.put({ id: uuid(), actor_user_id: by, action, target_type, target_id, before, after, created_at: now() });
}

// ---- live events ----------------------------------------------------------------------------------

export type DemoEvent = { type: string; run_id: string | null };
const listeners = new Set<(e: DemoEvent) => void>();
const waiting = new Map<string, DemoEvent>();
export function onDemoEvent(fn: (e: DemoEvent) => void) {
  listeners.add(fn);
  return () => void listeners.delete(fn);
}
export const emit = (type: string, run_id: string | null = null) => {
  if (clock === null) waiting.set(`${type} ${run_id}`, { type, run_id });
};
/** Saves what changed, then tells the screens. Called once at the end of every request and every step. */
export function settle() {
  persist();
  tell();
}
export function tell() {
  const events = [...waiting.values()];
  waiting.clear();
  for (const e of events) listeners.forEach((fn) => fn(e));
}
