/** Every figure on the Overview, counted from the runs in the demo (backend/oryn/metrics/service.py), so it moves with them. */
import type { S } from "@/api/client";
import { isLive } from "./engine";
import type { Query, Route } from "./router";
import { describe, type Cadence } from "./cadence";
import { about, matches, newest, requests } from "./runs";
import { tasks, workflowState } from "./scheduling";
import { db, now, nowMs, type Approval, type Run } from "./world";

const DAY = 86_400_000;
const HOURLY_RATE = 55;
const sum = <T>(rows: T[], n: (x: T) => number) => rows.reduce((t, x) => t + n(x), 0);
const dayOf = (iso: string) => iso.slice(0, 10);
/** The start of the first of the last `days` days, today included: the chart and the figures above it cover the same runs. */
const since = (days: number) => new Date(new Date(nowMs()).setUTCHours(0, 0, 0, 0) - (days - 1) * DAY).toISOString();
const real = (r: Run) => r.detail.kind !== "practice";

function percentile(sorted: number[], p: number): number | null {
  if (!sorted.length) return null;
  const at = (sorted.length - 1) * p;
  const low = sorted[Math.floor(at)];
  return low + (sorted[Math.ceil(at)] - low) * (at % 1);
}

const RESULTS: Record<string, [string, string]> = {
  meeting_booked: ["meeting", "booked"],
  deal_created: ["deal", "created"],
  ticket_resolved: ["ticket", "resolved"],
  invoice_collected: ["invoice", "collected"],
  report_delivered: ["report", "delivered"],
  lead_nurtured: ["lead", "followed up"],
};
/** How the hours saved were worked out, in words. */
function basis(outcomes: S["OutcomeOut"][]): string {
  const counted = Object.keys(RESULTS)
    .map((type) => outcomes.filter((o) => o.type === type))
    .map((rows) => ({ type: rows[0]?.type, n: rows.length, minutes: sum(rows, (o) => o.minutes_saved) }))
    .filter((x) => x.minutes > 0)
    .sort((a, b) => b.minutes - a.minutes);
  if (!counted.length) return "An estimate: each result counts for the minutes it usually takes a person. No results in this period yet.";
  const parts = counted.map(({ type, n, minutes }) => {
    const [[noun, verb], each] = [RESULTS[type], Math.round(minutes / n)];
    return `${n.toLocaleString("en-US")} ${noun}${n > 1 ? "s" : ""} ${verb} at ${each} minute${each === 1 ? "" : "s"}${n > 1 ? " each" : ""}`;
  });
  const listed = parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0];
  return `An estimate, not a measurement: ${listed}, with an hour of work valued at $${HOURLY_RATE}.`;
}

function overview(days: number, back = 0): S["OverviewMetrics"] {
  const from = new Date(Date.parse(since(days)) - back * days * DAY).toISOString();
  const until = back ? new Date(nowMs() - back * days * DAY).toISOString() : "9999"; // today isn't over, so neither is the day it's compared with
  const within = (iso: string) => iso >= from && iso < until;
  const runs = db.runs.all().filter((r) => real(r) && within(r.detail.started_at));
  const of = (status: S["RunStatus"]) => runs.filter((r) => r.detail.status === status);
  const completed = of("completed").length;
  const finished = runs.filter((r) => !isLive(r)).length;
  const took = of("completed")
    .map((r) => r.detail.duration_s ?? 0)
    .sort((a, b) => a - b);
  const cost = sum(runs, (r) => Number(r.detail.total_cost_usd));
  const outcomes = db.runs.all().flatMap((r) => r.detail.outcomes.filter((o) => within(o.occurred_at)));
  const won = (...types: string[]) => outcomes.filter((o) => types.includes(o.type));
  const value = (rows: S["OutcomeOut"][]) => sum(rows, (o) => Number(o.value_usd));
  const decided = db.approvals.all().filter((a) => a.decided_at && within(a.requested_at));
  const minutes = sum(outcomes, (o) => o.minutes_saved);
  const labor = (minutes / 60) * HOURLY_RATE;
  return {
    range_days: days,
    runs_total: runs.length,
    runs_completed: completed,
    completion_rate: finished ? completed / finished : null,
    failed: of("failed").length,
    escalated: of("escalated").length,
    in_flight: runs.filter(isLive).length,
    p50_duration_s: percentile(took, 0.5),
    p95_duration_s: percentile(took, 0.95),
    llm_cost_usd: cost,
    cost_per_completed_run_usd: completed ? cost / completed : null,
    tokens_in: sum(runs, (r) => r.detail.total_input_tokens),
    tokens_out: sum(runs, (r) => r.detail.total_output_tokens),
    simulated_cost: true,
    simulated_share: cost > 0 ? 1 : null,
    approvals_pending: db.approvals.all().filter((a) => a.status === "pending").length,
    avg_approval_wait_s: decided.length ? sum(decided, (a) => Date.parse(a.decided_at!) - Date.parse(a.requested_at)) / decided.length / 1000 : null,
    retry_rate: runs.length ? runs.filter((r) => r.spans.some((s) => s.kind === "retry")).length / runs.length : null,
    meetings_booked: won("meeting_booked").length,
    pipeline_usd: value(won("meeting_booked", "deal_created")),
    tickets_resolved: won("ticket_resolved").length,
    invoices_collected_usd: value(won("invoice_collected")),
    reports_delivered: won("report_delivered").length,
    minutes_saved: minutes,
    savings_basis: basis(outcomes),
    hourly_rate_usd: HOURLY_RATE,
    labor_savings_usd: labor,
    roi_multiple: cost > 0 ? labor / cost : null,
    outcomes_value_usd: value(outcomes),
    previous: back ? null : overview(days, 1),
  };
}

function timeseries(days: number): S["TimeseriesPoint"][] {
  const first = Date.parse(since(days));
  const runs = db.runs.all().filter(real);
  const outcomes = db.runs.all().flatMap((r) => r.detail.outcomes);
  return Array.from({ length: days }, (_, i) => {
    const day = dayOf(new Date(first + i * DAY).toISOString());
    const mine = runs.filter((r) => dayOf(r.detail.started_at) === day);
    return {
      day,
      runs: mine.length,
      completed: mine.filter((r) => r.detail.status === "completed").length,
      cost_usd: sum(mine, (r) => Number(r.detail.total_cost_usd)),
      outcomes_value_usd: sum(outcomes.filter((o) => dayOf(o.occurred_at) === day), (o) => Number(o.value_usd)),
    };
  });
}

function leaderboard(days: number): S["AgentLeaderboardRow"][] {
  const runs = db.runs.all().filter((r) => real(r) && r.detail.started_at >= since(days));
  return db.agents
    .all()
    .map((a) => {
      const mine = runs.filter((r) => r.spans.some((s) => s.agent_id === a.id && s.kind === "agent"));
      const finished = mine.filter((r) => !isLive(r));
      const spans = mine.flatMap((r) => r.spans.filter((s) => s.agent_id === a.id));
      const calls = spans.filter((s) => s.kind === "llm_call");
      const steps = spans.filter((s) => s.kind === "agent").length;
      return {
        agent_id: a.id,
        name: a.name,
        role: a.role,
        runs: mine.length,
        completion_rate: finished.length ? finished.filter((r) => r.detail.status === "completed").length / finished.length : null,
        cost_usd: sum(calls, (s) => Number(s.cost_usd)),
        avg_llm_calls: steps ? Math.floor(calls.length / steps) : null,
      };
    })
    .sort((a, b) => b.runs - a.runs);
}

const sentence = (s: string) => s.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

/** Who decided and what they said, or that nobody did. */
function decision(a: Approval): string | null {
  if (!a.decided_by) return a.status === "rejected" ? "Nobody decided in time" : null;
  const person = db.members.get(a.decided_by)?.name;
  return [person, a.comment].filter(Boolean).join(": ") || null;
}

/** What was done with a request. Only an action or an approval step is approved or rejected. */
function verb(a: Approval): string {
  const [choice, yes] = [(a.response as { choice?: string } | null)?.choice ?? "", a.status === "approved"];
  if (a.status === "cancelled") return "Closed";
  if (a.kind === "customer") return choice === "hand_back" ? "Handed back" : "Closed";
  if (a.kind === "question") return yes ? "Answered" : "Not answered";
  if (a.kind === "failure" || a.kind === "budget") return { retry: "Tried again", skip: "Skipped", stop: "Stopped" }[choice] ?? (!yes ? "Stopped" : a.kind === "budget" ? "More allowed" : "Tried again");
  return yes ? "Approved" : "Rejected";
}

function activity(q: Query): S["ActivityItem"][] {
  const items: S["ActivityItem"][] = [];
  for (const a of db.approvals.all()) {
    const title = a.run_title ?? "";
    items.push({ id: `approval_requested:${a.id}`, kind: "approval_requested", at: a.requested_at, title: a.description, detail: title, href: a.status === "pending" ? `/approvals/${a.id}` : `/runs/${a.run_id}`, tone: "hold", value_usd: null });
    if (a.decided_at)
      items.push({ id: `approval_decided:${a.id}`, kind: "approval_decided", at: a.decided_at, title: `${verb(a)}: ${a.description}`, detail: decision(a) ?? title, href: `/runs/${a.run_id}`, tone: a.status === "approved" ? "clear" : "neutral", value_usd: null });
  }
  for (const run of db.runs.all()) {
    const r = run.detail;
    if (real(run) && (r.status === "failed" || r.status === "escalated"))
      items.push({ id: `run:${r.id}`, kind: r.status === "failed" ? "run_failed" : "run_escalated", at: r.ended_at ?? r.started_at, title: r.title, detail: r.status === "failed" ? r.error : "Handed to a person", href: `/runs/${r.id}`, tone: r.status === "failed" ? "fail" : "divert", value_usd: null });
    r.outcomes.forEach((o, i) => items.push({ id: `outcome:${r.id}:${i}`, kind: "outcome", at: o.occurred_at, title: sentence(o.type), detail: r.title, href: `/runs/${r.id}`, value_usd: Number(o.value_usd) || null, tone: "clear" }));
  }
  return items
    .filter((i) => !q.before || i.at < String(q.before))
    .sort((a, b) => b.at.localeCompare(a.at))
    .slice(0, Number(q.limit ?? 30));
}

function search(q: string): S["SearchHit"][] {
  if (!q.trim()) return [];
  const found = <T>(rows: T[], wanted: (x: T) => boolean, hit: (x: T) => S["SearchHit"]) => rows.filter(wanted).slice(0, 5).map(hit);
  const forThem = about(q);
  const upNext = (s: ReturnType<typeof tasks>[number]) => (!s.enabled ? "Paused" : workflowState(s) === "off" ? "Its workflow is off" : describe(s.cadence as Cadence));
  return [
    ...found(requests().filter((a) => a.status === "pending"), (a) => matches(a.description, q) || forThem(db.runs.get(a.run_id)!), (a) => ({ kind: "approval", id: a.id, title: a.description, subtitle: `Waiting for ${a.min_role} approval`, href: `/approvals/${a.id}` })),
    ...found(newest(), forThem, (r) => ({ kind: "run", id: r.id, title: r.detail.title, subtitle: sentence(r.detail.status), href: `/runs/${r.id}` })),
    ...found(db.agents.all(), (a) => matches(a.name, q), (a) => ({ kind: "agent", id: a.id, title: a.name, subtitle: `${sentence(a.role)} agent`, href: `/agents/${a.id}` })),
    ...found(db.workflows.all(), (w) => !w.archived_at && matches(w.name, q), (w) => ({ kind: "workflow", id: w.id, title: w.name, subtitle: w.enabled ? `Runs on ${w.trigger_event}` : "Turned off", href: `/workflows/${w.id}` })),
    ...found(tasks(), (s) => matches(s.name, q), (s) => ({ kind: "schedule", id: s.id, title: s.name, subtitle: upNext(s), href: `/schedules/${s.id}` })),
  ];
}

const status = (): S["SystemStatus"] => ({
  ok: true,
  llm_provider: "replay",
  checked_at: now(),
  checks: ["Database", "Redis", "Temporal", "Workers"].map((name) => ({ name, ok: true, latency_ms: 1, detail: "Simulated in your browser (hosted demo)" })),
});

const range = (q: Query) => Number(q.range ?? 30);
export const metricRoutes: Route[] = [
  ["GET", "/api/metrics/overview", null, (r) => overview(range(r.query))],
  ["GET", "/api/metrics/timeseries", null, (r) => timeseries(range(r.query))],
  ["GET", "/api/metrics/agents", null, (r) => leaderboard(range(r.query))],
  ["GET", "/api/activity", null, (r) => activity(r.query)],
  ["GET", "/api/search", null, (r) => search(String(r.query.q ?? ""))],
  ["GET", "/api/system/status", null, status],
];
