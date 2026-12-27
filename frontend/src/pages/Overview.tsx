import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Ban, CalendarClock, ChevronRight, Clock, Hand, Hourglass, Pause, Repeat, Video, Zap } from "lucide-react";
import { useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { useAgents } from "@/components/agents/form";
import { MetricChart } from "@/components/charts/MetricChart";
import { Sparkline } from "@/components/charts/Sparkline";
import { ActivityList, useActivity } from "@/components/chrome/Popovers";
import { RunRoute } from "@/components/runs/RouteBoard";
import { Button, cx, DeltaText, Empty, ErrorNote, PageHeader, Segmented, Skeleton, StatusDot, Tag, type Delta } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { useNow } from "@/hooks/useNow";
import { useWaiting } from "@/hooks/useWaiting";
import { changeOf, pointsOf } from "@/lib/deltas";
import { cost, duration, num, pct, usd } from "@/lib/format";
import { PRESETS } from "@/lib/presets";
import { waitingWords } from "@/lib/status";

type Metric = "value" | "runs" | "completion" | "cost";

function greeting(now = new Date()) {
  const h = now.getHours();
  return h < 5 ? "Working late" : h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

const B = ({ children }: { children: ReactNode }) => <span className="font-semibold text-ink">{children}</span>;

/** A tab that is also a figure: label, value and its change. Picking it puts its series in the chart. */
function MetricTab({ on, label, value, note, delta, trend, onClick, testId }: { on: boolean; label: string; value: ReactNode; note?: string | null; delta?: Delta | null; trend?: number[]; onClick: () => void; testId?: string }) {
  return (
    <button
      role="tab"
      aria-selected={on}
      onClick={onClick}
      className={cx("relative min-w-0 px-5 pt-4 pb-3.5 text-left transition-colors", on ? "bg-pane" : "hover:bg-fill")}
    >
      {on && <span className="absolute inset-x-5 top-0 h-[2px] rounded-full bg-accent" aria-hidden />}
      <p className={cx("text-[12px]", on ? "font-semibold text-ink" : "text-ink-3")}>{label}</p>
      <p className="mt-1 font-figure text-[26px] text-ink" data-testid={testId}>
        {value}
      </p>
      {note && <Tag>{note}</Tag>}
      <div className="mt-1 flex items-end justify-between gap-3">
        {delta ? <DeltaText delta={delta} className="text-[12px]" /> : <p className="text-[12px] text-ink-3">No earlier period</p>}
        {trend && <Sparkline values={trend} on={on} className="hidden h-7 w-[38%] max-w-[120px] shrink-0 sm:block" />}
      </div>
    </button>
  );
}

/** How much of the model cost is simulated, in words, or nothing when it is all real. Never rounds a part to all or none. */
function simulatedWords(d: S["OverviewMetrics"]): string | null {
  const share = d.simulated_share === undefined ? Number(d.simulated_cost) : (d.simulated_share ?? 0);
  if (share <= 0) return null;
  return share >= 1 ? "Simulated" : `${Math.min(99, Math.max(1, Math.round(share * 100)))}% simulated`;
}

const KIND_ICON = { scheduled: Repeat, run: CalendarClock, booking: Video, block: Ban, timer: Hourglass, deadline: Clock } as const;
const KIND_TINT: Record<S["CalendarItem"]["kind"], string> = {
  scheduled: "bg-accent/12 text-accent",
  run: "bg-clear/12 text-clear",
  booking: "bg-flight/12 text-flight",
  block: "bg-fill-2 text-ink-3",
  timer: "bg-fill-2 text-ink-2",
  deadline: "bg-hold/12 text-hold",
};

/** "in 12 min", "3:00 PM" today, "Tomorrow 9:00 AM", or a weekday for anything later. */
function when(at: Date, now: number) {
  const mins = Math.round((at.getTime() - now) / 60_000);
  if (mins < 1) return "Now";
  if (mins < 60) return `in ${mins} min`;
  const time = at.toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" });
  const day = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const days = Math.round((day(at) - day(new Date(now))) / 86_400_000);
  if (days === 0) return time;
  if (days === 1) return `Tomorrow ${time}`;
  return `${at.toLocaleDateString("en-US", { weekday: "short" })} ${time}`;
}

const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;

/** What the calendar holds for the next two days: scheduled tasks, bookings, timers and deadlines. */
function UpNext() {
  const { tenant } = useAuth();
  const now = useNow(60_000);
  // Re-ask once an hour, not every minute: the window only needs to move forward now and then.
  const hour = Math.floor(now / 3_600_000) * 3_600_000;
  const q = useQuery({
    queryKey: ["calendar", "next", tenant?.tenant_id, hour],
    queryFn: () => api.get<S["CalendarOut"]>("/api/calendar", { start: new Date(hour).toISOString(), end: new Date(hour + 48 * 3_600_000).toISOString(), tz }),
    refetchInterval: 5 * 60_000,
  });
  const items = (q.data?.items ?? [])
    .filter((i) => i.kind !== "run" && !i.skipped && new Date(i.starts_at).getTime() >= now - 5 * 60_000)
    .sort((a, b) => a.starts_at.localeCompare(b.starts_at))
    .slice(0, 5);
  return (
    <Panel
      title="Up next"
      aside={
        <Link to="/calendar" className="text-accent hover:underline">
          Calendar
        </Link>
      }
    >
      {q.isLoading ? (
        <Skeleton className="m-3 h-24" />
      ) : q.error ? (
        <ErrorNote error={q.error} what="The calendar" onRetry={q.refetch} />
      ) : items.length ? (
        <ul>
          {items.map((i) => {
            const Icon = KIND_ICON[i.kind];
            return (
              <li key={i.id}>
                <Link to={i.href || "/calendar"} className="flex items-center gap-3 rounded-lg px-3 py-2.5 hover:bg-fill">
                  <span className={cx("flex h-7 w-7 shrink-0 items-center justify-center rounded-full", KIND_TINT[i.kind])}>
                    <Icon size={13} aria-hidden />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-[13px] font-semibold">{i.title}</span>
                    {i.subtitle && <span className="block truncate text-[12px] text-ink-3">{i.subtitle}</span>}
                  </span>
                  <span className="shrink-0 text-[12px] text-ink-2 tabular-nums">{when(new Date(i.starts_at), now)}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="px-3 py-6 text-center text-[13px] text-ink-3">Nothing on the calendar for the next two days.</p>
      )}
    </Panel>
  );
}

function LiveRun({ run }: { run: S["RunOut"] }) {
  const now = useNow(1000);
  return (
    <Link to={`/runs/${run.id}`} className="block rounded-lg px-3 py-2.5 hover:bg-fill">
      <div className="flex items-baseline gap-2">
        <StatusDot status={run.status} className="translate-y-[-1px]" />
        <span className="min-w-0 flex-1 truncate text-[13px] font-semibold">{run.title || "Untitled run"}</span>
        <span className="shrink-0 text-[11.5px] text-ink-3 tabular-nums">{duration((now - new Date(run.started_at).getTime()) / 1000)}</span>
      </div>
      <div className="mt-1.5 pl-4">
        <RunRoute run={run} />
        {waitingWords(run) && <p className="mt-1 text-[12px] text-hold">{waitingWords(run)}</p>}
      </div>
    </Link>
  );
}

function Panel({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="card flex min-w-0 flex-col">
      <div className="flex items-center justify-between px-4 pt-3.5 pb-1.5">
        <h2 className="text-[13px] font-semibold">{title}</h2>
        {aside && <span className="text-[12px]">{aside}</span>}
      </div>
      <div className="min-h-0 flex-1 px-1 pb-1.5">{children}</div>
    </section>
  );
}

export default function Overview() {
  const { tenant, user, can } = useAuth();
  const tid = tenant?.tenant_id;
  const toast = useToast();
  const qc = useQueryClient();
  const [range, setRange] = useState(30);
  const [metric, setMetric] = useState<Metric>("value");
  const m = useQuery({ queryKey: ["metrics", "overview", tid, range], queryFn: () => api.get<S["OverviewMetrics"]>("/api/metrics/overview", { range }) });
  const ts = useQuery({ queryKey: ["metrics", "ts", tid, range], queryFn: () => api.get<S["TimeseriesPoint"][]>("/api/metrics/timeseries", { range }) });
  const agents = useQuery({ queryKey: ["metrics", "agents", tid, range], queryFn: () => api.get<S["AgentLeaderboardRow"][]>("/api/metrics/agents", { range }) });
  const paused = (useAgents().data ?? []).filter((a) => a.enabled && a.paused_at);
  const runs = useQuery({ queryKey: ["runs", "board", tid], queryFn: () => api.get<S["RunPage"]>("/api/runs", { limit: 12 }) });
  const { query: pending, mine: waiting, count: waitingCount } = useWaiting();
  const activity = useActivity(8);
  const fire = useMutation({
    mutationFn: () => api.post<S["IngestOut"]>("/api/simulate/events", { type: PRESETS[0].type, payload: PRESETS[0].payload(tenant?.slug) }),
    onSuccess: (r) => {
      toast(r.run_ids.length ? "Sent a test lead. Watch it under Running now." : "Event received, but no workflow listens for it");
      qc.invalidateQueries({ queryKey: ["runs"] });
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  const d = m.data;
  const p = d?.previous ?? null;
  const simulated = d ? simulatedWords(d) : null;
  const hours = Math.round((d?.minutes_saved ?? 0) / 60);
  const points = ts.data ?? [];
  const live = (runs.data?.items ?? []).filter((r) => r.status === "running" || r.status === "waiting_approval");
  const running = live.filter((r) => r.status === "running").length;
  const first = user?.name?.split(" ")[0];
  const today = new Date().toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" });
  const series: Record<Metric, { label: string; data: { day: string; value: number }[]; format: (n: number) => string }> = {
    value: { label: "Outcome value", data: points.map((x) => ({ day: x.day, value: x.outcomes_value_usd })), format: (n) => usd(n) },
    runs: { label: "Runs", data: points.map((x) => ({ day: x.day, value: x.runs })), format: (n) => num(n) },
    completion: { label: "Completion rate", data: points.map((x) => ({ day: x.day, value: x.runs ? x.completed / x.runs : 0 })), format: (n) => `${Math.round(n * 100)}%` },
    cost: { label: "Model cost", data: points.map((x) => ({ day: x.day, value: x.cost_usd })), format: (n) => cost(n) },
  };
  // Long ranges are folded into about 24 buckets so the tab's line shows the shape, not daily noise.
  const trend = (k: Metric) => {
    const v = series[k].data.map((x) => x.value);
    if (v.length <= 24) return v;
    const size = Math.ceil(v.length / 24);
    const out: number[] = [];
    for (let i = 0; i < v.length; i += size) {
      const chunk = v.slice(i, i + size);
      out.push(chunk.reduce((a, b) => a + b, 0) / chunk.length);
    }
    return out;
  };

  return (
    <>
      <PageHeader
        title="Overview"
        actions={
          <Segmented
            label="Time range"
            value={range}
            onChange={setRange}
            options={[7, 30, 90].map((n) => ({ value: n, label: `${n}d` }))}
          />
        }
      />

      <div className="mx-auto max-w-[1180px]">
        <header className="on-scene flex flex-wrap items-end justify-between gap-6 pt-2">
          <div className="max-w-[46rem]">
            <p className="text-[12px] font-semibold text-ink-2">{today}</p>
            <p className="mt-2 text-[26px] leading-[1.25] font-semibold tracking-[-0.022em] text-balance md:text-[30px]">
              {greeting()}
              {first ? `, ${first}.` : "."}{" "}
              {d ? (
                <span className="font-normal text-ink-2">
                  In the last {range} days your agents booked <B>{num(d.meetings_booked)} meetings</B>, created <B>{usd(d.pipeline_usd)}</B> in pipeline and saved {hours > 0 && "about "}
                  <B>{d.minutes_saved > 0 && hours === 0 ? "under an hour" : `${num(hours)} ${hours === 1 ? "hour" : "hours"}`}</B> of work.
                </span>
              ) : (
                !m.error && <span className="font-normal text-ink-2">Gathering the numbers…</span>
              )}
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            {waiting.length > 0 && (
              <Link to="/approvals" className="glass floating flex items-center gap-2 rounded-full py-1.5 pr-3 pl-1.5 text-[13px] font-medium text-hold [text-shadow:none] hover:bg-hold/12">
                <span className="flex h-5 w-5 items-center justify-center rounded-full bg-hold text-white">
                  <Hand size={11} aria-hidden />
                </span>
                {waitingCount} waiting on you
              </Link>
            )}
            {paused.length > 0 && (
              <Link to={`/agents/${paused[0].id}`} className="glass floating flex items-center gap-2 rounded-full py-1.5 pr-3 pl-1.5 text-[13px] font-medium text-hold [text-shadow:none] hover:bg-hold/12">
                <span className="flex h-5 w-5 items-center justify-center rounded-full bg-hold text-white">
                  <Pause size={10} fill="currentColor" aria-hidden />
                </span>
                {paused.length === 1 ? `${paused[0].name} is paused` : `${paused.length} agents are paused`}
              </Link>
            )}
            <span className="glass floating flex items-center gap-2 rounded-full px-3 py-1.5 text-[13px] text-ink-2 [text-shadow:none]">
              <span className={cx("h-2 w-2 rounded-full", running ? "beacon bg-accent" : "bg-idle")} aria-hidden />
              {running ? `${running} running` : "Nothing running"}
            </span>
          </div>
        </header>

        <ErrorNote error={m.error} what="The numbers" onRetry={m.refetch} />
        <section className="card mt-7 overflow-hidden">
          {d ? (
            <div role="tablist" aria-label="Metric" className="grid grid-cols-2 divide-x divide-line/70 border-b border-line/70 lg:grid-cols-4">
              <MetricTab on={metric === "value"} onClick={() => setMetric("value")} label="Outcome value" value={usd(d.outcomes_value_usd ?? 0)} delta={changeOf(d.outcomes_value_usd, p?.outcomes_value_usd, range)} trend={trend("value")} />
              <MetricTab on={metric === "runs"} onClick={() => setMetric("runs")} label="Runs" value={num(d.runs_total)} delta={changeOf(d.runs_total, p?.runs_total, range, "none")} trend={trend("runs")} />
              <MetricTab
                on={metric === "completion"}
                onClick={() => setMetric("completion")}
                label="Completion rate"
                value={pct(d.completion_rate)}
                delta={pointsOf(d.completion_rate, p?.completion_rate, range)}
                trend={trend("completion")}
              />
              <MetricTab on={metric === "cost"} onClick={() => setMetric("cost")} label="Model cost" note={simulated} value={cost(d.llm_cost_usd)} delta={changeOf(d.llm_cost_usd, p?.llm_cost_usd, range, "none")} trend={trend("cost")} />
            </div>
          ) : (
            !m.error && <Skeleton className="m-4 h-20" />
          )}
          <div className="bg-pane px-3 pt-3 pb-2">
            {ts.data ? (
              <MetricChart key={metric} label={series[metric].label} data={series[metric].data} format={series[metric].format} />
            ) : ts.error ? (
              <ErrorNote error={ts.error} what="The chart" onRetry={ts.refetch} />
            ) : (
              <Skeleton className="h-60" />
            )}
          </div>
        </section>

        <div className="mt-5 grid gap-5 lg:grid-cols-2">
          <Panel
            title="Needs you"
            aside={
              <Link to="/approvals" className="text-accent hover:underline">
                Approvals
              </Link>
            }
          >
            {waiting.length ? (
              <ul>
                {waiting.slice(0, 5).map((a) => {
                  const args = a.action_args as Record<string, unknown>;
                  const amount = args.amount_usd !== undefined ? usd(Number(args.amount_usd), 2) : args.discount_pct !== undefined ? `${args.discount_pct}% off` : null;
                  return (
                    <li key={a.id}>
                      <Link to={`/approvals/${a.id}`} className="flex items-center gap-3 rounded-lg px-3 py-2.5 hover:bg-fill">
                        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full bg-hold text-white">
                          <Hand size={13} aria-hidden />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block truncate text-[13px] font-semibold">{a.description}</span>
                          <span className="block truncate text-[12px] text-ink-3">{a.run_title}</span>
                        </span>
                        {amount && <span className="font-figure text-[14px]">{amount}</span>}
                        <ChevronRight size={14} className="shrink-0 text-ink-3" aria-hidden />
                      </Link>
                    </li>
                  );
                })}
              </ul>
            ) : pending.error ? (
              <ErrorNote error={pending.error} what="What needs you" onRetry={pending.refetch} />
            ) : pending.isLoading ? (
              <Skeleton className="m-3 h-24" />
            ) : (
              <p className="px-3 py-6 text-center text-[13px] text-ink-3">Nothing is waiting on you.</p>
            )}
          </Panel>

          <Panel
            title="Running now"
            aside={
              <Link to="/runs" className="text-accent hover:underline">
                All runs
              </Link>
            }
          >
            {runs.isLoading ? (
              <Skeleton className="m-3 h-24" />
            ) : runs.error ? (
              <ErrorNote error={runs.error} what="Runs" onRetry={runs.refetch} />
            ) : live.length ? (
              <div>
                {live.slice(0, 4).map((r) => (
                  <LiveRun key={r.id} run={r} />
                ))}
              </div>
            ) : (
              <Empty
                title="Nothing in flight right now"
                action={
                  can("operator") && (
                    <Button size="sm" variant="primary" onClick={() => fire.mutate()} disabled={fire.isPending}>
                      <Zap size={13} aria-hidden /> Send a test lead
                    </Button>
                  )
                }
              >
                <span className="text-[13px]">Fire an event and watch an agent pick it up and hand off.</span>
              </Empty>
            )}
          </Panel>

          <UpNext />

          <Panel title="Activity">
            {activity.data?.length ? (
              <ActivityList items={activity.data.slice(0, 5)} />
            ) : activity.isLoading ? (
              <Skeleton className="m-3 h-24" />
            ) : activity.error ? (
              <ErrorNote error={activity.error} what="Activity" onRetry={activity.refetch} />
            ) : (
              <p className="px-3 py-6 text-center text-[13px] text-ink-3">Failures, approvals and outcomes will show up here.</p>
            )}
          </Panel>
        </div>

        {d && (
          <section className="card mt-5 grid grid-cols-2 gap-px overflow-hidden bg-line/70 sm:grid-cols-3 lg:grid-cols-6">
            {(
              [
                ["Hours saved (estimate)", d.minutes_saved > 0 && hours === 0 ? "Under 1" : num(hours), `${usd(d.labor_savings_usd)} of work`],
                ["Meetings booked", num(d.meetings_booked), null],
                ["Tickets resolved", num(d.tickets_resolved), null],
                ["Typical run", duration(d.p50_duration_s), `1 in 20 takes over ${duration(d.p95_duration_s)}`],
                ["Waiting for approval", num(d.approvals_pending), d.in_flight ? `${d.in_flight} live` : null],
              ] as [string, string, string | null][]
            ).map(([label, value, note]) => (
              <div key={label} className="bg-group px-4 py-3.5">
                <p className="text-[11.5px] text-ink-3">{label}</p>
                <p className="mt-1 font-figure text-[20px]">{value}</p>
                {note && <p className="text-[11.5px] text-ink-3">{note}</p>}
              </div>
            ))}
            <div className="bg-group px-4 py-3.5">
              <p className="text-[11.5px] text-ink-3">Estimated return on model cost</p>
              <p className="mt-1 flex items-baseline gap-1.5">
                <span className="font-figure text-[20px]" data-testid="roi">
                  {d.roi_multiple ? `${Math.round(d.roi_multiple).toLocaleString()}×` : "—"}
                </span>
              </p>
            </div>
            {d.savings_basis && (
              <p className="col-span-full bg-group px-4 py-2.5 text-[12px] text-ink-3">
                {d.savings_basis}
                {simulated && ` The return is worked out against a model cost that is ${simulated.toLowerCase()}.`}
              </p>
            )}
          </section>
        )}

        <section className="card mt-5 overflow-hidden">
          <div className="flex items-center justify-between px-4 pt-3.5 pb-2">
            <h2 className="text-[13px] font-semibold">Agents</h2>
            <Link to="/agents" className="text-[12px] text-accent hover:underline">
              Manage
            </Link>
          </div>
          {agents.data?.length ? (
            <div className="overflow-x-auto">
              <table className="w-full text-[13px]">
                <thead className="text-left text-[11.5px] text-ink-3">
                  <tr>
                    <th className="px-4 py-1.5 font-normal">Agent</th>
                    <th className="px-4 py-1.5 text-right font-normal">Runs</th>
                    <th className="px-4 py-1.5 font-normal">Completion</th>
                    <th className="hidden px-4 py-1.5 text-right font-normal sm:table-cell">Model calls per step</th>
                    <th className="px-4 py-1.5 text-right font-normal">Cost</th>
                  </tr>
                </thead>
                <tbody>
                  {agents.data.map((a) => (
                    <tr key={a.agent_id} className="border-t border-line/70">
                      <td className="px-4 py-2.5">
                        <span className="font-medium">{a.name}</span>
                        {a.name.toLowerCase() !== a.role && <span className="ml-2 text-ink-3 capitalize">{a.role}</span>}
                        {paused.some((p) => p.id === a.agent_id) && (
                          <span className="ml-2">
                            <Tag tone="hold">Paused</Tag>
                          </span>
                        )}
                      </td>
                      <td className="px-4 py-2.5 text-right tabular-nums">{num(a.runs)}</td>
                      <td className="px-4 py-2.5">
                        <span className="flex items-center gap-2.5">
                          <span className="h-1 w-20 overflow-hidden rounded-full bg-fill-2" aria-hidden>
                            <span className="block h-full rounded-full bg-clear" style={{ width: `${Math.round((a.completion_rate ?? 0) * 100)}%` }} />
                          </span>
                          <span className="tabular-nums">{a.completion_rate === null ? "—" : `${Math.round(a.completion_rate * 100)}%`}</span>
                        </span>
                      </td>
                      <td className="hidden px-4 py-2.5 text-right tabular-nums sm:table-cell">{a.avg_llm_calls?.toFixed(1) ?? "—"}</td>
                      <td className="px-4 py-2.5 text-right tabular-nums">{cost(a.cost_usd)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : agents.error ? (
            <div className="px-4 pb-4">
              <ErrorNote error={agents.error} what="Agents" onRetry={agents.refetch} />
            </div>
          ) : agents.isLoading ? (
            <Skeleton className="m-4 h-20" />
          ) : (
            <Empty title="No agent activity in this range" />
          )}
        </section>
      </div>
    </>
  );
}
