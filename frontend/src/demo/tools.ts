/** What the agents' tools do to the demo's records, like the sandbox connectors (backend/oryn/connectors/sandbox). */
import type { S } from "@/api/client";
import { db, emit, now, nowMs, omit, uuid, type Booking, type Invoice, type Json, type Message } from "./world";
import { money } from "./approvals";
import { BUSINESS_TZ, localDate, said } from "./times";

const lower = (v: unknown) => (v ? String(v).toLowerCase() : null);
const fail = (error: string): Json => ({ error, class: "non_retryable" });

export function findContact(email: unknown, phone: unknown, name?: unknown) {
  const all = db.contacts.all();
  const same = (c: { name: string }) => !name || c.name.toLowerCase() === lower(name);
  return all.find((c) => !!email && c.email === lower(email)) ?? all.find((c) => !!phone && c.phone === phone && same(c));
}
export const overdue = (): Invoice[] => {
  const today = now().slice(0, 10);
  return db.invoices.all().filter((i) => i.status === "open" && i.due_date < today).sort((a, b) => a.number.localeCompare(b.number));
};

// ---- the calendar -----------------------------------------------------------------------------------

const CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: BUSINESS_TZ, weekday: "short", hour: "numeric", minute: "numeric", hourCycle: "h23" });
const HALF_HOUR = 30 * 60_000;
const DAY = 86_400_000;
const DAYS_AHEAD = 365;
const busy = (from: number, to: number) => [...db.calendar.all().filter((b) => b.status === "confirmed"), ...db.blocks.all()].some((b) => Date.parse(b.starts_at) < to && Date.parse(b.ends_at) > from);
const clock = (ms: number) => {
  const p = Object.fromEntries(CLOCK.formatToParts(ms).map((x) => [x.type, x.value]));
  return { weekday: p.weekday, hour: Number(p.hour) + Number(p.minute) / 60 };
};

/** The next open slots within so many business days, or those on one `day`. */
export function findSlots({ duration_min = 30, within_days = 5, prefer = "any", day = null }: Json): { starts_at: string; ends_at: string }[] {
  const length = Number(duration_min) * 60_000;
  const only = day ? String(day) : null;
  if (only && (only < localDate(nowMs()) || only > localDate(nowMs() + DAYS_AHEAD * DAY))) return [];
  const last = only ? Date.parse(only) + 2 * DAY : Infinity;
  const out: { start: number; hour: number }[] = [];
  const days = new Set<number>();
  for (let t = Math.max(Math.floor(nowMs() / HALF_HOUR + 1) * HALF_HOUR, only ? Date.parse(only) : 0); days.size <= Number(within_days) && t < last; t += HALF_HOUR) {
    const { weekday, hour } = clock(t);
    if (weekday === "Sat" || weekday === "Sun" || hour < 9 || hour + length / 3_600_000 > 17 || (only && localDate(t) !== only)) continue;
    days.add(Math.floor(t / DAY));
    if (days.size <= Number(within_days) && !busy(t, t + length)) out.push({ start: t, hour });
  }
  const wrong = (hour: number) => (prefer === "morning" ? hour >= 12 : prefer === "afternoon" ? hour < 12 : false);
  out.sort((a, b) => Number(wrong(a.hour)) - Number(wrong(b.hour)) || a.start - b.start);
  return out.slice(0, 6).map(({ start }) => ({ starts_at: new Date(start).toISOString(), ends_at: new Date(start + length).toISOString() }));
}

// ---- the knowledge base -----------------------------------------------------------------------------

const STOP = new Set("the a an is are what your my of to do you for and in how i".split(" "));
const terms = (s: string) => new Set((s.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter((w) => !STOP.has(w) && w.length > 1));
export function searchDocs(query: string, k = 3) {
  const q = terms(query);
  const hits = (s: string) => [...terms(s)].filter((w) => q.has(w)).length;
  return db.documents
    .all()
    .map((d) => ({ id: d.id, title: d.title, snippet: d.body.slice(0, 280), score: 2 * hits(d.title) + hits(d.body) }))
    .filter((h) => h.score > 0)
    .sort((a, b) => b.score - a.score)
    .slice(0, k);
}

// ---- messages ---------------------------------------------------------------------------------------

export function message(m: Partial<Message> & { channel: string; body: string }): Message {
  const row = { id: uuid(), created_at: now(), direction: "out", to_addr: null, from_addr: "agents@oryn.local", subject: null, conversation_id: null, sent_at: now(), ...m };
  emit("message.sent");
  return db.messages.put(row);
}
const sent = (m: Message): Json => ({ message: { id: m.id, body: m.body, channel: m.channel, subject: m.subject, to_addr: m.to_addr, direction: m.direction, conversation_id: m.conversation_id } });
const bare = <T extends { created_at: string }>(row: T) => omit(row, "created_at");

// ---- the tools --------------------------------------------------------------------------------------

const week = () => new Date(nowMs() - 7 * 86_400_000).toISOString();
export const TOOL: Record<string, (args: Json) => Json> = {
  "crm.find_contact": (a) => {
    const c = findContact(a.email, a.phone, a.name);
    return c ? { found: true, contact: bare(c) } : { found: false, contact: null };
  },
  "crm.get_contact": (a) => {
    const c = db.contacts.get(String(a.contact_id));
    return { contact: c ? bare(c) : null };
  },
  "crm.list_deals": (a) => ({ deals: db.deals.all().filter((d) => !a.contact_id || d.contact_id === a.contact_id).slice(0, 20).map(bare) }),
  "crm.upsert_contact": (a) => {
    const old = findContact(a.email, a.phone, a.name);
    const keep = (k: "phone" | "company" | "source") => (a[k] as string | null | undefined) ?? old?.[k] ?? null;
    const c = {
      ...(old ?? { id: uuid(), created_at: now(), status: "lead" }),
      name: String(a.name),
      email: lower(a.email) ?? old?.email ?? null,
      phone: keep("phone"),
      company: keep("company"),
      source: keep("source"),
      attributes: { ...old?.attributes, ...(a.attributes as Json) },
    };
    return { contact: bare(db.contacts.put(c)) };
  },
  "crm.add_note": () => ({ ok: true }),
  "crm.create_deal": (a) => ({
    deal: bare(db.deals.put({ id: uuid(), created_at: now(), contact_id: (a.contact_id as string) ?? null, title: String(a.title), amount_usd: Number(a.amount_usd).toFixed(2), stage: "qualified", discount_pct: "0.00" })),
  }),
  "crm.apply_discount": (a) => {
    const d = db.deals.get(String(a.deal_id));
    if (!d) return fail(`deal ${a.deal_id} not found`);
    return { deal: bare(db.deals.put({ ...d, discount_pct: Number(a.discount_pct).toFixed(2) })) };
  },
  "calendar.find_slots": (a) => ({ slots: findSlots(a).map((s) => ({ ...s, when: said(s.starts_at) })) }),
  "calendar.book": (a) => {
    if (busy(Date.parse(String(a.starts_at)), Date.parse(String(a.ends_at)))) return fail("slot no longer available");
    const b: Booking = { id: uuid(), created_at: now(), title: String(a.title), contact_id: (a.contact_id as string) ?? null, starts_at: String(a.starts_at), ends_at: String(a.ends_at), status: "confirmed" };
    return { ...bare(db.calendar.put(b)), when: said(b.starts_at) };
  },
  "billing.list_overdue": () => ({ invoices: overdue().map(bare) }),
  "billing.issue_refund": (a) => {
    const i = db.invoices.get(String(a.invoice_id));
    if (!i) return fail(`invoice ${a.invoice_id} not found`);
    const [amount, left] = [Number(a.amount_usd), Number(i.amount_usd) - Number(i.refunded_usd)];
    if (!(amount > 0) || amount > left) return fail(`refund of $${money(amount)} exceeds refundable balance $${money(left)}`);
    return { invoice: bare(db.invoices.put({ ...i, refunded_usd: (Number(i.refunded_usd) + amount).toFixed(2), status: amount === left ? "refunded" : i.status })) };
  },
  "docs.search": (a) => ({ hits: searchDocs(String(a.query), Number(a.k ?? 3)) }),
  "messaging.send_email": (a) => sent(message({ channel: "email", to_addr: String(a.to), subject: String(a.subject ?? ""), body: String(a.body) })),
  "messaging.send_sms": (a) => sent(message({ channel: "sms", to_addr: String(a.to), body: String(a.body) })),
  // The two questions the scripts ask of the database: an invoice by its number, and the week's figures.
  "db.query": (a) => {
    const n = (a.params as Json | undefined)?.n;
    if (n) return { columns: ["id", "amount_usd", "refunded_usd"], rows: db.invoices.all().filter((i) => i.number === n).map((i) => [i.id, Number(i.amount_usd), Number(i.refunded_usd)]) };
    const since = week();
    const fresh = <T extends { created_at: string }>(rows: T[]) => rows.filter((r) => r.created_at > since);
    const deals = fresh(db.deals.all());
    return {
      columns: ["new_leads", "new_deals", "pipeline_usd", "meetings_booked", "overdue_invoices"],
      rows: [[fresh(db.contacts.all()).length, deals.length, deals.reduce((s, d) => s + Number(d.amount_usd), 0), fresh(db.calendar.all()).filter((b) => b.status === "confirmed").length, overdue().length]],
    };
  },
};

/** Practice: what a tool answers when nothing may really happen (backend/oryn/agents/practice.py). */
export function pretendTool(tool: string, args: Json): Json {
  const id = uuid();
  const out: Json = { practice: true, performed: false, note: "Practice run: this wasn't really done. Carry on as if it worked." };
  if (tool === "crm.upsert_contact") return { ...out, contact: { id, ...args } };
  if (tool === "crm.create_deal") return { ...out, deal: { id, discount_pct: 0, stage: "open", ...args } };
  if (tool === "crm.apply_discount") return { ...out, deal: { id: args.deal_id, discount_pct: args.discount_pct } };
  if (tool === "calendar.book") return { ...out, id, status: "confirmed", ...args };
  if (tool.startsWith("messaging.")) return { ...out, message: { id, status: "not sent (practice)", ...args } };
  if (tool === "billing.issue_refund") return { ...out, invoice: { id: args.invoice_id, refunded_usd: args.amount_usd } };
  return { ...out, ok: true };
}

/** The outage a connector's settings ask for on the Integrations page, or null when the call goes through. */
export function outage(connector: string, tool: string, attempt: number): string | null {
  const s = (db.connectors.all().find((c) => c.kind === connector) as S["ConnectorOut"] | undefined)?.settings ?? {};
  if (attempt <= Number(s.fail_attempts ?? 0)) return `sandbox: simulated outage in ${tool} (attempt ${attempt})`;
  if (Math.random() < Number(s.failure_rate ?? 0)) return `sandbox: injected transient failure in ${tool}`;
  return null;
}
export const latency = (connector: string) => Math.min(5000, Number(db.connectors.all().find((c) => c.kind === connector)?.settings.latency_ms ?? 0));
