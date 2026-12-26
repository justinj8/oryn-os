/**
 * Turning a few plain sentences into a workflow. A small port of the common phrases in
 * backend/oryn/builder/grammar.py, which knows more of them; what isn't understood here is said, never dropped.
 */
import type { S } from "@/api/client";
import { read } from "./definitions";
import type { Definition, FailurePolicy, FlowStep } from "./flow";
import { DEMO_MODELS } from "./models";
import type { Json } from "./world";

/** Prompts shown in the builder, all of them within what this file reads (backend/oryn/builder/examples.py). */
export const EXAMPLES = [
  "When a new lead arrives, have the sales agent qualify the lead and propose a quote. If the lead is qualified, have the scheduling agent book a 30-minute consultation within 5 business days, otherwise send them a nurture email. Ask a manager before offering discounts over 10%.",
  "When a new ticket comes in, have the support agent resolve the customer's issue. If the support agent gets stuck, ask a manager. Ask a manager before issuing refunds over $250.",
  "When an invoice is overdue, have the ops agent send a payment reminder by text. Wait 3 days, then text them a payment reminder.",
  "Every Monday, have the reporting agent send the weekly KPI report to the owner.",
  "When a new message is received, have the scheduling agent book a tune-up appointment. Wait 1 day, then send them an appointment reminder.",
  "When a new lead arrives, if the budget is over $10,000, get an owner's approval, otherwise have the sales agent qualify the lead and propose a quote.",
  "When a new lead arrives, have the sales agent qualify the lead and propose a quote. If it fails, try again once, then ask a manager. Spend at most $1 per run.",
];

const EVENTS: Record<string, [event: string, name: string]> = {
  lead: ["lead.created", "New lead"],
  ticket: ["ticket.created", "New ticket"],
  invoice: ["invoice.overdue", "Overdue invoice"],
  call: ["call.received", "New call"],
  email: ["email.received", "New email"],
  message: ["message.received", "New message"],
  day: ["schedule.daily", "Daily schedule"],
  week: ["schedule.weekly", "Weekly schedule"],
};
const WORDS: Record<string, string> = { scheduling: "scheduler", operations: "ops", billing: "ops" };
const APPROVER: Record<string, S["Role"]> = { manager: "operator", admin: "admin", owner: "owner" };
const SECONDS: Record<string, number> = { minute: 60, hour: 3600, day: 86400, week: 604800 };
const PERSON = "(?:a|an|the)\\s+(manager|admin|owner)";
const OVER = "(?:over|above|more than|of more than|greater than)";

const TRIGGER = /^when(?:ever)?\s+(?:an?\s+)?(?:new\s+)?(lead|ticket|invoice|call|email|message)s?\s+(?:arrives|comes in|is created|is overdue|becomes overdue|is received|is submitted|is opened)\b[,\s]*/i;
const EVERY = /^every\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|day|morning|weekday)\b[,\s]*/i;
const AGENT = /^(?:have|ask|let|get)\s+the\s+([a-z][\w'&-]*(?:\s+[a-z][\w'&-]*){0,3}?)\s+agent\s+(?:to\s+)?(.+)$/i;
const USING = /,?\s+(?:using|with|on)\s+((?:open\/)?[a-z][\w.:-]*\d[\w.:-]*)$/i;
const DISCOUNT = new RegExp(`^ask\\s+${PERSON}\\s+before\\s+(?:offering|giving|applying)\\s+(?:any\\s+)?discounts?\\s+${OVER}\\s+(\\d+(?:\\.\\d+)?)\\s*%$`, "i");
const REFUND = new RegExp(`^ask\\s+${PERSON}\\s+before\\s+(?:issuing|giving|approving|processing)\\s+(?:any\\s+)?refunds?\\s+${OVER}\\s+\\$?(\\d+(?:\\.\\d+)?)$`, "i");
const APPROVAL = /^(?:get|require|request)\s+(?:an?\s+)?(manager|admin|owner)(?:'s)?\s+approval(?:\s+before\s+(.+))?$/i;
const WAIT = /^wait\s+(?:for\s+)?(\d+)\s+(minute|hour|day|week)s?$/i;
const NOTIFY = /^(send|email|text)\s+(?:them|the customer|the lead|the contact)?\s*(?:an?\s+)?(.+)$/i;
const IF = /^if\s+(.+?),\s*(?:then\s+)?(.+?)(?:,?\s*(?:otherwise|else)\s*,?\s*(.+))?$/i;
const FAILS = /^if\s+(?:(?:the\s+)?([a-z][\w'& -]*?)\s+agent|it|that|this step|(anything))\s+(?:fails|gets stuck|is stuck|can'?t finish|cannot finish|goes wrong)\s*,?\s*(.+)$/i;
const LIMIT = /^(?:spend at most|don'?t spend more than|do not spend more than|keep (?:each|every|the) run under)\s+\$?(\d+(?:\.\d+)?)(?:\s+(?:per|a|each)\s+run)?$/i;
const THEN = /,?\s+(?:and\s+)?then\s+/i;

const clean = (s: string) => s.trim().replace(/^[.!?;,\s]+|[.!?;,\s]+$/g, "");

function template(what: string): string {
  const w = what.toLowerCase();
  if (/nurture|welcome|resources/.test(w)) return "nurture";
  if (w.includes("reminder") && w.includes("appointment")) return "appointment_reminder";
  if (w.includes("reminder") && /payment|invoice/.test(w)) return "payment_reminder";
  if (w.includes("thank")) return "thank_you";
  if (/follow|reminder/.test(w)) return "follow_up";
  return w.replace(/[^a-z0-9]+/g, "_").replace(/^_|_$/g, "").slice(0, 40) || "follow_up";
}

/** "try again twice, then ask a manager" */
function whenItFails(action: string): FailurePolicy | null {
  const policy: FailurePolicy = { then: "stop", retries: 0, goto: null, ask_role: "operator" };
  for (const part of clean(action).split(/,?\s+(?:and\s+)?then\s+|,\s*/i).map(clean).filter(Boolean)) {
    const again = part.match(/^(?:try again|retry(?: it)?)(?:\s+(once|twice|(\d)\s+times))?$/i);
    const ask = part.match(new RegExp(`^ask\\s+${PERSON}(?:\\s+what to do)?$`, "i"));
    if (again) policy.retries = Math.min(3, again[1]?.toLowerCase() === "twice" ? 2 : Number(again[2] ?? 1));
    else if (ask) Object.assign(policy, { then: "ask", ask_role: APPROVER[ask[1].toLowerCase()] });
    else if (/^(skip it|skip the step|skip that step|move on|carry on|continue)$/i.test(part)) policy.then = "skip";
    else if (!/^(stop|stop the run|end the run|give up)$/i.test(part)) return null;
  }
  return policy;
}

/** A condition's expression and the word that names it. */
function condition(text: string): [string, string] | null {
  const qualified = text.match(/^(?:the\s+)?(?:lead|it|they|customer|deal)\s+(?:is|are)\s+(not\s+)?qualified$/i);
  if (qualified) return [`blackboard.qualified == ${!qualified[1]}`, "qualified"];
  const number = text.match(/^(?:the\s+)?(budget|amount|deal value|deal size)\s+is\s+(over|above|more than|greater than|under|below|less than)\s+\$?(\d+(?:\.\d+)?)$/i);
  if (!number) return null;
  const field = number[1].toLowerCase();
  return [`trigger.${field === "budget" ? "budget_usd" : "amount_usd"} ${/over|above|more|greater/i.test(number[2]) ? ">" : "<"} ${Number(number[3])}`, field.split(" ")[0]];
}

type Entry = { step: FlowStep; branches?: [FlowStep | null, FlowStep | null] };

export function draft(text: string, agents: { key: string; name: string }[]): S["DraftOut"] {
  const clauses: S["ClauseMatch"][] = [];
  const warnings: string[] = [];
  const out = (more: Partial<S["DraftOut"]>): S["DraftOut"] => ({ definition: null, warnings, errors: [], clauses, findings: [], left_out: [], explanation: [], ...more });
  if (!text.trim()) return out({ errors: ["Describe the workflow in a sentence or two — start with 'When …'."] });

  const ids = new Set<string>();
  const uid = (base: string) => {
    let id = base;
    for (let i = 2; ids.has(id); i++) id = `${base}_${i}`;
    ids.add(id);
    return id;
  };
  const saw = (clause: string, rule: string | null, step_id: string | null = null) => {
    clauses.push({ text: clause, rule, step_id });
    return null;
  };
  const lost = (clause: string, why: string) => {
    warnings.push(why);
    return saw(clause, null);
  };
  const agentKey = (words: string) => {
    const w = words.toLowerCase().replace(/\s+/g, " ");
    const known = agents.find((a) => [a.key, a.key.replace(/_/g, " "), a.name.toLowerCase(), a.name.toLowerCase().replace(/ agent$/, "")].includes(w))?.key;
    if (!known && !WORDS[w]) warnings.push(`There's no ${w} agent yet. Make one on the Agents page, or use one of: ${agents.map((a) => a.key).sort().join(", ")}.`);
    return known ?? WORDS[w] ?? w.replace(/[^a-z0-9]+/g, "_");
  };
  const approval: Json = {};

  function step(raw: string): FlowStep | null {
    const t = clean(raw);
    let m: RegExpMatchArray | null;
    if ((m = t.match(AGENT))) {
      let goal = clean(m[2]);
      const model = goal.match(USING)?.[1];
      if (model) goal = clean(goal.replace(USING, ""));
      const known = DEMO_MODELS.some((x) => x.id === model);
      if (model && !known) warnings.push(`Unknown model '${model}' — the agent's own model will be used.`);
      const role = agentKey(m[1]);
      const id = uid(role);
      saw(t, "agent", id);
      return { id, type: "agent", role, goal: goal[0].toUpperCase() + goal.slice(1), ...(known ? { model } : {}) };
    }
    if ((m = t.match(DISCOUNT)) || (m = t.match(REFUND))) {
      approval[/%$/.test(t) ? "discount_pct_over" : "refund_usd_over"] = Number(m[2]);
      return saw(t, "policy");
    }
    if ((m = t.match(APPROVAL))) {
      const who = m[1].toLowerCase();
      const id = uid("approval");
      saw(t, "approval", id);
      return { id, type: "approval", description: `${who[0].toUpperCase()}${who.slice(1)} approval${m[2] ? ` before ${clean(m[2])}` : ""}`, min_role: APPROVER[who] };
    }
    if ((m = t.match(WAIT))) {
      const id = uid("wait");
      saw(t, "wait", id);
      return { id, type: "wait", seconds: Number(m[1]) * SECONDS[m[2].toLowerCase()] };
    }
    if ((m = t.match(NOTIFY))) {
      const channel = m[1].toLowerCase() === "text" || /\b(text|sms)\b/i.test(m[2]) ? "sms" : "email";
      const id = uid(`notify_${channel}`);
      saw(t, "notify", id);
      return { id, type: "notify", channel, template: template(clean(m[2]).replace(/\s+(?:by\s+)?(?:email|text|sms)$/i, "")) };
    }
    return lost(t, `Didn't understand: '${t}' — it was not added.`);
  }

  const entries: Entry[] = [];
  let event: [string, string] | null = null;
  let onFailure: FailurePolicy | null = null;
  let limit: number | null = null;

  /** "If the support agent gets stuck, ask a manager." */
  function failure(t: string, m: RegExpMatchArray) {
    const policy = whenItFails(m[3]);
    if (!policy) return lost(t, `Didn't understand what to do when it fails: '${clean(m[3])}' — try 'ask a manager', 'try again once', 'skip it' or 'stop'.`);
    if (m[2]) {
      onFailure = policy;
      return saw(t, "on_failure");
    }
    const role = m[1] && agentKey(m[1]);
    const target = entries.flatMap((e) => [e.step, ...(e.branches ?? [])]).filter((s): s is FlowStep => s?.type === "agent" && (!role || s.role === role)).pop();
    if (!target) return lost(t, `'${t}' has no earlier step for ${m[1] ? `the ${m[1].toLowerCase()} agent` : "an agent"} to apply to, so it was not added.`);
    target.on_failure = policy;
    return saw(t, "on_failure", target.id);
  }

  function branch(t: string, m: RegExpMatchArray) {
    const found = condition(clean(m[1]));
    if (!found) return lost(t, `Didn't understand the condition '${clean(m[1])}' — try 'if the lead is qualified'.`);
    const id = uid(`check_${found[1]}`);
    saw(clean(m[1]), "condition", id);
    entries.push({ step: { id, type: "condition", if: found[0] }, branches: [step(m[2]), m[3] ? step(m[3]) : null] });
    return null;
  }

  const sentences = text.replace(/(\d),(\d{3})\b/g, "$1$2").split(/(?<=[.!?;])\s+|\n+/).filter((s) => clean(s));
  sentences.forEach((sentence, i) => {
    let body = clean(sentence);
    if (!i) {
      const m = body.match(TRIGGER) ?? body.match(EVERY);
      if (m) {
        const word = m[1].toLowerCase();
        event = EVENTS[word] ?? EVENTS[/^(day|morning|weekday)$/.test(word) ? "day" : "week"];
        saw(m[0].replace(/[,\s]+$/, ""), "trigger");
        body = clean(body.slice(m[0].length));
      }
    }
    if (!body) return;
    const [fails, forks, spend] = [FAILS, IF, LIMIT].map((re) => body.match(re));
    if (fails) return failure(body, fails);
    if (forks) return branch(body, forks);
    if (spend) {
      limit = Number(spend[1]);
      return saw(body, "limit");
    }
    for (const clause of body.split(THEN)) {
      const s = step(clause);
      if (s) entries.push({ step: s });
    }
  });

  if (!event) return out({ errors: ["Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'."] });
  const steps = entries.flatMap(({ step: s, branches }, i) => {
    if (!branches) return [s];
    const after = entries[i + 1]?.step.id ?? "end";
    return [{ ...s, then: branches[0]?.id ?? after, else: branches[1]?.id ?? after }, ...branches.filter((b): b is FlowStep => !!b).map((b) => ({ ...b, next: after }))];
  });
  if (!steps.length) return out({ errors: ["Trigger found but no steps — add something like 'have the sales agent …'."] });
  const policies = { approval, ...(onFailure ? { on_failure: onFailure } : {}), ...(limit !== null ? { limits: { max_cost_usd: limit } } : {}) };
  const { definition, errors } = read({ name: `${event[1]} workflow`, trigger: { event: event[0] }, steps, policies } satisfies Definition);
  return out({ definition: definition as unknown as S["DraftOut"]["definition"], errors });
}
