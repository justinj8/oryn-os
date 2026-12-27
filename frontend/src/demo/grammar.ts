/**
 * Turning plain sentences into a workflow: a port of backend/oryn/builder/grammar.py, which lists every phrase it knows.
 * It keeps the same names and order. Each part of a description becomes a step, a rule or a timetable, or comes back in
 * `left_out` with the reason: nothing is dropped silently, and nothing is added that the words don't say.
 *
 * __tests__/builder.test.ts holds it to answers recorded from the real one.
 */
import type { S } from "@/api/client";
import { APPROVER, aboutMoney, advice, adviceOnly, alreadyDoes, asked, cannotRead, isWork, moneyRules, onceApproved, oneAction, onePerson, roleOf, titleOf, type Asked, type MoneyRule } from "./asked";
import type { Cadence } from "./cadence";
import { closest } from "./closest";
import { read as readDefinition } from "./definitions";
import type { Definition, FailurePolicy, FlowStep } from "./flow";
import { knownModel } from "./models";
import { CHECK_IN, COUNT, DURATION, MAX_WAIT, MONEY, NAMED, capital, condition, message, money, seconds, timetable, type Cond } from "./phrases";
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
/** Who such work usually goes to; a schedule's goes to reporting. */
const USUAL_AGENT: Record<string, string> = { "lead.created": "sales", "ticket.created": "support", "invoice.overdue": "ops", "call.received": "support", "email.received": "support", "message.received": "support" };
const NOUN_EVENTS: Record<string, string> = { lead: "lead.created", ticket: "ticket.created", call: "call.received", email: "email.received", message: "message.received", text: "message.received" };
const ROLES: Record<string, string> = { sales: "sales", support: "support", scheduling: "scheduler", scheduler: "scheduler", reporting: "reporting", ops: "ops", operations: "ops", billing: "ops" };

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

const WAIT = rx(`^(?:wait|pause|hold(?: off)?)\\s+(?:for\\s+)?(?<time>${DURATION})$`);
const AFTER = rx(`^(?:(?:after|in)\\s+(?<time>${DURATION})|(?<later>${DURATION})\\s+(?:later|after that))\\b,?\\s*(?<rest>.*)$`, "is");
const IN_A_WHILE = rx(`^(?<head>.+?),?\\s+(?:(?:after|in)\\s+(?<time>${DURATION})|(?<later>${DURATION})\\s+later)$`, "is");
const FAILURE = rx(
  `^if\\s+(?:(?<some>they|both(?:\\s+of\\s+them)?|(?:either|one|any)(?:\\s+(?:agent|step)|\\s+of\\s+(?:them|those|the\\s+\\w+))?)|(?:the\\s+)?(?<role>${NAME})\\s+agent|(?<it>it|that|this step)|(?<any>anything))\\s+` +
    "(?:fails?|gets? stuck|(?:is|are) stuck|can'?t finish|cannot finish|escalates?|goes wrong)\\s*,?\\s*(?<action>.+)$",
  "is",
);
const USING = /,?\s+(?:using|with|on)\s+(?<model>(?:open\/)?[a-z][\w.:-]*\d[\w.:-]*)$/i;
const RETRY = /^(?:try again|retry(?: it)?)(?:\s+(?<count>once|twice|(?<n>\d)\s+times))?$/i;
const ASK = /^ask\s+(?:a|an|the)\s+(?<who>manager|admin|owner)(?:\s+what to do)?$/i;
const SKIP = /^(?:skip it|skip the step|skip that step|move on|carry on|continue)$/i;
const HERE = "(?:\\s+it)?\\s+(?:there|here|the (?:run|workflow))";
const STOP = rx(`^(?:stop(?:${HERE})?|(?:end|finish)${HERE}|give up)$`);
const NOTHING = /^(?:do nothing|don'?t do anything|do not do anything)(?:\s+(?:else|more))?$/i;
const AMOUNT = /\b(?:over|above|under|below|more than|less than|at least|of|up to)\s+\$?\d[\d.]*\s*[k%]?.*$/i;
const LIMIT = rx(`^(?:spend at most|spend no more than|don'?t spend more than|do not spend more than|keep (?:each|every|the) run under|cap (?:each|every) run at)\\s+${MONEY}(?:\\s+(?:per|a|each|on (?:each|a))\\s+run)?$`);

const LINK = /^(?:and then|and|but|also|next|after that|afterwards?|finally|lastly|first|then|please)\b,?\s+/i;
const JOIN = /(?<then>,?\s+(?:and\s+)?then\s+|;\s*(?:and\s+)?(?:then\s+)?)|,\s*(?:(?:and|but)\s+)?|\s+(?:and|but|&)\s+|(?<bare>(?<=»)\s+)/gi; // the last is 'text them "Thanks" wait 2 days'
const STARTS_STEP = rx(`^(?:have|ask|let|get|require|request|wait|pause|send|e-?mail|text|notify|tell|alert|spend|if|(?:after|in)\\s+${COUNT})\\b`);
const GUARD = /^(?:wait|pause|hold|after|once|until|get|require|request|ask|check|make sure|(?:a|an|the)\s+(?:manager|admin|owner)\b)/i;
const MARKER = /^\s*(?:[-*•\u2013]|\(?\d{1,2}[.)]|step\s+\d+\s*[:.)-])\s+/i;
const SAYING = /(?:\b(?:saying|that says|with the (?:message|text|words)|which says)\s*:?\s*|(?<=\w)\s*:\s*(?=["“])|(?<=\w)\s+(?=["“]))(?:["“](?<quoted>[^"”]+)["”]|['\u2018](?<single>[^\n]+?)'(?!\w)|(?<plain>[^\n]+?)(?=(?<=[.!?])(?:\s|$)|,?\s+(?:and\s+)?then\s|\n|$))/gi;

const WORDS_IF = /^,?\s+(?:unless|but only if|only if|if|as long as)\s+(?<cond>.+)/is;
const TO_THEM = /\b(?:you|yours?|us|we|our)\b/i; // talking to the customer, not to the builder
const PROMISE = /\b(?:\w+'ll|will|can|could|would|please|to)\b[^,.;]*$/i; // "we'll check and …"
const IS_WHEN = /\b(?:is|are|'s|'re|be|due|you)$/i; // "your visit is in 2 days"
const THOUSANDS = /(?<=\d),(?=\d{3}\b)/g;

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
/** Not a step: it ends the branch it's in, and `assemble` takes it out. */
const ENDS = { id: "end", type: "stop" } as unknown as FlowStep;
const ends = (step?: FlowStep | Branch) => step === ENDS;
const MAX_PARTS = 40; // "and"s and commas in one sentence, before it's asked to be split up
const AFTER_STOP = "This comes after 'stop', and the run has ended by then. Put it before 'stop', or in a sentence of its own if it's for the runs that go on.";
const COVERS_EVERY_RUN = "A rule like this covers every run, so it can't sit inside an 'if'. Give it its own sentence.";
const IN_AN_IF = "An 'if' inside an 'if' can't be drafted from words. Add it in the step editor.";
const ONLY_IN_AN_IF = "The run goes on to the next step. To end some runs early, put it in an 'if', like 'if the lead isn't qualified, stop'.";
const NO_TRIGGER = "Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'.";
const CONDITIONS = "'if the lead is qualified', 'if the customer is a VIP' or 'if the budget is over $5,000'";

/** Something the person asked for that the draft doesn't do: their words, and why. */
type Left = { text: string; reason: string };
/** What one clause means, before anything is added to the draft. */
type Read = {
  rule: string;
  text: string;
  step?: Partial<FlowStep>;
  /** The step's id, made unique when it's added. */
  base?: string;
  /** An approval step, and what it is about. */
  ask?: Asked;
  /** Who approves which refunds and discounts. */
  policies?: MoneyRule[];
  limit?: number;
  /** Understood, but can't be done as asked. */
  problem?: string;
  /** Left out of a step that was added. */
  notes?: Left[];
  warnings?: string[];
};
/** An "if". A gate has no "otherwise": when it isn't true, the run ends there. */
class Branch {
  constructor(
    public step: FlowStep,
    public then: FlowStep[],
    public otherwise: FlowStep[] | null = null,
    public gate = false,
    /** Said as "unless": the steps it leads with are the ones in `otherwise`. */
    public unless = false,
  ) {}
}
type Into = (FlowStep | Branch)[];
const goalOf = (step: Partial<FlowStep>) => (step.type === "notify" ? (step.channel === "email" ? "email them" : "text them") : (step.goal ?? ""));
/** Whether a yes said after a step can still go in front of it. Work an agent does in one go can't be split. */
const canWaitForAYes = (step: Partial<FlowStep>) => (step.type !== "agent" && step.type !== "parallel") || isOneAction(step);
const isOneAction = (step: Partial<FlowStep>) => step.type === "notify" || (step.type === "agent" && oneAction(step.goal!));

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
  leftOut: Left[] = [];
  /** Message text, held as «0» while clauses are split. */
  quotes: string[] = [];
  /** The same, as it was typed: 'saying "Thanks!"'. */
  typed: string[] = [];
  /** Left-out waits and approvals the next step ignores. */
  unguarded: Left[] = [];
  /** A "stop" outside an "if", until something follows it. */
  stopped: string | null = null;
  /** Whether the clause being read starts its sentence, and whether the sentence goes on after it. */
  leads = true;
  more = false;
  refunds: [role: string, over: number][] = [];
  reads = new Map<string, Read | null>();
  cuts = new Map<string, RegExpExecArray | null>();

  constructor(
    public agents: Map<string, string>,
    public me: string | null,
  ) {}

  words = (text: string) => text.replace(/saying «(\d+)»/g, (_, n) => this.typed[Number(n)]);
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
  /** Every step so far; with `into`, only the ones that can have run before a step added there. */
  allSteps(into?: Into): FlowStep[] {
    const out = this.entries.flatMap((e) => (!(e instanceof Branch) ? [e] : into && (into === e.then || into === e.otherwise) ? [] : [...e.then, ...(e.otherwise ?? [])]));
    if (into && into !== this.entries) out.push(...(into as FlowStep[]).filter((s) => !out.includes(s))); // a branch still being read
    return out;
  }
  agentSteps = (into?: Into) => this.allSteps(into).flatMap((s) => (s.type === "parallel" ? s.branches! : [s])).filter((s) => s.type === "agent");
  booked = () => this.agentSteps().some((a) => a.role === "scheduler");

  /** How to ask for work that didn't say who does it. The agent named is one the workspace has. */
  giveToAnAgent(text: string): string {
    if (!isWork(text)) return "";
    const [usual, has] = [USUAL_AGENT[this.trigger ?? ""] ?? "reporting", [...this.agents.values()]];
    const who = has.length && !has.includes(usual) ? has[0] : usual;
    return ` If an agent should do it, say which: 'have the ${who === "ops" ? "billing" : who.replace(/_/g, " ")} agent ${text.slice(0, 1).toLowerCase()}${text.slice(1)}'.`;
  }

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
    const ask = asked(t);
    if (!ask) return onePerson(t) ? { rule: "approval", text: t, problem: "Requests go to a role, not one person. Say 'get an owner's approval', for example." } : null;
    if (!aboutMoney(ask.what)) return this.approvalStep(t, ask);
    const policies = moneyRules(ask); // a rule every agent is held to, never a step
    return policies ? { rule: "policy", text: t, policies } : { rule: "policy", text: t, problem: cannotRead(ask) };
  }

  approvalStep(t: string, ask: Asked): Read {
    const about = ask.what && !["it", "this", "that"].includes(ask.what.toLowerCase()) ? ` ${ask.link} ${ask.what}` : "";
    const amount = AMOUNT.exec(ask.what)?.[0].trim();
    const notes = amount
      ? [{ text: amount, reason: "An approval step asks every time: it can't look at an amount. To ask only for some, put it in an 'if', like 'if the budget is over $5,000, get the owner's approval'." }]
      : [];
    return { rule: "approval", text: t, step: { type: "approval", description: `${titleOf(ask)} approval${about}`, min_role: roleOf(ask) }, base: "approval", ask, notes };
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
    const got = this.readTogether(t) ?? this.readApproval(t) ?? this.readAgent(t);
    if (got) return got;
    if (STOP.test(t) || NOTHING.test(t)) return { rule: "stop", text: t, step: ENDS };
    let m = WAIT.exec(t);
    if (m) return this.readWait(t, m.groups!.time);
    if ((m = LIMIT.exec(t))) {
      const limit = money(m[1], m[2]);
      return { rule: "limit", text: t, limit, problem: limit > 0 ? undefined : "A spending limit has to be more than $0." };
    }
    const msg = message(t, this.quotes, this.me, this.trigger, this.booked());
    if (!msg) return null;
    const why = "message" in msg.step ? "The message goes out once, just as you wrote it, so this changes nothing." : "The ready-made message doesn't say that. Write it yourself with 'saying …'.";
    const problem = msg.unknown ? msg.why! + this.giveToAnAgent(this.words(t)) : msg.why;
    return { rule: "notify", text: t, step: msg.step.type && msg.step, base: `notify_${msg.step.channel}`, problem, notes: msg.extra ? [{ text: this.words(msg.extra), reason: why }] : [] };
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
      if (m.groups!.bare) {
        const got = this.read(this.first(tail));
        if (got && !got.problem) return m;
        continue;
      }
      if (/^if\b/i.test(tail) || this.askedFirst(tail)) return m;
      const first = this.first(tail);
      let got = this.read(first);
      if (!got || got.problem) got = this.readWhen(first) ?? got;
      const before = this.read(head)?.rule;
      if (before === "agent" || before === "parallel") {
        // The rest stays in the agent's goal, word for word, unless it's clearly a step of its own.
        if (CHECK_IN.test(clean(first))) continue; // "call them and follow up with them" is all the agent's work
        if (got && (!got.problem || got.rule !== "notify")) return m;
      } else if (m.groups!.then || got || STARTS_STEP.test(tail)) return m;
    }
    return null;
  }

  /** "before booking, get a manager's approval" → "get a manager's approval before booking". */
  askedFirst(text: string): string | null {
    const m = /^before\s+(?<what>[^,]+),\s*(?<ask>.+)$/is.exec(text)?.groups;
    if (!m) return null;
    const ask = clean(this.first(m.ask));
    const said = `${ask} before ${m.what}`;
    return asked(ask)?.what || !asked(said) ? null : said + m.ask.slice(ask.length);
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
    const soon = IN_A_WHILE.exec(t)?.groups;
    const later = soon ? this.read(soon.head) : null;
    if (later) return later.rule === "agent" ? null : later;
    const only = ONLY_IF.exec(t)?.groups;
    const got = only ? this.read(only.head) : null;
    if (!got || got.rule === "agent" || (got.rule === "notify" && !condition(clean(only!.cond), this.trigger))) return null; // an agent before it can weigh the words itself
    return got;
  }

  // ---- adding to the draft -------------------------------------------------------------------------------------

  /** Adds one understood clause to `into`: the workflow, or a branch when `inside` an "if". */
  add(read: Read, into: Into, inside = into !== this.entries) {
    this.warnings.push(...(read.warnings ?? []));
    const said = this.words(read.text);
    if (read.problem) return this.lose(read.text, read.problem);
    if (read.policies || read.limit !== undefined) {
      if (inside) return this.lose(read.text, COVERS_EVERY_RUN);
      if (read.limit !== undefined) this.limits.max_cost_usd = read.limit;
      else if (read.policies!.map((r) => this.policy(r.kind, r.role, r.over)).includes(false)) {
        const kinds = [...new Set(read.policies!.map((r) => `${r.kind}s`))].join(" and ");
        return this.lose(read.text, `A workflow holds one rule for ${kinds}. The first one stays, and this one isn't used.`);
      }
      return this.saw(said, read.rule);
    }
    if (read.rule === "stop") {
      if (inside) into.push(ENDS);
      else this.stopped = read.text;
      return this.saw(said, "stop");
    }
    if (this.stopped && !inside) {
      this.skip(this.stopped, ONLY_IN_AN_IF);
      this.stopped = null;
    }
    const [before, sure] = read.ask ? this.workAskedAbout(read.ask, into) : [null, true];
    if (before && !(sure && into[into.length - 1] === before && canWaitForAYes(before))) return this.lose(read.text, tooLate(before));
    const step = { id: this.uid(read.base!), ...read.step } as FlowStep;
    if (step.type === "parallel") step.branches = step.branches!.map((b) => ({ ...b, id: this.uid(b.role!) }));
    this.saw(said, read.rule, step.id);
    for (const x of this.unguarded) x.reason += ` Without it, '${said}' happens straight away.`;
    this.unguarded = [];
    into.splice(before ? into.length - 1 : into.length, 0, step);
    this.leftOut.push(...(read.notes ?? []));
  }

  /** The earlier step that already does what this yes is about, if there is one, and whether that's certain. */
  workAskedAbout(ask: Asked, into: Into): [step: FlowStep | null, sure: boolean] {
    const last = into[into.length - 1];
    // "Get a manager's approval first, then …" is about what comes next
    if (ask.link === "first") return [last && !(last instanceof Branch) && !(this.leads && this.more) ? last : null, true];
    if (!ask.what) return [null, true];
    for (const step of this.allSteps(into).reverse()) {
      const found = (step.type === "parallel" ? step.branches!.map(goalOf) : [goalOf(step)]).map((goal) => alreadyDoes(goal, ask));
      if (found.some((x) => x !== false)) return [step, found.includes(true)];
    }
    return [null, true];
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
    const once = onceApproved(t);
    const work = once && this.read(once.what);
    if (once && work?.step && !work.problem) {
      const goal = goalOf(work.step);
      const policies = moneyRules({ ...once, what: goal });
      if (policies || isOneAction(work.step)) {
        // "send a quote once the owner approves"
        this.add(policies ? { rule: "policy", text: t, policies } : this.approvalStep(t, { ...once, what: goal.slice(0, 1).toLowerCase() + goal.slice(1) }), into);
        return this.add(work, into);
      }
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
      const why = cond && (into !== this.entries ? IN_AN_IF : (head.problem ?? COVERS_EVERY_RUN)); // the 'if' is fine, so it's what comes before it
      if (head.rule !== "agent" && head.rule !== "parallel") return this.lose(t, why || `Didn't understand the condition '${this.words(clean(only.cond))}', so the whole thing was left out. Try ${CONDITIONS}.`);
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
    this.lose(t, `Didn't understand: '${said}' — it was not added.${suggest(said) || this.giveToAnAgent(said)}`);
  }

  /** Every clause of a sentence, in order. */
  steps(text: string, into: Into) {
    let all = into === this.entries;
    for (let rest = clean(text).replace(LINK, ""); rest; rest = clean(rest).replace(LINK, "")) {
      if (ends(into[into.length - 1])) return this.lose(rest, AFTER_STOP);
      if (/^(?:if|unless)\b/i.test(rest)) return this.if(rest, into);
      rest = this.askedFirst(rest) ?? rest;
      const cut = this.nextCut(rest);
      [this.leads, this.more, all] = [all, !!cut, false];
      this.clause(cut ? rest.slice(0, cut.index) : rest, into);
      rest = cut ? rest.slice(cut.index + cut[0].length) : "";
    }
  }

  // ---- failures and conditions ---------------------------------------------------------------------------------

  /** "If the support agent gets stuck, ask a manager." True if the sentence was handled. */
  failure(t: string, into: Into): boolean {
    const m = FAILURE.exec(t)?.groups;
    if (!m) return false;
    const got = whenItFails(m.action);
    const said = this.words(t);
    if (!got) {
      this.lose(t, `Didn't understand what to do when it fails: '${this.words(clean(m.action))}' — try 'ask a manager', 'try again once', 'skip it' or 'stop'.`);
      return true;
    }
    const [policy, unused] = got;
    if (m.any) {
      this.onFailure = policy;
      this.leftOut.push(...unused);
      this.saw(said, "on_failure");
      return true;
    }
    let agents = this.agentSteps(into);
    const last = this.allSteps(into).filter((s) => s.type === "agent" || s.type === "parallel").pop();
    if (/^both/i.test(m.some ?? "")) {
      this.lose(t, "What to do is decided as soon as one of them fails. Say 'if one of them fails, …'.");
      return true;
    }
    if ((m.some || m.it) && last?.type === "parallel") agents = [last];
    else if (m.some && agents.length > 1) {
      this.lose(t, "I can't tell which steps this is about. Say 'if the sales agent fails, …' or 'if anything fails, …'.");
      return true;
    }
    if (m.role) {
      const [role, warning] = this.agent(m.role);
      if (warning) this.warnings.push(warning);
      agents = agents.filter((a) => a.role === role);
    }
    const target = agents.pop();
    if (!target) this.lose(t, `'${said}' has no earlier step for ${m.role ? `the ${m.role.toLowerCase()} agent` : "an agent"} to apply to, so it was not added.`);
    else {
      target.on_failure = policy;
      this.leftOut.push(...unused);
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
    if (this.failure(t, into)) return;
    if (into !== this.entries) return this.lose(t, IN_AN_IF);
    const unless = /^unless\b/i.test(t);
    const body = t.replace(/^(?:if|unless|when|whenever)\s+/i, "");
    let found: { cond: Cond; said: string; rest: string } | null = null;
    for (const m of body.matchAll(/,\s*(?:then\s+)?|\s+then\s+|:\s*|\s+(?=(?:have|ask|get|send|text|email|wait|stop)\b)/gi)) {
      const said = body.slice(0, m.index);
      const cond = condition(clean(said), this.trigger);
      if (cond) {
        found = { cond, said, rest: body.slice(m.index + m[0].length) };
        break;
      }
    }
    if (!found) return this.lose(t, `Didn't understand the condition '${this.words(clean(body.split(/,|\s+then\s+/)[0]))}' — try ${CONDITIONS}.`);
    const branch = new Branch(this.branch(found.cond, found.said), [], null, false, unless);
    const not = IF_NOT.exec(found.rest);
    const [does, other] = not ? [found.rest.slice(0, not.index), found.rest.slice(not.index + not[0].length)] : [found.rest, null];
    const before = this.leftOut.length;
    if (unless) this.steps(does, (branch.otherwise = []));
    else this.steps(does, branch.then);
    if (other !== null) this.steps(other, unless ? branch.then : (branch.otherwise = []));
    if (branch.then.length || branch.otherwise?.length || this.leftOut.length === before) this.entries.push(branch);
  }

  /** A sentence of its own: "Otherwise, send them a nurture email." */
  otherwise(body: string): boolean {
    const m = /^(?:otherwise|if not|or else|else)\b\s*,?\s*/i.exec(body);
    if (!m) return false;
    const last = this.entries[this.entries.length - 1];
    const rest = body.slice(m[0].length);
    if (last instanceof Branch && last.unless && !last.then.length && clean(rest)) this.steps(rest, last.then);
    else if (last instanceof Branch && !last.otherwise && !last.gate && clean(rest)) this.steps(rest, (last.otherwise = []));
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

  /** Whether the words after a message are a step of their own, not more of the message. */
  ownStep(text: string): boolean {
    const cond = /^if\s+(.+)$/is.exec(text)?.[1];
    if (cond) return !!condition(clean(this.first(cond)), this.trigger);
    const first = clean(this.first(text));
    const after = AFTER.exec(first)?.groups;
    if (after) return !after.rest || this.ownStep(after.rest);
    let got = this.read(first);
    if (!got || got.problem) got = this.readWhen(first) ?? got;
    if (!got?.problem) return !!got;
    return !TO_THEM.test(first) && (got.rule !== "notify" || NAMED.test(first));
  }

  /** Where a message without quotes stops: "thanks for writing | and email the owner a summary". */
  messageEnd(words: string, n: number): number {
    const doubts: string[] = [];
    let end = words.length;
    const joints = [...words.matchAll(JOIN), ...words.matchAll(/(?=,?\s+(?:but only |only )?(?:if|unless)\s)/g)].sort((a, b) => a.index - b.index);
    for (const m of joints) {
      if (!clean(words.slice(0, m.index)) || m.index >= end) continue;
      const rest = words.slice(m.index + m[0].length);
      const tail = rest.replace(SAYING, ` saying «${n}»`).replace(THOUSANDS, "");
      if (!m[0]) {
        const cond = WORDS_IF.exec(tail)?.groups!.cond;
        if (cond && condition(clean(this.first(cond)), this.trigger)) end = m.index;
      } else if (this.ownStep(tail)) {
        if (PROMISE.test(words.slice(0, m.index)) && /\band\b|&/i.test(m[0])) doubts.push(this.first(rest)); // "we'll look into it and email the owner"
        else end = m.index;
      }
    }
    const own = clean(words.slice(0, end));
    const late = IN_A_WHILE.exec(own)?.groups;
    if (late && !PROMISE.test(late.head) && !IS_WHEN.test(late.head)) doubts.push(own.slice(late.head.length));
    this.leftOut.push(...doubts.map((x) => ({ text: clean(x), reason: "This is sent as part of the message. If you meant a step or a time, put the message in quotes." })));
    return end;
  }

  /** The line with the words of each message swapped for «0», so nothing inside them is read as a step. */
  hold(line: string): string {
    const saying = new RegExp(SAYING);
    let [out, at] = ["", 0];
    for (let m = saying.exec(line); m; m = saying.exec(line)) {
      const n = this.quotes.push("") - 1;
      this.typed.push("");
      let end = m.index + m[0].length;
      let words = m.groups!.quoted ?? m.groups!.single;
      let stop = false;
      if (words === undefined) {
        const start = end - m.groups!.plain.length;
        end = start + this.messageEnd(m.groups!.plain, n);
        words = line.slice(start, end);
        stop = /[.!?]$/.test(words);
      } else if (/(?:^|[.!?])$/.test(words.trim())) stop = /^\s*$|^\s+["“]?[A-Z]/.test(line.slice(end)); // '"Thanks!" Wait 2 days.': the full stop is inside the quotes
      this.quotes[n] = capital(words.trim());
      this.typed[n] = line.slice(m.index, end).trim();
      out += `${line.slice(at, m.index).trimEnd()} saying «${n}»${stop ? "." : ""}`;
      saying.lastIndex = at = end;
    }
    return out + line.slice(at);
  }

  sentences(text: string): string[] {
    const plain = text.replace(/[«»]/g, '"').replace(/\u2019/g, "'").replace(/\b([ap])\.\s?m\b\.?/gi, "$1m"); // "9 a.m." isn't a full stop
    const out = plain.split(/\r\n|[\n\r\v\f\u2028\u2029]/).flatMap((raw, i) => {
      const line = raw.replace(MARKER, "").replace(/(?<=[:.;,])\s+\(?\d{1,2}[.)]\s+(?=[a-z])/gi, " "); // "… arrives: 1) have …"
      if (!i) this.trigger = triggerEvent(line)?.event ?? null; // what "it" means in "if it's over $500"
      return this.hold(line)
        .replace(THOUSANDS, "") // 5,000 → 5000 so commas only separate clauses
        .split(/(?<=[.!?;])\s+/)
        .map((s) => s.trim())
        .filter(clean);
    });
    this.reads.clear(); // read before every message was known
    this.cuts.clear();
    return out;
  }

  /** The steps in order, with each "if" pointing at its branches and at whatever comes after it. */
  assemble(): FlowStep[] {
    return this.entries.flatMap((entry, i) => {
      if (!(entry instanceof Branch)) return [entry];
      const later = this.entries[i + 1];
      const after = !later ? "end" : later instanceof Branch ? later.step.id : later.id;
      const { step, then, otherwise, gate } = entry;
      const last = (all: FlowStep[]) => {
        const over = ends(all[all.length - 1]);
        const steps = over ? all.slice(0, -1) : all;
        return steps.map((s, n) => (n === steps.length - 1 ? { ...s, next: over ? "end" : after } : s));
      };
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

    for (const { goal } of this.agentSteps()) {
      const said = advice(goal!);
      if (said) this.leftOut.push({ text: said, reason: adviceOnly(goal!) });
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

/** Why a yes that comes after the work it's about is left out. */
function tooLate(step: FlowStep): string {
  if (step.type === "notify") return "This yes would come too late: the message has gone out by then. Ask for it before the message.";
  const names = (step.type === "parallel" ? step.branches! : [step]).map((b) => b.role).join(" and ");
  return `This yes would come too late: by then the ${names} agent has been asked to do it. Split that step: have the agent prepare the work, then ask for the yes, then have it do the rest.`;
}

/** What to do for "try again twice, then ask a manager", and the words that don't fit in it. */
function whenItFails(action: string): [policy: FailurePolicy, unused: Left[]] | null {
  let retries = 0;
  const unused: Left[] = [];
  const last: [said: string, policy: Partial<FailurePolicy>][] = []; // what to do in the end: only one of these can happen
  for (const part of clean(action).split(/,?\s+(?:and\s+)?then\s+|,\s*(?:and\s+)?|\s+and\s+/).map(clean).filter(Boolean)) {
    const again = RETRY.exec(part)?.groups;
    const ask = ASK.exec(part)?.groups;
    if (again) {
      const n = Number(again.n ?? (again.count?.toLowerCase() === "twice" ? 2 : 1));
      retries = Math.min(3, n);
      if (n > 3) unused.push({ text: part, reason: "3 is the most, so it's tried 3 more times." });
    } else if (ask) last.push([part, { then: "ask", ask_role: APPROVER[ask.who.toLowerCase()] }]);
    else if (SKIP.test(part)) last.push([part, { then: "skip" }]);
    else if (STOP.test(part)) last.push([part, { then: "stop" }]);
    else return null;
  }
  // Someone who is asked chooses what happens, so asking wins over the rest.
  const [said, end] = last.find(([, p]) => p.then === "ask") ?? last[0] ?? ["", {}];
  const reason = `Only one thing can happen in the end, and here that's '${said}'.${end.then === "ask" ? " The person asked chooses: try again, skip it or stop." : ""}`;
  unused.push(...last.filter(([other]) => other !== said).map(([text]) => ({ text, reason })));
  return [{ then: "stop", goto: null, ask_role: "operator", ...end, retries }, unused];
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
