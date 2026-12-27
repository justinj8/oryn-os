/** The workspace's time zone. */
export const BUSINESS_TZ = "America/New_York";

const dates = new Intl.DateTimeFormat("en-CA", { timeZone: BUSINESS_TZ });
/** The business's own date at a moment, "2026-12-29". */
export const localDate = (ms: number) => dates.format(ms);

const clocks = new Map<string, Intl.DateTimeFormat>();
/** A time as people there say it, "Tue Dec 29, 9:00 AM" (backend/oryn/core/times.py). */
export function said(iso: string, timeZone = BUSINESS_TZ): string {
  const at = Date.parse(iso);
  if (Number.isNaN(at)) return iso;
  let clock = clocks.get(timeZone);
  if (!clock) clocks.set(timeZone, (clock = new Intl.DateTimeFormat("en-US", { timeZone, weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })));
  const p = Object.fromEntries(clock.formatToParts(at).map((x) => [x.type, x.value]));
  return `${p.weekday} ${p.month} ${p.day}, ${p.hour}:${p.minute} ${p.dayPeriod}`;
}
