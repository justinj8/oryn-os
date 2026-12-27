/**
 * Rehearsals: a whole workflow, saved or not, run in practice on an example. The run is a practice run that points at no
 * workflow, event or schedule, so no list or count finds it; what was rehearsed is kept in the first line of its trace.
 * Ports of backend/oryn/builder/rehearsal_example.py and rehearsal_result.py.
 */
import type { S } from "@/api/client";
import { isRehearsal } from "./agents";
import { holds, parse, valueAt, type Cmp } from "./conditions";
import { END, isScheduled, read, targets } from "./definitions";
import { openRun, span, start } from "./engine";
import { AMOUNTS, EVERYONE, FACTS, ROLE_WORDS, comparison, conditionWords, dollars, duration } from "./explain";
import { wants, type Answer, type Definition, type FailurePolicy, type FlowInput, type FlowStep } from "./flow";
import { CUSTOMER, recipientRole } from "./messages";
import type { Req, Route } from "./router";
import { titleFor, whoFrom } from "./runs";
import { BUSINESS_TZ } from "./scheduling";
import { DemoError, audit, db, me, rank, type Json, type Role, type Run, type Span } from "./world";
import { agentNames, eventRuns, find, valid } from "./workflows";

// ---- the example it starts from -------------------------------------------------------------------------------

type Field = S["ExampleField"];
const PERSON = { name: "Dana Reyes", email: "dana.reyes@example.com", phone: "+15550101" };
const TICKET = { name: PERSON.name, email: PERSON.email, subject: "Help needed", body: "My furnace is making a weird noise" };
const NEED = "heat pump install";
const USUAL: Record<string, Json> = {
  "lead.created": { ...PERSON, company: "Reyes Co", need: NEED, budget_usd: 8200, source: "web" },
  "ticket.created": TICKET,
  "email.received": TICKET,
  "message.received": { name: PERSON.name, phone: PERSON.phone, body: TICKET.body },
  "call.received": { name: PERSON.name, phone: PERSON.phone, need: NEED },
};
const LONG = ["body", "message", "description", "notes"];
const RECENT = 20; // events looked at for the names of their fields
const PICKABLE = 10;

const isObject = (v: unknown): v is Json => !!v && typeof v === "object" && !Array.isArray(v);
const words = (path: string) => path.replace(/_usd$/, "").replace(/[_.]/g, " ").trim();
const upper = (text: string) => text.slice(0, 1).toUpperCase() + text.slice(1);
const kindOf = (key: string, v: unknown): Field["kind"] | null =>
  typeof v === "boolean" ? "yes_no" : typeof v === "number" ? "number" : typeof v === "string" ? (LONG.includes(key) ? "long_text" : "text") : null;

/** A value that makes a comparison true, so the example has something to show. */
function passes({ op, value: v }: Cmp): unknown {
  if (op === null) return true;
  if (typeof v !== "number") return op === "==" ? v : null;
  if (op === ">") return v >= 5 ? Math.round(v * 1.2) : v + 1;
  if (op === "<") return v >= 5 ? Math.round(v * 0.8) : v - 1;
  return op === "!=" ? v + 1 : v;
}
function invent(path: string): unknown {
  const last = path.split(".").pop()!;
  const known = Object.entries(PERSON).find(([k]) => last.endsWith(k));
  return known ? known[1] : last.endsWith("_usd") ? 100 : `Example ${words(last)}`;
}
function put(example: Json, path: string, value: unknown) {
  const parents = path.split(".");
  const last = parents.pop()!;
  for (const p of parents) example = isObject(example[p]) ? example[p] : ((example[p] = {}) as Json);
  example[last] = value;
}
const leaves = (value: Json, prefix = ""): string[] => Object.entries(value).flatMap(([k, v]) => (isObject(v) ? leaves(v, `${prefix}${k}.`) : [prefix + k]));

/** Shaped like the events that start this workflow, with every detail invented: past events lend the names of their
 * fields and what kind of thing goes in them, never what a customer wrote. */
function exampleFor(d: Definition, past: Json[]): Pick<S["ExampleOut"], "example" | "fields"> {
  const shape: Record<string, Field["kind"]> = {};
  for (const [k, v] of isScheduled(d) ? [] : past.flatMap((p) => Object.entries(p))) {
    const kind = kindOf(k, v);
    if (kind && /^[A-Za-z]\w{0,39}$/.test(k)) shape[k] ??= kind;
  }
  const example: Json = isScheduled(d) ? {} : { ...USUAL[d.trigger.event] };
  const filter = d.trigger.filter ?? {};
  const hints: Record<string, string> = {};
  for (const [k, v] of Object.entries(filter)) {
    example[k] = v;
    hints[k] = `It only starts when this is ${typeof v === "boolean" ? (v ? "yes" : "no") : v}.`;
  }
  for (const s of d.steps) {
    if (s.type === "condition")
      for (const c of parse(s.if!).flat().filter((x) => x.path.startsWith("trigger."))) {
        const path = c.path.slice("trigger.".length);
        hints[path] ??= `The workflow checks whether ${comparison(c)}.`;
        const value = path in filter || holds(c, { trigger: example }) ? null : passes(c);
        if (value !== null) put(example, path, value);
      }
    if (s.type === "notify")
      for (const [, path] of `${s.to ?? ""} ${s.message ?? ""}`.matchAll(/\{\{\s*trigger\.([\w.]+)\s*\}\}/g)) {
        hints[path] ??= "A message uses this.";
        if (valueAt(example, path) === null) put(example, path, invent(path));
      }
  }
  const field = (path: string, kind: Field["kind"]): Field => ({ path, label: upper(words(path)) + (path.endsWith("_usd") ? " ($)" : ""), kind, hint: hints[path] ?? null });
  const fields = leaves(example).map((p) => field(p, kindOf(p, valueAt(example, p)) ?? shape[p] ?? "text"));
  const known = new Set(fields.map((f) => f.path.split(".")[0]));
  return { example, fields: [...fields, ...Object.entries(shape).filter(([k]) => !known.has(k)).map(([k, kind]) => field(k, kind))] };
}

function example({ body }: Req): S["ExampleOut"] {
  const d = valid(body);
  // The demo keeps an event with each run it started, so one that started several is here several times.
  const once = new Map(isScheduled(d) ? [] : eventRuns(d.trigger.event).reverse().map((r) => [JSON.stringify(r.trigger), r]));
  const events = [...once.values()].reverse().slice(0, RECENT);
  const picks = events.filter((r) => wants(d, r.trigger!)).slice(0, PICKABLE);
  return { ...exampleFor(d, events.map((r) => r.trigger!)), past_events: picks.map((r) => ({ id: r.id, label: whoFrom(r.trigger!) || "No name", received_at: r.detail.started_at, payload: r.trigger! })) };
}

// ---- starting one -----------------------------------------------------------------------------------------------

type About = { definition: Definition; example: Json; if_asked: Answer; workflow_id: string | null };
const MAX_EXAMPLE = 50_000;

function begin(definition: Definition, { example, if_asked = "approve" }: Json, workflow_id: string | null): S["RehearsalStarted"] {
  if (!isObject(example)) throw new DemoError(422, "The example has to be a JSON object.");
  if (JSON.stringify(example).length > MAX_EXAMPLE) throw new DemoError(422, "this example is too long; keep it under 50,000 characters");
  const about: About = { definition, example, if_asked: if_asked as Answer, workflow_id };
  const run = openRun({ title: `Rehearsal: ${titleFor(definition.name, example)}`.slice(0, 300), kind: "practice" }, { started_by: me().id });
  run.detail.temporal_workflow_id = `demo:rehearsal:${run.id}`;
  span(run.id, { kind: "run", name: "Rehearsal started", input: about });
  start("flow", run.id, { definition, trigger: example, practice: true, if_asked: about.if_asked } satisfies FlowInput & { trigger: Json });
  audit("workflow.rehearsed", "workflow", workflow_id, null, { name: definition.name, run_id: run.id, if_asked });
  return { run_id: run.id };
}

function saved({ id, body }: Req) {
  const w = find(id);
  if (w.archived_at) throw new DemoError(409, `${w.name} is archived. Bring it back to rehearse it.`);
  return begin(read(w.definition).definition, body, id);
}

// ---- reading it back --------------------------------------------------------------------------------------------

type Line = S["RehearsalLine"];
type Said = Omit<Line, "text"> & { branch: string };
const MESSAGES = ["messaging.send_email", "messaging.send_sms"];

const squash = (v: unknown) => String(v ?? "").split(/\s+/).filter(Boolean).join(" ");
const fullStop = (text: string) => (/[.!?]”?$/.test(squash(text)) ? squash(text) : `${squash(text)}.`);
const quoted = (v: unknown) => `“${squash(v).replace(/\.+$/, "")}”`;
const anyOf = (items: string[]) => (items.length === 1 ? items[0] : `${items.slice(0, -1).join(", ")} or ${items[items.length - 1]}`);
const usd = (v: unknown) => (Number.isFinite(Number(v ?? NaN)) ? dollars(Number(v)) : String(v));
const clean = (summary: string) => summary.replace(/^(?:Escalated: |Failed at step '[^']*': )+/, "").trim().replace(/\.+$/, "") || "it didn't say why";
const orAbove = (role: Role) => (role === "owner" ? "" : " or above");
const stepOf = (key: string) => key.split(/[.#]/)[0];
const branchOf = (key: string) => key.split(".").slice(1).join(".");

const CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: BUSINESS_TZ, weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
function when(iso: unknown): string {
  if (Number.isNaN(Date.parse(String(iso)))) return String(iso);
  const p = Object.fromEntries(CLOCK.formatToParts(Date.parse(String(iso))).map((x) => [x.type, x.value]));
  return `${p.weekday} ${p.month} ${p.day}, ${p.hour}:${p.minute} ${p.dayPeriod}`;
}

/** What a tool that changes something would do, to follow "would". */
const WOULD: Record<string, (a: Json) => string> = {
  "crm.upsert_contact": (a) => `add or update ${a.name || a.email || a.phone || "someone"} in your contacts`,
  "crm.add_note": (a) => `add a note to the contact: ${quoted(a.text)}`,
  "crm.create_deal": (a) => `create the deal ${quoted(a.title)} for ${usd(a.amount_usd)}`,
  "crm.apply_discount": (a) => `take ${a.discount_pct}% off the deal`,
  "calendar.book": (a) => `book ${quoted(a.title)} for ${when(a.starts_at)}`,
  "calendar.cancel": () => "cancel a booking",
  "messaging.send_email": (a) => `email ${a.to ?? ""}`,
  "messaging.send_sms": (a) => `text ${a.to ?? ""}`,
  "billing.create_invoice": (a) => `create an invoice for ${usd(a.amount_usd)}`,
  "billing.issue_refund": (a) => `refund ${usd(a.amount_usd)}`,
};
const would = (tool: string, a: Json) => WOULD[tool]?.(a) ?? `use ${tool}`;

const count = (rows: unknown, one: string, many = one) => {
  const n = Array.isArray(rows) ? rows.length : 0;
  return n === 0 ? `none ${many}` : `${n} ${n === 1 ? one : many}`;
};
const contact = (out: Json) => (out.contact ? `found ${(out.contact as Json).name || "them"}` : "not there yet");
/** What a tool that only reads looked for, and what came back. */
const LOOKED: Record<string, [what: string, found: (out: Json) => string]> = {
  "crm.find_contact": ["Looked for the customer in your contacts", contact],
  "crm.get_contact": ["Looked for the customer in your contacts", contact],
  "crm.list_deals": ["Looked through your deals", (o) => count(o.deals, "found")],
  "calendar.find_slots": ["Looked for free times in the calendar", (o) => count(o.slots, "free")],
  "billing.list_overdue": ["Looked for overdue invoices", (o) => count(o.invoices, "found")],
  "docs.search": ["Searched your documents", (o) => count(o.hits, "result", "results")],
  "db.query": ["Looked something up in your data", () => ""],
};

/** A rehearsal's trace, step by step in plain words: what each step did or would have done, and what went wrong. */
class Reader {
  lines: Record<string, (Line & { branch: string })[]> = {};
  touched: string[] = []; // steps, in the order they were reached
  declinedAt: string | null = null;
  asked = new Set<Role>();
  waited = 0;
  sends = false;
  customer = false; // one of them to whoever the example is about, or a meeting with them
  stoppedAtLimit = false;
  names = agentNames();
  people = db.members.all().filter((m) => !m.left).sort((a, b) => a.name.localeCompare(b.name));
  spans: Span[];

  constructor(
    public d: Definition,
    public run: Run,
    public example: Json,
  ) {
    this.spans = run.spans.slice(1);
    for (const s of this.spans) this.hear(s);
    // An agent's last word goes after everything it did, and in quotes: it believes it did it ("Booked for Monday").
    for (const s of this.spans) if (s.kind === "agent" && s.output?.status === "finished") this.add(s, this.place(s).key, fullStop(`Would report back: ${quoted(s.output.summary || "Done")}`));
  }

  agent = (key: string) => this.names[key] ?? upper(key.replace(/_/g, " ").toLowerCase());
  step = (id: string) => this.d.steps.find((s) => s.id === id);
  titled = (id: string) => `“${this.title(this.step(id)!)}”`;
  title(s: FlowStep): string {
    const bare = (text = "") => text.trim().replace(/\.+$/, "");
    if (s.type === "agent") return `${this.agent(s.role!)}: ${bare(s.goal)}`;
    if (s.type === "parallel") return `At the same time: ${s.branches!.map((b) => this.agent(b.role!)).join(" and ")}`;
    if (s.type === "condition") return `Check whether ${conditionWords(s.if!)}`;
    if (s.type === "approval") return `Ask ${ROLE_WORDS[s.min_role!]}: ${bare(s.description)}`;
    if (s.type === "wait") return `Wait ${duration(s.seconds!)}`;
    const role = recipientRole(s.to);
    return `${s.channel === "email" ? "Email" : "Text"} ${!s.to || s.to === CUSTOMER ? "the customer" : role ? EVERYONE[role] : s.to}`;
  }

  /** The step an agent's line belongs to, and who that agent is. */
  place(s: Span | undefined): { key: string; who: string | null } {
    while (s && s.kind !== "agent") s = this.spans.find((x) => x.id === s!.parent_span_id);
    const at = s?.name.lastIndexOf(" · ") ?? -1;
    return s && at >= 0 ? { key: s.name.slice(at + 3), who: s.name.slice(0, at) } : { key: "", who: null };
  }
  add(from: Span | null, key: string, text: string, more: Partial<Said> = {}) {
    const id = stepOf(key);
    if (!this.step(id)) return;
    this.touch(id);
    (this.lines[id] ??= []).push({ text, who: from && this.place(from).who, would: false, problem: false, message: null, branch: branchOf(key), ...more });
  }
  touch(id: string) {
    if (this.step(id) && !this.touched.includes(id)) this.touched.push(id);
  }

  hear(s: Span) {
    const out = s.output ?? {};
    if (s.kind === "agent") this.turn(s, out);
    else if (s.kind === "tool_call") this.tool(s, out);
    else if (s.kind === "notify") this.notify(s, out);
    else if (s.kind === "decision") this.decision(s, out);
    else if (s.kind === "wait") {
      this.waited += Number(out.seconds);
      this.add(null, String(out.step), `Would wait ${duration(Number(out.seconds))}. Skipped here.`, { would: true });
    }
  }

  turn(s: Span, out: Json) {
    const { key } = this.place(s);
    this.touch(stepOf(key));
    const h = /^(.*)\.h(\d+)$/.exec(key);
    if (h) {
      const before = h[2] === "1" ? h[1] : `${h[1]}.h${Number(h[2]) - 1}`;
      const from = this.spans.filter((x) => x.kind === "agent" && x.name.endsWith(` · ${before}`)).pop();
      this.add(s, key, `Took over from ${this.place(from).who ?? "a teammate"}: ${fullStop(String(s.input?.goal || "the task"))}`);
    }
    if (out.status !== "over_budget") return;
    this.stoppedAtLimit = true;
    this.add(s, key, "Reached its own limit. In a real run a person would be asked whether to allow more; a rehearsal stops here.", { problem: true });
  }

  tool(s: Span, out: Json) {
    const { key } = this.place(s);
    const args = s.input ?? {};
    if (out.practice) {
      const message = MESSAGES.includes(s.name) ? this.message(s.name.endsWith("email") ? "email" : "sms", [args.to], args) : null;
      if (s.name === "calendar.book") this.customer = true;
      return this.add(s, key, fullStop(`Would ${would(s.name, args)}`), { would: true, message });
    }
    const [looked, found] = LOOKED[s.name] ?? [`Used ${s.name}`, () => ""];
    const what = s.status === "error" ? `that didn't work (${clean(String(out.error))})` : found(out);
    this.add(s, key, what ? `${looked}: ${what}.` : `${looked}.`);
  }
  message(channel: string, to: unknown[], said: Json): S["RehearsalMessage"] {
    this.sends = true;
    if (to.some((a) => a && (a === this.example.email || a === this.example.phone))) this.customer = true;
    return { channel, to: to.map(String), subject: channel === "email" ? ((said.subject as string) ?? null) : null, body: String(said.body ?? "") };
  }
  notify(s: Span, out: Json) {
    const id = String(out.step);
    if (s.status === "error") {
      const why = s.name.split(": ").slice(1).join(": ");
      const nobody = s.name.startsWith("notify skipped") ? `there's no ${why.includes("sms") ? "phone number" : "email address"} for the customer` : why;
      return this.add(null, id, fullStop(`Nobody would get this: ${nobody}`), { problem: true });
    }
    const to = out.to as string[];
    this.add(null, id, `Would ${out.channel === "email" ? "email" : "text"} ${to.join(", ")}.`, { would: true, message: this.message(String(out.channel), to, out) });
  }

  decision(s: Span, out: Json) {
    const already = /^(\S+): (\S+) already handled via handoff/.exec(s.name);
    if (out.policy) this.failed(out as { step: string; attempt: number; summary: string; policy: FailurePolicy });
    else if (s.parent_span_id) this.agentDecided(s, out);
    else if (already) this.add(null, already[1], `Nothing left to do: ${this.agent(already[2])} already did this after the hand-off.`);
    else if (out.facts) this.branched(out as { step: string; result: boolean; went: string; facts: Json });
    else if (out.kind) this.request(out);
  }
  agentDecided(s: Span, out: Json) {
    const { key } = this.place(s);
    const args = s.input ?? {};
    if (s.name.startsWith("practice: would ask a person: ")) this.add(s, key, `Would ask your team: “${args.question}” Nobody answers in a rehearsal, so it went on without an answer.`, { would: true });
    else if (s.name === "practice: would remember") this.add(s, key, `Would remember about the customer: ${quoted(args.fact)}.`, { would: true });
    else if (out.tool) {
      const role = out.min_role as Role;
      const { nobody } = this.whoCould(role);
      this.add(s, key, `Would first ask ${ROLE_WORDS[role]} whether to ${would(String(out.tool), args)}, because ${(out.reasons as string[]).join(" and ")}. In this rehearsal they say ${out.decision === "declined" ? "no" : "yes"}.`, { would: true });
      if (nobody) this.add(s, key, nobody, { problem: true });
    }
  }
  /** Who here could answer, or what's wrong when nobody could. */
  whoCould(role: Role): { here: string; nobody: string | null } {
    this.asked.add(role);
    const names = this.people.filter((m) => rank(m.role) >= rank(role)).map((m) => m.name);
    if (!names.length) return { here: "", nobody: `Nobody here is ${ROLE_WORDS[role]}${orAbove(role)}, so in a real run this would wait and then be turned down.` };
    return { here: ` Here that's ${anyOf(names.length <= 4 ? names : [...names.slice(0, 3), `${names.length - 3} others`])}.`, nobody: null };
  }
  failed({ step: key, attempt, summary, policy: { then, retries, goto } }: { step: string; attempt: number; summary: string; policy: FailurePolicy }) {
    if (this.stoppedAtLimit && this.lines[stepOf(key)]) return;
    this.add(null, key, fullStop(`Couldn't finish: ${clean(summary)}`), { problem: true });
    if (attempt <= retries) this.add(null, key, "Tried again, as the step says.");
    else if (then === "skip") this.add(null, key, "Skipped the step and went on, as it says to when it fails.");
    else if (then === "goto" && goto && this.step(goto)) this.add(null, key, `Went to ${this.titled(goto)}, as it says to when it fails.`);
    else if (then === "stop") this.add(null, key, "The run ends here, as it says to when this fails.");
  }
  branched({ step: id, result, went, facts }: { step: string; result: boolean; went: string; facts: Json }) {
    const said = new Set<string>();
    const unsure = new Set<string>();
    for (const c of parse(this.step(id)!.if!).flat()) {
      const value = facts[c.path] ?? null;
      const what = words(c.path.split(".").slice(1).join("."));
      const theirs = c.path.startsWith("trigger.");
      if (value === null) {
        const fact = theirs ? `the example has no ${what}` : `no agent recorded “${what}”`;
        if ((c.op && c.value !== null) || c.path in FACTS) unsure.add(fact);
        said.add(fact);
      } else if (c.path in FACTS && typeof value === "boolean") said.add(FACTS[c.path][value ? 0 : 1]);
      else {
        const shown = typeof value === "boolean" ? (value ? "yes" : "no") : c.path.endsWith("_usd") ? usd(value) : value;
        said.add(`${AMOUNTS[c.path] ?? `the ${theirs ? "example's" : "agents'"} ${what}`} is ${shown}`);
      }
    }
    this.add(null, id, `${result ? "Yes" : "No"}: ${[...said].join(" and ")}.`);
    this.add(null, id, went === END ? "So the run ended there." : `So it went on to ${this.titled(went)}.`);
    for (const fact of unsure) this.add(null, id, `${upper(fact)}, so this check couldn't really tell.`, { problem: true });
  }
  request(out: Json) {
    const [key, role] = [String(out.step), out.min_role as Role];
    if (out.kind === "budget") {
      this.stoppedAtLimit = true;
      return this.add(null, key, `Reached the workflow's own cost limit. In a real run ${ROLE_WORDS[role]} would be asked whether to spend more; a rehearsal stops here.`, { problem: true });
    }
    const { here, nobody } = this.whoCould(role);
    const no = out.decision === "declined" || out.decision === "stop";
    const who = `Would ask ${ROLE_WORDS[role]}${orAbove(role)}`;
    if (out.kind === "failure") {
      this.add(null, key, `${who} what to do: try again, skip it or stop.${here}`, { would: true });
      this.add(null, key, `In this rehearsal they say to ${no ? "stop, so the run ends here" : "skip it, so it goes on"}.`);
    } else {
      this.add(null, key, `${who}: ${quoted(out.description)}.${here}`, { would: true });
      this.add(null, key, `In this rehearsal they say ${no ? "no, so the run ends here" : "yes, so it goes on"}.`);
      if (no) this.declinedAt = key;
    }
    if (nobody) this.add(null, key, nobody, { problem: true });
  }

  // ---- the whole thing
  steps(running: boolean): S["RehearsalStep"][] {
    const last = this.touched[this.touched.length - 1];
    const ahead = last ? this.after(last) : new Set(this.d.steps.map((s) => s.id));
    return this.d.steps.map((s) => {
      const order = (l: { branch: string }) => (s.branches ?? []).findIndex((b) => b.id === stepOf(l.branch)); // each agent's own story, one after the other
      const lines = [...(this.lines[s.id] ?? [])].sort((a, b) => order(a) - order(b));
      const works = s.type === "agent" || s.type === "parallel";
      const status = !this.touched.includes(s.id) ? (running && ahead.has(s.id) ? "waiting" : "not_reached") : running && s.id === last && works ? "running" : lines.some((l) => l.problem) ? "problem" : "done";
      return { id: s.id, type: s.type, title: this.title(s), status, lines: lines.map(({ text, who, would, problem, message }) => ({ text, who, would, problem, message })) };
    });
  }
  after(id: string): Set<string> {
    const seen = new Set<string>();
    const todo = [id];
    for (let at = todo.pop(); at; at = todo.pop())
      for (const t of targets(this.d, this.step(at)!))
        if (t !== END && !seen.has(t)) {
          seen.add(t);
          todo.push(t);
        }
    return seen;
  }
  cannotTell(): string[] {
    const roles = [...this.asked].sort((a, b) => rank(a) - rank(b)).map((r) => ROLE_WORDS[r]);
    const agents = this.spans.some((s) => s.kind === "agent");
    return [
      this.sends && "Whether a message would really reach the people it's for.",
      this.customer && "What a real customer would do: answer, say no, or never read it.",
      roles.length > 0 && `What ${anyOf(roles)} would really decide, or how long they'd take.`,
      this.waited > 0 && `What would change in the ${duration(this.waited)} it would really wait.`,
      agents && "Whether the agents would do exactly the same next time: they decide afresh on every run.",
      agents && "How your own model would do. The agents in this demo follow a script, so they may not do everything a goal asks.",
    ].filter((x) => x !== false);
  }
}

function result({ id }: Req): S["RehearsalOut"] {
  const run = db.runs.get(id);
  if (!run || !isRehearsal(run)) throw new DemoError(404, "rehearsal not found");
  const { definition: d, example, if_asked, workflow_id } = run.spans[0].input as About;
  const { status, started_at, ended_at, outcome_summary } = run.detail;
  const r = new Reader(d, run, example);
  const steps = r.steps(!ended_at);
  const problems: S["RehearsalProblem"][] = steps.flatMap((s) => [...new Set(s.lines.filter((l) => l.problem).map((l) => l.text))].map((text) => ({ step_id: s.id, text })));
  let ending = "";
  if (ended_at) {
    if (status === "cancelled") ending = "Somebody stopped it before the end.";
    else if (status !== "completed") {
      ending = "It stopped before the end.";
      if (!problems.length && outcome_summary) problems.push({ step_id: null, text: fullStop(outcome_summary) });
    } else ending = r.declinedAt && r.step(r.declinedAt) ? `It ended at ${r.titled(r.declinedAt)}, because the answer was no.` : "It ran to the end.";
  }
  const about = (text: string) => ({ step_id: null, text });
  const paused = db.agents.all().filter((a) => a.paused_at && run.spans.some((s) => s.agent_id === a.id)).sort((a, b) => a.name.localeCompare(b.name));
  const needs = Object.entries(d.trigger.filter ?? {}).map(([k, v]) => `${k.replace(/_/g, " ")} is ${v}`);
  const calls = run.spans.filter((s) => s.kind === "llm_call");
  return {
    run_id: run.id,
    workflow_id,
    name: d.name,
    status,
    example,
    if_asked,
    started_at,
    ended_at,
    ending,
    problems: [
      ...(wants(d, example) ? [] : [about(`This example wouldn't have started the workflow: it only starts when ${needs.join(" and ")}.`)]),
      ...paused.map(({ name }) => about(`${name} is paused, so a real run would wait for ${name} to be resumed.`)),
      ...problems,
    ],
    steps,
    cannot_tell: r.spans.length ? r.cannotTell() : [],
    cost_usd: calls.reduce((n, s) => n + Number(s.cost_usd), 0).toFixed(6),
    simulated_cost: calls.length > 0 && calls.every((s) => s.simulated),
    limit_usd: d.policies?.limits?.max_cost_usd ?? null,
  };
}

export const rehearsalRoutes: Route[] = [
  ["POST", "/api/workflows/rehearse/example", "admin", example],
  ["POST", "/api/workflows/rehearse", "admin", ({ body }) => begin(valid(body), body, body.workflow_id ? find(String(body.workflow_id)).id : null)],
  ["POST", "/api/workflows/:id/rehearse", "admin", saved],
  ["GET", "/api/workflows/rehearsals/:id", null, result],
];
