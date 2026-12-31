/** When a scheduled task runs, in its own time zone, and how to say so (backend/oryn/scheduling/cadence.py). */
import type { S } from "@/api/client";
import type { Schedule } from "./world";

export type Cadence = Partial<S["Cadence"]> & { kind: S["Cadence"]["kind"] };
export type Window = { timezone: string; anchor: number; starts_at?: string | null; ends_at?: string | null };

const DAY = 86_400_000;
const UNIT = { minutes: 60_000, hours: 3_600_000, days: DAY, weeks: 7 * DAY };
const NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const formats = new Map<string, Intl.DateTimeFormat>();
/** What the clock on the wall says at `ms` in a time zone, as if that were UTC. */
export function wall(ms: number, timeZone: string): number {
  let f = formats.get(timeZone);
  if (!f) formats.set(timeZone, (f = new Intl.DateTimeFormat("en-US", { timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric" })));
  const p = Object.fromEntries(f.formatToParts(ms).map((x) => [x.type, Number(x.value)]));
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute);
}
/** The moment at which the clock on the wall says this. */
export function moment(local: number, timeZone: string): number {
  const guess = local - (wall(local, timeZone) - local);
  return guess + (local - wall(guess, timeZone));
}

/** One field of a cron line ("*", "5", "1-5", "0,30", "* /15"), as the numbers it allows. */
function field(text: string, low: number, high: number): number[] {
  const out = new Set<number>();
  for (const part of text.split(",")) {
    const m = part.match(/^(\*|\d+)(?:-(\d+))?(?:\/(\d+))?$/);
    if (!m) throw new Error(`'${text}' isn't a cron field`);
    const from = m[1] === "*" ? low : Number(m[1]);
    const to = m[2] ? Number(m[2]) : m[1] === "*" || m[3] ? high : from;
    const step = Number(m[3] ?? 1);
    if (from < low || to > high || from > to || !step) throw new Error(`'${text}' isn't a cron field`);
    for (let n = from; n <= to; n += step) out.add(n);
  }
  return [...out].sort((a, b) => a - b);
}

type Plan = { times: number[]; on: (day: Date) => boolean };
const minutes = (hhmm: string) => Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3));
const lastOf = (d: Date) => new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate();

function planOf(c: Cadence): Plan {
  if (c.kind === "cron") {
    const f = (c.cron ?? "").trim().split(/\s+/);
    if (f.length !== 5) throw new Error("a cron line has five parts: minute, hour, day, month and weekday");
    const [mins, hours, dom, month, dow] = [field(f[0], 0, 59), field(f[1], 0, 23), field(f[2], 1, 31), field(f[3], 1, 12), field(f[4], 0, 7).map((d) => d % 7)];
    const day = (d: Date) => dom.includes(d.getUTCDate());
    const weekday = (d: Date) => dow.includes(d.getUTCDay());
    // With both a day and a weekday, cron runs on either.
    const either = f[2] !== "*" && f[4] !== "*";
    return { times: hours.flatMap((h) => mins.map((m) => h * 60 + m)), on: (d) => month.includes(d.getUTCMonth() + 1) && (either ? day(d) || weekday(d) : day(d) && weekday(d)) };
  }
  const times = (c.times ?? []).map(minutes).sort((a, b) => a - b);
  if (c.kind === "monthly") return { times, on: (d) => !!c.days_of_month?.some((n) => n === d.getUTCDate() || (n === -1 && d.getUTCDate() === lastOf(d))) };
  return { times, on: (d) => (c.kind === "daily" && !c.weekdays?.length) || !!c.weekdays?.includes((d.getUTCDay() + 6) % 7) };
}

/** Every time a cadence falls after `after` and up to `until`, earliest first. Throws when it can't be read. */
export function occurrences(c: Cadence, w: Window, after: number, until: number, limit = 400): string[] {
  const from = Math.max(after, w.starts_at ? Date.parse(w.starts_at) - 1 : after);
  const to = Math.min(until, w.ends_at ? Date.parse(w.ends_at) : until);
  const out: number[] = [];
  if (c.kind === "once") {
    const t = Date.parse(c.at ?? "");
    if (t > from && t <= to) out.push(t);
  } else if (c.kind === "interval") {
    const step = Math.max(1, c.every ?? 1) * UNIT[c.unit ?? "hours"];
    const anchor = w.starts_at ? Date.parse(w.starts_at) : w.anchor;
    for (let n = Math.max(w.starts_at ? 0 : 1, Math.ceil((from - anchor) / step)); out.length < limit; n++) {
      const t = anchor + n * step;
      if (t > to) break;
      if (t > from) out.push(t);
    }
  } else {
    const { times, on } = planOf(c);
    const first = Math.floor(wall(from, w.timezone) / DAY) * DAY;
    for (let day = first; day <= to + DAY && out.length < limit; day += DAY) {
      if (!on(new Date(day))) continue;
      for (const m of times) {
        const t = moment(day + m * 60_000, w.timezone);
        if (t > from && t <= to && out.length < limit) out.push(t);
      }
    }
  }
  return out.map((t) => new Date(t).toISOString());
}

const join = (items: string[]) => (items.length < 2 ? (items[0] ?? "") : `${items.slice(0, -1).join(", ")} and ${items[items.length - 1]}`);
const nth = (n: number) => (n === -1 ? "last day" : `${n}${n >= 10 && n <= 20 ? "th" : ({ 1: "st", 2: "nd", 3: "rd" }[n % 10] ?? "th")}`);

export function describe(c: Cadence): string {
  const times = join(c.times ?? []);
  if (c.kind === "once") return `Once, ${new Date(c.at ?? 0).toLocaleString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })}`;
  const unit = c.unit ?? "hours";
  if (c.kind === "interval") return c.every === 1 ? `Every ${unit.slice(0, -1)}` : `Every ${c.every} ${unit}`;
  if (c.kind === "cron") return `Cron: ${c.cron}`;
  if (c.kind === "monthly") return `Monthly on the ${join([...(c.days_of_month ?? [])].sort((a, b) => Number(a === -1) - Number(b === -1) || a - b).map(nth))} at ${times}`;
  const days = c.weekdays ?? [];
  if (c.kind === "daily" && (!days.length || days.length === 7)) return `Every day at ${times}`;
  if (days.join() === "0,1,2,3,4") return `Weekdays at ${times}`;
  if (days.join() === "5,6") return `Weekends at ${times}`;
  return `${days.length === 1 ? "Every " : ""}${join(days.map((d) => NAMES[d] + (days.length > 1 ? "s" : "")))} at ${times}`;
}

/** Every field written out, as the API keeps a task's cadence. */
export const filledIn = (c: Cadence): S["Cadence"] => ({ kind: c.kind, unit: c.unit ?? "hours", times: [...new Set(c.times ?? [])].sort(), weekdays: [...new Set(c.weekdays ?? [])].sort(), days_of_month: [...new Set(c.days_of_month ?? [])].sort((a, b) => a - b), ...(c.at && { at: c.at }), ...(c.every && { every: c.every }), ...(c.cron && { cron: c.cron }) });

const EMPTY: [string, (c: Cadence) => boolean, string][] = [
  ["once", (c) => !c.at, "a one-off task needs a time"],
  ["interval", (c) => !c.every, "an interval needs 'every'"],
  ["daily", (c) => !c.times?.length, "a daily cadence needs at least one time"],
  ["weekly", (c) => !c.times?.length || !c.weekdays?.length, "a weekly cadence needs weekdays and times"],
  ["monthly", (c) => !c.times?.length || !c.days_of_month?.length, "a monthly cadence needs days of the month and times"],
  ["cron", (c) => !c.cron, "a cron cadence needs an expression"],
];
/** What stops this cadence from being read, before asking whether it ever runs. */
export function unreadable(c: Cadence): string | null {
  const bad = (c.times ?? []).filter((t) => !/^([01]?\d|2[0-3]):[0-5]\d$/.test(t));
  if (bad.length) return `times must look like 09:30: ${bad.join(", ")}`;
  return EMPTY.find(([kind, missing]) => kind === c.kind && missing(c))?.[2] ?? null;
}

const FAR = 5 * 366 * DAY;
export const NEVER = "this cadence never runs (no time in the next 5 years, or the end date has passed)";
/** The next few times it runs, or why it never does. */
export function plan(c: Cadence, w: Window, from: number, limit = 5): { next: string[]; errors: string[] } {
  const wrong = unreadable(c);
  if (wrong) return { next: [], errors: [wrong] };
  try {
    const next = occurrences(c, w, from, from + FAR, limit);
    return { next, errors: next.length ? [] : [NEVER] };
  } catch (e) {
    return { next: [], errors: [(e as Error).message] };
  }
}

export const windowOf = (s: Schedule): Window => ({ timezone: s.timezone, anchor: Date.parse(s.created_at), starts_at: s.starts_at, ends_at: s.ends_at });
