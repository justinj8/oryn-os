import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft, CirclePlay, Pause, Play, Plus, Trash2 } from "lucide-react";
import { useId, useMemo, useState } from "react";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, ApiError, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { useAgents } from "@/components/agents/form";
import { CadencePicker, defaultsFor, formatIn, fromLocalInput, TIMEZONES, toLocalInput, type Cadence } from "@/components/schedules/CadencePicker";
import { ModelSelect } from "@/components/models/ModelSelect";
import { Button, cx, Empty, ErrorNote, PageHeader, Section, Segmented, Skeleton, Switch } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago, humanize } from "@/lib/format";
import { usePageTitle } from "@/lib/title";

type Schedule = S["ScheduleOut"];
type Spec = Omit<S["ScheduleSpec"], "cadence"> & { cadence: Cadence };
const FAILURE = {
  stop: { label: "Stop the run", policy: null },
  ask: { label: "Ask a person (retry, skip or stop)", policy: { then: "ask" } },
  retry: { label: "Try again once, then ask a person", policy: { then: "ask", retries: 1 } },
  skip: { label: "Skip it", policy: { then: "skip" } },
} as const;
type FailureKey = keyof typeof FAILURE;

const OUTCOME: Record<string, string> = {
  started: "started a run",
  skipped: "skipped (by a person)",
  skipped_overlap: "skipped: the last run was still going",
  missed: "missed during downtime",
  finished: "reached its last run",
  no_target: "couldn't run: its workflow is gone",
  workflow_off: "didn't run: its workflow is turned off",
  agent_paused: "skipped: an earlier run is still waiting for a paused agent",
};

/** Set when the schedule's workflow is off or archived: until that changes, nothing runs whatever the schedule says. */
const stoppedBy = (s: Schedule) => (s.workflow_state === "off" || s.workflow_state === "archived" ? s.workflow_state : null);

/** The agent a scheduled task is for, while it is paused. */
const pausedAgent = (s: Schedule, agents: S["AgentOut"][] | undefined) => (s.target === "agent_task" ? agents?.find((a) => a.key === s.agent_role && a.enabled && a.paused_at) : undefined);

function failureKey(p: Record<string, unknown> | null | undefined): FailureKey {
  if (!p || p.then === "stop") return "stop";
  if (p.then === "skip") return "skip";
  return p.retries ? "retry" : "ask";
}

function blank(tz: string, at?: string | null): Spec {
  const cadence: Cadence = at ? { kind: "once", at } : defaultsFor("daily");
  return {
    name: "",
    target: "agent_task",
    agent_role: "ops",
    goal: "",
    cadence,
    timezone: tz,
    overlap: "skip",
    catch_up: true,
    jitter_seconds: 0,
    require_approval: false,
    approval_role: "operator",
    enabled: true,
    payload: {},
  } as Spec;
}

function fromSchedule(s: Schedule): Spec {
  return {
    name: s.name,
    target: s.target as Spec["target"],
    workflow_id: s.workflow_id,
    payload: s.payload,
    agent_role: s.agent_role as Spec["agent_role"],
    goal: s.goal,
    model: s.model,
    on_failure: s.on_failure as Spec["on_failure"],
    cadence: s.cadence as Cadence,
    timezone: s.timezone,
    starts_at: s.starts_at,
    ends_at: s.ends_at,
    max_runs: s.max_runs,
    overlap: s.overlap as Spec["overlap"],
    catch_up: s.catch_up,
    jitter_seconds: s.jitter_seconds,
    require_approval: s.require_approval,
    approval_role: s.approval_role,
    enabled: s.enabled,
  };
}

/** Running the schedule day to day: operators can do all of this; only changing or deleting it needs an admin. */
function DayToDay({ schedule }: { schedule: Schedule }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const operator = can("operator");
  const stopped = stoppedBy(schedule);
  const paused = pausedAgent(schedule, useAgents().data);
  const why = useId();
  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["schedules"] });
    qc.invalidateQueries({ queryKey: ["calendar"] });
  };
  const onError = (e: Error) => toast(e.message, "error");
  const runNow = useMutation({
    mutationFn: () => api.post<S["RunNowOut"]>(`/api/schedules/${schedule.id}/run-now`),
    onSuccess: (r) => {
      toast("Started a run now");
      qc.invalidateQueries({ queryKey: ["runs"] });
      if (r.run_id) nav(`/runs/${r.run_id}`);
    },
    onError,
  });
  const turn = useMutation({
    mutationFn: (to: "pause" | "resume") => api.post<Schedule>(`/api/schedules/${schedule.id}/${to}`),
    onSuccess: (s) => {
      toast(s.enabled ? `Resumed. ${s.next_runs[0] ? `Next run ${formatIn(s.next_runs[0], s.timezone)}` : ""}`.trim() : "Paused. Runs already going carry on.");
      refresh();
    },
    onError,
  });
  const skip = useMutation({
    mutationFn: (v: { occurrence: string; skip: boolean }) => api.post<Schedule>(`/api/schedules/${schedule.id}/skip`, v),
    onSuccess: refresh,
    onError,
  });
  const remove = useMutation({
    mutationFn: () => api.del(`/api/schedules/${schedule.id}`),
    onSuccess: () => {
      toast(`Deleted “${schedule.name}”`);
      refresh();
      nav("/schedules", { replace: true });
    },
    onError,
  });

  return (
    <Section title={schedule.name}>
      <p className="text-[13px] text-ink-2">{schedule.description}</p>
      {stopped && (
        <p className="mt-3 rounded-xl bg-hold/12 px-4 py-3 text-[13px] text-ink">
          <span id={why}>
            Nothing runs while the workflow “{schedule.workflow_name}” is {stopped}.
          </span>{" "}
          <Link className="text-accent" to={`/workflows/${schedule.workflow_id}`}>
            Open the workflow
          </Link>
        </p>
      )}
      {paused && !stopped && (
        <p className="mt-3 rounded-xl bg-hold/12 px-4 py-3 text-[13px] text-ink">
          {paused.name} is paused. A run that starts now waits until someone resumes it, and later ones are skipped while it waits.{" "}
          <Link className="text-accent" to={`/agents/${paused.id}`}>
            Open {paused.name}
          </Link>
        </p>
      )}
      {operator && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          <Button onClick={() => runNow.mutate()} disabled={runNow.isPending || !!stopped} aria-describedby={stopped ? why : undefined}>
            <Play size={14} aria-hidden /> Run now
          </Button>
          <Button onClick={() => turn.mutate(schedule.enabled ? "pause" : "resume")} disabled={turn.isPending}>
            {schedule.enabled ? <Pause size={14} aria-hidden /> : <CirclePlay size={14} aria-hidden />} {schedule.enabled ? "Pause" : "Resume"}
          </Button>
          {can("admin") && (
            <Button variant="danger" className="sm:ml-auto" disabled={remove.isPending} onClick={() => confirm(`Delete “${schedule.name}”? Runs it already started keep going.`) && remove.mutate()}>
              <Trash2 size={14} aria-hidden /> Delete
            </Button>
          )}
        </div>
      )}
      {!stopped && <h3 className="mt-4 mb-1.5 text-[12.5px] text-ink-2">Coming up</h3>}
      {stopped ? null : schedule.next_runs.length ? (
        <ul className="space-y-1.5">
          {schedule.next_runs.map((t) => (
            <li key={t} className="flex items-center justify-between gap-3 text-[13px]">
              <span>{formatIn(t, schedule.timezone)}</span>
              {operator && (
                <button type="button" className="shrink-0 text-accent" disabled={skip.isPending} onClick={() => skip.mutate({ occurrence: t, skip: true })}>
                  Skip this one
                </button>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-[13px] text-ink-3">{schedule.enabled ? "No more runs." : "Paused. Nothing runs until someone resumes it."}</p>
      )}
      {!stopped && schedule.skip_occurrences.length > 0 && (
        <ul className="mt-3 space-y-1.5 border-t border-line/70 pt-3">
          {schedule.skip_occurrences.map((t) => (
            <li key={t} className="flex items-center justify-between gap-3 text-[13px] text-ink-3">
              <span className="line-through">{formatIn(t, schedule.timezone)}</span>
              {operator && (
                <button type="button" className="shrink-0 text-accent" disabled={skip.isPending} onClick={() => skip.mutate({ occurrence: t, skip: false })}>
                  Run it after all
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      {schedule.last_fired_at && (
        <p className="mt-3 text-[12.5px] text-ink-3">
          Last: {ago(schedule.last_fired_at)}, {OUTCOME[schedule.last_outcome ?? ""] ?? schedule.last_outcome}.{" "}
          {schedule.last_run_id && (
            <Link className="text-accent" to={`/runs/${schedule.last_run_id}`}>
              Open the run
            </Link>
          )}
        </p>
      )}
    </Section>
  );
}

function Editor({ existing, tenantTz }: { existing?: Schedule; tenantTz: string }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const [spec, setSpec] = useState<Spec>(() => (existing ? fromSchedule(existing) : blank(tenantTz, params.get("at"))));
  const [payloadText, setPayloadText] = useState(JSON.stringify(existing?.payload ?? {}, null, 2));
  const [more, setMore] = useState(false);
  const editable = can("admin");
  const set = (patch: Partial<Spec>) => setSpec((s) => ({ ...s, ...patch }));
  const workflows = useQuery({ queryKey: ["workflows"], queryFn: () => api.get<S["WorkflowOut"][]>("/api/workflows") });
  const agents = useAgents();
  // The agent it runs: the one chosen, or the workspace's ops agent, or its first agent.
  const keys = agents.data?.map((a) => a.key) ?? [];
  const agentKey = spec.agent_role && (keys.length === 0 || keys.includes(spec.agent_role)) ? spec.agent_role : keys.includes("ops") ? "ops" : keys[0];
  const payloadError = useMemo(() => {
    try {
      const v = JSON.parse(payloadText || "{}");
      return typeof v === "object" && v && !Array.isArray(v) ? null : "The trigger payload must be a JSON object.";
    } catch {
      return "The trigger payload isn't valid JSON.";
    }
  }, [payloadText]);

  const save = useMutation({
    mutationFn: () => {
      const body = { ...spec, agent_role: spec.target === "agent_task" ? agentKey : spec.agent_role, payload: JSON.parse(payloadText || "{}") };
      if (!existing) return api.post<Schedule>("/api/schedules", body);
      // What runs is fixed once created, and pausing has its own button; everything else can change.
      const patch: Record<string, unknown> = { ...body };
      for (const fixed of ["target", "workflow_id", "agent_role", "enabled"]) delete patch[fixed];
      return api.patch<Schedule>(`/api/schedules/${existing.id}`, patch);
    },
    onSuccess: (s) => {
      const next = s.next_runs[0] ? `Next run ${formatIn(s.next_runs[0], s.timezone)}.` : stoppedBy(s) ? "It runs once its workflow is on." : "No runs are coming up.";
      toast(existing ? `Saved. ${next}` : `Scheduled “${s.name}”. ${next}`);
      qc.invalidateQueries({ queryKey: ["schedules"] });
      qc.invalidateQueries({ queryKey: ["calendar"] });
      nav(`/schedules/${s.id}`, { replace: true });
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const valid = spec.name.trim() && (spec.target === "workflow" ? !!spec.workflow_id : !!spec.goal?.trim()) && !payloadError;
  const window = useMemo(() => ({ starts_at: spec.starts_at, ends_at: spec.ends_at }), [spec.starts_at, spec.ends_at]);

  return (
    <fieldset disabled={!editable} className="min-w-0 space-y-4">
      <Section title={existing ? "What it does" : "New scheduled task"}>
        <label className="block text-[12.5px] text-ink-2">
          Name
          <input className="field mt-1 w-full" value={spec.name} placeholder="Morning invoice sweep" onChange={(e) => set({ name: e.target.value })} />
        </label>
        <div className="mt-4">
          <p className="mb-1.5 text-[12.5px] text-ink-2">What runs</p>
          {existing ? (
            <p className="text-[13px]">
              {existing.target === "workflow" ? (
                <>
                  The workflow{" "}
                  <Link className="text-accent" to={`/workflows/${existing.workflow_id}`}>
                    {existing.workflow_name}
                  </Link>
                </>
              ) : (
                <>The {existing.agent_role} agent, with a goal</>
              )}
            </p>
          ) : (
            <Segmented
              label="What runs"
              value={spec.target}
              onChange={(t) => set({ target: t })}
              options={[
                { value: "agent_task", label: "An agent, with a goal" },
                { value: "workflow", label: "A workflow" },
              ]}
            />
          )}
        </div>
        {spec.target === "workflow" ? (
          <div className="mt-3 grid gap-3">
            {!existing && (
              <label className="block text-[12.5px] text-ink-2">
                Workflow
                <select className="field mt-1 w-full" value={spec.workflow_id ?? ""} onChange={(e) => set({ workflow_id: e.target.value || null })}>
                  <option value="">Choose a workflow…</option>
                  {workflows.data?.map((w) => (
                    <option key={w.id} value={w.id}>
                      {w.name} ({w.trigger_event}){w.enabled ? "" : " (turned off)"}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <label className="block text-[12.5px] text-ink-2">
              Trigger payload (optional JSON the run starts with)
              <textarea className="field mt-1 w-full font-mono text-[12.5px]" rows={3} value={payloadText} onChange={(e) => setPayloadText(e.target.value)} />
              {payloadError && <span className="text-fail">{payloadError}</span>}
            </label>
          </div>
        ) : (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            <label className="block text-[12.5px] text-ink-2">
              Agent
              <select className="field mt-1 w-full" value={agentKey ?? ""} disabled={!!existing} onChange={(e) => set({ agent_role: e.target.value })}>
                {existing && !keys.includes(existing.agent_role ?? "") && <option value={existing.agent_role ?? ""}>{humanize(existing.agent_role ?? "agent")}</option>}
                {agents.data?.map((a) => (
                  <option key={a.key} value={a.key}>
                    {a.name}
                    {!a.enabled ? " (turned off)" : a.paused_at ? " (paused)" : ""}
                  </option>
                ))}
              </select>
            </label>
            <label className="block text-[12.5px] text-ink-2">
              Model
              <ModelSelect value={spec.model} onChange={(model) => set({ model })} emptyLabel="The agent's own model" />
            </label>
            <label className="block text-[12.5px] text-ink-2 sm:col-span-2">
              Goal
              <textarea className="field mt-1 w-full" rows={2} value={spec.goal ?? ""} placeholder="Check for overdue invoices and text each customer a friendly reminder." onChange={(e) => set({ goal: e.target.value })} />
            </label>
            <label className="block text-[12.5px] text-ink-2 sm:col-span-2">
              If it fails
              <select
                className="field mt-1 w-full"
                value={failureKey(spec.on_failure as Record<string, unknown> | null)}
                onChange={(e) => set({ on_failure: FAILURE[e.target.value as FailureKey].policy as Spec["on_failure"] })}
              >
                {Object.entries(FAILURE).map(([k, v]) => (
                  <option key={k} value={k}>
                    {v.label}
                  </option>
                ))}
              </select>
            </label>
          </div>
        )}
      </Section>

      <Section title="When">
        <CadencePicker value={spec.cadence} onChange={(cadence) => set({ cadence })} timezone={spec.timezone ?? tenantTz} window={window} />
        <label className="mt-3 block text-[12.5px] text-ink-2">
          Time zone
          <select className="field mt-1 w-full" value={spec.timezone ?? tenantTz} onChange={(e) => set({ timezone: e.target.value })}>
            {[...new Set([tenantTz, ...TIMEZONES])].map((z) => (
              <option key={z} value={z}>
                {z}
                {z === tenantTz ? " (workspace)" : ""}
              </option>
            ))}
          </select>
        </label>
        <button type="button" className="mt-3 text-[13px] text-accent" onClick={() => setMore((m) => !m)} aria-expanded={more}>
          {more ? "Fewer options" : "More options"}
        </button>
        {more && (
          <div className="mt-3 grid gap-3 sm:grid-cols-2">
            {!existing && (
              <div className="sm:col-span-2">
                <Switch showLabel label={spec.enabled ? "On: runs on schedule" : "Paused"} checked={!!spec.enabled} onChange={(enabled) => set({ enabled })} />
              </div>
            )}
            <label className="block text-[12.5px] text-ink-2">
              Start (optional)
              <input type="datetime-local" className="field mt-1 w-full" value={toLocalInput(spec.starts_at)} onChange={(e) => set({ starts_at: fromLocalInput(e.target.value) })} />
            </label>
            <label className="block text-[12.5px] text-ink-2">
              End (optional)
              <input type="datetime-local" className="field mt-1 w-full" value={toLocalInput(spec.ends_at)} onChange={(e) => set({ ends_at: fromLocalInput(e.target.value) })} />
            </label>
            <label className="block text-[12.5px] text-ink-2">
              Stop after this many runs (optional)
              <input type="number" min={1} className="field mt-1 w-full" value={spec.max_runs ?? ""} onChange={(e) => set({ max_runs: e.target.value ? Math.max(1, Number(e.target.value)) : null })} />
            </label>
            <label className="block text-[12.5px] text-ink-2">
              Random delay, up to (seconds)
              <input type="number" min={0} max={3600} className="field mt-1 w-full" value={spec.jitter_seconds ?? 0} onChange={(e) => set({ jitter_seconds: Math.min(3600, Math.max(0, Number(e.target.value) || 0)) })} />
            </label>
            <label className="block text-[12.5px] text-ink-2">
              If the last run is still going
              <select className="field mt-1 w-full" value={spec.overlap} onChange={(e) => set({ overlap: e.target.value as Spec["overlap"] })}>
                <option value="skip">Skip this run</option>
                <option value="allow">Start another anyway</option>
              </select>
            </label>
            <label className="block text-[12.5px] text-ink-2">
              After downtime (missed runs)
              <select className="field mt-1 w-full" value={spec.catch_up ? "yes" : "no"} onChange={(e) => set({ catch_up: e.target.value === "yes" })}>
                <option value="yes">Run once to catch up</option>
                <option value="no">Skip what was missed</option>
              </select>
            </label>
            <Switch showLabel label="Ask a person before each run" checked={!!spec.require_approval} onChange={(require_approval) => set({ require_approval })} />
            {spec.require_approval && (
              <label className="block text-[12.5px] text-ink-2">
                Who decides
                <select className="field mt-1 w-full" value={spec.approval_role} onChange={(e) => set({ approval_role: e.target.value as Spec["approval_role"] })}>
                  <option value="operator">A manager (operator) or above</option>
                  <option value="admin">An admin or owner</option>
                  <option value="owner">The owner</option>
                </select>
              </label>
            )}
          </div>
        )}
        <div className="mt-4 flex items-center gap-2">
          <Button variant="primary" onClick={() => save.mutate()} disabled={!valid || save.isPending || !editable}>
            {existing ? "Save changes" : "Schedule it"}
          </Button>
          {!editable && <span className="text-[13px] text-ink-3">Only admins can change scheduled tasks.</span>}
        </div>
      </Section>
    </fieldset>
  );
}

export default function Schedules() {
  const { scheduleId } = useParams();
  const { can, tenant } = useAuth();
  const nav = useNavigate();
  const { pathname } = useLocation();
  const isNew = !scheduleId && pathname.endsWith("/new");
  const q = useQuery({ queryKey: ["schedules", tenant?.tenant_id], queryFn: () => api.get<Schedule[]>("/api/schedules") });
  const agents = useAgents();
  const tz = useQuery({ queryKey: ["schedule-defaults", tenant?.tenant_id], queryFn: () => api.get<S["DefaultsOut"]>("/api/schedules/defaults") });
  const listed = q.data?.find((s) => s.id === scheduleId);
  // The list leaves out schedules put away with their workflow; their address still works.
  const one = useQuery({
    queryKey: ["schedules", tenant?.tenant_id, scheduleId],
    queryFn: () => api.get<Schedule>(`/api/schedules/${scheduleId}`),
    enabled: !!scheduleId && !!q.data && !listed,
    retry: false,
  });
  const current = listed ?? (scheduleId ? one.data : undefined);
  usePageTitle("Schedules");
  const tenantTz = tz.data?.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone ?? "UTC";

  return (
    <>
      <PageHeader
        title="Schedules"
        sub="Work that runs on its own: a workflow or an agent task, on any cadence."
        actions={
          can("admin") && (
            <Button variant="primary" onClick={() => nav("/schedules/new")}>
              <Plus size={15} aria-hidden /> <span>New<span className="max-sm:sr-only"> scheduled task</span></span>
            </Button>
          )
        }
      />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <div className={cx("card overflow-hidden", (isNew || scheduleId) && "hidden lg:block")}>
          {q.isLoading ? (
            <Skeleton className="m-4 h-40" />
          ) : q.error && !q.data ? (
            <div className="p-4">
              <ErrorNote error={q.error} what="The scheduled tasks" onRetry={q.refetch} />
            </div>
          ) : q.data?.length ? (
            <ul aria-label="Scheduled tasks">
              {q.data.map((s) => (
                <li key={s.id}>
                  <Link to={`/schedules/${s.id}`} className={cx("block border-b border-line/70 px-4 py-3 hover:bg-fill", s.id === scheduleId && "bg-fill")} aria-current={s.id === scheduleId ? "page" : undefined}>
                    <div className="flex items-baseline gap-2">
                      <span className={cx("h-2 w-2 shrink-0 rounded-full", s.enabled && !stoppedBy(s) ? "bg-clear" : "bg-idle")} aria-hidden />
                      <span className="min-w-0 flex-1 truncate text-[13.5px] font-semibold">{s.name}</span>
                      <span className="shrink-0 text-[12px] text-ink-3">{s.target === "workflow" ? "Workflow" : humanize(s.agent_role ?? "agent")}</span>
                    </div>
                    <p className="mt-0.5 pl-4 text-[12.5px] text-ink-3">
                      {s.description}
                      {stoppedBy(s) ? " · its workflow is off" : s.enabled ? (s.next_runs[0] ? ` · next ${formatIn(s.next_runs[0], s.timezone)}` : " · no more runs") : " · paused"}
                      {pausedAgent(s, agents.data) && ` · ${pausedAgent(s, agents.data)?.name} is paused`}
                    </p>
                  </Link>
                </li>
              ))}
            </ul>
          ) : (
            <Empty title="Nothing scheduled yet">Schedule a workflow, or give an agent a goal to work on every morning, every hour, or on the last day of the month.</Empty>
          )}
        </div>
        <div className="min-w-0 space-y-4">
          {(isNew || scheduleId) && (
            <div className="on-scene lg:hidden">
              <Link to="/schedules" className="inline-flex items-center gap-1 text-[13px] text-accent">
                <ChevronLeft size={15} aria-hidden /> All schedules
              </Link>
            </div>
          )}
          {isNew ? (
            tz.isLoading ? (
              <Skeleton className="h-64" />
            ) : (
              <Editor key="new" tenantTz={tenantTz} />
            )
          ) : current ? (
            <>
              <DayToDay key={current.id} schedule={current} />
              <Editor key={`${current.id}:${current.cadence ? JSON.stringify(current.cadence) : ""}`} existing={current} tenantTz={tenantTz} />
            </>
          ) : scheduleId && one.error ? (
            one.error instanceof ApiError && one.error.status === 404 ? (
              <Empty title="This scheduled task doesn't exist any more.">Someone may have deleted it. Runs it started are still under Runs.</Empty>
            ) : (
              <ErrorNote error={one.error} what="This scheduled task" onRetry={one.refetch} />
            )
          ) : scheduleId && !q.error ? (
            <Skeleton className="h-64" />
          ) : (
            <p className="hidden px-2 py-8 text-center text-[13px] text-ink-3 lg:block">Pick a task to see and change when it runs.</p>
          )}
        </div>
      </div>
    </>
  );
}
