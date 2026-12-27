import type { S } from "@/api/client";
import { freshDemo, get, signIn } from "./helpers";
import recorded from "@/demo/snapshot.json?raw";
import seeds from "@/demo/seeds.ts?raw";

type Row = { id: string; created_at: string };
type Booking = Row & { title: string; contact_id: string; starts_at: string; ends_at: string };
type Message = Row & { to_addr: string | null; body: string };
const table = async <T,>(name: string) => (await get<{ items: T[] }>(`/api/sandbox/${name}`, { limit: 500 })).items;
const SPOKEN = /booked for (\w{3} \w{3} \d{1,2}, \d{1,2}:\d{2} [AP]M)/;

beforeEach(async () => {
  freshDemo();
  await signIn("owner");
});
afterEach(() => void vi.useRealTimers());

test("the business sells heating and cooling, to customers with real names", () => {
  for (const text of [recorded, seeds]) expect(text.match(/chaos|dental|dentist|teeth|tooth|invisalign|patient/gi)).toBeNull();
  const people = [...recorded.matchAll(/"title":"New lead workflow for ([^"]+)"/g)].map((m) => m[1]);
  const times = people.map((p) => people.filter((x) => x === p).length);
  expect(Math.max(...times)).toBeLessThan(5); // the title is written twice per run: in the run and on its request
});

test("bookings are on weekdays, one at a time, in business hours, and some are still to come", async () => {
  const bookings = await table<Booking>("calendar");
  const starts = bookings.map((b) => new Date(b.starts_at));
  expect(starts.every((d) => d.getUTCDay() % 6 !== 0 && d.getUTCHours() >= 14 && d.getUTCHours() < 21)).toBe(true);
  expect(new Set(starts.map(Number)).size).toBe(bookings.length);
  expect(starts.filter((d) => +d > Date.now()).length).toBeGreaterThan(4);
  expect(bookings.every((b) => b.created_at < b.starts_at && b.created_at <= new Date().toISOString())).toBe(true);
});

test("the time written to a customer is the time in the calendar", async () => {
  const [bookings, messages, contacts] = [await table<Booking>("calendar"), await table<Message>("messages"), await table<Row & { email: string }>("contacts")];
  const { said } = await import("@/demo/times");
  const told = messages.filter((m) => SPOKEN.test(m.body));
  expect(told.length).toBeGreaterThan(40);
  for (const m of told) {
    const person = contacts.find((c) => c.email === m.to_addr);
    const theirs = bookings.filter((b) => b.contact_id === person?.id).map((b) => said(b.starts_at));
    expect(theirs).toContain(m.body.match(SPOKEN)![1]);
  }
});

test("every deal, booking and invoice belongs to someone in the contacts", async () => {
  const known = new Set((await table<Row>("contacts")).map((c) => c.id));
  for (const name of ["deals", "calendar", "invoices"]) {
    const rows = await table<{ contact_id: string }>(name);
    expect(rows.length).toBeGreaterThan(0);
    expect(rows.filter((r) => !known.has(r.contact_id))).toEqual([]);
  }
});

test("money refunded on the invoices was refunded by a run", async () => {
  const invoices = await table<{ number: string; refunded_usd: string }>("invoices");
  const runs = await get<S["RunPage"]>("/api/runs", { limit: 500 });
  const given = runs.items.map((r) => r.outcome_summary?.match(/^Refunded \$([\d,.]+) on (INV-\d+)/)).filter(Boolean);
  const total = given.reduce((n, m) => n + Number(m![1].replace(",", "")), 0);
  expect(total).toBeGreaterThan(0);
  expect(invoices.reduce((n, i) => n + Number(i.refunded_usd), 0)).toBe(total);
});

test("a finished run says who worked on it, and this month is compared with a whole one before it", async () => {
  const runs = (await get<S["RunPage"]>("/api/runs", { limit: 500 })).items;
  expect(runs.filter((r) => r.kind !== "conversation" && r.route.length === 0)).toEqual([]);
  const now = await get<S["OverviewMetrics"]>("/api/metrics/overview", { range: 30 });
  expect(now.runs_total / now.previous!.runs_total).toBeLessThan(2.5);
});

test("the recorded runs reach up to today, and past decisions say what was asked", async () => {
  const series = await get<{ day: string; runs: number }[]>("/api/metrics/timeseries", { range: 30 });
  const working = series.filter((d) => new Date(`${d.day}T12:00:00Z`).getUTCDay() % 6 !== 0);
  expect(working.filter((d) => d.runs === 0).length).toBeLessThan(3);
  const decided = (await get<S["ApprovalOut"][]>("/api/approvals")).filter((a) => a.status !== "pending");
  expect(decided.length).toBeGreaterThan(20);
  expect(decided.every((a) => a.kind === "action" && a.run_title && a.expires_at! > a.requested_at)).toBe(true);
});

test("a discount in the recording is written as it is now", () => {
  expect(recorded).toMatch(/Apply a 15% discount/);
  expect(recorded).not.toMatch(/\d\.0% discount/);
});
