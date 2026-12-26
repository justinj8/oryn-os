/**
 * Turning plain sentences into a workflow: a port of backend/oryn/builder/grammar.py, which lists every phrase it knows.
 * It keeps the same names and order. Each part of a description becomes a step, a rule or a timetable, or comes back in
 * `left_out` with the reason: nothing is dropped silently, and nothing is added that the words don't say.
 *
 * __tests__/builder.test.ts holds it to answers recorded from the real one.
 */
import type { S } from "@/api/client";
import type { Cadence } from "./cadence";
import { closest } from "./closest";
import { read as readDefinition } from "./definitions";
import type { Definition, FailurePolicy, FlowStep } from "./flow";
import { knownModel } from "./models";
import { COUNT, DURATION, MAX_WAIT, MONEY, capital, condition, message, money, seconds, timetable, type Cond } from "./phrases";
import type { Json } from "./world";

/** Prompts shown in the builder (backend/oryn/builder/examples.py, for this company's trade). */
export const EXAMPLES = [
  "When a new lead arrives, have the sales agent qualify the lead and propose a quote. If the lead is qualified, have the scheduling agent book a 30-minute consultation within 5 business days, otherwise send them a nurture email. Ask a manager before offering discounts over 10%.",
  "When a new ticket comes in, have the support agent resolve the customer's issue. If the support agent gets stuck, ask a manager. Ask a manager before issuing refunds over $250.",
  "When an invoice is overdue, have the ops agent send a payment reminder by text. Wait 3 days, then text them a payment reminder.",
  "Every Monday, have the reporting agent send the weekly KPI report to the owner.",
  "When a new message is received, have the scheduling agent book a tune-up appointment. Wait 1 day, then send them an appointment reminder.",
  "When a new lead arrives, if the budget is over $10,000, get an owner's approval. Then have the sales agent qualify the lead and propose a quote.",
  "When a new lead arrives, have the sales agent qualify the lead and propose a quote. If it fails, try again once, then ask a manager. Spend at most $1 per run.",
];

const EVENT_NAMES: Record<string, string> = {
  "lead.created": "New lead",
  "ticket.created": "New ticket",
  "invoice.overdue": "Overdue invoice",
  "call.received": "New call",
  "email.received": "New email",
  "message.received": "New message",
  "schedule.weekly": "Weekly schedule",
  "schedule.daily": "Daily schedule",
  "schedule.monthly": "Monthly schedule",
  "schedule.interval": "Repeating schedule",
};
const NOUN_EVENTS: Record<string, string> = { lead: "lead.created", ticket: "ticket.created", call: "call.received", email: "email.received", message: "message.received", text: "message.received" };
const ROLES: Record<string, string> = { sales: "sales", support: "support", scheduling: "scheduler", scheduler: "scheduler", reporting: "reporting", ops: "ops", operations: "ops", billing: "ops" };
const APPROVER: Record<string, S["Role"]> = { manager: "operator", operator: "operator", admin: "admin", owner: "owner" };

const rx = (source: string, flags = "i") => new RegExp(source, flags);
const NOUN = "(?<noun>lead|ticket|call|email|message|text)(?:\\s+message)?";
const WHEN = "^(?:when|whenever|every time|each time|any\\s?time)\\s+";
const TRIGGERS = [
  rx(`${WHEN}(?:(?:a|an|any|another|the)\\s+)?(?:new\\s+)?(?:support\\s+|phone\\s+|inbound\\s+|incoming\\s+)?${NOUN}s?\\s+(?:arrives?|comes? in|is created|is received|is submitted|is opened|is added|shows up)\\b(?<rest>.*)$`, "is"),
  rx(`${WHEN}we\\s+(?:get|receive)\\s+(?:a\\s+|an\\s+)?(?:new\\s+)?(?:support\\s+|phone\\s+)?${NOUN}s?\\b(?<rest>.*)$`, "is"),
  rx(`${WHEN}(?:a|an|the|any)?\\s*(?:customer|client|someone|anyone|lead)\\s+(?<noun>text|message|email|call)s\\b(?:\\s+us|\\s+in)?\\b(?<rest>.*)$`, "is"),
];
const TRIGGER_INVOICE = rx(`${WHEN}(?:a\\s+|an\\s+|the\\s+)?(?:invoice|bill|payment)s?\\s+(?:is|are|becomes?|goes)\\s+(?<how>[\\w\\s]*?\\bdays?\\s+)?(?:overdue|past due|late)\\b(?<rest>.*)$`, "is");
/** An agent's name is a word or a few ("the collections agent", "the front desk agent"). */
const NAME = "[a-z][\\w'&-]*(?:\\s+[a-z][\\w'&-]*){0,3}?";
const AGENT = rx(`^(?:have|ask|let|get)\\s+(?:the|our|my)\\s+(?<role>${NAME})\\s+agent\\s+(?:to\\s+)?(?<goal>.+)$`, "is");
const AGENT_SHOULD = rx(`^(?:the|our|my)\\s+(?<role>${NAME})\\s+agent\\s+(?:should|will|must|has to|needs to)\\s+(?<goal>.+)$`, "is");
const AGENT_BARE = /^(?:have|ask|let|get)\s+(?:the\s+|our\s+)?(.+)$/is;
const TOGETHER = rx(`^(?:have|ask|let|get)\\s+(?<who>the\\s+${NAME}\\s+agent(?:,?\\s+and\\s+the\\s+${NAME}\\s+agent|,\\s*the\\s+${NAME}\\s+agent)+)\\s+(?:to\\s+)?(?:both\\s+)?(?<goal>.+)$`, "is");
const IF_NOT = /,?\s*\b(?:otherwise|or else|else|if not)\b\s*,?\s*/i;
const ONLY_IF = /^(?<head>.+?),?\s+(?<kw>unless|but only if|only if|if|as long as)\s+(?<cond>.+)$/i;

const PERSON = "manager|admin|owner|operator";
const A = "(?:a|an|the|our|any)\\s+";
const YES = "(?:approval|sign[- ]?off|permission|go[- ]ahead|ok|okay)";
const BEFORE = "(?:\\s+(?:first|(?<link>before|to|for)\\s+(?<what>.+)))?$";
const APPROVALS = [
  `^(?:get|require|request|obtain|need|wait for)\\s+(?:${A})?(?<who>${PERSON})(?:'s?|s'?)?\\s+${YES}${BEFORE}`,
  `^(?:get|require|request|obtain|need|wait for)\\s+(?:an?\\s+|the\\s+)?${YES}\\s+from\\s+${A}(?<who>${PERSON})${BEFORE}`,
  `^ask\\s+${A}(?<who>${PERSON})\\s+for\\s+(?:an?\\s+|their\\s+)?${YES}${BEFORE}`,
  `^(?:have|let|ask|get)\\s+${A}(?<who>${PERSON})\\s+(?:to\\s+)?(?:approve|sign off on|ok)(?:\\s+(?<what>.+))?$`,
  `^${A}(?<who>${PERSON})\\s+(?:must|has to|needs to|should)\\s+(?:approve|sign off on|ok)(?:\\s+(?<what>.+))?$`,
  `^(?:get|require|request)\\s+(?:an?\\s+)?${YES}${BEFORE}`,
].map((s) => rx(s));
const APPROVAL_OTHER = rx(`^(?:get|require|request|wait for)\\s+.*\\b${YES}\\b`);

/** "over 10%", "of at least $200", "$200 or more" */
const line = (n: string) => `(?:\\s+(?:over|above|of more than|more than|greater than|bigger than)\\s+(?<over>${n})|\\s+(?:of\\s+)?(?:at least\\s+(?<least>${n})|(?<ormore>${n})\\s+or\\s+(?:more|over|above)))?`;
const DISCOUNTS = `(?:any\\s+|a\\s+|the\\s+)?(?<kind>discount)s?${line("\\d+(?:\\.\\d+)?\\s*%")}`;
const REFUNDS = `(?:any\\s+|a\\s+|the\\s+)?(?<kind>refund)s?${line("\\$?\\s?(?:\\d+(?:\\.\\d+)?)\\s?(?:k)?\\b")}`;
const GIVING = "(?:offering|giving|applying|approving|making|issuing|processing|sending)\\s+(?:them\\s+|customers?\\s+|anyone\\s+)?";
const ASK_FIRST = `^(?:(?:ask|check with)\\s+${A}(?<who>${PERSON})\\s+(?:first\\s+)?|(?:get|require)\\s+(?:${A})?(?<who2>${PERSON})(?:'s?|s'?)?\\s+${YES}\\s+|(?:get|require)\\s+${YES}\\s+from\\s+${A}(?<who3>${PERSON})\\s+)before\\s+${GIVING}`;
const NEVER = "^(?:never|don'?t|do not)\\s+(?:offer|give|apply|issue|approve|process|make)\\s+(?:them\\s+|customers?\\s+|anyone\\s+)?";
const WITHOUT = `\\s+without\\s+(?:(?:asking|checking with|(?:approval|permission) from)\\s+${A}(?<who>${PERSON})|${A}(?<who2>${PERSON})'?s'?\\s+${YES})$`;
const POLICIES = [DISCOUNTS, REFUNDS].flatMap((what) => [rx(`${ASK_FIRST}${what}$`), rx(`${NEVER}${what}${WITHOUT}`)]);
const WAIT = rx(`^(?:wait|pause|hold(?: off)?)\\s+(?:for\\s+)?(?<time>${DURATION})$`);
const AFTER = rx(`^(?:(?:after|in)\\s+(?<time>${DURATION})|(?<later>${DURATION})\\s+(?:later|after that))\\b,?\\s*(?<rest>.*)$`, "is");
const IN_A_WHILE = rx(`^(?<head>.+?),?\\s+(?:(?:after|in)\\s+(?<time>${DURATION})|(?<later>${DURATION})\\s+later)$`, "is");
const FAILURE = rx(`^if\\s+(?:(?:the\\s+)?(?<role>${NAME})\\s+agent|(?<it>it|that|this step)|(?<any>anything))\\s+(?:fails|gets stuck|is stuck|can'?t finish|cannot finish|escalates|goes wrong)\\s*,?\\s*(?<action>.+)$`, "is");
const USING = /,?\s+(?:using|with|on)\s+(?<model>(?:open\/)?[a-z][\w.:-]*\d[\w.:-]*)$/i;
const RETRY = /^(?:try again|retry(?: it)?)(?:\s+(?<count>once|twice|(?<n>\d)\s+times))?$/i;
const ASK = /^ask\s+(?:a|an|the)\s+(?<who>manager|admin|owner)(?:\s+what to do)?$/i;
const SKIP = /^(?:skip it|skip the step|skip that step|move on|carry on|continue)$/i;
const STOP = /^(?:stop|stop the run|end the run|give up)$/i;
const LIMIT = rx(`^(?:spend at most|spend no more than|don'?t spend more than|do not spend more than|keep (?:each|every|the) run under|cap (?:each|every) run at)\\s+${MONEY}(?:\\s+(?:per|a|each|on (?:each|a))\\s+run)?$`);

const LINK = /^(?:and then|and|also|next|after that|afterwards?|finally|lastly|first|then|please)\b,?\s+/i;
const JOIN = /(?<then>,?\s+(?:and\s+)?then\s+|;\s*(?:and\s+)?(?:then\s+)?)|,\s*(?:and\s+)?|\s+(?:and|&)\s+/gi;
const STARTS_STEP = rx(`^(?:have|ask|let|get|require|request|wait|pause|send|e-?mail|text|notify|tell|alert|spend|if|(?:after|in)\\s+${COUNT})\\b`);
const GUARD = /^(?:wait|pause|hold|after|once|until|get|require|request|ask|check|make sure|(?:a|an|the)\s+(?:manager|admin|owner)\b)/i;
const MARKER = /^\s*(?:[-*•\u2013]|\(?\d{1,2}[.)]|step\s+\d+\s*[:.)-])\s+/i;
const SAYING = /(?:\b(?:saying|that says|with the (?:message|text|words)|which says)\s*:?\s*|(?<=\w)\s*:\s*(?=["“])|(?<=\w)\s+(?=["“]))(?:["“](?<quoted>[^"”]+)["”]|(?<plain>[^\n]+?)(?=(?<=[.!?])(?:\s|$)|,?\s+(?:and\s+)?then\s|\n|$))/gi;

const SUGGESTIONS = [
  "have the sales agent qualify the lead",
  "have the scheduling agent book a visit",
  "get a manager's approval",
  "get approval from the owner",
  "ask a manager before offering discounts over 10%",
  "ask a manager before issuing refunds over $250",
  "wait 2 days",
  "text them a follow up",
  "email them a follow up",
  "send them a nurture email",
  "send them a thank you",
  "text them an appointment reminder",
  "text them a payment reminder",
  "email the owner a summary",
  "text them saying we got your request",
  "if the lead is qualified, have the scheduling agent book a visit",
  "if the budget is over $5000, get an owner's approval",
  "if the customer is a VIP, email the owner a summary",
  "if it fails, ask a manager",
  "spend at most $1 per run",
];
const STARTS = ["When a new lead arrives", "When a new ticket comes in", "When a new call is received", "When a new email comes in", "When a new message comes in", "When an invoice is overdue", "Every Monday at 9am", "Every weekday at 9am"];
const MAX_PARTS = 40; // "and"s and commas in one sentence, before it's asked to be split up
const NO_TRIGGER = "Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'.";
const CONDITIONS = "'if the lead is qualified', 'if the customer is a VIP' or 'if the budget is over $5,000'";

/** What one clause means, before anything is added to the draft. */
type Read = {
  rule: string;
  text: string;
  step?: Partial<FlowStep>;
  /** The step's id, made unique when it's added. */
  base?: string;
  policy?: [kind: string, role: S["Role"], over: number];
  limit?: number;
  /** Understood, but can't be done as asked. */
  problem?: string;
  /** Left out of a step that was added. */
  note?: { text: string; reason: string };
  warnings?: string[];
};
/** An "if". A gate has no "otherwise": when it isn't true, the run ends there. */
class Branch {
  constructor(
    public step: FlowStep,
    public then: FlowStep[],
    public otherwise: FlowStep[] | null = null,
    public gate = false,
  ) {}
}
type Into = (FlowStep | Branch)[];

const clean = (s: string) => s.trim().replace(/^[.!?;,:]+|[.!?;,:]+$/g, "").trim();
const spaced = (s: string) => s.trim().split(/\s+/).join(" ");
function keyFrom(text: string): string {
  let base = text.toLowerCase().replace(/[^a-z0-9]+/g, "_").replace(/^_+|_+$/g, "");
  if (!/^[a-z]/.test(base)) base = base ? `agent_${base}` : "agent";
  base = base.slice(0, 28).replace(/_+$/, "") || "agent";
  return base.length < 2 ? `${base}_agent` : base;
}

/** What people might call each agent: its name, its key, with or without "agent". */
function agentWords(agents: { key: string; name: string }[]): Map<string, string> {
  const out = new Map<string, string>();
  for (const { key, name } of agents) {
    const n = spaced(name.toLowerCase());
    for (const w of [key, key.replace(/_/g, " "), n, n.replace(/ agent$/, ""), n.replace(/^the /, "")]) if (!out.has(w)) out.set(w, key);
  }
  return out;
}

class Compiler {
  trigger: string | null = null;
  cadence: Cadence | null = null;
  approval: Json = {};
  onFailure: FailurePolicy | null = null;
  limits: Json = {};
  entries: Into = [];
  ids = new Set<string>();
  clauses: S["ClauseMatch"][] = [];
  warnings: string[] = [];
  leftOut: { text: string; reason: string }[] = [];
  /** Message text, held as «0» while clauses are split. */
  quotes: string[] = [];
  /** Left-out waits and approvals the next step ignores. */
  unguarded: { reason: string }[] = [];
  refunds: [role: string, over: number][] = [];
  reads = new Map<string, Read | null>();
  cuts = new Map<string, RegExpExecArray | null>();

  constructor(
    public agents: Map<string, string>,
    public me: string | null,
  ) {}

  words = (text: string) => text.replace(/«(\d+)»/g, (_, n) => this.quotes[Number(n)]);
  saw = (text: string, rule: string | null, step_id: string | null = null) => void this.clauses.push({ text, rule, step_id });
  skip(text: string, reason: string) {
    const left = { text: this.words(clean(text)), reason };
    this.leftOut.push(left);
    if (GUARD.test(left.text)) this.unguarded.push(left);
  }
  /** Leaves a clause out of the draft, and says why. */
  lose(text: string, reason: string) {
    this.saw(this.words(text), null);
    this.skip(text, reason);
  }

  /** The key of the agent these words name, and a warning when the workspace has no such agent. */
  agent(words: string): [key: string, warning: string | null] {
    const w = spaced(words.toLowerCase());
    const known = this.agents.get(w) ?? ROLES[w];
    if (known || !this.agents.size) return [known ?? keyFrom(w), null];
    const close = closest(w, [...this.agents.keys()], 0.75);
    const all = [...new Set(this.agents.values())].sort().join(", ");
    return [keyFrom(w), `There's no ${w} agent yet. ${close ? `Did you mean the ${close} agent? If not, make` : "Make"} one on the Agents page, or use one of: ${all}.`];
  }
  uid(base: string): string {
    let id = base;
    for (let i = 2; this.ids.has(id); i++) id = `${base}_${i}`;
    this.ids.add(id);
    return id;
  }
  agentSteps = () => this.entries.flatMap((e) => (e instanceof Branch ? [...e.then, ...(e.otherwise ?? [])] : [e])).flatMap((s) => (s.type === "parallel" ? s.branches! : [s])).filter((s) => s.type === "agent");
  booked = () => this.agentSteps().some((a) => a.role === "scheduler");

  // ---- reading one clause --------------------------------------------------------------------------------------

  readAgent(t: string): Read | null {
    const m = AGENT.exec(t) ?? AGENT_SHOULD.exec(t);
    let [name, goal] = [m?.groups!.role ?? "", m?.groups!.goal ?? ""];
    if (!m) {
      // "have sales qualify the lead": only for names we know, or every "ask …" would be an agent
      const words = AGENT_BARE.exec(t)?.[1].trim().split(/\s+/) ?? [];
      let n = Math.min(4, words.length - 1);
      while (n > 0 && !this.agents.has(words.slice(0, n).join(" ").toLowerCase()) && !(words.slice(0, n).join(" ").toLowerCase() in ROLES)) n--;
      if (n < 1) return null;
      [name, goal] = [words.slice(0, n).join(" "), words.slice(n).join(" ").replace(/^agent /, "").replace(/^to /, "")];
      if (!goal || /^(?:rep|reps|team|person|people|staff|manager|department|lead|guy)\b/i.test(goal)) return null; // "our sales rep" is a person, not the sales agent
    }
    if (/^and\b/i.test(goal)) return null;
    const [role, warning] = this.agent(name);
    const warnings = warning ? [warning] : [];
    goal = clean(goal);
    const using = USING.exec(goal);
    let model = using?.groups!.model;
    if (using) goal = clean(goal.slice(0, using.index));
    if (model && !knownModel(model)) {
      warnings.push(`Unknown model '${model}' — the agent's own model will be used.`);
      model = undefined;
    }
    if (this.me && /\bme\b/i.test(goal)) goal += ` (me: ${this.me})`; // the agent has no other way to know who wrote this
    return { rule: "agent", text: t, step: { type: "agent", role, goal: capital(this.words(goal)), ...(model && { model }) }, base: role, warnings };
  }

  readTogether(t: string): Read | null {
    const m = TOGETHER.exec(t)?.groups;
    if (!m) return null;
    const goal = clean(m.goal.replace(/,?\s*\b(?:at the same time|at once|together|in parallel|simultaneously)\b/gi, ""));
    const named = [...m.who.matchAll(rx(`the\\s+(${NAME})\\s+agent`, "gi"))].map((x) => this.agent(x[1]));
    const roles = named.map(([role]) => role);
    if (!goal || new Set(roles).size !== roles.length || roles.length < 2 || roles.length > 5) return null;
    const branches = roles.map((role) => ({ type: "agent", role, goal: capital(this.words(goal)) }) as FlowStep);
    return { rule: "parallel", text: t, step: { type: "parallel", branches }, base: "together", warnings: named.flatMap(([, w]) => w ?? []) };
  }

  readApproval(t: string): Read | null {
    for (const pattern of APPROVALS) {
      const m = pattern.exec(t)?.groups;
      if (!m) continue;
      const who = (m.who ?? "manager").toLowerCase();
      const what = clean(m.what ?? "");
      const about = what && !["it", "this", "that"].includes(what.toLowerCase()) ? ` ${(m.link ?? "for").toLowerCase()} ${what}` : "";
      return { rule: "approval", text: t, step: { type: "approval", description: `${who === "operator" ? "Manager" : capital(who)} approval${about}`, min_role: APPROVER[who] }, base: "approval" };
    }
    return APPROVAL_OTHER.test(t) ? { rule: "approval", text: t, problem: "Requests go to a role, not one person. Say 'get an owner's approval', for example." } : null;
  }

  readPolicy(t: string): Read | null {
    for (const pattern of POLICIES) {
      const m = pattern.exec(t)?.groups;
      if (!m) continue;
      const who = m.who ?? m.who2 ?? m.who3;
      const least = m.least ?? m.ormore;
      const n = rx(MONEY).exec(m.over ?? least ?? "0")!;
      const value = money(n[1], n[2]);
      return { rule: "policy", text: t, policy: [m.kind.toLowerCase(), APPROVER[who.toLowerCase()], least ? Number((value - 0.01).toFixed(2)) : value] }; // rules fire above their line, so "$200 or more" is "over $199.99"
    }
    return null;
  }

  readWait(t: string, time: string): Read {
    const n = seconds(time);
    if (n > MAX_WAIT) return { rule: "wait", text: t, problem: "The longest wait is 30 days." };
    if (n < 1) return { rule: "wait", text: t, problem: "A wait has to be at least a minute." };
    return { rule: "wait", text: t, step: { type: "wait", seconds: n }, base: "wait" };
  }

  /** What one clause means, or null when it isn't a phrase we know. Changes nothing. */
  read(text: string): Read | null {
    const t = clean(text);
    const key = `${this.booked()} ${t}`; // the one thing earlier steps change about a clause
    if (!this.reads.has(key)) this.reads.set(key, this.readClause(t));
    return this.reads.get(key)!;
  }

  readClause(t: string): Read | null {
    const got = this.readTogether(t) ?? this.readPolicy(t) ?? this.readApproval(t) ?? this.readAgent(t);
    if (got) return got;
    let m = WAIT.exec(t);
    if (m) return this.readWait(t, m.groups!.time);
    if ((m = LIMIT.exec(t))) {
      const limit = money(m[1], m[2]);
      return { rule: "limit", text: t, limit, problem: limit > 0 ? undefined : "A spending limit has to be more than $0." };
    }
    const msg = message(t, this.quotes, this.me, this.trigger, this.booked());
    if (!msg) return null;
    const note = msg.extra ? { text: this.words(msg.extra), reason: "The ready-made message doesn't say that. Write it yourself with 'saying …'." } : undefined;
    return { rule: "notify", text: t, step: msg.step, base: `notify_${msg.step.channel}`, problem: msg.why, note };
  }

  // ---- splitting a sentence ------------------------------------------------------------------------------------

  nextCut(text: string): RegExpExecArray | null {
    const key = `${this.booked()} ${text}`;
    if (!this.cuts.has(key)) this.cuts.set(key, this.findCut(text));
    return this.cuts.get(key)!;
  }

  /** Where the next clause starts. "qualify the lead and propose a quote" is one agent's goal; "qualify the lead and wait 2 days" is two steps. */
  findCut(text: string): RegExpExecArray | null {
    const together = TOGETHER.exec(text);
    const start = together ? text.length - together.groups!.goal.length : 0;
    for (const m of text.matchAll(JOIN)) {
      if (m.index < Math.max(start, 1)) continue;
      const [head, tail] = [clean(text.slice(0, m.index)), text.slice(m.index + m[0].length)];
      if (!clean(tail) || !head) continue;
      if (/^if\b/i.test(tail)) return m;
      const first = this.first(tail);
      const got = this.read(first) ?? this.readWhen(first);
      const before = this.read(head)?.rule;
      if (before === "agent" || before === "parallel") {
        // The rest stays in the agent's goal, word for word, unless it's clearly a step of its own.
        if (got && (!got.problem || got.rule !== "notify")) return m;
      } else if (m.groups!.then || got || STARTS_STEP.test(tail)) return m;
    }
    return null;
  }

  first(text: string): string {
    const cut = this.nextCut(text);
    return cut ? text.slice(0, cut.index) : text;
  }

  /** The step inside "text them a follow up in 3 days" or "after 2 days text them …". */
  readWhen(text: string): Read | null {
    const t = clean(text);
    const after = AFTER.exec(t)?.groups;
    if (after) return !after.rest || this.read(after.rest) ? { rule: "wait", text, step: { type: "wait" } } : null;
    const m = (IN_A_WHILE.exec(t) ?? ONLY_IF.exec(t))?.groups;
    const got = m ? this.read(m.head) : null;
    return got?.rule === "agent" ? null : got;
  }

  // ---- adding to the draft -------------------------------------------------------------------------------------

  /** Adds one understood clause to `into`: the workflow, or a branch when `inside` an "if". */
  add(read: Read, into: Into, inside = into !== this.entries) {
    this.warnings.push(...(read.warnings ?? []));
    const said = this.words(read.text);
    if (read.problem) return this.lose(read.text, read.problem);
    if (read.policy || read.limit !== undefined) {
      if (inside) return this.lose(read.text, "A rule like this covers every run, so it can't sit inside an 'if'. Give it its own sentence.");
      if (read.limit !== undefined) this.limits.max_cost_usd = read.limit;
      else if (!this.policy(...read.policy!)) return this.lose(read.text, "The workflow already has a rule for that, and it can hold one line per role.");
      return this.saw(said, read.rule);
    }
    const step = { id: this.uid(read.base!), ...read.step } as FlowStep;
    if (step.type === "parallel") step.branches = step.branches!.map((b) => ({ ...b, id: this.uid(b.role!) }));
    this.saw(said, read.rule, step.id);
    for (const x of this.unguarded) x.reason += ` Without it, '${said}' happens straight away.`;
    this.unguarded = [];
    into.push(step);
    if (read.note) this.leftOut.push(read.note);
  }

  policy(kind: string, role: S["Role"], over: number): boolean {
    if (kind === "discount") {
      if ("discount_pct_over" in this.approval) return false;
      this.approval.discount_pct_over = over;
      if (role !== "operator") this.approval.discount_role = role;
      return true;
    }
    if (!this.refunds.length) {
      this.refunds.push([role, over]);
      this.approval.refund_usd_over = over;
      if (role !== "operator") this.approval.refund_role = role;
      return true;
    }
    // "a manager over $50, an admin over $500" is the one pair the rules can hold.
    const lines = Object.fromEntries([...this.refunds, [role, over]]);
    if (this.refunds.length > 1 || lines.operator === undefined || lines.admin === undefined || lines.operator >= lines.admin) return false;
    this.refunds.push([role, over]);
    Object.assign(this.approval, { refund_usd_over: lines.operator, admin_refund_usd_over: lines.admin });
    delete this.approval.refund_role;
    return true;
  }

  waitThen = (said: string, time: string, into: Into) => this.add(this.readWait(clean(said), time), into);

  /** Adds one clause: a step, a rule, a step with a condition or a delay, or a note that it was left out. */
  clause(text: string, into: Into) {
    const t = clean(text);
    if (!t) return;
    const after = AFTER.exec(t)?.groups;
    if (after) {
      const rest = clean(after.rest);
      this.waitThen(t.slice(0, t.length - after.rest.length), after.time ?? after.later, into);
      if (rest) this.steps(rest, into);
      return;
    }
    const only = ONLY_IF.exec(t)?.groups;
    const head = only ? this.read(only.head) : null;
    if (only && head && !/\b(?:check|see|ask(?: them)?|find out|know|decide|verify|confirm|determine|tell)$/i.test(only.head)) {
      const cond = condition(clean(only.cond), this.trigger);
      if (cond && into === this.entries && head.step) {
        const branch = this.branch(cond, only.cond);
        const steps: FlowStep[] = [];
        this.add(head, steps, true);
        this.entries.push(only.kw.toLowerCase() === "unless" ? new Branch(branch, [], steps) : new Branch(branch, steps));
        return;
      }
      // An agent can weigh the words itself; a message can't.
      if (head.rule !== "agent" && head.rule !== "parallel") return this.lose(t, `Didn't understand the condition '${this.words(clean(only.cond))}', so the whole thing was left out. Try ${CONDITIONS}.`);
    }
    const soon = IN_A_WHILE.exec(t)?.groups;
    const later = soon ? this.read(soon.head) : null;
    if (soon && later?.rule === "notify") {
      this.waitThen(t.slice(soon.head.length), soon.time ?? soon.later, into);
      return this.add(later, into);
    }
    const read = this.read(t);
    if (read) return this.add(read, into);
    const said = this.words(t);
    this.lose(t, `Didn't understand: '${said}' — it was not added.${suggest(said)}`);
  }

  /** Every clause of a sentence, in order. */
  steps(text: string, into: Into) {
    for (let rest = clean(text).replace(LINK, ""); rest; rest = clean(rest).replace(LINK, "")) {
      if (/^if\b/i.test(rest)) return this.if(rest, into);
      const cut = this.nextCut(rest);
      this.clause(cut ? rest.slice(0, cut.index) : rest, into);
      rest = cut ? rest.slice(cut.index + cut[0].length) : "";
    }
  }

  // ---- failures and conditions ---------------------------------------------------------------------------------

  /** "If the support agent gets stuck, ask a manager." True if the sentence was handled. */
  failure(t: string): boolean {
    const m = FAILURE.exec(t)?.groups;
    if (!m) return false;
    const policy = whenItFails(m.action);
    const said = this.words(t);
    if (!policy) {
      this.lose(t, `Didn't understand what to do when it fails: '${this.words(clean(m.action))}' — try 'ask a manager', 'try again once', 'skip it' or 'stop'.`);
      return true;
    }
    if (m.any) {
      this.onFailure = policy;
      this.saw(said, "on_failure");
      return true;
    }
    let agents = this.agentSteps();
    if (m.role) {
      const [role, warning] = this.agent(m.role);
      if (warning) this.warnings.push(warning);
      agents = agents.filter((a) => a.role === role);
    }
    const target = agents.pop();
    if (!target) this.lose(t, `'${said}' has no earlier step for ${m.role ? `the ${m.role.toLowerCase()} agent` : "an agent"} to apply to, so it was not added.`);
    else {
      target.on_failure = policy;
      this.saw(said, "on_failure", target.id);
    }
    return true;
  }

  branch([expr, key]: Cond, said: string): FlowStep {
    const id = this.uid(`check_${key}`);
    this.saw(clean(said), "condition", id);
    return { id, type: "condition", if: expr };
  }

  /** "If the lead is qualified, <steps>, otherwise <steps>." The whole sentence hangs on the condition. */
  if(text: string, into: Into) {
    const t = clean(text);
    if (this.failure(t)) return;
    if (into !== this.entries) return this.lose(t, "An 'if' inside an 'if' can't be drafted from words. Add it in the step editor.");
    const body = t.replace(/^(?:if|when|whenever)\s+/i, "");
    let found: { cond: Cond; said: string; rest: string } | null = null;
    for (const m of body.matchAll(/,\s*(?:then\s+)?|\s+then\s+|:\s*|\s+(?=(?:have|ask|get|send|text|email|wait)\s)/gi)) {
      const said = body.slice(0, m.index);
      const cond = condition(clean(said), this.trigger);
      if (cond) {
        found = { cond, said, rest: body.slice(m.index + m[0].length) };
        break;
      }
    }
    if (!found) return this.lose(t, `Didn't understand the condition '${this.words(clean(body.split(/,|\s+then\s+/)[0]))}' — try ${CONDITIONS}.`);
    const branch = new Branch(this.branch(found.cond, found.said), []);
    const not = IF_NOT.exec(found.rest);
    const before = this.leftOut.length;
    this.steps(not ? found.rest.slice(0, not.index) : found.rest, branch.then);
    if (not) this.steps(found.rest.slice(not.index + not[0].length), (branch.otherwise = []));
    if (branch.then.length || branch.otherwise?.length || this.leftOut.length === before) this.entries.push(branch);
  }

  /** A sentence of its own: "Otherwise, send them a nurture email." */
  otherwise(body: string): boolean {
    const m = /^(?:otherwise|if not|or else|else)\b\s*,?\s*/i.exec(body);
    if (!m) return false;
    const last = this.entries[this.entries.length - 1];
    const rest = body.slice(m[0].length);
    if (last instanceof Branch && !last.otherwise && !last.gate && clean(rest)) this.steps(rest, (last.otherwise = []));
    else this.lose(body, "'Otherwise' needs an 'if …' just before it.");
    return true;
  }

  // ---- the first sentence --------------------------------------------------------------------------------------

  /** Reads the trigger off the first sentence. Returns the rest of it, or null when there's no trigger. */
  start(body: string): string | null {
    const got = triggerEvent(body);
    const time = got ? null : timetable(body);
    if (!got && !time) return null;
    const rest = (got ?? time)!.rest;
    this.trigger = (got ?? time)!.event;
    this.cadence = time?.cadence ?? null;
    this.saw(time?.said ?? body.slice(0, body.length - rest.length).replace(/^[ ,:]+|[ ,:]+$/g, ""), "trigger");
    if (got?.how) this.skip(got.how, "It starts as soon as an invoice is marked overdue, however late it is.");
    for (const [words, reason] of time?.problems ?? []) this.skip(words, reason);
    if (!clean(rest) || /^\s*[,:.\-\u2013\u2014]/.test(rest) || STARTS_STEP.test(rest.trim())) return clean(rest);
    // "… and the budget is over $10,000, …" or "… from our website, …": more about when it starts.
    const comma = rest.indexOf(",");
    const [more, after] = comma < 0 ? [rest, ""] : [rest.slice(0, comma), rest.slice(comma + 1)];
    const said = /^\s+(?:and|if|where)\s+(.+)$/i.exec(more)?.[1] ?? more.replace(/^\s+with\s+(?:an?\s+)?(budget|amount)\s+(?:of\s+)?/i, "the $1 is ");
    const cond = comma < 0 ? null : condition(clean(said), this.trigger);
    if (cond) {
      if (IF_NOT.test(after)) return `if ${clean(said)}, ${clean(after)}`; // with an "otherwise" it's an ordinary "if"
      this.entries.push(new Branch(this.branch(cond, clean(said)), [], null, true));
      return clean(after);
    }
    if (comma < 0) return clean(rest).replace(LINK, "");
    this.skip(more, this.cadence ? "I couldn't read this part of the timetable. Times are in the workspace's own time zone." : "It will start every time. The only things I can narrow it by are the budget and the amount.");
    return clean(after);
  }

  noTrigger(body: string): string {
    let first = body.split(/[,:]/)[0].trim();
    if (first.length > 100) first = `${first.slice(0, 100).trimEnd()}…`;
    const close = closest(first.toLowerCase(), STARTS.map((s) => s.toLowerCase()), 0.8);
    if (close) return `Missing trigger — did you mean '${STARTS.find((s) => s.toLowerCase() === close)}'?`;
    if (/^(?:when|whenever|once|as soon as|if)\b/i.test(body)) return `I can't start a workflow on '${this.words(first)}'. It can start when a new lead, ticket, call, email or message comes in, when an invoice is overdue, or at set times ('Every Monday at 9am').`;
    return NO_TRIGGER;
  }

  sentences(text: string): string[] {
    const plain = text.replace(/[«»]/g, '"').replace(/\u2019/g, "'").replace(/\b([ap])\.\s?m\b\.?/gi, "$1m"); // "9 a.m." isn't a full stop
    return plain.split(/\r\n|[\n\r\v\f\u2028\u2029]/).flatMap((raw) =>
      raw
        .replace(MARKER, "")
        .replace(/(?<=[:.;,])\s+\(?\d{1,2}[.)]\s+(?=[a-z])/gi, " ") // "… arrives: 1) have …"
        .replace(SAYING, (...args) => {
          const { quoted, plain: said } = args[args.length - 1] as Record<string, string>;
          const words = (quoted ?? said).trim();
          // The full stop inside the message also ends the sentence; without it the next one would be swallowed.
          return ` saying «${this.quotes.push(capital(words)) - 1}»${/[.!?]$/.test(words) ? "." : ""}`;
        })
        .replace(/(\d),(\d{3})\b/g, "$1$2") // 5,000 → 5000 so commas only separate clauses
        .split(/(?<=[.!?;])\s+/)
        .map((s) => s.trim())
        .filter(clean),
    );
  }

  /** The steps in order, with each "if" pointing at its branches and at whatever comes after it. */
  assemble(): FlowStep[] {
    return this.entries.flatMap((entry, i) => {
      if (!(entry instanceof Branch)) return [entry];
      const later = this.entries[i + 1];
      const after = !later ? "end" : later instanceof Branch ? later.step.id : later.id;
      const { step, then, otherwise, gate } = entry;
      const last = (steps: FlowStep[]) => steps.map((s, n) => (n === steps.length - 1 ? { ...s, next: after } : s));
      return [{ ...step, then: then[0]?.id ?? after, else: otherwise?.[0]?.id ?? (gate ? "end" : after) }, ...last(then), ...last(otherwise ?? [])];
    });
  }

  compile(text: string): S["DraftOut"] {
    let error: string | null = null;
    const sentences = this.sentences(text);
    for (const [i, sentence] of sentences.entries()) {
      let body = clean(sentence);
      if ((body.match(JOIN) ?? []).length > MAX_PARTS) {
        const reason = "That sentence has too many parts to follow. Split it into shorter ones.";
        this.lose(body, reason);
        if (!i) error = reason;
        continue;
      }
      if (!i) {
        const started = this.start(body);
        if (started === null) error = this.noTrigger(body);
        else body = started;
      } else if (triggerEvent(body) || (this.trigger && /^every\b/i.test(body) && timetable(body))) {
        this.lose(sentences.slice(i).join(" "), "A workflow starts one way. Make a second workflow for this.");
        break;
      }
      if (!body || this.otherwise(body)) continue;
      const when = /^when(?:ever)?\s+(.+?),\s/i.exec(body);
      if (when && condition(clean(when[1]), this.trigger)) this.if(body, this.entries); // "When the lead is qualified, …"
      else this.steps(body, this.entries);
    }

    const out = { definition: null, warnings: [...this.warnings, ...this.leftOut.map((x) => x.reason)], errors: [] as string[], clauses: this.clauses, left_out: [] as S["DraftOut"]["left_out"], findings: [], explanation: [] };
    if (!this.trigger) return { ...out, errors: [error ?? NO_TRIGGER] };
    out.left_out = this.leftOut;
    const steps = this.assemble();
    if (steps.every((s) => s.type === "condition")) return { ...out, errors: ["Trigger found but no steps — add something like 'have the sales agent …'."] };
    const policies = { approval: this.approval, ...(this.onFailure && { on_failure: this.onFailure }), limits: this.limits };
    const trigger = { event: this.trigger, ...(this.cadence && { cadence: this.cadence }) };
    const { definition, errors } = readDefinition({ name: `${EVENT_NAMES[this.trigger]} workflow`, trigger, steps, policies } satisfies Definition);
    return { ...out, definition: definition as unknown as S["DraftOut"]["definition"], errors };
  }
}

function suggest(text: string): string {
  if (/^(?:never|don'?t|do not|no)\b/i.test(text)) return " A workflow can't hold a 'never': put it in the agent's instructions, or take the tool away from it."; // never suggest the thing they ruled out
  const close = closest(text.toLowerCase(), SUGGESTIONS, 0.6);
  return close ? ` The closest I know is '${close}'.` : "";
}

/** "try again twice, then ask a manager" */
function whenItFails(action: string): FailurePolicy | null {
  const policy: FailurePolicy = { then: "stop", retries: 0, goto: null, ask_role: "operator" };
  for (const part of clean(action).split(/,?\s+(?:and\s+)?then\s+|,\s*/).filter(Boolean).map(clean)) {
    const again = RETRY.exec(part)?.groups;
    const ask = ASK.exec(part)?.groups;
    if (again) policy.retries = Math.min(3, again.count?.toLowerCase() === "twice" ? 2 : Number(again.n ?? 1));
    else if (ask) Object.assign(policy, { then: "ask", ask_role: APPROVER[ask.who.toLowerCase()] });
    else if (SKIP.test(part)) policy.then = "skip";
    else if (STOP.test(part)) policy.then = "stop";
    else return null;
  }
  return policy;
}

/** The event, the words after it, and words about how overdue an invoice is. */
function triggerEvent(body: string): { event: string; rest: string; how?: string } | null {
  for (const pattern of TRIGGERS) {
    const m = pattern.exec(body)?.groups;
    if (m) return { event: NOUN_EVENTS[m.noun.toLowerCase()], rest: m.rest };
  }
  const m = TRIGGER_INVOICE.exec(body)?.groups;
  return m ? { event: "invoice.overdue", rest: m.rest, how: m.how } : null;
}

/** `me` is the address of the person writing, for "email me …". */
export function draft(text: string, agents: { key: string; name: string }[], me: string | null): S["DraftOut"] {
  if (!text.trim()) return { definition: null, warnings: [], errors: ["Describe the workflow in a sentence or two — start with 'When …'."], clauses: [], left_out: [], findings: [], explanation: [] };
  return new Compiler(agentWords(agents), me).compile(text);
}
