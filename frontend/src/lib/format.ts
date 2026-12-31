export const usd = (n: number | string | null | undefined, digits = 0) =>
  n === null || n === undefined
    ? "—"
    : Number(n).toLocaleString("en-US", { style: "currency", currency: "USD", maximumFractionDigits: digits, minimumFractionDigits: digits });

export const cost = (n: number | string | null | undefined) => {
  if (n === null || n === undefined) return "—";
  const v = Number(n);
  return v < 1 ? `$${v.toFixed(v < 0.01 ? 4 : 3)}` : usd(v, 2);
};

export const pct = (n: number | null | undefined) => (n === null || n === undefined ? "—" : `${Math.round(n * 100)}%`);

export const num = (n: number | null | undefined) => (n === null || n === undefined ? "—" : n.toLocaleString("en-US"));

export function duration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 1) return `${Math.round(seconds * 1000)}ms`;
  if (seconds < 59.5) return `${seconds.toFixed(seconds < 9.95 ? 1 : 0)}s`;
  const whole = Math.round(seconds); // first, or 119.6 is "1m 60s"
  const m = Math.floor(whole / 60);
  if (m < 60) return `${m}m ${whole % 60}s`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h}h ${m % 60}m` : `${Math.floor(h / 24)}d ${h % 24}h`;
}

export function ago(iso: string | null | undefined): string {
  if (!iso) return "—";
  const s = (Date.now() - new Date(iso).getTime()) / 1000;
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return new Date(iso).toLocaleDateString("en-US", { month: "short", day: "numeric" });
}

export const humanize = (s: string) => (s.charAt(0).toUpperCase() + s.slice(1)).replace(/_/g, " ");

/** A message from the server as a sentence: "run not found" becomes "Run not found." */
export const sentence = (s: string) => s.charAt(0).toUpperCase() + s.slice(1) + (/[.!?…”)]$/.test(s) ? "" : ".");

/** A moment ahead or behind, short enough for a sentence: "3:40 PM", "tomorrow at 9:00 AM", "Dec 28 at 9:00 AM". */
export function moment(iso: string, now = new Date()): string {
  const at = new Date(iso);
  const time = at.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(at) - day(now)) / 86_400_000);
  if (days === 0) return time;
  if (days === 1) return `tomorrow at ${time}`;
  if (days === -1) return `yesterday at ${time}`;
  return `${at.toLocaleDateString("en-US", { month: "short", day: "numeric" })} at ${time}`;
}

/** The day a moment falls on in a time zone: from its midnight to the next. That's 23 or 25 hours when the clocks change. */
export function dayIn(at: Date, timeZone: string): [Date, Date] {
  const clock = new Intl.DateTimeFormat("en-US", { timeZone, hourCycle: "h23", year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric" });
  // What the clock there reads, written as if it were UTC.
  const reads = (ms: number) => {
    const part = Object.fromEntries(clock.formatToParts(ms).map((p) => [p.type, Number(p.value)]));
    return Date.UTC(part.year, part.month - 1, part.day, part.hour, part.minute);
  };
  const DAY = 86_400_000;
  // Midnight there is off from UTC by what it was a day before or is a day after. Of the two, the first already on that day.
  const midnight = (day: number) => {
    const starts = [day - DAY, day + DAY].map((near) => day - (reads(near) - near)).sort((a, b) => a - b);
    return new Date(starts.find((ms) => reads(ms) >= day) ?? starts[1]);
  };
  const today = Math.floor(reads(at.getTime()) / DAY) * DAY;
  return [midnight(today), midnight(today + DAY)];
}

/** Whether the clocks in two time zones read the same at a moment. False for a zone the browser doesn't know. */
export function sameClock(a: string | undefined, b: string | undefined, at = new Date()): boolean {
  try {
    const [x, y] = [a, b].map((timeZone) => at.toLocaleString("en-US", { timeZone }));
    return x === y;
  } catch {
    return false;
  }
}
