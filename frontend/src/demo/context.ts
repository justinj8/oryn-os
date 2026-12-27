/**
 * What a person needs to know to decide a request (backend/oryn/services/request_context.py): who the customer is, what
 * they wrote, which record it touches, which agent is asking, who decided, and what happens if nobody does.
 */
import type { S } from "@/api/client";
import { blocked, nextUp } from "./approvals";
import { db, omit, type Approval, type Contact, type Json, type Message, type Run } from "./world";

type Customer = S["CustomerOut"];
const LONGEST_MESSAGE = 4000;
const FIELDS = ["name", "company", "email", "phone"] as const;

/** A short piece of text from something that could hold anything. */
function text(value: unknown, limit = 320): string | null {
  if (typeof value !== "string" && !Number.isInteger(value)) return null;
  const s = String(value).trim();
  return (s.length > limit ? `${s.slice(0, limit).trimEnd()}…` : s) || null;
}

const usd = (n: unknown) => `$${Number(n).toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
const known = (c: Customer) => FIELDS.some((k) => c[k]);
const card = ({ name, company, email, phone }: Contact): Customer => ({ name, company, email, phone });

/** By address only: anyone can write in under somebody else's name. */
const samePerson = (c: Contact, who: Customer) => (who.email && c.email ? who.email.toLowerCase() === c.email.toLowerCase() : !!who.phone && who.phone === c.phone);

/** What the customer said last in a chat, or last before the request was decided. */
function lastWords(a: Approval, run: Run): Message | undefined {
  const chat = db.chats.all().find((c) => c.run_id === run.id);
  if (!chat) return undefined;
  const said = db.messages.all().filter((m) => m.conversation_id === chat.id && m.direction === "in" && (!a.decided_at || m.sent_at <= a.decided_at));
  return said.sort((x, y) => y.sent_at.localeCompare(x.sent_at))[0];
}

/** What a customer sent, as opposed to what the workspace typed into a scheduled task. */
const sent = (run: Run): Json | null => (run.trigger && !("scheduled_for" in run.trigger) ? run.trigger : null);

/** Who set this off, as far as they said: what came in, or the address a chat comes from. */
function sender(run: Run, words: Message | undefined): Customer | null {
  if (run.detail.kind === "conversation" && !words) return {};
  if (words) {
    const address = text(words.from_addr);
    // Chats are titled after whoever is writing; a visitor or a number is not a name.
    const who = ["chat", "sms"].includes(words.channel) ? run.detail.title.split(" with ").slice(1).join(" with ").trim() : "";
    const name = who && who !== "a website visitor" && !who.includes("@") && !who.startsWith("+") ? who : null;
    // Nobody known is still somebody: the record's owner is not who is writing.
    return { name, ...(address && { [address.includes("@") ? "email" : "phone"]: address }) };
  }
  const p = sent(run);
  const said = p && Object.fromEntries(FIELDS.map((k) => [k, text(p[k])]));
  return said && known(said) ? said : null;
}

function wrote(run: Run): string | null {
  const p = sent(run);
  if (!p) return null;
  const body = ["body", "message", "text", "notes", "need"].map((k) => text(p[k], LONGEST_MESSAGE)).find(Boolean);
  return [text(p.subject), body].filter(Boolean).join("\n") || null;
}

/** Whoever wrote in, filled in from the CRM. The record's owner only when nobody wrote in: someone asking about another
 * customer's invoice must not be shown as that customer. */
function customerOf(from: Customer | null, owner: Contact | undefined): Customer | null {
  if (!from) return owner ? card(owner) : null;
  const match = db.contacts.all().find((c) => samePerson(c, from));
  return Object.fromEntries(FIELDS.map((k) => [k, from[k] || match?.[k] || null]));
}

function records(a: Approval, run: Run) {
  const ids = a.kind === "action" ? a.action_args : { ...run.trigger, ...run.detail.blackboard, ...a.action_args };
  const id = (k: string) => (typeof ids[k] === "string" ? (ids[k] as string) : null);
  const [invoice, deal, booking] = [db.invoices.get(id("invoice_id")), db.deals.get(id("deal_id")), db.calendar.get(id("booking_id"))];
  const owner = db.contacts.get(invoice ? invoice.contact_id : deal ? deal.contact_id : booking ? booking.contact_id : id("contact_id"));
  return { invoice, deal, booking, owner };
}

const when = (iso: string) => {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(iso)).map((x) => [x.type, x.value]));
  return `${p.weekday} ${p.month} ${p.day}, ${p.hour}:${p.minute}`;
};

function about({ invoice, deal, booking, owner }: ReturnType<typeof records>, customer: Customer | null): string | null {
  const theirs = owner && customer && (samePerson(owner, customer) || FIELDS.every((k) => (customer[k] ?? null) === (owner[k] ?? null)));
  const whose = owner && !theirs ? ` for ${owner.name}` : "";
  if (invoice) return `Invoice ${invoice.number}${whose}, ${usd(invoice.amount_usd)} ${invoice.status}${Number(invoice.refunded_usd) ? `, ${usd(invoice.refunded_usd)} already refunded` : ""}`;
  if (deal) return `Deal “${deal.title}”${whose}, ${usd(deal.amount_usd)}${Number(deal.discount_pct) ? `, already ${Number(deal.discount_pct)}% off` : ""}`;
  if (booking) return `Appointment “${booking.title}”${whose}, ${when(booking.starts_at)}`;
  return whose ? `Customer record${whose}` : null;
}

/** The agent that asked: the last one at work on that step when it did. Steps and failures aren't asked by an agent. */
function asker(a: Approval, run: Run) {
  if (a.kind === "customer") return db.agents.get(a.asked_by);
  if (a.kind === "gate" || a.kind === "failure" || "limit_usd" in a.action_args) return undefined;
  const worked = run.spans.filter((s) => s.kind === "agent" && s.name.endsWith(` · ${a.step_id}`) && s.started_at <= a.requested_at);
  return db.agents.get(worked[worked.length - 1]?.agent_id);
}

/** A request as whoever is signed in sees it. The only way one leaves the demo, so every screen says the same. */
export function shown(a: Approval): S["ApprovalOut"] {
  const run = db.runs.get(a.run_id)!;
  const pending = a.status === "pending";
  const why = pending ? blocked(a) : null;
  const words = lastWords(a, run);
  const found = records(a, run);
  const customer = customerOf(sender(run, words), found.owner);
  const agent = asker(a, run);
  return {
    ...omit(a, "asked_by"),
    can_decide: pending && !why,
    blocked_reason: why,
    customer: customer && known(customer) ? customer : null,
    customer_message: words ? text(words.body, LONGEST_MESSAGE) : wrote(run),
    about: about(found, customer),
    agent_id: agent?.id ?? null,
    agent_name: agent?.name ?? null,
    agent_note: null, // the scripted agents only act; they write nothing next to it
    decided_by_name: db.members.get(a.decided_by)?.name ?? null,
    escalates_to: pending && a.kind !== "customer" ? nextUp(a) : null,
  };
}
