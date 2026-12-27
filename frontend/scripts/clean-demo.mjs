// Tidies a recording made by record-demo.mjs, so the hosted demo reads like one business's real month.
//
//   node scripts/clean-demo.mjs [recording, default src/demo/snapshot.json]
//
// It rewrites the file in place: test customers get real names, requests are for heating and cooling work, runs are
// spread over working days (some of them up to a week ahead: the demo hides those until their time comes), bookings land
// on free weekday slots, and the records are rebuilt from what the runs did, so the two always agree.
// The result only depends on the recording. Running it on a tidied file changes nothing.
import { createHash } from "node:crypto";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const FILE = process.argv[2] ?? fileURLToPath(new URL("../src/demo/snapshot.json", import.meta.url));
const snap = JSON.parse(readFileSync(FILE, "utf8"));
if (snap.tidied) {
  console.log("already tidied");
  process.exit(0);
}

const MINUTE = 60_000;
const HALF_HOUR = 30 * MINUTE;
const DAY = 86_400_000;
const STAMP = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?Z$/;

const ms = (iso) => Date.parse(iso);
const iso = (t) => new Date(t).toISOString();
const slotIso = (t) => iso(t).replace(".000Z", "Z");
const pad = (n) => String(n).padStart(2, "0");
const CLOCK = new Intl.DateTimeFormat("en-US", { timeZone: "America/New_York", weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
/** "Tue Dec 29, 9:00 AM", the way the agents write a time to a customer. */
const spoken = (t) => {
  const p = Object.fromEntries(CLOCK.formatToParts(t).map((x) => [x.type, x.value]));
  return `${p.weekday} ${p.month} ${p.day}, ${p.hour}:${p.minute} ${p.dayPeriod}`;
};
const weekday = (t) => new Date(t).getUTCDay() % 6 !== 0;
const titled = (s) => s.replace(/\w\S*/g, (w) => w[0].toUpperCase() + w.slice(1));
const usd = (n) => Math.round(n).toLocaleString("en-US");
const idFor = (name) => createHash("sha256").update(name).digest("hex").replace(/^(.{8})(.{4}).(.{3}).(.{3})(.{12}).*$/, "$1-$2-4$3-8$4-$5");

let state = 20261125;
function random() {
  state = (state + 0x6d2b79f5) | 0;
  let t = Math.imul(state ^ (state >>> 15), 1 | state);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}
const pick = (list) => list[Math.floor(random() * list.length)];
function shuffle(list) {
  for (let i = list.length - 1; i > 0; i--) {
    const j = Math.floor(random() * (i + 1));
    [list[i], list[j]] = [list[j], list[i]];
  }
  return list;
}
/** A copy of `value` with `fn` applied to every string in it. */
function each(value, fn) {
  if (typeof value === "string") return fn(value);
  if (Array.isArray(value)) return value.map((v) => each(v, fn));
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, each(v, fn)]));
  return value;
}
/** Applies replacements to everything a run says, wherever it says it. */
const reword = (run, pairs) => JSON.parse(pairs.reduce((text, [from, to]) => text.replaceAll(from, to), JSON.stringify(run)));

const about = (run) => run.detail.title.split(" for ")[1];
const isLead = (run) => run.detail.title.startsWith("New lead");
const isTicket = (run) => run.detail.title.startsWith("New ticket");
const calls = (run, name) => run.spans.filter((s) => s.kind === "tool_call" && s.name.replace(" (approved)", "") === name && s.status === "ok");
const outputs = (run, name) => calls(run, name).map((s) => s.output);

// ---- who and what ---------------------------------------------------------------------------------

/** Requests recorded while testing: one customer, over and over, or a name no customer has. */
const REPEATED = /^(Dana Reyes|Chaos Test \d+)$/;
const PEOPLE = [
  ["Elena Vargas", "Vargas Residence"], ["Tom Whitaker", "Whitaker Farm"], ["Amara Obi", "Obi Tailoring"], ["Joel Kessler", null],
  ["Renee Dubois", "Dubois Florist"], ["Victor Tran", "Tran Auto Repair"], ["Nadia Rahman", null], ["Caleb Foster", "Foster Print Shop"],
  ["Ingrid Holm", "Holm Bakery"], ["Andre Mitchell", null], ["Yuki Tanaka", "Tanaka Ramen"], ["Paul Brennan", "Brennan Hardware"],
  ["Carla Mendes", "Mendes Laundry"], ["Simon Achterberg", "Lakeside Storage"], ["Fatima Zahra", null], ["Dana Reyes", "Reyes Co"],
];
const NEEDS = { "teeth whitening": "ductless mini-split install", "new patient cleaning": "boiler replacement", "invisalign consult": "water heater replacement" };
/** Nobody spends $12,000 on a tune-up: a small job with a large budget is the larger job. */
const LARGER = { "AC tune-up": "AC replacement", "duct cleaning": "ductwork replacement", "smart thermostat": "zoned heating install", "emergency repair": "furnace replacement" };
const SMALLER = { "boiler replacement": "boiler repair", "ductless mini-split install": "mini-split repair", "water heater replacement": "water heater repair", "furnace replacement": "furnace repair", "heat pump install": "heat pump repair" };
const BUDGETS = [6400, 7200, 7800, 8900, 9600, 11200, 13400, 15800];
const QUESTIONS = { "I have a tooth pain since yesterday": ["There's water pooling under my indoor unit", "The air from one vent is much colder than the rest", "My thermostat screen has gone blank"] };

function rename(run, i) {
  const [name, company] = PEOPLE[i];
  const contact = outputs(run, "crm.find_contact")[0]?.contact ?? outputs(run, "crm.upsert_contact")[0].contact;
  const [old, budget, discount] = [about(run), BUDGETS[i % BUDGETS.length], [12, 15, 18, 20][i % 4]];
  const [oldBudget, oldDiscount] = [run.detail.blackboard.budget_usd, calls(run, "crm.apply_discount")[0]?.input.discount_pct ?? 15];
  const email = `${name.toLowerCase().replace(" ", ".")}@example.com`;
  const text = JSON.stringify(run)
    .replace(/(dana|chaos)\.\d+@example\.com/g, email)
    .replaceAll(contact.phone, `+1202555${String(100 + i * 7).padStart(4, "0")}`)
    .replaceAll(contact.id, idFor(`contact ${name}`))
    .replaceAll(old, name)
    .replaceAll(`— ${contact.company ?? name}`, `— ${company ?? name}`)
    .replaceAll(`"company":${JSON.stringify(contact.company)}`, `"company":${JSON.stringify(company)}`)
    .replace(new RegExp(`\\b(Hi|out,) ${old.split(" ")[0]}\\b`, "g"), `$1 ${name.split(" ")[0]}`)
    .replace(new RegExp(`\\b${oldBudget}\\b`, "g"), budget)
    .replaceAll(usd(oldBudget), usd(budget))
    .replaceAll(`"discount_pct":${oldDiscount}`, `"discount_pct":${discount}`)
    .replaceAll(`"discount_pct":"${oldDiscount}.0"`, `"discount_pct":"${discount}.0"`)
    .replaceAll(`${oldDiscount}.0%`, `${discount}.0%`)
    .replaceAll(`discount ${oldDiscount}%`, `discount ${discount}%`);
  return JSON.parse(text);
}

function tidyWords(run, i) {
  if (isLead(run)) {
    const { need, budget_usd } = run.detail.blackboard;
    let now = NEEDS[need] ?? need;
    now = (budget_usd > 3000 ? LARGER : SMALLER)[now] ?? now;
    const recorded = need.replace(/\w\S*/g, (w) => w.split("-").map((p) => p[0].toUpperCase() + p.slice(1).toLowerCase()).join("-"));
    run = reword(run, [[need, now], [`${recorded} —`, `${titled(now)} —`]]);
  }
  for (const [asked, instead] of Object.entries(QUESTIONS)) run = reword(run, [[asked, instead[i % instead.length]]]);
  return reword(run, [["Maple Dental", "Maple Street Books"], ["after 1 escalations", "after 1 escalation"], ['"comment":"chaos demo"', '"comment":null']]);
}

// ---- when -----------------------------------------------------------------------------------------

const captured = ms(snap.capturedAt);
const anchor = Math.floor(captured / DAY) * DAY;
const [FROM, TO] = [anchor - 61 * DAY, anchor + 7 * DAY]; // a 30-day figure has 30 days before it to compare with

/** `n` moments on working days during the hours people write in: some days are busier, and each month a little more so. */
function moments(n) {
  const days = [];
  for (let d = FROM; d < TO; d += DAY) if (weekday(d)) days.push([d, (0.6 + random() * 0.8) * (0.7 + (0.6 * (d - FROM)) / (TO - FROM))]);
  const total = days.reduce((sum, [, w]) => sum + w, 0);
  const out = [];
  let owed = 0;
  for (const [d, w] of days) for (owed += (n * w) / total; owed >= 0.5 && out.length < n; owed--) out.push(d + 13 * 60 * MINUTE + Math.floor(random() * 9.2 * 60 * MINUTE));
  while (out.length < n) out.push(days[days.length - 1][0] + 14 * 60 * MINUTE + Math.floor(random() * 6 * 60 * MINUTE));
  return out.sort((a, b) => a - b);
}

const booked = new Set();
/** The openings the calendar has from `t` on: weekdays, inside business hours in winter and in summer time. */
function openings(t, prefer, n) {
  const first = Math.max(t + 2 * 60 * MINUTE, Math.floor(t / DAY) * DAY + pick([0, 1, 1, 2, 2, 3, 4]) * DAY);
  const all = [];
  for (let s = Math.ceil(first / HALF_HOUR) * HALF_HOUR; all.length < 40; s += HALF_HOUR) {
    const hour = (s % DAY) / (60 * MINUTE);
    if (weekday(s) && hour >= 14 && hour <= 20.5 && !booked.has(s)) all.push(s);
  }
  const wrong = (s) => (prefer === "morning" ? s % DAY >= 17 * 60 * MINUTE : prefer === "afternoon" ? s % DAY < 17 * 60 * MINUTE : false);
  return [...all.filter((s) => !wrong(s)), ...all.filter(wrong)].slice(0, n);
}

/** Moves a run to `start`: its steps, what was decided and when, and the appointment it found. */
function retime(run, start) {
  const moved = start - ms(run.detail.started_at);
  // A person takes a while to decide. The recording's quick ones were a script.
  const quick = run.detail.approvals.find((a) => a.decided_at && ms(a.decided_at) - ms(a.requested_at) < 10_000);
  const thinking = quick ? (3 + random() * 50) * MINUTE : 0;
  // The real wait before a second reminder is three days. The recording skipped it.
  const waited = run.spans.find((s) => s.kind === "wait");
  const pause = waited ? Number(waited.output.seconds) * 1000 : 0;
  const at = (t) => t + moved + (quick && t >= ms(quick.decided_at) ? thinking : 0) + (waited && t >= ms(waited.ended_at) ? pause : 0);

  const looked = calls(run, "calendar.find_slots");
  const offered = [...new Set(looked.flatMap((s) => s.output.slots.map((x) => ms(x.starts_at))))];
  const open = looked.length ? openings(at(ms(looked[0].started_at)), looked[0].input.prefer, offered.length) : [];
  const slots = new Map(offered.map((old, i) => [old, open[i]]));
  const text = (v) => {
    for (const [old, now] of slots) v = v.replaceAll(spoken(old), `<slot ${now}>`); // marked first: one's new time may be another's old one
    return v.replace(/<slot (\d+)>/g, (_, t) => spoken(Number(t)));
  };
  const appointment = (v) => {
    if (Array.isArray(v)) return v.map(appointment);
    if (!v || typeof v !== "object") return v;
    const out = Object.fromEntries(Object.entries(v).map(([k, x]) => [k, appointment(x)]));
    if (slots.has(ms(v.starts_at))) Object.assign(out, { starts_at: `<at ${slots.get(ms(v.starts_at))}>`, ends_at: `<at ${slots.get(ms(v.starts_at)) + HALF_HOUR}>` });
    return out;
  };
  run = each(appointment(run), (v) => (v.startsWith("<at ") ? slotIso(Number(v.slice(4, -1))) : STAMP.test(v) ? iso(at(ms(v))) : text(v)));
  for (const a of run.detail.approvals) a.expires_at = iso(ms(a.requested_at) + 3_600_000 * (a.escalation_level + 1));
  run.detail.duration_s = (ms(run.detail.ended_at) - ms(run.detail.started_at)) / 1000;
  outputs(run, "calendar.book").forEach((b) => booked.add(ms(b.starts_at)));
  return run;
}

// ---- the runs -------------------------------------------------------------------------------------

/** What the customer sent, read back from what the agent did with it: it lets a run be started again or previewed. */
function triggerOf(run) {
  const name = about(run);
  if (isLead(run)) {
    const b = run.detail.blackboard;
    const saved = calls(run, "crm.upsert_contact")[0]?.input;
    const known = outputs(run, "crm.find_contact")[0]?.contact;
    const asked = run.detail.approvals[0]?.action_args.discount_pct ?? calls(run, "crm.apply_discount")[0]?.input.discount_pct;
    const time = JSON.stringify(run).match(/Prefers (morning|afternoon) appointments/)?.[1];
    return { name, email: b.contact_email, phone: b.contact_phone, company: (saved ?? known).company ?? null, need: b.need, budget_usd: b.budget_usd, source: saved?.source ?? "web", ...(asked ? { requested_discount_pct: asked } : {}), ...(time ? { preferred_time: time } : {}) };
  }
  if (!isTicket(run)) return null;
  const refund = run.detail.approvals[0];
  const invoice = calls(run, "db.query")[0]?.input.params.n;
  const body = refund ? `I'd like a refund of $${refund.action_args.amount_usd} on ${invoice}` : (calls(run, "docs.search")[0]?.input.query ?? "Hi, are you there?");
  return { name, email: `${name.toLowerCase().replace(" ", ".")}@example.com`, subject: refund ? "Refund" : "Help needed", body };
}

const IDENTIFIER = /(^|_)id$/;
const recorded = Object.values(snap.runs)
  .filter((r) => r.detail.ended_at) // one that is still waiting can't be carried on in the browser
  .sort((a, b) => a.detail.started_at.localeCompare(b.detail.started_at));
let person = 0;
let runs = recorded.map(({ summary, detail, spans }) => ({ detail: { ...detail, route: summary.route }, spans: [...spans].sort((a, b) => a.started_at.localeCompare(b.started_at)) }));
runs = runs.map((r) => (isLead(r) && REPEATED.test(about(r)) ? rename(r, person++) : r)).map(tidyWords);

const scheduled = { "Overdue invoice workflow": [-22, -19, -13, -8, -5], "Weekly schedule workflow": [-16, -9] }; // days from the recording's own
const timed = Object.entries(scheduled).flatMap(([title, days]) => runs.filter((r) => r.detail.title === title).map((r, i) => [r, anchor + days[i] * DAY + 14 * 60 * MINUTE + 1000 * (i + 2)]));
const others = shuffle(runs.filter((r) => !(r.detail.title in scheduled)));
// Refunds stay in the order they were given, and before the recording's own date: the invoices already count them.
const refunds = others.filter((r) => isTicket(r) && r.detail.approvals.length).sort((a, b) => a.detail.started_at.localeCompare(b.detail.started_at));
const rest = others.filter((r) => !refunds.includes(r));
refunds.forEach((r, i) => rest.splice(Math.floor(((i + 1) / (refunds.length + 1)) * 0.72 * others.length), 0, r));
const starts = moments(rest.length);
timed.push(...rest.map((r, i) => [r, starts[i]]));
runs = timed.sort((a, b) => a[1] - b[1]).map(([r, start]) => retime(r, start));

for (const r of runs) {
  r.trigger = triggerOf(r);
  r.detail.rerunnable = r.trigger !== null;
  for (const a of r.detail.approvals) {
    Object.assign(a, { kind: "action", options: [], response: null, run_title: r.detail.title, editable_fields: Object.keys(a.action_args).filter((k) => !IDENTIFIER.test(k)) });
  }
}

// ---- the records the runs left behind -------------------------------------------------------------

const listed = (key) => (Array.isArray(snap.get[key]) ? snap.get[key] : (snap.get[key]?.items ?? []));
const SET_UP = iso(FROM - 6 * DAY + 14 * 60 * MINUTE); // when the business started using it
/** Its customers from before that: the invoices are theirs. */
const CUSTOMERS = [["Ann Lee", "ann.lee@example.com", "+15550199", "Lee Bakery"], ["Marcus Johnson", "marcus.j@example.com", "+15550142", null], ["Sofia Garcia", "sofia@garcia-realty.com", "+15550177", "Garcia Realty"], ["Kwame Okafor", "kwame@okafor.dev", "+15550133", null], ["Grace Kim", "grace.kim@example.com", "+15550155", "Kim Studio"], ["Diego Silva", "diego@silva.co", "+15550166", "Silva & Co"]];

const [contacts, deals, calendar, messages, memories, audit] = [new Map(), new Map(), [], [], [], []];
const invoices = listed("/api/sandbox/invoices").map((i) => ({ ...i, created_at: SET_UP }));
[...invoices].sort((a, b) => a.number.localeCompare(b.number)).forEach((i, n) => {
  const [name, email, phone, company] = CUSTOMERS[n];
  contacts.set(i.contact_id, { id: i.contact_id, created_at: SET_UP, name, email, phone, company, status: "customer", source: null, attributes: {} });
});
const message = (id, created_at, rest) => messages.push({ id, created_at, channel: "email", direction: "out", to_addr: null, from_addr: "agents@oryn.local", subject: null, body: "", conversation_id: null, sent_at: created_at, ...rest });

for (const r of runs) {
  for (const s of r.spans) {
    const at = s.ended_at ?? s.started_at;
    const made = s.output ?? {};
    if (s.kind === "notify" && s.name.startsWith("email → ")) {
      const name = String(s.output.subject).split(", ")[1];
      message(idFor(`message ${s.id}`), at, { to_addr: s.name.slice(8), subject: s.output.subject, body: `Hi ${name}, thanks for your interest! We'll send a few helpful resources and follow up when you're ready to talk.` });
    }
    if (s.kind !== "tool_call" || s.status !== "ok") continue;
    const contact = made.contact;
    if (contact && !contacts.has(contact.id)) contacts.set(contact.id, { ...contact, created_at: at, source: s.input.source ?? "web" });
    if (made.deal) deals.set(made.deal.id, { ...made.deal, created_at: deals.get(made.deal.id)?.created_at ?? at, discount_pct: Number(made.deal.discount_pct).toFixed(2) });
    if (s.name === "calendar.book") calendar.push({ ...made, created_at: at });
    if (made.message) message(made.message.id, at, { ...made.message });
  }
  for (const s of r.spans.filter((x) => x.kind === "llm_call")) {
    for (const c of s.output?.tool_calls ?? []) {
      if (c.name === "control.remember") {
        c.arguments = { fact: c.arguments.fact }; // whose record it goes on is up to the run
        memories.push({ id: idFor(`memory ${s.id}`), scope: "contact", subject_key: `contact:${r.trigger.email}`, content: c.arguments.fact, source_run_id: r.detail.id, created_at: s.ended_at });
      }
      if (r.detail.kind !== "conversation" || !c.arguments.reply) continue;
      const talk = { channel: "chat", from_addr: null, conversation_id: idFor(`chat ${r.detail.id}`) };
      message(idFor(`question ${s.id}`), r.spans[0].started_at, { ...talk, direction: "in", body: r.spans[0].input.inbound });
      message(idFor(`answer ${s.id}`), s.ended_at, { ...talk, body: c.arguments.reply });
    }
  }
  for (const a of r.detail.approvals) {
    if (a.decided_by) audit.push({ id: idFor(`decision ${a.id}`), actor_user_id: a.decided_by, action: `approval.${a.status}`, target_type: "approval", target_id: a.id, before: { status: "pending" }, after: { status: a.status, comment: a.comment }, created_at: a.decided_at });
  }
}

/** The weekly report counts what is there now that everything has moved. */
runs = runs.map((r) => {
  const query = calls(r, "db.query")[0];
  if (r.detail.title !== "Weekly schedule workflow") return r;
  const t = ms(query.started_at);
  const week = (rows) => rows.filter((x) => ms(x.created_at) <= t && ms(x.created_at) > t - 7 * DAY);
  const due = invoices.filter((i) => i.status === "open" && i.due_date < iso(t).slice(0, 10)).length;
  const fresh = week([...deals.values()]);
  const row = [week([...contacts.values()]).length, fresh.length, fresh.reduce((n, d) => n + Number(d.amount_usd), 0), week(calendar).length, due];
  const lines = (v) => [["new leads", usd(v[0])], ["new deals", usd(v[1])], ["pipeline usd", usd(v[2])], ["meetings booked", usd(v[3])], ["overdue invoices", usd(v[4])]].map(([k, n]) => `${k}: ${n}`);
  const old = query.output.rows[0];
  query.output.rows = [row];
  return reword(r, lines(old).map((l, i) => [l, lines(row)[i]]));
});
for (const m of messages) if (m.subject === "Your weekly operations report") m.body = runs.flatMap((r) => outputs(r, "messaging.send_email")).find((o) => o.message.id === m.id).message.body;

const newest = (rows) => rows.sort((a, b) => b.created_at.localeCompare(a.created_at));
const settled = (value) => each(value, (v) => (STAMP.test(v) ? SET_UP : v));
const kept = ["/api/agents", "/api/tools", "/api/workflows", "/api/connectors", "/api/members", "/api/api-keys", "/api/sandbox/documents", ...listed("/api/workflows").map((w) => `/api/workflows/${w.id}`)];
const get = Object.fromEntries(kept.map((k) => [k, settled(Array.isArray(snap.get[k]) ? snap.get[k] : (snap.get[k].items ?? snap.get[k]))]));
Object.assign(get, {
  "/api/sandbox/contacts": newest([...contacts.values()]),
  "/api/sandbox/deals": newest([...deals.values()]),
  "/api/sandbox/calendar": newest(calendar),
  "/api/sandbox/messages": newest(messages),
  "/api/sandbox/invoices": invoices,
  "/api/sandbox/tickets": [],
  "/api/memories": newest(memories).slice(0, 80), // the Agents page lists 100, and visitors add some
  "/api/audit": newest(audit),
});

const out = { tidied: true, capturedAt: snap.capturedAt, tenant: snap.tenant, get, runs: Object.fromEntries(runs.reverse().map((r) => [r.detail.id, r])) };
writeFileSync(FILE, `${JSON.stringify(out)}\n`);
console.log(`${runs.length} runs, ${contacts.size} contacts, ${calendar.length} bookings, ${Math.round(JSON.stringify(out).length / 1024)} KB`);
