/**
 * Scheduled tasks, the calendar and the model catalog for the hosted demo (no backend).
 *
 * The recording predates these features, so the demo keeps a few scheduled tasks in memory and works
 * out their upcoming runs here. Cadences are evaluated in the browser's time zone (the real server
 * uses each task's own zone and handles every cadence, including cron).
 */
import type { S } from "@/api/client";

type Schedule = S["ScheduleOut"];
type Cadence = Partial<S["Cadence"]> & { kind: S["Cadence"]["kind"] };
type Item = S["CalendarItem"];

export class DemoScheduleError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
const uuid = () => crypto.randomUUID();
const iso = (d: Date) => d.toISOString();
const DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export const DEMO_MODELS: S["ModelOut"][] = [
  ["claude-fable-5-2", "anthropic", "Anthropic (Claude)", "Claude Fable 5.2", "8", "40", "Most capable", "ANTHROPIC_API_KEY"],
  ["claude-opus-5-5", "anthropic", "Anthropic (Claude)", "Claude Opus 5.5", "4", "20", "Default", "ANTHROPIC_API_KEY"],
  ["claude-sonnet-5-5", "anthropic", "Anthropic (Claude)", "Claude Sonnet 5.5", "2", "10", "", "ANTHROPIC_API_KEY"],
  ["claude-haiku-5-5", "anthropic", "Anthropic (Claude)", "Claude Haiku 5.5", "0.10", "0.50", "Fastest", "ANTHROPIC_API_KEY"],
  ["gpt-6-astra", "openai", "OpenAI", "GPT-6 Astra", "10", "50", "Most capable", "OPENAI_API_KEY"],
  ["gpt-6.1-sol", "openai", "OpenAI", "GPT-6.1 Sol", "2", "10", "", "OPENAI_API_KEY"],
  ["gpt-6-luna", "openai", "OpenAI", "GPT-6 Luna", "0.10", "0.50", "Fastest", "OPENAI_API_KEY"],
  ["gpt-5.4-mini", "openai", "OpenAI", "GPT-5.4 mini", "0.75", "4.50", "", "OPENAI_API_KEY"],
  ["grok-4.7", "xai", "xAI (Grok)", "Grok 4.7", "2", "6", "Flagship", "XAI_API_KEY"],
  ["grok-4.3", "xai", "xAI (Grok)", "Grok 4.3", "1.25", "2.50", "", "XAI_API_KEY"],
  ["grok-build-0.1", "xai", "xAI (Grok)", "Grok Build 0.1", "1", "2", "Fast agentic", "XAI_API_KEY"],
  ["open/gpt-oss-120b", "open", "Open-weight models", "gpt-oss 120B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/gpt-oss-20b", "open", "Open-weight models", "gpt-oss 20B", "0", "0", "Runs on a laptop", "OPEN_MODELS_BASE_URL"],
  ["open/qwen3.8-27b", "open", "Open-weight models", "Qwen3.8 27B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/deepseek-v4.1-flash", "open", "Open-weight models", "DeepSeek V4.1 Flash", "0", "0", "", "OPEN_MODELS_BASE_URL"],
  ["open/gemma-4-31b", "open", "Open-weight models", "Gemma 4 31B", "0", "0", "", "OPEN_MODELS_BASE_URL"],
].map(([id, provider, provider_label, label, inp, out, note, setting]) => ({
  id,
  provider,
  provider_label,
  label,
  context_tokens: 1_000_000,
  input_usd_per_mtok: inp,
  output_usd_per_mtok: out,
  vision: !provider.startsWith("open") || label.startsWith("Qwen") || label.startsWith("Gemma"),
  open_weights: provider === "open",
  note,
  status: "offline",
  setting,
}));

// ------------------------------------------------------------------ cadences (browser time)
function at(day: Date, hhmm: string): Date {
  const [h, m] = hhmm.split(":").map(Number);
  return new Date(day.getFullYear(), day.getMonth(), day.getDate(), h, m);
}

export function occurrences(c: Cadence, after: Date, until: Date, anchor: Date, limit = 400): Date[] {
  const out: Date[] = [];
  if (c.kind === "once") {
    const t = new Date(c.at ?? 0);
    return t > after && t <= until ? [t] : [];
  }
  if (c.kind === "interval") {
    const ms = (c.every ?? 1) * { minutes: 60_000, hours: 3_600_000, days: 86_400_000, weeks: 604_800_000 }[c.unit ?? "hours"];
    let t = new Date(anchor.getTime() + Math.max(0, Math.floor((after.getTime() - anchor.getTime()) / ms)) * ms);
    while (t <= until && out.length < limit) {
      if (t > after) out.push(t);
      t = new Date(t.getTime() + ms);
    }
    return out;
  }
  if (c.kind === "cron") return out; // the full system evaluates cron; the demo just doesn't draw it
  for (let day = new Date(after.getFullYear(), after.getMonth(), after.getDate()); day <= until && out.length < limit; day = new Date(day.getFullYear(), day.getMonth(), day.getDate() + 1)) {
    const wd = (day.getDay() + 6) % 7;
    const last = new Date(day.getFullYear(), day.getMonth() + 1, 0).getDate();
    const match =
      c.kind === "daily" ? !c.weekdays?.length || c.weekdays.includes(wd) : c.kind === "weekly" ? !!c.weekdays?.includes(wd) : !!c.days_of_month?.some((d) => d === day.getDate() || (d === -1 && day.getDate() === last));
    if (!match) continue;
    for (const t of (c.times ?? []).map((x) => at(day, x)).sort((a, b) => +a - +b)) if (t > after && t <= until) out.push(t);
  }
  return out;
}

export function describe(c: Cadence): string {
  const times = (c.times ?? []).join(" and ");
  switch (c.kind) {
    case "once":
      return `Once, ${new Date(c.at ?? 0).toLocaleString()}`;
    case "interval":
      return c.every === 1 ? `Every ${c.unit?.slice(0, -1)}` : `Every ${c.every} ${c.unit}`;
    case "cron":
      return `Cron: ${c.cron}`;
    case "monthly":
      return `Monthly on the ${(c.days_of_month ?? []).map((d) => (d === -1 ? "last day" : `${d}${d === 1 ? "st" : d === 2 ? "nd" : d === 3 ? "rd" : "th"}`)).join(" and ")} at ${times}`;
    default: {
      const wd = c.weekdays ?? [];
      if (c.kind === "daily" && wd.length === 0) return `Every day at ${times}`;
      if (wd.join() === "0,1,2,3,4") return `Weekdays at ${times}`;
      return `${wd.length === 1 ? "Every " : ""}${wd.map((d) => DAY_NAMES[d] + (wd.length > 1 ? "s" : "")).join(" and ")} at ${times}`;
    }
  }
}

// ------------------------------------------------------------------ state
function make(name: string, cadence: Cadence, extra: Partial<Schedule>): Schedule {
  return {
    id: uuid(),
    name,
    enabled: true,
    target: "agent_task",
    workflow_id: null,
    workflow_name: null,
    payload: {},
    agent_role: "ops",
    goal: "",
    model: null,
    on_failure: { then: "ask", retries: 0, goto: null, ask_role: "operator" },
    cadence: cadence as S["Cadence"],
    description: describe(cadence),
    timezone: tz,
    starts_at: null,
    ends_at: null,
    max_runs: null,
    overlap: "skip",
    catch_up: true,
    jitter_seconds: 0,
    require_approval: false,
    approval_role: "operator",
    skip_occurrences: [],
    run_count: 0,
    last_fired_at: null,
    last_run_id: null,
    last_outcome: null,
    next_runs: [],
    created_at: iso(new Date(Date.now() - 20 * 86_400_000)),
    ...extra,
  };
}

let schedules: Schedule[] | null = null;
let blocks: { id: string; title: string; starts_at: string; ends_at: string }[] = [];

export function allSchedules(workflows: S["WorkflowOut"][]): Schedule[] {
  return all(workflows);
}

function all(workflows: S["WorkflowOut"][]): Schedule[] {
  if (!schedules) {
    const weekly = workflows.find((w) => w.trigger_event === "schedule.weekly");
    schedules = [
      make("Morning invoice sweep", { kind: "daily", times: ["08:30"], weekdays: [0, 1, 2, 3, 4] }, { goal: "Check for overdue invoices and text each customer a friendly payment reminder.", run_count: 14 }),
      make("Month-end numbers", { kind: "monthly", times: ["17:00"], days_of_month: [-1] }, { agent_role: "reporting", goal: "Email the owner a summary of this month's bookings, refunds and revenue.", model: "gpt-6.1-sol" }),
      ...(weekly ? [make(weekly.name, { kind: "weekly", times: ["09:00"], weekdays: [0] }, { target: "workflow", workflow_id: weekly.id, workflow_name: weekly.name, agent_role: null, goal: null, on_failure: null, run_count: 2 })] : []),
    ];
  }
  const now = new Date();
  for (const s of schedules) {
    s.description = describe(s.cadence as Cadence);
    s.next_runs = s.enabled
      ? occurrences(s.cadence as Cadence, now, new Date(+now + 400 * 86_400_000), new Date(s.created_at), 10)
          .map(iso)
          .filter((t) => !s.skip_occurrences.includes(t))
          .slice(0, 3)
      : [];
  }
  return schedules;
}

function find(id: string, workflows: S["WorkflowOut"][]): Schedule {
  const s = all(workflows).find((x) => x.id === id);
  if (!s) throw new DemoScheduleError(404, "scheduled task not found");
  return s;
}

// ------------------------------------------------------------------ the API
export function scheduleGet(path: string, workflows: S["WorkflowOut"][]): unknown {
  if (path === "/api/schedules") return all(workflows);
  if (path === "/api/schedules/defaults") return { timezone: tz };
  const m = path.match(/^\/api\/schedules\/([^/]+)$/);
  if (m) return find(m[1], workflows);
  return undefined;
}

export function preview(b: Record<string, unknown>): S["PreviewOut"] {
  const c = b.cadence as Cadence;
  const now = new Date();
  const next = occurrences(c, now, new Date(+now + 400 * 86_400_000), now, 5).map(iso);
  return { description: describe(c), next_runs: next, errors: c.kind === "cron" ? ["The hosted demo can't evaluate cron. Run Oryn OS locally for every cadence."] : next.length ? [] : ["this cadence never runs"] };
}

export function scheduleWrite(method: string, path: string, b: Record<string, unknown>, workflows: S["WorkflowOut"][]): unknown {
  let m: RegExpMatchArray | null;
  if (method === "POST" && path === "/api/schedules") {
    const wf = workflows.find((w) => w.id === b.workflow_id);
    const s = make(String(b.name), b.cadence as Cadence, { ...(b as Partial<Schedule>), id: uuid(), workflow_name: wf?.name ?? null, created_at: iso(new Date()) });
    schedules = [...all(workflows), s];
    return all(workflows).find((x) => x.id === s.id);
  }
  if (method === "PATCH" && (m = path.match(/^\/api\/schedules\/([^/]+)$/))) {
    const s = find(m[1], workflows);
    Object.assign(s, b);
    if (b.cadence) s.skip_occurrences = [];
    return all(workflows).find((x) => x.id === s.id);
  }
  if (method === "DELETE" && (m = path.match(/^\/api\/schedules\/([^/]+)$/))) {
    schedules = all(workflows).filter((x) => x.id !== m![1]);
    return undefined;
  }
  if (method === "POST" && (m = path.match(/^\/api\/schedules\/([^/]+)\/skip$/))) {
    const s = find(m[1], workflows);
    const t = iso(new Date(String(b.occurrence)));
    s.skip_occurrences = b.skip === false ? s.skip_occurrences.filter((x) => x !== t) : [...s.skip_occurrences, t];
    return all(workflows).find((x) => x.id === s.id);
  }
  if (method === "POST" && /^\/api\/schedules\/[^/]+\/run-now$/.test(path)) {
    throw new DemoScheduleError(403, "Starting runs from a schedule needs the full system. Run Oryn OS locally with make up.");
  }
  if (method === "POST" && path === "/api/calendar/blocks") {
    const block = { id: uuid(), title: String(b.title ?? "Blocked"), starts_at: String(b.starts_at), ends_at: String(b.ends_at) };
    blocks = [...blocks, block];
    return { ...block, overlaps: 0 };
  }
  if (method === "DELETE" && (m = path.match(/^\/api\/calendar\/blocks\/([^/]+)$/))) {
    if (!blocks.some((x) => x.id === m![1])) throw new DemoScheduleError(404, "block not found (bookings can't be removed here)");
    blocks = blocks.filter((x) => x.id !== m![1]);
    return undefined;
  }
  return undefined;
}

export function calendar(
  query: Record<string, unknown>,
  ctx: { workflows: S["WorkflowOut"][]; approvals: S["ApprovalOut"][]; bookings: { id: string; title: string; starts_at: string; ends_at: string; status: string }[] },
): S["CalendarOut"] {
  const start = new Date(String(query.start));
  const end = new Date(String(query.end));
  const layers = new Set(String(query.layers ?? "scheduled,runs,bookings,timers,deadlines").split(","));
  const now = new Date();
  const items: Item[] = [];
  const base = { ends_at: null, status: "", href: null, schedule_id: null, run_id: null, approval_id: null, skipped: false, subtitle: "" };
  if (layers.has("scheduled"))
    for (const s of all(ctx.workflows).filter((x) => x.enabled))
      for (const t of occurrences(s.cadence as Cadence, start > now ? start : now, end, new Date(s.created_at))) {
        const skipped = s.skip_occurrences.includes(iso(t));
        items.push({ ...base, id: `scheduled:${s.id}:${iso(t)}`, kind: "scheduled", title: s.name, subtitle: s.description, starts_at: iso(t), status: skipped ? "skipped" : "upcoming", href: `/schedules/${s.id}`, schedule_id: s.id, skipped });
      }
  if (layers.has("bookings")) {
    for (const b of ctx.bookings.filter((x) => x.status === "confirmed" && new Date(x.starts_at) < end && new Date(x.ends_at) > start))
      items.push({ ...base, id: `booking:${b.id}`, kind: "booking", title: b.title, subtitle: "Booked by an agent", starts_at: b.starts_at, ends_at: b.ends_at, status: b.status });
    for (const b of blocks.filter((x) => new Date(x.starts_at) < end && new Date(x.ends_at) > start))
      items.push({ ...base, id: `block:${b.id}`, kind: "block", title: b.title, subtitle: "Agents won't book here", starts_at: b.starts_at, ends_at: b.ends_at, status: "confirmed" });
  }
  if (layers.has("deadlines"))
    for (const a of ctx.approvals.filter((x) => x.status === "pending" && x.expires_at && new Date(x.expires_at) >= start && new Date(x.expires_at) < end))
      items.push({ ...base, id: `deadline:${a.id}`, kind: "deadline", title: a.description, subtitle: "Escalates to a more senior person if nobody decides", starts_at: a.expires_at!, status: a.kind ?? "action", href: `/approvals/${a.id}`, run_id: a.run_id, approval_id: a.id });
  items.sort((a, b) => a.starts_at.localeCompare(b.starts_at));
  return { start: iso(start), end: iso(end), timezone: tz, items, days: [] };
}
