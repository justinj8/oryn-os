import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, type S } from "@/api/client";
import { cx, Segmented } from "@/components/ui";
import { sameClock } from "@/lib/format";

type Kind = S["Cadence"]["kind"];
/** A cadence as edited: only the fields its kind uses are set (the API fills in the rest). */
export type Cadence = { kind: Kind } & Partial<Omit<S["Cadence"], "kind">>;

const KINDS: { value: Kind; label: string }[] = [
  { value: "daily", label: "Daily" },
  { value: "weekly", label: "Weekly" },
  { value: "monthly", label: "Monthly" },
  { value: "interval", label: "Every…" },
  { value: "once", label: "Once" },
  { value: "cron", label: "Cron" },
];
const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
export const TIMEZONES = [
  "UTC",
  "America/New_York",
  "America/Chicago",
  "America/Denver",
  "America/Los_Angeles",
  "Europe/London",
  "Europe/Berlin",
  "Asia/Kolkata",
  "Asia/Singapore",
  "Asia/Tokyo",
  "Australia/Sydney",
];

/** Sensible starting values when the person switches kind, so the preview is never empty. */
export function defaultsFor(kind: Kind, from?: Partial<Cadence>): Cadence {
  const times = from?.times?.length ? from.times : ["09:00"];
  switch (kind) {
    case "daily":
      return { kind, times, weekdays: from?.weekdays ?? [] };
    case "weekly":
      return { kind, times, weekdays: from?.weekdays?.length ? from.weekdays : [0] };
    case "monthly":
      return { kind, times, days_of_month: from?.days_of_month?.length ? from.days_of_month : [1] };
    case "interval":
      return { kind, every: from?.every ?? 1, unit: from?.unit ?? "hours" };
    case "once":
      return { kind, at: from?.at ?? new Date(Date.now() + 3600_000).toISOString() };
    case "cron":
      return { kind, cron: from?.cron ?? "0 9 * * 1-5" };
  }
}

function parseTimes(text: string): string[] {
  return text
    .split(/[,\s]+/)
    .map((t) => t.trim())
    .filter(Boolean);
}

function parseDays(text: string): number[] {
  return text
    .split(/[,\s]+/)
    .filter(Boolean)
    .map((t) => (/^last$/i.test(t) ? -1 : Number(t)))
    .filter((n) => Number.isInteger(n));
}

/** "2026-12-01T09:00" in the browser's zone ⇄ an ISO instant. */
export function toLocalInput(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}
export const fromLocalInput = (v: string) => (v ? new Date(v).toISOString() : null);

/** A time on the schedule's own clock, naming the zone when it isn't the reader's. */
export function formatIn(iso: string, timeZone: string) {
  const at = new Date(iso);
  const timeZoneName = sameClock(timeZone, undefined, at) ? undefined : "short";
  try {
    return new Intl.DateTimeFormat(undefined, { timeZone, timeZoneName, weekday: "short", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" }).format(at);
  } catch {
    return new Date(iso).toLocaleString();
  }
}

export function CadencePicker({
  value,
  onChange,
  timezone,
  window,
}: {
  value: Cadence;
  onChange: (c: Cadence) => void;
  timezone: string;
  window?: { starts_at?: string | null; ends_at?: string | null };
}) {
  const [timesText, setTimesText] = useState((value.times ?? []).join(", "));
  const [daysText, setDaysText] = useState((value.days_of_month ?? []).map((d) => (d === -1 ? "last" : d)).join(", "));

  // Live explanation from the same engine the scheduler uses, so what you read is what will run.
  const [debounced, setDebounced] = useState({ value, timezone, window });
  useEffect(() => {
    const t = setTimeout(() => setDebounced({ value, timezone, window }), 250);
    return () => clearTimeout(t);
  }, [value, timezone, window]);
  const preview = useQuery({
    queryKey: ["cadence-preview", debounced],
    queryFn: () =>
      api.post<S["PreviewOut"]>("/api/schedules/preview", {
        cadence: debounced.value,
        timezone: debounced.timezone,
        starts_at: debounced.window?.starts_at || null,
        ends_at: debounced.window?.ends_at || null,
      }),
    retry: false,
  });

  const kind = value.kind;
  const days = value.weekdays ?? [];
  const toggleDay = (d: number) => onChange({ ...value, weekdays: days.includes(d) ? days.filter((x) => x !== d) : [...days, d].sort() });

  return (
    <div className="space-y-3">
      <Segmented
        label="Cadence"
        value={kind}
        onChange={(k) => {
          const next = defaultsFor(k, value);
          setTimesText((next.times ?? []).join(", "));
          setDaysText((next.days_of_month ?? []).map((d) => (d === -1 ? "last" : d)).join(", "));
          onChange(next);
        }}
        options={KINDS}
      />

      {(kind === "daily" || kind === "weekly" || kind === "monthly") && (
        <label className="block text-[12.5px] text-ink-2">
          At (24-hour, separate several with commas)
          <input
            className="field mt-1 w-full"
            value={timesText}
            placeholder="09:00, 17:30"
            onChange={(e) => {
              setTimesText(e.target.value);
              onChange({ ...value, times: parseTimes(e.target.value) });
            }}
          />
        </label>
      )}
      {(kind === "daily" || kind === "weekly") && (
        <fieldset>
          <legend className="text-[12.5px] text-ink-2">{kind === "daily" ? "Only on (leave empty for every day)" : "On"}</legend>
          <div className="mt-1 flex flex-wrap gap-1.5">
            {DAYS.map((d, i) => (
              <button
                key={d}
                type="button"
                aria-pressed={days.includes(i)}
                onClick={() => toggleDay(i)}
                className={cx("rounded-full border px-2.5 py-1 text-[12.5px]", days.includes(i) ? "border-accent bg-accent-soft text-accent" : "border-line text-ink-2")}
              >
                {d}
              </button>
            ))}
            {kind === "daily" && (
              <button type="button" className="px-1 text-[12.5px] text-accent" onClick={() => onChange({ ...value, weekdays: [0, 1, 2, 3, 4] })}>
                Weekdays
              </button>
            )}
          </div>
        </fieldset>
      )}
      {kind === "monthly" && (
        <label className="block text-[12.5px] text-ink-2">
          On these days of the month ("last" for the last day)
          <input
            className="field mt-1 w-full"
            value={daysText}
            placeholder="1, 15, last"
            onChange={(e) => {
              setDaysText(e.target.value);
              onChange({ ...value, days_of_month: parseDays(e.target.value) });
            }}
          />
        </label>
      )}
      {kind === "interval" && (
        <div className="flex items-end gap-2">
          <label className="block text-[12.5px] text-ink-2">
            Every
            <input
              type="number"
              min={1}
              className="field mt-1 w-24"
              value={value.every ?? 1}
              onChange={(e) => onChange({ ...value, every: Math.max(1, Number(e.target.value) || 1) })}
            />
          </label>
          <label className="block text-[12.5px] text-ink-2">
            <span className="sr-only">Unit</span>
            <select className="field" value={value.unit ?? "hours"} onChange={(e) => onChange({ ...value, unit: e.target.value as Cadence["unit"] })}>
              {["minutes", "hours", "days", "weeks"].map((u) => (
                <option key={u} value={u}>
                  {u}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {kind === "once" && (
        <label className="block text-[12.5px] text-ink-2">
          At (your local time)
          <input type="datetime-local" className="field mt-1 w-full" value={toLocalInput(value.at)} onChange={(e) => onChange({ ...value, at: fromLocalInput(e.target.value) })} />
        </label>
      )}
      {kind === "cron" && (
        <label className="block text-[12.5px] text-ink-2">
          Cron expression (minute hour day-of-month month day-of-week)
          <input className="field mt-1 w-full font-mono" value={value.cron ?? ""} placeholder="*/15 9-17 * * MON-FRI" onChange={(e) => onChange({ ...value, cron: e.target.value })} />
        </label>
      )}

      <div className="rounded-xl bg-group px-4 py-3 shadow-[inset_0_0_0_0.5px_var(--line)]" role="status" aria-label="Cadence preview">
        {preview.data?.errors.length ? (
          preview.data.errors.map((e) => (
            <p key={e} className="text-[13px] text-fail">
              {e}
            </p>
          ))
        ) : preview.error ? (
          <p className="text-[13px] text-fail">Not a valid cadence yet.</p>
        ) : (
          <>
            <p className="text-[13px] font-medium">{preview.data?.description ?? "…"}</p>
            <ul className="mt-1.5 space-y-0.5 text-[12.5px] text-ink-3">
              {preview.data?.next_runs.map((t) => (
                <li key={t}>{formatIn(t, timezone)}</li>
              ))}
            </ul>
          </>
        )}
      </div>
    </div>
  );
}
