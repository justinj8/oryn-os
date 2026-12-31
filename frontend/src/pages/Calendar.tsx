import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Ban,
  CalendarClock,
  ChevronLeft,
  ChevronRight,
  Clock,
  Hourglass,
  Plus,
  Repeat,
  Video,
} from "lucide-react";
import {
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
} from "react";
import { createPortal } from "react-dom";
import { Link, useNavigate } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import {
  Button,
  cx,
  ErrorNote,
  Kbd,
  PANE,
  Segmented,
  Skeleton,
  Toolbar,
} from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { dayIn, humanize, sameClock } from "@/lib/format";
import { isPageKey } from "@/lib/keys";
import { usePageTitle } from "@/lib/title";

type Item = S["CalendarItem"];
type View = "week" | "month" | "agenda";
type Layer = "scheduled" | "runs" | "bookings" | "timers" | "deadlines";

const LAYERS: { id: Layer; label: string; color: string }[] = [
  { id: "scheduled", label: "Scheduled", color: "var(--accent)" },
  { id: "runs", label: "Past runs", color: "var(--clear)" },
  { id: "bookings", label: "Bookings & blocks", color: "var(--flight)" },
  { id: "timers", label: "Timers", color: "var(--idle)" },
  { id: "deadlines", label: "Deadlines", color: "var(--hold)" },
];
const KIND_LAYER: Record<Item["kind"], Layer> = {
  scheduled: "scheduled",
  run: "runs",
  booking: "bookings",
  block: "bookings",
  timer: "timers",
  deadline: "deadlines",
};
const KIND_ICON = {
  scheduled: Repeat,
  run: CalendarClock,
  booking: Video,
  block: Ban,
  timer: Hourglass,
  deadline: Clock,
} as const;
const HOUR = 44; // px per hour in the week view
const OPENS = 7 * HOUR; // where the week view starts
const STORE = "oryn.calendar";
const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;

const cityOf = (zone: string) => zone.split("/").pop()!.replaceAll("_", " ");

/** The time zone the business runs on, once it's known. */
function useWorkspaceZone(): string | undefined {
  const { tenant } = useAuth();
  return useQuery({
    queryKey: ["schedule-defaults", tenant?.tenant_id],
    queryFn: () => api.get<S["DefaultsOut"]>("/api/schedules/defaults"),
  }).data?.timezone;
}

function color(i: Item): string {
  if (i.kind === "run")
    return i.status === "failed" || i.status === "escalated"
      ? "var(--fail)"
      : "var(--clear)";
  if (i.kind === "block") return "var(--ink-3)";
  return LAYERS.find((l) => l.id === KIND_LAYER[i.kind])!.color;
}

// ------------------------------------------------------------------ dates (the browser's zone)
const startOfDay = (d: Date) =>
  new Date(d.getFullYear(), d.getMonth(), d.getDate());
const addDays = (d: Date, n: number) =>
  new Date(
    d.getFullYear(),
    d.getMonth(),
    d.getDate() + n,
    d.getHours(),
    d.getMinutes(),
  );
const startOfWeek = (d: Date) =>
  addDays(startOfDay(d), -((d.getDay() + 6) % 7)); // Monday
const sameDay = (a: Date, b: Date) => a.toDateString() === b.toDateString();
const dayKey = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const fmt = (d: Date, o: Intl.DateTimeFormatOptions) =>
  new Intl.DateTimeFormat(undefined, o).format(d);
const time = (iso: string) =>
  fmt(new Date(iso), { hour: "numeric", minute: "2-digit" });

/** What an item takes up on one day. */
type Part = { item: Item; from: Date; to: Date; when: string };

/** Time that is booked or blocked shows on every day it reaches into; the rest on the day it starts. */
function partOn(item: Item, day: Date): Part | null {
  const next = addDays(day, 1);
  const from = new Date(item.starts_at);
  const to = new Date(item.ends_at ?? item.starts_at);
  const holds = item.kind === "booking" || item.kind === "block";
  if (from >= next || (from < day && !(holds && to > day))) return null;
  const when =
    from <= day && to >= next && holds
      ? "all day"
      : from < day
        ? `until ${time(item.ends_at!)}`
        : to > next
          ? `from ${time(item.starts_at)}`
          : "";
  return { item, from: from < day ? day : from, to: to > next ? next : to, when };
}
const partsOn = (items: Item[], day: Date) =>
  items
    .flatMap((i) => partOn(i, day) ?? [])
    .sort((a, b) => a.from.getTime() - b.from.getTime());

/** Where a moment is on that day's clock, in minutes. The next midnight is the end of it. */
const clockOn = (day: Date, at: Date) =>
  at >= addDays(day, 1) ? 24 * 60 : at.getHours() * 60 + at.getMinutes();

/** When an item is, in full: the day and time it starts, and the day it ends when that is another one. */
function whenWords(item: Item): string {
  const from = new Date(item.starts_at);
  const day = startOfDay(from);
  const date = (d: Date) =>
    fmt(d, { weekday: "short", month: "short", day: "numeric" });
  const start = `${date(from)}, ${time(item.starts_at)}`;
  if (!item.ends_at) return start;
  const to = new Date(item.ends_at);
  if (sameDay(from, to)) return `${start}–${time(item.ends_at)}`;
  if (+from === +day && +to === +addDays(day, 1)) return `${date(from)}, all day`;
  return `${start} – ${date(to)}, ${time(item.ends_at)}`;
}

function range(view: View, anchor: Date): [Date, Date] {
  if (view === "week")
    return [startOfWeek(anchor), addDays(startOfWeek(anchor), 7)];
  if (view === "agenda")
    return [startOfDay(anchor), addDays(startOfDay(anchor), 14)];
  const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
  const gridStart = startOfWeek(first);
  return [gridStart, addDays(gridStart, 42)];
}

function loadLayers(): Set<Layer> {
  try {
    const saved = JSON.parse(localStorage.getItem(STORE) ?? "null");
    if (Array.isArray(saved)) return new Set(saved as Layer[]);
  } catch {
    /* storage unavailable: use defaults */
  }
  return new Set(LAYERS.map((l) => l.id));
}

// ------------------------------------------------------------------ popovers
type Pop = { x: number; y: number } & ({ item: Item } | { slot: Date } | { more: Part[] });

function ItemActions({ item, close }: { item: Item; close: () => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const done = (msg: string) => {
    toast(msg);
    qc.invalidateQueries({ queryKey: ["calendar"] });
    qc.invalidateQueries({ queryKey: ["schedules"] });
    close();
  };
  const fail = (e: unknown) => toast((e as Error).message, "error");
  const skip = useMutation({
    mutationFn: () =>
      api.post(`/api/schedules/${item.schedule_id}/skip`, {
        occurrence: item.starts_at,
        skip: !item.skipped,
      }),
    onSuccess: () =>
      done(
        item.skipped
          ? "It'll run after all."
          : "Skipped this run. The rest of the schedule is unchanged.",
      ),
    onError: fail,
  });
  const runNow = useMutation({
    mutationFn: () =>
      api.post<S["RunNowOut"]>(`/api/schedules/${item.schedule_id}/run-now`),
    onSuccess: (r) => {
      done("Started a run now");
      if (r.run_id) nav(`/runs/${r.run_id}`);
    },
    onError: fail,
  });
  const unblock = useMutation({
    mutationFn: () => api.del(`/api/calendar/blocks/${item.id.split(":")[1]}`),
    onSuccess: () =>
      done("Removed the block. Agents can book this time again."),
    onError: fail,
  });
  return (
    <div className="mt-3 flex flex-wrap gap-2">
      {item.kind === "scheduled" && can("operator") && (
        <>
          <Button onClick={() => skip.mutate()} disabled={skip.isPending}>
            {item.skipped ? "Run it after all" : "Skip this run"}
          </Button>
          <Button onClick={() => runNow.mutate()} disabled={runNow.isPending}>
            Run now
          </Button>
        </>
      )}
      {item.kind === "block" && can("operator") && (
        <Button
          variant="danger"
          onClick={() => unblock.mutate()}
          disabled={unblock.isPending}
        >
          Remove block
        </Button>
      )}
      {item.href && (
        <Link
          to={item.href}
          onClick={close}
          className="inline-flex h-8.5 items-center rounded-lg px-3 text-sm font-medium text-accent hover:bg-accent/8"
        >
          {item.kind === "deadline"
            ? "Decide now"
            : item.kind === "scheduled"
              ? "Open task"
              : "Open run"}
        </Link>
      )}
    </div>
  );
}

const ALL_DAY = 24;

function SlotActions({ slot, close }: { slot: Date; close: () => void }) {
  const { can } = useAuth();
  const zone = useWorkspaceZone();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const [hours, setHours] = useState(1);
  const [from, to] =
    hours === ALL_DAY && zone
      ? dayIn(slot, zone)
      : [slot, new Date(slot.getTime() + hours * 3600_000)];
  const block = useMutation({
    mutationFn: () =>
      api.post<S["BlockOut"]>("/api/calendar/blocks", {
        starts_at: from.toISOString(),
        ends_at: to.toISOString(),
        title: "Blocked",
      }),
    onSuccess: (b) => {
      toast(
        b.overlaps
          ? `Blocked. ${b.overlaps} booking${b.overlaps > 1 ? "s" : ""} already in that time stay${b.overlaps > 1 ? "" : "s"}.`
          : "Blocked. Agents won't book into this time.",
      );
      qc.invalidateQueries({ queryKey: ["calendar"] });
      close();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <div className="mt-3 space-y-2">
      {can("admin") && (
        <Button
          className="w-full justify-start"
          onClick={() =>
            nav(`/schedules/new?at=${encodeURIComponent(slot.toISOString())}`)
          }
        >
          <Plus size={14} aria-hidden /> Schedule a task here
        </Button>
      )}
      {can("operator") && (
        <div className="flex items-center gap-2">
          <Button
            className="flex-1 justify-start"
            onClick={() => block.mutate()}
            disabled={block.isPending}
          >
            <Ban size={14} aria-hidden /> Block
          </Button>
          <label className="flex items-center gap-1 text-[12.5px] text-ink-3">
            <select
              className="field h-8 py-0"
              value={hours}
              onChange={(e) => setHours(Number(e.target.value))}
              aria-label="Block length"
            >
              {[0.5, 1, 2, 4, 8, ALL_DAY].map((h) => (
                <option key={h} value={h} disabled={h === ALL_DAY && !zone}>
                  {h < 1 ? "30 min" : h === ALL_DAY ? "all day" : `${h} h`}
                </option>
              ))}
            </select>
          </label>
        </div>
      )}
      {hours === ALL_DAY && zone && !sameClock(zone, tz, from) && (
        <p className="text-[12.5px] text-ink-3">
          Blocks all of {fmt(from, { timeZone: zone, weekday: "long", month: "short", day: "numeric" })} on {cityOf(zone)} time.
        </p>
      )}
      {!can("operator") && (
        <p className="text-[13px] text-ink-3">Viewers can look, not change.</p>
      )}
    </div>
  );
}

function Popover({
  pop,
  close,
  onItem,
}: {
  pop: Pop;
  close: () => void;
  onItem: (e: React.MouseEvent, i: Item) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close();
    const onDown = (e: MouseEvent) =>
      ref.current && !ref.current.contains(e.target as Node) && close();
    window.addEventListener("keydown", onKey);
    window.addEventListener("mousedown", onDown);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("mousedown", onDown);
    };
  }, [close]);
  const style: CSSProperties = {
    left: Math.min(pop.x, window.innerWidth - 300),
    top: Math.min(pop.y, window.innerHeight - 260),
  };
  const item = "item" in pop ? pop.item : null;
  const more = "more" in pop ? pop.more : null;
  const Icon = item ? KIND_ICON[item.kind] : Plus;
  // On <body>, so the calendar's glass pane doesn't become its frame.
  return createPortal(
    <div
      ref={ref}
      role="dialog"
      aria-label={item ? item.title : more ? `${more.length} more` : "This time"}
      className="material fixed z-40 w-[280px] rounded-2xl p-4 shadow-[var(--pop-shadow)]"
      style={style}
    >
      {more ? (
        <ul className="max-h-[220px] space-y-1 overflow-y-auto">
          {more.map((p) => (
            <li key={p.item.id}>
              <Chip part={p} onOpen={onItem} />
            </li>
          ))}
        </ul>
      ) : (
        <div className="flex items-start gap-2">
          <Icon
            size={15}
            className="mt-0.5 shrink-0"
            style={{ color: item ? color(item) : "var(--accent)" }}
            aria-hidden
          />
          <div className="min-w-0">
            <p
              className={cx(
                "text-[14px] font-semibold",
                item?.skipped && "line-through",
              )}
            >
              {item
                ? item.title
                : fmt((pop as { slot: Date }).slot, {
                    weekday: "long",
                    hour: "numeric",
                    minute: "2-digit",
                  })}
            </p>
            {item && (
              <p className="text-[12.5px] text-ink-3">
                {whenWords(item)}
                {item.status && item.kind !== "booking" && item.kind !== "block"
                  ? ` · ${humanize(item.status)}`
                  : ""}
              </p>
            )}
            {item?.subtitle && (
              <p className="mt-1 text-[12.5px] text-ink-2">{item.subtitle}</p>
            )}
          </div>
        </div>
      )}
      {item ? (
        <ItemActions item={item} close={close} />
      ) : more ? null : (
        <SlotActions slot={(pop as { slot: Date }).slot} close={close} />
      )}
    </div>,
    document.body,
  );
}

// ------------------------------------------------------------------ views
function Chip({
  part: { item, when },
  onOpen,
  style,
  compact,
  tall,
}: {
  part: Part;
  onOpen: (e: React.MouseEvent, i: Item) => void;
  style?: CSSProperties;
  compact?: boolean;
  tall?: boolean;
}) {
  const Icon = KIND_ICON[item.kind];
  const c = color(item);
  if (tall) {
    // Room for two lines: the title first (it's what people scan for), the time under it.
    return (
      <button
        type="button"
        onClick={(e) => {
          e.stopPropagation();
          onOpen(e, item);
        }}
        title={`${item.title} · ${when || time(item.starts_at)}`}
        className={cx(
          "flex w-full min-w-0 flex-col overflow-hidden rounded-md px-1.5 py-0.5 text-left text-[11.5px] leading-[16px] hover:brightness-95",
          item.skipped && "opacity-50 line-through",
          item.kind === "block" &&
            "bg-[repeating-linear-gradient(135deg,var(--fill),var(--fill)_6px,transparent_6px,transparent_12px)]",
        )}
        style={{
          background:
            item.kind === "block"
              ? undefined
              : `color-mix(in srgb, ${c} 16%, transparent)`,
          boxShadow: `inset 2px 0 0 ${c}`,
          ...style,
        }}
      >
        <span className="flex min-w-0 items-center gap-1">
          <Icon
            size={11}
            className="shrink-0"
            style={{ color: c }}
            aria-hidden
          />
          <span className="truncate font-medium text-ink">{item.title}</span>
        </span>
        <span className="truncate tabular-nums text-ink-3">
          {when || `${time(item.starts_at)}${item.ends_at ? `–${time(item.ends_at)}` : ""}`}
        </span>
      </button>
    );
  }
  return (
    <button
      type="button"
      onClick={(e) => {
        e.stopPropagation();
        onOpen(e, item);
      }}
      title={`${item.title} · ${when || time(item.starts_at)}`}
      className={cx(
        "flex w-full min-w-0 items-center gap-1 overflow-hidden rounded-md px-1.5 text-left text-[11.5px] leading-[20px] hover:brightness-95",
        item.skipped && "opacity-50 line-through",
        item.kind === "block" &&
          "bg-[repeating-linear-gradient(135deg,var(--fill),var(--fill)_6px,transparent_6px,transparent_12px)]",
      )}
      style={{
        background:
          item.kind === "block"
            ? undefined
            : `color-mix(in srgb, ${c} 16%, transparent)`,
        boxShadow: `inset 2px 0 0 ${c}`,
        ...style,
      }}
    >
      <Icon size={11} className="shrink-0" style={{ color: c }} aria-hidden />
      {!compact && (
        <span className="shrink-0 tabular-nums text-ink-3">
          {when || time(item.starts_at)}
        </span>
      )}
      <span className="truncate text-ink">{item.title}</span>
    </button>
  );
}

type Placed = { part: Part; lane: number; of: number; end: number; more?: Part[] };

/** Lay out a day's timed items side by side where they overlap: two at most, the rest behind "+N more". */
function lanes(parts: Part[]): Placed[] {
  const out: Placed[] = [];
  let group: typeof out = [];
  let groupEnd = 0;
  for (const part of parts) {
    const s = part.from.getTime();
    const e = Math.max(part.to.getTime(), s + 30 * 60_000);
    if (s >= groupEnd) {
      group.forEach((g) => (g.of = Math.max(...group.map((x) => x.lane)) + 1));
      group = [];
    }
    const used = new Set(group.filter((g) => g.end > s).map((g) => g.lane));
    let lane = 0;
    while (used.has(lane)) lane++;
    const entry = { part, lane, of: 1, end: e };
    group.push(entry);
    out.push(entry);
    groupEnd = Math.max(groupEnd, e);
  }
  group.forEach((g) => (g.of = Math.max(...group.map((x) => x.lane)) + 1));

  const shown: Placed[] = [];
  let gathered: Placed | null = null; // the crowd on the right that later overlapping items join
  for (const p of out) {
    if (p.of <= 2 || p.lane === 0) {
      shown.push({ ...p, of: Math.min(p.of, 2) });
    } else if (gathered && p.part.from.getTime() < gathered.end) {
      gathered.more = [...(gathered.more ?? [gathered.part]), p.part];
      gathered.end = Math.max(gathered.end, p.end);
    } else {
      shown.push((gathered = { ...p, lane: 1, of: 2 }));
    }
  }
  return shown;
}

function WeekView({
  start,
  items,
  onItem,
  onMore,
  onSlot,
}: {
  start: Date;
  items: Item[];
  onItem: (e: React.MouseEvent, i: Item) => void;
  onMore: (e: React.MouseEvent, more: Part[]) => void;
  onSlot: (e: React.MouseEvent, d: Date) => void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (scroller.current) scroller.current.scrollTop = OPENS - 10;
  }, []);
  // On a phone the week is wider than the screen: start at today, and move the day names along with the days.
  const head = useRef<HTMLDivElement>(null);
  const sideways = useRef<HTMLDivElement>(null);
  const first = start.getTime();
  useEffect(() => {
    const day = Math.floor((Date.now() - first) / 86_400_000);
    const el = sideways.current;
    if (el) el.scrollLeft = day > 0 && day < 7 ? (el.scrollWidth / 7) * day : 0;
  }, [first]);
  const days = Array.from({ length: 7 }, (_, i) => addDays(start, i));
  const now = new Date();
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div ref={head} className="overflow-hidden border-b border-line/70 pl-12 text-[12px]">
        <div className="grid min-w-[852px] grid-cols-7">
          {days.map((d) => (
            <div
              key={dayKey(d)}
              className={cx(
                "px-2 py-1.5 text-center",
                sameDay(d, now) && "font-semibold text-accent",
              )}
            >
              {fmt(d, { weekday: "short" })}{" "}
              <span className="tabular-nums">{d.getDate()}</span>
            </div>
          ))}
        </div>
      </div>
      <div ref={scroller} className="min-h-0 flex-1 overflow-y-auto">
        <div className="flex" style={{ height: 24 * HOUR }}>
          <div className="relative w-12 shrink-0">
            {Array.from({ length: 24 }, (_, h) => (
              <span
                key={h}
                className="absolute right-2 -translate-y-1/2 text-[10.5px] text-ink-3 tabular-nums"
                style={{ top: h * HOUR }}
              >
                {h ? fmt(new Date(2026, 0, 1, h), { hour: "numeric" }) : ""}
              </span>
            ))}
          </div>
          <div
            ref={sideways}
            className="min-w-0 flex-1 overflow-x-auto overflow-y-hidden"
            onScroll={(e) => {
              if (head.current) head.current.scrollLeft = e.currentTarget.scrollLeft;
            }}
          >
            <div className="grid h-full min-w-[852px] grid-cols-7">
              {days.map((d) => {
                return (
                  <div
                    key={dayKey(d)}
                    role="gridcell"
                    aria-label={fmt(d, {
                      weekday: "long",
                      month: "long",
                      day: "numeric",
                    })}
                    className="relative border-l border-line/60"
                    style={{
                      backgroundImage: `repeating-linear-gradient(to bottom, transparent 0, transparent ${HOUR - 1}px, var(--line) ${HOUR - 1}px, var(--line) ${HOUR}px)`,
                    }}
                    onClick={(e) => {
                      const y =
                        e.clientY - e.currentTarget.getBoundingClientRect().top;
                      const minutes = Math.floor((y / HOUR) * 2) * 30;
                      onSlot(
                        e,
                        new Date(
                          d.getFullYear(),
                          d.getMonth(),
                          d.getDate(),
                          0,
                          minutes,
                        ),
                      );
                    }}
                  >
                    {sameDay(d, now) && (
                      <div
                        className="pointer-events-none absolute inset-x-0 z-10 h-px bg-fail"
                        style={{
                          top:
                            ((now.getHours() * 60 + now.getMinutes()) / 60) * HOUR,
                        }}
                      />
                    )}
                    {lanes(partsOn(items, d)).map(({ part, lane, of, more }) => {
                      const { item, from, to } = part;
                      const top = (clockOn(d, from) / 60) * HOUR;
                      const height = Math.max(20, (clockOn(d, to) / 60) * HOUR - top);
                      if (more)
                        return (
                          <button
                            key={item.id}
                            type="button"
                            aria-label={`${more.length} more`}
                            className="absolute truncate rounded-md bg-fill-2 px-1.5 text-left text-[11.5px] leading-[20px] font-medium text-ink hover:brightness-95"
                            style={{ top, left: "calc(50% + 2px)", width: "calc(50% - 4px)" }}
                            onClick={(e) => {
                              e.stopPropagation();
                              onMore(e, more);
                            }}
                          >
                            +{more.length} more
                          </button>
                        );
                      return (
                        <Chip
                          key={item.id}
                          part={part}
                          onOpen={onItem}
                          compact={height < 30}
                          tall={height >= 36}
                          style={{
                            position: "absolute",
                            top,
                            height,
                            left: `calc(${(lane / of) * 100}% + 2px)`,
                            width: `calc(${100 / of}% - 4px)`,
                            alignItems: "flex-start",
                            // Time taken since early morning is named where the day opens, not out of sight above it.
                            paddingTop: top < OPENS && top + height > OPENS + HOUR ? OPENS - top : undefined,
                          }}
                        />
                      );
                    })}
                  </div>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}

function MonthView({
  start,
  anchor,
  items,
  days,
  onItem,
  onDay,
}: {
  start: Date;
  anchor: Date;
  items: Item[];
  days: S["DaySummary"][];
  onItem: (e: React.MouseEvent, i: Item) => void;
  onDay: (d: Date) => void;
}) {
  const summary = new Map(days.map((d) => [d.date, d]));
  return (
    <div className="grid min-h-0 flex-1 grid-cols-[repeat(7,minmax(104px,1fr))] grid-rows-[auto_repeat(6,minmax(min-content,1fr))] overflow-auto">
      {["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => (
        <div
          key={d}
          className="border-b border-line/70 px-2 py-1.5 text-[12px] text-ink-3"
        >
          {d}
        </div>
      ))}
      {Array.from({ length: 42 }, (_, i) => {
        const d = addDays(start, i);
        const list = partsOn(items, d);
        const s = summary.get(dayKey(d));
        return (
          <div
            key={dayKey(d)}
            className={cx(
              "min-h-[92px] border-b border-l border-line/60 p-1",
              d.getMonth() !== anchor.getMonth() && "bg-sunk/40",
            )}
          >
            <button
              type="button"
              onClick={() => onDay(d)}
              className={cx(
                "mb-0.5 flex w-full items-center justify-between px-1 text-[12px]",
                sameDay(d, new Date()) && "font-semibold text-accent",
              )}
            >
              <span className="tabular-nums">{d.getDate()}</span>
              {s && (
                <span
                  className="text-[11px] text-ink-3"
                  title={`${s.runs} runs, ${s.failed} failed or escalated`}
                >
                  {s.runs} runs
                  {s.failed ? (
                    <span className="text-fail"> · {s.failed}</span>
                  ) : null}
                </span>
              )}
            </button>
            <div className="space-y-0.5">
              {list.slice(0, 3).map((p) => (
                <Chip key={p.item.id} part={p} onOpen={onItem} />
              ))}
              {list.length > 3 && (
                <button
                  type="button"
                  onClick={() => onDay(d)}
                  className="px-1 text-[11.5px] text-accent"
                >
                  +{list.length - 3} more
                </button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}

function AgendaView({
  start,
  items,
  loading,
  onItem,
}: {
  start: Date;
  items: Item[];
  loading: boolean;
  onItem: (e: React.MouseEvent, i: Item) => void;
}) {
  const days = Array.from({ length: 14 }, (_, i) => addDays(start, i))
    .map((d) => ({ d, list: partsOn(items, d) }))
    .filter(({ list }) => list.length);
  if (loading) return <Skeleton className="m-4 h-40" />;
  if (!days.length)
    return (
      <p className="p-8 text-center text-[13px] text-ink-3">
        Nothing in the next two weeks on the layers you've chosen.
      </p>
    );
  return (
    <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
      {days.map(({ d, list }) => (
        <section key={dayKey(d)} className="mb-4">
          <h3 className="mb-1.5 text-[12.5px] font-semibold text-ink-2">
            {fmt(d, {
              weekday: "long",
              month: "long",
              day: "numeric",
            })}
          </h3>
          <ul className="space-y-1">
            {list.map((p) => (
              <li key={p.item.id}>
                <Chip part={p} onOpen={onItem} />
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ page
export default function Calendar() {
  const { tenant, can } = useAuth();
  const nav = useNavigate();
  const [view, setView] = useState<View>(() =>
    window.innerWidth < 768 ? "agenda" : "week",
  );
  const [anchor, setAnchor] = useState(() => new Date());
  const [layers, setLayers] = useState<Set<Layer>>(loadLayers);
  const [pop, setPop] = useState<Pop | null>(null);
  const [start, end] = useMemo(() => range(view, anchor), [view, anchor]);
  const q = useQuery({
    queryKey: [
      "calendar",
      tenant?.tenant_id,
      start.toISOString(),
      end.toISOString(),
      [...layers].sort().join(","),
    ],
    queryFn: () =>
      api.get<S["CalendarOut"]>("/api/calendar", {
        start: start.toISOString(),
        end: end.toISOString(),
        tz,
        ...(layers.size < LAYERS.length
          ? { layers: [...layers].join(",") }
          : {}),
      }),
    enabled: layers.size > 0,
    refetchInterval: 60_000,
  });
  const items = layers.size ? (q.data?.items ?? []) : [];
  const workspace = useWorkspaceZone();

  usePageTitle("Calendar");
  useEffect(() => {
    try {
      localStorage.setItem(STORE, JSON.stringify([...layers]));
    } catch {
      /* not persisted: fine */
    }
  }, [layers]);
  const step = (dir: number) =>
    setAnchor((a) =>
      view === "month"
        ? new Date(a.getFullYear(), a.getMonth() + dir, 1)
        : addDays(a, dir * (view === "week" ? 7 : 14)),
    );
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!isPageKey(e)) return;
      if (e.key === "ArrowLeft") step(-1);
      if (e.key === "ArrowRight") step(1);
      if (e.key === "t") setAnchor(new Date());
      if (e.key === "w") setView("week");
      if (e.key === "m") setView("month");
      if (e.key === "a") setView("agenda");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const title =
    view === "month"
      ? fmt(anchor, { month: "long", year: "numeric" })
      : `${fmt(start, { month: "short", day: "numeric" })} – ${fmt(addDays(end, -1), { month: "short", day: "numeric", year: "numeric" })}`;
  const toggle = (l: Layer) =>
    setLayers((s) =>
      s.has(l) ? new Set([...s].filter((x) => x !== l)) : new Set([...s, l]),
    );
  const openItem = (e: React.MouseEvent, item: Item) =>
    setPop({ x: e.clientX + 8, y: e.clientY + 8, item });
  const dates = (
    <>
      <Button size="sm" onClick={() => setAnchor(new Date())}>
        Today
      </Button>
      <button
        type="button"
        aria-label="Previous"
        className="rounded-md p-1 hover:bg-fill"
        onClick={() => step(-1)}
      >
        <ChevronLeft size={16} />
      </button>
      <button
        type="button"
        aria-label="Next"
        className="rounded-md p-1 hover:bg-fill"
        onClick={() => step(1)}
      >
        <ChevronRight size={16} />
      </button>
      <span
        className="min-w-0 truncate text-[13px] font-medium"
        aria-live="polite"
      >
        {title}
      </span>
    </>
  );

  return (
    <section aria-label="Calendar" className={cx(PANE, "min-w-0 flex-1")}>
      <Toolbar title="Calendar">
        <div className="hidden items-center gap-1.5 md:flex">{dates}</div>
      </Toolbar>
      <div className="flex flex-wrap items-center gap-2 border-b border-line/70 px-4 py-2">
        {/* No room beside the app's own buttons on a phone. */}
        <div className="flex w-full items-center gap-1.5 md:hidden">{dates}</div>
        <Segmented
          label="View"
          value={view}
          onChange={setView}
          options={[
            { value: "week", label: "Week" },
            { value: "month", label: "Month" },
            { value: "agenda", label: "Agenda" },
          ]}
        />
        <div
          role="group"
          aria-label="Layers"
          className="flex flex-wrap gap-1.5"
        >
          {LAYERS.map((l) => (
            <button
              key={l.id}
              type="button"
              aria-pressed={layers.has(l.id)}
              onClick={() => toggle(l.id)}
              className={cx(
                "flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-[12px]",
                layers.has(l.id)
                  ? "border-line bg-panel text-ink"
                  : "border-transparent text-ink-3 line-through",
              )}
            >
              <span
                className="h-2 w-2 rounded-full"
                style={{ background: l.color }}
                aria-hidden
              />
              {l.label}
            </button>
          ))}
        </div>
        {workspace && !sameClock(workspace, tz) && (
          <p className="text-[12px] text-ink-3">
            Times are in your own time zone. The workspace runs on {cityOf(workspace)} time.
          </p>
        )}
        <span className="ml-auto hidden items-center gap-1 text-[11.5px] text-ink-3 xl:flex">
          <Kbd>←</Kbd>
          <Kbd>→</Kbd> move <Kbd>T</Kbd> today <Kbd>W</Kbd>
          <Kbd>M</Kbd>
          <Kbd>A</Kbd> view
        </span>
        {can("admin") && (
          <Button
            size="sm"
            variant="primary"
            onClick={() => nav("/schedules/new")}
          >
            <Plus size={14} aria-hidden /> Schedule a task
          </Button>
        )}
      </div>
      <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
        {q.error && (
          <div className="px-4 py-3">
            <ErrorNote error={q.error} what="The calendar" onRetry={q.refetch} />
          </div>
        )}
        {view === "week" && (
          <WeekView
            start={start}
            items={items}
            onItem={openItem}
            onMore={(e, more) =>
              setPop({ x: e.clientX + 8, y: e.clientY + 8, more })
            }
            onSlot={(e, d) =>
              setPop({ x: e.clientX + 8, y: e.clientY + 8, slot: d })
            }
          />
        )}
        {view === "month" && (
          <MonthView
            start={start}
            anchor={anchor}
            items={items}
            days={q.data?.days ?? []}
            onItem={openItem}
            onDay={(d) => {
              setAnchor(d);
              setView("week");
            }}
          />
        )}
        {view === "agenda" && !(q.error && !items.length) && (
          <AgendaView start={start} items={items} loading={q.isLoading} onItem={openItem} />
        )}
      </div>
      {pop && (
        <Popover pop={pop} close={() => setPop(null)} onItem={openItem} />
      )}
    </section>
  );
}
