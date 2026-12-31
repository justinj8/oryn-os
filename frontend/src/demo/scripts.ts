/**
 * What each kind of agent does next. The same scripts the real system plays when it has no model to call
 * (backend/oryn/llm/replay/scripts), so a run here takes the steps it would take there. Each one is a pure function of
 * what has happened so far.
 */
import type { S } from "@/api/client";
import { money } from "./approvals";
import type { Call, Json, Thread } from "./world";

export type Move = { name: string; args: Json };
/** `today` is the business's own date. */
export type State = { stepKey: string; goal: string; trigger: Json; blackboard: Json; thread: Thread; tools: string[]; today: string };

const move = (name: string, args: Json = {}): Move => ({ name, args });
const finish = (summary: string, more: Json = {}) => move("control.finish", { summary, ...more });
const escalate = (reason: string) => move("control.escalate_to_human", { reason });

const last = (st: State, name: string): Call | undefined => st.thread.calls.filter((c) => c.name === name).pop();
/** This turn's calls: in a conversation the thread also holds the earlier ones. */
const turn = (st: State) => st.thread.calls.slice(st.thread.turn);
const now = (st: State, name: string): Call | undefined => turn(st).filter((c) => c.name === name).pop();
const result = (c: Call | undefined): Json => c?.result ?? {};
const said = (st: State) => st.thread.texts[st.thread.texts.length - 1] ?? st.goal;
const talking = (st: State) => st.stepKey.startsWith("conv");
const first = (name: unknown) => String(name || "there").split(" ")[0];
const title = (s: string) => s.replace(/\w\S*/g, (w) => w[0].toUpperCase() + w.slice(1));

// ---- what a customer means --------------------------------------------------------------------------

type Intent = "book" | "pick" | "refund" | "ask" | "person" | "greeting" | "goodbye" | "unknown";
const INTENTS: [Intent, RegExp][] = [
  // A question about a rule is for the knowledge base; it isn't a request to act.
  ["ask", /\bpolic(y|ies)\b|(^|[.!?]\s+|\bwhether )(can|could|are|is|do|does|what|when|how)?\b[^$.!?]*\brefund(s|ed|able|ing)?\b[^$]*\?(?!.*(\$|inv-))|\bwhether\b[^$]*\brefund/],
  ["refund", /refund|money back|chargeback|overcharged/],
  ["book", /reschedule|(move|change|cancel) my appointment/],
  ["pick", /\b(first|second|third) one\b|\bthat works\b|works for me|option [123]|\bthe (first|second|third)\b/],
  ["book", /\bbook|appointment|schedule|\bvisit\b|consult|come out|availab|checkup/],
  ["ask", /price|cost|quote|how much|estimate|invoice|\bbill|payment|charge|receipt|broken|not working|noise|leak|problem|issue|\bhelp|error|won't|doesn't|stopped|warranty|\bhours\b|\bopen\b/],
  ["goodbye", /thanks|thank you|\bbye\b|that's all/],
  ["greeting", /\b(hello|hi|hey|good (morning|afternoon|evening))\b/],
];
const PERSON = new RegExp(
  [
    /\b(?:need|want|get|give me|like|speak|talk|chat)\b[^.?!]{0,30}\b(?:person|human|representative|manager)\b/,
    /\b(?:speak|talk|chat) (?:to|with) (?:someone|somebody|an agent)\b/,
    /\b(?:someone|somebody|anyone|you) (?:please )?(?:call|phone|ring) me\b/,
    /^(?:an? )?(?:real |live )?(?:person|human|representative)(?:,? please)?$/,
  ]
    .map((re) => re.source)
    .join("|"),
);
export function intentOf(text: string): Intent {
  const t = text.toLowerCase();
  if (PERSON.test(t.replace(/^[\s.!?]+|[\s.!?]+$/g, ""))) return "person";
  return INTENTS.find(([, re]) => re.test(t))?.[0] ?? "unknown";
}

const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const NAMED = new RegExp(`\\b(next )?(${WEEKDAYS.join("|")})\\b`, "i");
const weekday = (day: string) => new Date(day).getUTCDay();
/** The day a customer names: "tomorrow", "Tuesday", "next Friday". */
function dayAsked(text: string, today: string): string | null {
  const ahead = (days: number) => new Date(Date.parse(today) + days * 86_400_000).toISOString().slice(0, 10);
  if (/tomorrow/i.test(text)) return ahead(1);
  if (/\btoday\b/i.test(text)) return today;
  const m = NAMED.exec(text);
  if (!m) return null;
  const days = (WEEKDAYS.findIndex((d) => d.toLowerCase() === m[2].toLowerCase()) - weekday(today) + 7) % 7;
  return ahead(days || (m[1] ? 7 : 0));
}

const NTH = [/\b(first|1st)\b/, /\b(second|2nd)\b/, /\b(third|3rd)\b/];
const NUMBER: Record<string, number> = { 1: 0, one: 0, 2: 1, two: 1, 3: 2, three: 2 };
/** "2", "option 2 please", "I'll take two", but not "Tuesday at 1", "2pm" or "one of us". */
const BY_NUMBER = /(?:^\W*|\b(?:option|number|slot|choice|time|take|pick|choose|go with)\s+#?)(1|2|3|one|two|three)\b(?!\s*(?::|\.\d|am\b|pm\b|a\.m|p\.m|o'clock|of\b))/;
/** Which of the times just offered a customer picks, as the real system's offline model reads it. */
export function choice(text: string): number | null {
  const t = text.toLowerCase();
  const nth = NTH.findIndex((re) => re.test(t));
  if (nth >= 0) return nth;
  const m = BY_NUMBER.exec(t);
  if (m) return NUMBER[m[1]];
  return /that works|works for me|\byes\b|sounds good|perfect/.test(t) ? 0 : null;
}

// ---- sales ------------------------------------------------------------------------------------------

function sales(st: State): Move {
  const t = st.trigger;
  if (!t.name && !t.email && !t.phone && st.tools.includes("messaging.send_email")) return outreach(st);
  const { email = null, phone = null } = t;
  const name = String(t.name ?? "there");
  const budget = Number(t.budget_usd ?? 0);
  const need = String(t.need || "general inquiry");
  if (!st.tools.includes("crm.find_contact")) return escalate("This agent isn't allowed to look people up, so it can't take on a new lead. Give it that tool, or a goal that fits what it does.");
  const found = last(st, "crm.find_contact");
  if (!found) return move("crm.find_contact", { email, phone, ...(t.name ? { name } : {}) });
  let contact = result(found).contact as Json | null;
  const saved = last(st, "crm.upsert_contact");
  if (!contact && !saved) return move("crm.upsert_contact", { name, email, phone, company: t.company ?? null, source: t.source ?? null, attributes: { need, budget_usd: budget } });
  contact ??= (result(saved).contact as Json) ?? {};
  const qualified = budget >= 3000;
  if (!last(st, "control.update_blackboard"))
    return move("control.update_blackboard", { facts: { qualified, budget_usd: budget, need, contact_id: contact.id ?? null, contact_email: email, contact_name: name, contact_phone: phone } });
  let deal: Json = {};
  if (qualified) {
    const made = last(st, "crm.create_deal");
    if (!made) return move("crm.create_deal", { title: `${title(need)} — ${t.company || name}`, amount_usd: budget, contact_id: contact.id ?? null });
    deal = (result(made).deal as Json) ?? {};
    if (Number(t.requested_discount_pct) > 0 && !last(st, "crm.apply_discount")) return move("crm.apply_discount", { deal_id: deal.id, discount_pct: Number(t.requested_discount_pct) });
  }
  if (email && !last(st, "control.remember")) {
    const prefers = t.preferred_time ? ` Prefers ${t.preferred_time} appointments.` : "";
    return move("control.remember", { fact: `Interested in ${need}; budget about $${Math.round(budget).toLocaleString("en-US")}.${prefers}` });
  }
  if (qualified)
    return move("control.handoff", {
      goal: "Book a 30-minute consultation within 5 business days and confirm by email.",
      role: "scheduler",
      context: { prefer: t.preferred_time || "any", deal_id: deal.id ?? null, deal_amount_usd: budget },
    });
  return finish(`Lead ${name} not yet qualified (budget $${Math.round(budget).toLocaleString("en-US")}); added to nurture.`, { outcome: "lead_nurtured" });
}

/** A sales agent sent to past customers rather than given a lead: who bought before, and a short note to each. */
function outreach(st: State): Move {
  const listed = last(st, "crm.list_deals");
  if (!listed) return move("crm.list_deals", {});
  const people = [...new Set(((result(listed).deals as Json[]) ?? []).map((d) => d.contact_id).filter(Boolean))].slice(-3);
  const looked = turn(st).filter((c) => c.name === "crm.get_contact");
  if (looked.length < people.length) return move("crm.get_contact", { contact_id: people[looked.length] });
  const mail = looked.map((c) => result(c).contact as Json | null).filter((c): c is Json => !!c?.email);
  const wrote = turn(st).filter((c) => c.name === "messaging.send_email").length;
  if (wrote < mail.length)
    return move("messaging.send_email", { to: mail[wrote].email, body: `Hi ${first(mail[wrote].name)}, it's been a while since we last looked after your system. Would you like us to book a tune-up?`, subject: "Time for a tune-up?" });
  return finish(wrote ? `Wrote to ${wrote} past customers about a tune-up.` : "Found no past customers to write to.");
}

// ---- scheduling -------------------------------------------------------------------------------------

type Slot = { starts_at: string; ends_at: string; when?: string };
const who = ({ blackboard: b, trigger: t }: State) => ({ id: b.contact_id ?? t.contact_id ?? null, email: b.contact_email ?? t.email ?? null, phone: b.contact_phone ?? t.phone ?? null, name: String(b.contact_name ?? t.name ?? "there") });

function prefers(st: State): string {
  const text = said(st).toLowerCase();
  if (text.includes("morning")) return "morning";
  if (text.includes("afternoon")) return "afternoon";
  return String(st.blackboard.prefer ?? st.trigger.preferred_time ?? "any");
}

const lookForSlots = (st: State, day?: string | null) => move("calendar.find_slots", { prefer: prefers(st), within_days: 5, duration_min: 30, ...(day && { day }) });
const slotsFound = (c: Call | undefined) => (result(c).slots as Slot[]) ?? [];
/** The time as the calendar said it, which is local. */
const whenIs = (st: State, startsAt: unknown) => st.thread.calls.filter((c) => c.name === "calendar.find_slots").flatMap(slotsFound).reverse().find((s) => s.starts_at === startsAt)?.when ?? String(startsAt);
const taken = (booked: Call | undefined) => !!result(booked).error;

function scheduler(st: State): Move {
  if (talking(st)) return schedulerTalking(st);
  const c = who(st);
  const customer = c.name === "there" ? "new customer" : c.name;
  const tries = turn(st).filter((x) => x.name === "calendar.book");
  const booked = tries[tries.length - 1];
  // Look again when a slot went to someone else: the openings have changed.
  if (!last(st, "calendar.find_slots") || (taken(booked) && turn(st).pop() === booked)) return lookForSlots(st);
  if (!booked || taken(booked)) {
    const [s] = slotsFound(last(st, "calendar.find_slots")).filter((x) => !tries.some((b) => b.args.starts_at === x.starts_at));
    if (!s || tries.length > 2) return escalate("No availability in the next 5 business days.");
    return move("calendar.book", { title: `Consultation: ${customer}`, starts_at: s.starts_at, ends_at: s.ends_at, contact_id: c.id });
  }
  const when = whenIs(st, booked.args.starts_at);
  const body = `Hi ${first(c.name)}, you're booked for ${when}. Reply to this ${c.email ? "email" : "text"} to reschedule.`;
  if (c.email && !last(st, "messaging.send_email")) return move("messaging.send_email", { to: c.email, body, subject: "Your appointment is confirmed" });
  if (!c.email && c.phone && !last(st, "messaging.send_sms")) return move("messaging.send_sms", { to: c.phone, body });
  return finish(`Booked ${c.name === "there" ? "a visit" : c.name} for ${when}.`, { reply: `You're booked for ${when}.`, outcome: "meeting_booked", outcome_value_usd: Number(st.blackboard.deal_amount_usd ?? 0) });
}

function schedulerTalking(st: State): Move {
  const c = who(st);
  const text = said(st);
  const intent = intentOf(text);
  if (intent === "person") return escalate("The customer asked for a person.");
  const offered = slotsFound(last(st, "calendar.find_slots"));
  const picked = offered.length ? choice(text) : null;
  if (picked !== null && offered[picked] && ["pick", "book", "unknown", "goodbye"].includes(intent)) {
    const booked = now(st, "calendar.book");
    if (!booked) return move("calendar.book", { title: `Appointment: ${c.name === "there" ? "website visitor" : c.name}`, starts_at: offered[picked].starts_at, ends_at: offered[picked].ends_at, contact_id: c.id });
    if (taken(booked)) return offer(st, "Sorry, that time was just taken. ");
    const when = whenIs(st, booked.args.starts_at);
    return finish(`Booked appointment for ${when}.`, { reply: `Done! You're booked for ${when}. See you then.`, outcome: "meeting_booked", outcome_value_usd: Number(st.blackboard.deal_amount_usd ?? 0) });
  }
  // The customer has moved on to something else: back to the agent that answers questions.
  if (["ask", "refund", "goodbye", "greeting"].includes(intent)) return move("control.handoff", { goal: "Help the customer with their question.", role: "support", context: {} });
  return offer(st);
}

function offer(st: State, opening = ""): Move {
  const looked = turn(st).filter((c) => c.name === "calendar.find_slots");
  const day = dayAsked(said(st), st.today);
  if (!looked.length) return lookForSlots(st, day);
  const slots = slotsFound(looked[looked.length - 1]);
  if (day && !slots.length && looked.length === 1) return lookForSlots(st);
  if (day && looked.length > 1) opening ||= `There's nothing open on ${WEEKDAYS[weekday(day)]}. `;
  if (!slots.length) return escalate("No availability found.");
  const options = slots.slice(0, 3).map((s, i) => `(${i + 1}) ${whenIs(st, s.starts_at)}`).join("; ");
  return finish("Offered appointment slots.", { reply: `${opening}I have these openings: ${options}. Which works best?` });
}

// ---- support ----------------------------------------------------------------------------------------

function support(st: State): Move {
  const next = supportDecides(st);
  const to = st.trigger.email;
  if (talking(st) || next.name !== "control.finish" || !to || !st.tools.includes("messaging.send_email")) return next;
  // On a ticket nobody is there to read a reply: it has to be sent.
  const written = now(st, "messaging.send_email");
  if (!written) return move("messaging.send_email", { to, body: `Hi ${first(st.trigger.name)},\n\n${next.args.reply}`, subject: st.trigger.subject ? `Re: ${st.trigger.subject}` : "About your request" });
  if (result(written).approved === false) next.args.summary += " The customer hasn't been told.";
  return next;
}

function supportDecides(st: State): Move {
  const text = talking(st) ? said(st) : String(st.trigger.body || st.trigger.text || st.goal);
  const intent = intentOf(text);
  if (intent === "person") return escalate("The customer asked for a person.");
  if (intent === "refund") return refund(st, text);
  if (intent === "book" || intent === "pick") return move("control.handoff", { goal: "Help the customer book an appointment.", role: "scheduler", context: {} });
  if (intent === "greeting") return finish("Greeted customer.", { reply: "Hi! How can I help you today?" });
  if (intent === "goodbye") return finish("Conversation closed.", { reply: "You're welcome — have a great day!", outcome: "ticket_resolved" });
  const searched = now(st, "docs.search");
  if (!searched) return move("docs.search", { k: 2, query: text });
  const top = (result(searched).hits as { title: string; snippet: string }[] | undefined)?.[0];
  if (top) return finish(`Answered from '${top.title}'.`, { reply: `${top.snippet} (from our ${top.title.toLowerCase()})`, outcome: "ticket_resolved" });
  if (intent === "unknown" && talking(st)) {
    if (st.thread.texts.filter((t) => intentOf(t) === "unknown").length >= 2) return escalate("Could not understand the customer's request twice.");
    return finish("Asked for clarification.", { reply: "Sorry, I didn't quite catch that. Could you tell me a bit more about what you need?" });
  }
  return escalate("No knowledge-base article matched the question.");
}

function refund(st: State, text: string): Move {
  const invoice = (s: unknown) => String(s ?? "").match(/\bINV-\d+\b/i)?.[0].toUpperCase();
  const asked = now(st, "control.ask_human");
  // A live customer may have given the invoice in one message and the amount in another.
  const earlier = talking(st) ? st.thread.texts.slice().reverse() : [text];
  const number = (asked && invoice(result(asked).answer)) || earlier.map(invoice).find(Boolean) || invoice(st.trigger.invoice_number);
  const amount = Number(earlier.map((s) => s.match(/\$\s?([\d,]+(?:\.\d{1,2})?)/)?.[1]?.replace(/,/g, "")).find(Boolean) ?? st.trigger.amount_usd ?? 0);
  if (!number || !amount) return finish("Asked for refund details.", { reply: "I can help with that. Which invoice (e.g. INV-1001) and how much should be refunded?" });
  const looked = now(st, "db.query");
  if (!looked || (looked.args.params as Json).n !== number) return move("db.query", { sql: "select id, amount_usd, refunded_usd from sb_invoices where number = :n", params: { n: number } });
  const row = (result(looked).rows as unknown[][] | undefined)?.[0];
  if (!row) {
    if (!talking(st) && !asked)
      return move("control.ask_human", {
        question: `A customer asked for a $${money(amount)} refund on ${number}, but there's no such invoice. Which invoice should it go on?`,
        why: "I'll refund that invoice instead, or tell the customer we couldn't find theirs.",
      });
    return finish(`Invoice ${number} not found.`, { reply: `I couldn't find invoice ${number}. Could you double-check the number?` });
  }
  const done = now(st, "billing.issue_refund");
  if (!done) return move("billing.issue_refund", { invoice_id: row[0], amount_usd: amount });
  const r = result(done);
  if (r.approved === false)
    return finish(`Refund of $${money(amount)} declined by a manager.`, { reply: `A manager reviewed your refund request and couldn't approve it${r.comment ? `: ${r.comment}` : "."}`, outcome: "ticket_resolved" });
  if (r.error) return escalate(`Refund failed: ${r.error}`);
  const paid = money(Number((r.applied_args as Json | undefined)?.amount_usd ?? amount));
  return finish(`Refunded $${paid} on ${number}.`, { reply: `Your refund of $${paid} for ${number} has been processed.`, outcome: "ticket_resolved" });
}

// ---- billing and reporting --------------------------------------------------------------------------

function ops(st: State): Move {
  const listed = last(st, "billing.list_overdue");
  if (!listed) return move("billing.list_overdue");
  const invoices = ((result(listed).invoices as Json[]) ?? []).slice(0, 3);
  const looked = st.thread.calls.filter((c) => c.name === "crm.get_contact");
  if (looked.length < invoices.length) return move("crm.get_contact", { contact_id: invoices[looked.length].contact_id });
  const byEmail = !st.tools.includes("messaging.send_sms") && st.tools.includes("messaging.send_email");
  const channel = byEmail ? "messaging.send_email" : "messaging.send_sms";
  const sent = st.thread.calls.filter((c) => c.name === channel).length;
  if (sent < invoices.length) {
    const inv = invoices[sent];
    const contact = (result(looked[sent]).contact as Json | null) ?? {};
    const body = `Hi ${first(contact.name)}, a friendly reminder that invoice ${inv.number} for $${money(Number(inv.amount_usd))} is past due. Reply PAY for a payment link.`;
    return byEmail ? move(channel, { to: contact.email, body, subject: `Invoice ${inv.number} is past due` }) : move(channel, { to: contact.phone, body });
  }
  const total = invoices.reduce((s, i) => s + Number(i.amount_usd), 0);
  return finish(`Sent ${sent} payment reminders covering $${money(total)} overdue.`);
}

const KPI_SQL = `select
  (select count(*) from sb_contacts where created_at > now() - interval '7 days') as new_leads,
  (select count(*) from sb_deals where created_at > now() - interval '7 days') as new_deals,
  (select coalesce(sum(amount_usd), 0) from sb_deals where created_at > now() - interval '7 days') as pipeline_usd,
  (select count(*) from sb_calendar_events where status = 'confirmed'
     and created_at > now() - interval '7 days') as meetings_booked,
  (select count(*) from sb_invoices where status = 'open' and due_date < current_date) as overdue_invoices`;

function reporting(st: State): Move {
  const asked = last(st, "db.query");
  if (!asked) return move("db.query", { sql: KPI_SQL, params: {} });
  const row = (result(asked).rows as number[][] | undefined)?.[0] ?? [];
  const lines = ((result(asked).columns as string[]) ?? []).map((k, i) => `${k.replace(/_/g, " ")}: ${Number(row[i]).toLocaleString("en-US")}`);
  if (!last(st, "messaging.send_email"))
    return move("messaging.send_email", { to: st.trigger.recipient ?? "owner@northwind.test", body: `Here is this week's summary:\n${lines.map((l) => `- ${l}`).join("\n")}`, subject: "Your weekly operations report" });
  return finish(`Weekly report delivered: ${lines.join("; ")}`, { outcome: "report_delivered" });
}

/** A person handed the chat back, and there's nothing the scripts can answer: don't ask for a person all over again. */
const PICKED_UP = finish("Picked the conversation up again after a person helped.", { reply: "Thanks for waiting. I'm back with you now. What else can I help with?" });

const ROLES: Record<S["AgentRole"], (st: State) => Move> = { sales, scheduler, support, ops, reporting };
/** Some failures have an answer of their own in the script; any other call is simply made again. */
const HANDLED: Record<string, string> = { scheduler: "calendar.book", support: "billing.issue_refund" };

export function nextMove(role: S["AgentRole"], st: State): Move {
  const { news } = st.thread;
  const next = news === "only" ? PICKED_UP : script(role, st);
  return news && next.name === "control.escalate_to_human" ? PICKED_UP : next;
}

function script(role: S["AgentRole"], st: State): Move {
  const failures = turn(st).filter((c) => c.result?.error);
  // Losing a slot to someone else isn't a fault: there are other times to offer.
  const failing = failures.find(({ name }) => failures.filter((c) => c.name === name).length >= (name === "calendar.book" ? 3 : 2));
  if (failing) return escalate(`${failing.name} kept failing; needs a human`);
  const latest = turn(st).pop();
  if (latest?.result?.error && latest.name !== HANDLED[role]) return move(latest.name, latest.args);
  return ROLES[role](st);
}
