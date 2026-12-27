/**
 * Draft a new agent from a plain-words description: keyword rules, the same as the real system's when no model is
 * connected (backend/oryn/agents/{drafting,templates}.py). `__tests__/agent-drafts.json` holds the two together.
 */
import type { S } from "@/api/client";
import { keyFrom } from "@/components/agents/form";
import { DEMO_MODELS } from "./models";
import { TOOLS as SPECS } from "./world";

type Template = S["TemplateOut"] & { keywords: string[] };
const t = (id: string, name: string, role: S["AgentRole"], description: string, allowed_tools: string[], instructions: string, example_goal: string, keywords: string[], autonomy: S["Autonomy"] = "act_with_approval"): Template => ({
  id,
  name,
  role,
  description,
  allowed_tools,
  autonomy,
  instructions,
  example_goal,
  keywords,
});

export const TEMPLATES: Template[] = [
  t("sales", "Sales", "sales", "Qualifies new leads and turns them into deals.", ["crm.*", "docs.search"], "Qualify on budget and need. Never promise a discount yourself; ask first.", "Qualify Dana Reyes, who wants a heat pump installed, and propose a quote.", ["lead", "quote", "deal", "prospect", "sell", "sales", "pricing", "upsell"]),
  t("support", "Support", "support", "Answers customer questions from the knowledge base.", ["docs.search", "db.query", "billing.*", "crm.find_contact", "messaging.send_email"], "Answer only from the knowledge base. Refunds follow the refund policy.", "A customer asks whether unused parts can be refunded.", ["question", "ticket", "support", "help", "complaint", "customer service", "policy"]),
  t("scheduler", "Scheduler", "scheduler", "Books, moves and confirms appointments.", ["calendar.*", "messaging.*", "crm.get_contact"], "Book inside business hours and confirm every booking by text.", "Book Dana Reyes a consultation next week and text her the time.", ["book", "appointment", "calendar", "schedule", "reschedule", "visit", "slot", "meeting"]),
  t("reporting", "Reporting", "reporting", "Sends summaries of how the business is doing.", ["db.query", "messaging.send_email"], "Lead with what changed since last time. Keep it to five lines and real numbers.", "Email the owner a summary of this week's leads, bookings and revenue.", ["report", "summary", "numbers", "metrics", "kpi", "digest", "revenue", "dashboard"]),
  t("ops", "Billing ops", "ops", "Chases overdue invoices and keeps billing tidy.", ["billing.*", "crm.get_contact", "messaging.send_sms"], "Be polite and specific: the invoice, the amount and the due date.", "Find invoices more than 14 days overdue and send a polite reminder.", ["invoice", "billing", "payment", "overdue", "refund", "bill"]),
  t("collections", "Collections", "ops", "Follows up on overdue invoices by email and text, firmly but politely.", ["billing.list_overdue", "crm.get_contact", "crm.add_note", "messaging.send_email", "messaging.send_sms"], "Start friendly. On a second reminder, name the amount and the due date. Never threaten. Note every contact on the customer's record. Offer a payment plan only if a person agrees.", "Chase every invoice more than 30 days overdue.", ["collect", "collections", "chase", "debt", "owe", "owed", "unpaid", "late payment", "overdue", "invoice"]),
  t("receptionist", "Receptionist", "scheduler", "Greets new callers and messages, finds out what they need, and books them in.", ["crm.find_contact", "crm.upsert_contact", "calendar.*", "messaging.send_sms", "docs.search"], "Find out who they are and what they need before booking. Answer hours and prices from the docs.", "A new caller wants their furnace looked at this week.", ["receptionist", "front desk", "greet", "caller", "intake", "inbound", "phone"]),
  t("winback", "Win-back", "sales", "Reaches out to past customers who've gone quiet with a timely offer.", ["crm.list_deals", "crm.get_contact", "crm.add_note", "messaging.send_email"], "One short, personal email per customer. Mention their last job. Never discount on your own.", "Email customers whose last service was over a year ago about a tune-up.", ["win back", "winback", "lapsed", "past customer", "re-engage", "reactivate", "gone quiet"]),
  t("knowledge", "Knowledge helper", "support", "Drafts answers from the knowledge base for a person to send.", ["docs.search", "crm.find_contact", "messaging.send_email"], "Quote the policy you relied on. If the docs don't answer it, say so instead of guessing.", "Draft a reply to a customer asking about the maintenance plan.", ["draft", "knowledge", "faq", "answers", "kb"], "suggest"),
];

const LEAD_IN = /^\s*(?:i\s+(?:want|need|would like)\s+)?(?:an?\s+|the\s+)?(?:new\s+)?(?:ai\s+)?(?:agent|assistant|bot|helper|someone)\s+(?:that|who|which|to)\s+/i;
const CALLED = /\b(?:called|named)\s+["“']?([A-Za-z][\w&' -]{0,38}?)["”']?(?=[.,;:!?]|\s+(?:that|who|to)\b|$)/;
const BUDGET = /(?:\$\s?(\d+(?:\.\d{1,2})?)|(\d{1,2})\s*(?:cents?|¢))\s*(?:per|a|each|every)\s*(?:run|task|job|time)/i;
const RULE = /\b(?:never|always|don't|do not|only|must|should|avoid|make sure)\b/i;

/** The tools a description asks for by mentioning what they do. */
const MENTIONS: [words: string[], tool: string, why: string][] = [
  [["email", "e-mail"], "messaging.send_email", "email"],
  [["text", "sms", "texts"], "messaging.send_sms", "texting"],
  [["book", "appointment", "calendar", "reschedule"], "calendar.*", "booking"],
  [["refund"], "billing.issue_refund", "refunds"],
  [["overdue", "unpaid", "invoices"], "billing.list_overdue", "overdue invoices"],
  [["note", "notes", "log it", "record"], "crm.add_note", "keeping notes"],
  [["knowledge base", "policy", "policies", "faq", "docs"], "docs.search", "the knowledge base"],
  [["report", "numbers", "metrics", "revenue"], "db.query", "numbers"],
  [["discount"], "crm.apply_discount", "discounts"],
];
const SUGGEST = ["draft", "suggest", "for me to send", "for a person to send", "don't send", "never send", "for review"];
const AUTONOMOUS = ["on its own", "automatically", "without asking", "no need to ask", "don't ask", "fully autonomous"];
const ASK_FIRST = ["check with", "checks with", "ask me", "asks me", "ask first", "asks first", "approval", "approve", "before sending", "before it sends"];
const ONE_THING = /[,;!?]\s*|\.(?:\s+|$)|\s+but\s+|\s+and\s+(?=(?:can|may|could|is allowed to)\b)/i;
const ADDED_ON = /^(?:and\s+)?(?:can|may|could|is allowed to)\s+(?!(?:also\s+)?(?:work|act|run|operate|do (?:this|it|that|its|every\w*))\b)/i;
const AMOUNT = /\$\s?\d|\b\d+(?:\.\d+)?\s*(?:%|percent|dollars?|usd)/i;
const NOT_ALONE = /\b(?:never|not|don't|doesn't|shouldn't|mustn't|can't|cannot)\b[^.;!?]*?\b(?:on its own|on their own|automatically|without (?:asking|checking|approval|permission))\b/i;

/** "Never …", "don't …", "no refunds": what follows is ruled out, not asked for. */
const NEGATED =
  /\b(?:never|(?:do|does|should|must|can|will|may)(?:n't| not)|won't|cannot|not (?:to|allowed to)|avoid|(?:^\s*|(?<=\bbut )|(?<=\band ))not(?!\s+(?:only|just|limited|sure|yet|necessarily|always)\b)|instead of|rather than|no(?=\s+(?:refund|discount|e-?mail|text|sms|cancel)\w*)|without(?=\s+(?:giv|offer|issu|send|text|email|touch|chang|book|cancel|refund|discount)\w*ing\b))(?!\w)/i;
const PASSIVE = /\b(refunds?|discounts?|e-?mails?|texts?|cancellations?)\s+(?:are|is)\s+(?:not|never|n't)\s+(?:allowed|ok(?:ay)?)\b/gi;
/** "customers who don't answer the phone" is about the customer, unless it's about what they get. */
const THEIRS = /\b(?:who|they|customers|clients|people|leads)\s+(?:do|can|will|may)(?:n't| not)$|\bwho\s+won't$/i;
const GETS = /^\s+(?:get|receive|be given|have)\b/i;
/** A limit on when, who or how much is a rule to follow; it doesn't take the tool away. */
const LIMIT = /\b(?:over|above|under|below|more than|less than|at least|before|after|without|unless|until|if|when|except|during|outside|twice|again|at night|on (?:the )?(?:week\w*|holidays?|\w+days?))\b|\d/i;
/** "only by email", "by text only": the other way to write to someone is ruled out. */
const ONLY_BY = /(?<!\bnot )\bonly\s+(?:by|via|over|through)\s+(?:e-?mails?|texts?|text messages?|sms)(?=\s*$)|\b(?:by|via|over|through)\s+(?:e-?mails?|texts?|text messages?|sms)\s+only\b/i;
const TURN = /\s+(?:but|instead|however)\b|\s+and\s+(?=(?:always|only|just)\b)/i;
const SAID_AS_RULE = /\b(?:always|only|make sure|asks? me|asks? first|checks? with)\b.*$/is;
const CONTINUES = /\b(?:or|nor)\b|^(?:and\s+)?(?:refund|discount)|\b(?:refund|discount)/i;

const RULED_OUT: [what: RegExp, tools: string[]][] = [
  [/\brefund|money back/i, ["billing.issue_refund"]],
  [/\bdiscount|money off|%\s*off|price cuts?\b/i, ["crm.apply_discount"]],
  [/\be-?mail/i, ["messaging.send_email"]],
  [/\b(?:text|sms)/i, ["messaging.send_sms"]],
  [/\b(?:contact|messag|write to|reach out to)\w*\s+(?:the\s+|our\s+|any\s+)?(?:customer|client|people|person|anyone|anybody|them|lead)|\bsend(?:ing|s)?\s+(?:anything|messages?)\b/i, ["messaging.*"]],
  [/\bcancel/i, ["calendar.cancel"]],
  [/\b(?:re)?(?:book|schedul)(?!\w*[^.]*\bcancel)/i, ["calendar.book"]],
  [/\b(?:creat|send|issu|rais|mak|writ)\w*\s+(?:\w+\s+)?(?:invoice|bill)|\b(?:charg|bill|invoic)(?:e|ing)?\b/i, ["billing.create_invoice"]],
  [/\b(?:creat|open|mak|add)\w*\s+(?:\w+\s+)?deals?\b/i, ["crm.create_deal"]],
  [/\bnotes?\b/i, ["crm.add_note"]],
  [/\b(?:touch|us|access|open|look)\w*\s+(?:\w+\s+){0,2}(?:crm|customer records?)\b/i, ["crm.*"]],
  [/\b(?:crm|(?:customer|contact) (?:record|detail|info)\w*)\b/i, ["crm.upsert_contact", "crm.add_note", "crm.create_deal", "crm.apply_discount"]],
  [/\b(?:touch|us|access|chang|edit)\w*\s+(?:\w+\s+){0,2}calendar\b/i, ["calendar.*"]],
  [/\b(?:touch|us|access|chang|edit)\w*\s+(?:\w+\s+){0,2}(?:billing|invoices)\b/i, ["billing.*"]],
];
const INVOICING = /\b(?:creat|issu|rais|mak|writ|send)\w*\s+(?:\w+\s+){0,2}?invoices?\b(?!\s+(?:reminder|follow|chas))|\binvoices?\s+(?:customers|clients|them)\b/i;

const straight = (text: string) => text.replace(/\u2019/g, "'");
const has = (text: string, words: string[]) => words.filter((w) => new RegExp(`(?<![\\w-])${w}(?:s|es)?(?![\\w-])`).test(text));
const sentencesOf = (text: string) => text.split(/(?<=[.!?])\s+|\n+/).map((s) => s.trim()).filter(Boolean);
function sentence(words: string) {
  const s = words.trim().replace(/[.!?;,]+$/, "");
  return s && `${s[0].toUpperCase()}${s.slice(1)}.`;
}
const unique = <T>(list: T[]) => [...new Set(list)];

/** Every tool an agent can be given, the ones that only look things up first. */
const TOOLS = SPECS.map((s) => s.name);
const changes = (tool: string) => SPECS.find((s) => s.name === tool)!.side_effect;
const covered = (tool: string, patterns: string[]) => patterns.some((p) => p === tool || (p.endsWith(".*") && tool.startsWith(p.slice(0, -1))));
const covers = (pattern: string) => TOOLS.filter((x) => covered(x, [pattern]));

type Said = { asked: string; rules: string[]; banned: Map<string, string> };

/** The description, split into what it asks for, the rules it sets, and the tools it rules out. */
function read(text: string): Said {
  const said: Said = { asked: "", rules: [], banned: new Map() };
  const ban = (tool: string, why: string) => said.banned.has(tool) || said.banned.set(tool, why);
  sentencesOf(straight(text).replace(PASSIVE, "no $1")).forEach((words, n) => {
    const parts = words.split(/[,;]\s*|\s+(?=(?:but|however)\s)/).filter((p) => p.trim());
    const asked: string[] = [];
    const nevers: string[] = [];
    for (let k = 0; k < parts.length; ) {
      const part = parts[k++];
      const only = ONLY_BY.exec(part.replace(/[ .!?]+$/, ""))?.[0];
      if (only) ban(only.toLowerCase().includes("mail") ? "messaging.send_sms" : "messaging.send_email", only);
      const m = NEGATED.exec(part);
      if (!m) {
        asked.push(part);
        const rule = n === 0 && SAID_AS_RULE.exec(part);
        if (rule) said.rules.push(sentence(rule[0]));
        continue;
      }
      const end = m.index + m[0].length;
      let scope = part.slice(m.index);
      const turn = TURN.exec(scope);
      if (turn) {
        parts.splice(k, 0, scope.slice(turn.index + turn[0].length));
        scope = scope.slice(0, turn.index);
      } else {
        // "never issue refunds, give discounts or cancel appointments"
        while (k < parts.length && CONTINUES.test(parts[k]) && !NEGATED.test(parts[k]) && !/^(?:but|however|always|only|just)\b/i.test(parts[k])) scope += `, ${parts[k++]}`;
      }
      asked.push(part.slice(0, m.index));
      if (THEIRS.test(part.slice(0, end)) && !GETS.test(part.slice(end))) continue;
      const clause = scope.trim().replace(/[.!?]+$/, "");
      nevers.push(clause);
      if (!LIMIT.test(scope.slice(m[0].length))) for (const [what, tools] of RULED_OUT) if (what.test(clause)) for (const tool of tools.flatMap(covers)) ban(tool, clause);
    }
    if (n === 0) said.rules.push(...nevers.map(sentence));
    else if (nevers.length || RULE.test(words)) said.rules.push(sentence(words));
    said.asked += `${asked.map((a) => a.trim()).filter(Boolean).join(", ")}\n`;
  });
  return said;
}

/** The tools minus everything the description rules out. 'billing.*' becomes the ones that are left. */
function without(patterns: string[], { banned }: Said, notes: string[]): string[] {
  const dropped = new Map<string, string[]>();
  const left = patterns.flatMap((p) => {
    const out = covers(p).filter((x) => banned.has(x));
    for (const x of out) dropped.set(banned.get(x)!, [...(dropped.get(banned.get(x)!) ?? []), x]);
    return out.length ? covers(p).filter((x) => !banned.has(x)) : [p];
  });
  for (const [why, list] of dropped) notes.push(`Left out ${unique(list).join(", ")} because you said '${why}'.`);
  return unique(left);
}

/** 'can refund up to $50 without asking': a go-ahead for one action or up to an amount, not for everything. */
function aloneOnOneThing(text: string): string | null {
  let found: string | null = null;
  for (const part of straight(text).replace(new RegExp(BUDGET, "gi"), "").split(ONE_THING)) {
    if (!has(part.toLowerCase(), AUTONOMOUS).length) continue;
    if (!AMOUNT.test(part) && !ADDED_ON.test(part)) return null; // they said it about the whole job as well
    found ||= part.trim();
  }
  return found;
}

function autonomyAsked(text: string): [S["Autonomy"], why: string] | null {
  const low = straight(text.toLowerCase());
  const suggest = has(low, SUGGEST)[0];
  if (suggest) return ["suggest", suggest];
  const ask = NOT_ALONE.exec(low)?.[0] ?? has(low, ASK_FIRST)[0];
  if (ask) return ["act_with_approval", ask];
  const alone = !aloneOnOneThing(text) && has(low, AUTONOMOUS)[0];
  return alone ? ["autonomous", alone] : null;
}

export function draftAgent(description: string, taken: string[]): S["AgentDraftResult"] {
  const text = description.trim();
  const low = text.toLowerCase();
  const said = read(text);
  const asked = said.asked.toLowerCase();
  const notes: string[] = [];

  // Most of its words wins, in what's asked for and then in everything said ("never cancel an appointment" is still
  // about appointments); on a tie the more specific job (listed later) wins.
  const work = asked.replace(/\bhelp\s+(?:me|us|with)\b/g, ""); // that's a request, not the help desk
  const [best] = TEMPLATES.map((tp, i) => ({ tp, i, hits: has(work, tp.keywords), all: has(low, tp.keywords).length })).sort((a, b) => b.hits.length - a.hits.length || b.all - a.all || b.i - a.i);
  const { hits } = best;
  const template = hits.length ? best.tp : TEMPLATES.find((x) => x.id === "support")!;
  notes.push(hits.length ? `Built on ${template.name} because you mentioned ${hits.slice(0, 3).map((h) => `'${h}'`).join(", ")}.` : "Couldn't tell what kind of work this is, so it's built on Support and can only look things up. Change that if it's wrong, and add the tools it needs.");

  const called = CALLED.exec(text);
  const name = called ? called[1].trim().replace(/[A-Za-z]+/g, (w) => w[0].toUpperCase() + w.slice(1).toLowerCase()) : template.name;
  let first = sentencesOf(text)[0] ?? "";
  if (called) first = first.replace(new RegExp(CALLED, "g"), "");
  first = first.split(/\s+/).filter(Boolean).join(" ").replace(LEAD_IN, "").replace(/^[ ,]+|[ ,]+$/g, "");

  // A guess doesn't get to change anything, and nothing gets a tool the words rule out.
  const tools = without(hits.length ? template.allowed_tools : template.allowed_tools.flatMap(covers).filter((x) => !changes(x)), said, notes);
  for (const [words, tool, why] of MENTIONS) {
    const more = without([tool], said, []).filter((x) => !covered(x, tools));
    if (!more.length || !has(asked, words).length) continue;
    tools.push(...more);
    notes.push(`Added ${more.join(", ")} for ${why}.`);
  }
  const bill = "billing.create_invoice";
  if (INVOICING.test(asked) && !said.banned.has(bill) && !covered(bill, tools)) {
    tools.push(bill);
    notes.push(`Added ${bill} for making invoices.`);
  }

  const wanted = autonomyAsked(text);
  const one = aloneOnOneThing(text);
  const autonomy = wanted?.[0] ?? template.autonomy;
  if (wanted) notes.push(`Autonomy set from '${wanted[1]}'.`);
  else if (autonomy === "act_with_approval" && !one) notes.push("It asks before changing anything; say 'on its own' if it shouldn't.");
  if (one) notes.push(`You said '${one}'. An agent can't be let off asking for one thing only, so it asks before every change.${/\brefund/i.test(one) ? " A refund always waits for a person's yes." : ""}`);

  const rules = unique(said.rules);
  if (rules.length) notes.push(`Added your ${rules.length === 1 ? "rule" : `${rules.length} rules`} to its instructions.`);

  const budget = BUDGET.exec(text);
  const cost = budget ? (budget[1] ?? (Number(budget[2]) / 100).toFixed(2)) : "0.50";
  if (budget) notes.push(`Spends at most $${cost} per run, as you said.`);
  const model = DEMO_MODELS.find((m) => low.includes(m.id) || low.includes(m.label.toLowerCase()))?.id ?? null;
  if (model) notes.push(`Uses ${model}.`);

  return {
    source: "offline",
    notes,
    draft: {
      name: name.slice(0, 200),
      key: keyFrom(name, taken),
      description: first ? sentence(first).slice(0, 300) : template.description,
      role: template.role,
      system_prompt: [template.instructions, ...rules.map((r) => `- ${r}`)].join("\n"),
      allowed_tools: tools,
      autonomy,
      max_tokens_per_run: 20000,
      max_cost_usd_per_run: cost,
      model,
      template: template.id,
    },
  };
}
