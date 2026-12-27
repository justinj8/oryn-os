/**
 * A workflow read back in plain sentences, made from the definition alone, so that anything the builder got wrong shows up
 * as a sentence nobody asked for. A port of backend/oryn/builder/explain.py.
 */
import type { S } from "@/api/client";
import { POLICY } from "./approvals";
import { describe } from "./cadence";
import { parse, type Cmp } from "./conditions";
import { END, STOP, nextOf, runsOn, same } from "./definitions";
import type { Definition, FailurePolicy, FlowStep } from "./flow";
import { CUSTOMER, TEAM, TEMPLATES, recipientRole } from "./messages";
import { rank } from "./world";

type Role = S["Role"];
export const ROLE_WORDS: Record<Role, string> = { viewer: "a viewer", operator: "a manager", admin: "an admin", owner: "an owner" };
export const EVERYONE: Record<Role, string> = { viewer: "every viewer", operator: "every manager", admin: "every admin", owner: "every owner" };
const STARTS: Record<string, string> = {
  "lead.created": "a new lead comes in",
  "ticket.created": "a new ticket comes in",
  "call.received": "a call comes in",
  "email.received": "an email comes in",
  "message.received": "a message comes in",
  "invoice.overdue": "an invoice is overdue",
};
export const FACTS: Record<string, [yes: string, no: string]> = {
  "blackboard.qualified": ["the lead is qualified", "the lead isn't qualified"],
  "blackboard.vip": ["the customer is a VIP", "the customer isn't a VIP"],
};
export const AMOUNTS: Record<string, string> = { "trigger.budget_usd": "the budget", "trigger.amount_usd": "the amount" };
const MAX_SENTENCES = 60; // a hand-made graph can cross itself; a page of prose is already too much

export const dollars = (n: number) => `$${n.toLocaleString("en-US", Number.isInteger(n) ? {} : { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const join = (items: string[], word = "and") => (items.length === 1 ? items[0] : `${items.slice(0, -1).join(", ")} ${word} ${items[items.length - 1]}`);
const sentence = (text: string) => text.slice(0, 1).toUpperCase() + text.slice(1) + (/[.!?]”?$/.test(text) ? "" : ".");
/** "Qualify the lead" → "qualify the lead", but "KPI report" stays. */
const lowerFirst = (text: string) => (/^.\p{Lu}/u.test(text) ? text : text.slice(0, 1).toLowerCase() + text.slice(1));
/** What follows inside a branch: "then" says it belongs to the sentence before it. */
const then = (sentences: string[]) => sentences.map((x) => (/^(?:then |if |otherwise, |either way, |and so on)/.test(x) ? x : `then ${x}`));

function field(path: string): string {
  const [where, ...rest] = path.split(".");
  const words = rest.join(".").replace(/_usd$/, "").replace(/[_.]/g, " ") || where;
  return where === "trigger" ? `the event's ${words}` : `what the agents recorded for '${words}'`;
}

export function comparison(c: Cmp): string {
  const fact = FACTS[c.path];
  if (fact && (c.op === null || typeof c.value === "boolean")) return fact[c.op === null || c.value === (c.op === "==") ? 0 : 1];
  const what = AMOUNTS[c.path] ?? field(c.path);
  if (c.op === null) return `${what} is set`;
  const v = c.value;
  const value = typeof v === "number" ? (c.path.endsWith("_usd") ? dollars(v) : v) : v === null ? "empty" : typeof v === "boolean" ? (v ? "yes" : "no") : v;
  return ({ "==": `${what} is ${value}`, "!=": `${what} isn't ${value}`, ">": `${what} is over ${value}`, ">=": `${what} is ${value} or more`, "<": `${what} is under ${value}`, "<=": `${what} is ${value} or less` } as Record<string, string>)[c.op];
}
export const conditionWords = (expr: string) => join(parse(expr).map((group) => group.map(comparison).join(" and ")), "or");

export function duration(seconds: number): string {
  for (const [size, unit] of [[86400, "day"], [3600, "hour"], [60, "minute"]] as const)
    if (seconds % size === 0) return `${seconds / size} ${unit}${seconds === size ? "" : "s"}`;
  return `${seconds} seconds`;
}

function failure(p: FailurePolicy): string {
  const what = { stop: "the run stops", ask: `${ROLE_WORDS[p.ask_role ?? "operator"]} is asked what to do`, skip: "it's skipped and the run carries on", goto: `the run jumps to '${p.goto}'` }[p.then];
  return (["", "it's tried once more, then "][p.retries] ?? `it's tried ${p.retries} more times, then `) + what;
}

class Reader {
  left = MAX_SENTENCES;
  constructor(
    public d: Definition,
    public names: Record<string, string>,
  ) {}
  at = (id: string) => this.d.steps.find((s) => s.id === id)!;

  message(s: FlowStep): string {
    const role = recipientRole(s.to);
    const sent = `${!s.to || s.to === CUSTOMER ? "the customer" : role ? EVERYONE[role] : s.to} is ${s.channel === "email" ? "emailed" : "texted"}`;
    if (!s.message && s.template === TEAM) return `${sent} a summary of what came in and what the agents did`;
    const body = (s.message ?? TEMPLATES[s.template!]?.[1] ?? s.template!).replace(/\{\{\s*(?:trigger\.|blackboard\.)?([\w.]+)\s*\}\}/g, (_, x: string) => `[${x.replace(/_/g, " ")}]`);
    return `${sent}: “${body.trim().split(/\s+/).join(" ")}”`;
  }
  ask(s: FlowStep): string {
    const name = this.names[s.role!] ?? s.role!.replace(/_/g, " ").toLowerCase().replace(/^./, (x) => x.toUpperCase());
    return `${name} is asked to ${lowerFirst(s.goal!.trim().replace(/\.+$/, ""))}${s.model ? ` (using ${s.model})` : ""}`;
  }
  /** One step as sentences without their capital letter or full stop. */
  step(s: FlowStep): string[] {
    const out: string[] = [];
    if (s.type === "agent") out.push(this.ask(s));
    else if (s.type === "parallel") out.push(`at the same time, ${join(s.branches!.map((b) => this.ask(b)))}`);
    else if (s.type === "wait") out.push(`the run waits ${duration(s.seconds!)}`);
    else if (s.type === "notify") out.push(this.message(s));
    else if (s.type === "approval") out.push(`${ROLE_WORDS[s.min_role!]}${s.min_role === "owner" ? "" : " or above"} has to say yes to “${s.description}” (if they say no, the run ends)`);
    if (s.on_failure) out.push(`if that fails, ${failure(s.on_failure)}`);
    return out;
  }
  reachable(start: string): string[] {
    const seen: string[] = [];
    const todo = [start];
    for (let id = todo.shift(); id; id = todo.shift()) {
      if (id === END || seen.includes(id)) continue;
      seen.push(id);
      const s = this.at(id);
      todo.push(...(s.type === "condition" ? [s.then!, s.else!] : [nextOf(this.d, id)]));
    }
    return seen;
  }
  /** Where two branches come back together: the first step on both, or the end. */
  meets(a: string, b: string): string {
    const [one, two] = [this.reachable(a), this.reachable(b)];
    const both = one.filter((x) => two.includes(x));
    return both.find((x) => both.every((y) => this.reachable(x).includes(y))) ?? END;
  }
  path(start: string, stop: string): string[] {
    const out: string[] = [];
    for (let id = start; id !== END && id !== stop; ) {
      if (this.left-- <= 0) return [...out, "and so on; the diagram has the rest"];
      const s = this.at(id);
      if (s.type !== "condition") {
        out.push(...this.step(s));
        id = nextOf(this.d, id);
        continue;
      }
      const join = this.meets(s.then!, s.else!);
      const outer = join !== END ? join : stop;
      const [yes, no] = [this.path(s.then!, outer), this.path(s.else!, outer)];
      const when = conditionWords(s.if!);
      // When both branches meet again, "either way, …" says what happens to the one with no steps.
      const ends = outer === END ? ["the run ends"] : join === stop ? ["it goes straight on"] : [];
      if (yes.length) out.push(`if ${when}, ${yes[0]}`, ...then(yes.slice(1)), ...(no.length ? no : ends).slice(0, 1).map((x) => `otherwise, ${x}`), ...then(no.slice(1)));
      else if (no.length) out.push(`if ${when}, ${ends[0] ?? "it goes straight on"}`, `otherwise, ${no[0]}`, ...then(no.slice(1)));
      if (join !== END && join !== stop) {
        const rest = this.path(join, stop);
        return rest.length ? [...out, `either way, ${rest[0]}`, ...then(rest.slice(1))] : out;
      }
      id = join;
    }
    return out;
  }
}

function start(d: Definition, tz: string): string {
  const { event, filter = {} } = d.trigger;
  const cadence = runsOn(d);
  const when = event.startsWith("schedule.") ? (cadence ? `${describe(cadence)} (${tz.replace(/_/g, " ")} time)` : "On its schedule") : `When ${STARTS[event] ?? `'${event}' happens`}`;
  const only = Object.entries(filter).map(([k, v]) => `its ${k.replace(/_/g, " ")} is ${v}`);
  return when + (only.length ? ` (only if ${only.join(" and ")})` : "");
}

function rules(d: Definition): string[] {
  const out: string[] = [];
  const { on_failure, limits, approval } = d.policies ?? {};
  if (on_failure && !same(on_failure, STOP)) out.push(`If ${d.steps.some((s) => s.on_failure) ? "any other" : "a"} step fails, ${failure(on_failure)}.`);
  if (d.steps.some((s) => s.type === "agent" || s.type === "parallel")) {
    const a = { ...POLICY, ...approval };
    const least = (role: Role, set?: Role | null) => ROLE_WORDS[set && rank(set) > rank(role) ? set : role];
    const [discount, refund, big] = [least("operator", a.discount_role), least("operator", a.refund_role), least("admin", a.refund_role)];
    const over = a.discount_pct_over <= 0 ? "Any discount" : `A discount over ${a.discount_pct_over}%`;
    const refunds = a.refund_usd_over <= 0 ? "any refund" : `a refund over ${dollars(a.refund_usd_over)}`;
    out.push(`${over} needs ${discount}'s approval, ${refunds} needs ${refund}'s${big === refund ? "" : ` (${big} over ${dollars(a.admin_refund_usd_over)})`}, and any amount over ${dollars(a.owner_amount_usd_over)} needs an owner's.`);
  }
  if (limits?.max_cost_usd) out.push(`Each run can spend ${dollars(limits.max_cost_usd)} on AI, then it stops to ask for more.`);
  return out;
}

/** The workflow in sentences, in the order things happen. `names` is agent key → name. Assumes it has no errors. */
export function explain(d: Definition, names: Record<string, string>, tz: string): string[] {
  const did = new Reader(d, names).path(d.steps[0]?.id ?? END, END);
  return [...[start(d, tz) + (did.length ? `, ${did[0]}` : ""), ...did.slice(1)].map(sentence), ...rules(d)];
}
