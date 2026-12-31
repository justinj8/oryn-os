/**
 * Moves the recording to today. It moves by whole weeks, so a Tuesday stays a Tuesday, a booking stays inside business
 * hours, and dates written inside messages can be rewritten to match.
 */
import { moment } from "./cadence";
import { BUSINESS_TZ, said } from "./times";

const DAY_MS = 86_400_000;
const WEEK_MS = 7 * DAY_MS;
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const SPOKEN = new RegExp(`\\b(${DAYS.join("|")}) (${MONTHS.join("|")}) (\\d{1,2})\\b(?:, (\\d{1,2}):(\\d\\d) ([AP])M\\b)?`, "g");

/** How far to move a recording made at `recorded`, in milliseconds: the whole weeks since then. */
export const weeksBetween = (recorded: number, now: number) => Math.floor((now - recorded) / WEEK_MS) * WEEK_MS;

const pad = (n: number) => String(n).padStart(2, "0");

function text(value: string, ms: number, year: number): string {
  return value.replace(SPOKEN, (all, weekday: string, month: string, day: string, hour?: string, minute?: string, half?: string) => {
    // The year isn't written down: it's the one near the recording in which that date is that weekday.
    const y = [year, year + 1, year - 1].find((x) => DAYS[new Date(Date.UTC(x, MONTHS.indexOf(month), Number(day))).getUTCDay()] === weekday);
    if (y === undefined) return all;
    // A time of day is the business's own: the same moment can be an hour later there in summer.
    if (hour) return said(new Date(moment(Date.UTC(y, MONTHS.indexOf(month), Number(day), (Number(hour) % 12) + (half === "P" ? 12 : 0), Number(minute)), BUSINESS_TZ) + ms).toISOString());
    const d = new Date(Date.UTC(y, MONTHS.indexOf(month), Number(day)) + ms);
    return `${DAYS[d.getUTCDay()]} ${MONTHS[d.getUTCMonth()]} ${day.length === 2 ? pad(d.getUTCDate()) : d.getUTCDate()}`;
  });
}

/** A copy of `value` with every date in it moved by `ms`, including the ones written inside text. */
export function shift<T>(value: T, ms: number, year: number): T {
  if (typeof value === "string") {
    if (ISO.test(value)) return new Date(new Date(value).getTime() + ms).toISOString() as T;
    if (DATE.test(value)) return new Date(new Date(`${value}T00:00:00Z`).getTime() + ms).toISOString().slice(0, 10) as T;
    return text(value, ms, year) as T;
  }
  if (Array.isArray(value)) return value.map((v) => shift(v, ms, year)) as T;
  if (value && typeof value === "object") return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, shift(v, ms, year)])) as T;
  return value;
}
