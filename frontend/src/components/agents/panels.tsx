import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRightLeft, CircleHelp, Eye, FlaskConical, ListChecks, ShieldQuestion, Sparkles, Wrench } from "lucide-react";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, DEMO, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, Empty, ErrorNote, Figure, Section, Skeleton, StatusPill, Tag } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago, cost, humanize, pct } from "@/lib/format";
import type { TestPrefill } from "./tests";

/** How it's been doing: the last 30 days of real runs (practice never counts). */
export function Scorecard({ agent }: { agent: S["AgentOut"] }) {
  const q = useQuery({ queryKey: ["agent-stats", agent.id], queryFn: () => api.get<S["AgentStats"]>(`/api/agents/${agent.id}/stats`) });
  if (q.isLoading) return <Skeleton className="h-20" />;
  const s = q.data;
  if (!s) return <ErrorNote error={q.error} what="The scorecard" onRetry={q.refetch} />;
  return (
    <section className="card px-5 py-4" aria-label="Last 30 days">
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-5">
        <Figure label="Runs, last 30 days" value={s.runs} note={s.last_run_at ? `last ${ago(s.last_run_at)}` : undefined} />
        <Figure label="Finished" value={s.runs ? pct(s.finished / s.runs) : "—"} note={s.failed ? `${s.failed} didn't` : undefined} />
        <Figure label="Asked a person" value={s.asked_a_person} note={s.declined ? `${s.declined} declined` : undefined} />
        <Figure label="Cost per run" value={s.avg_cost_usd ? cost(s.avg_cost_usd) : "—"} note={Number(s.cost_usd) ? `${cost(s.cost_usd)} total` : undefined} />
        <Figure label="Remembers" value={s.memories} note={s.practice_runs ? `${s.practice_runs} practice runs` : undefined} />
      </dl>
    </section>
  );
}

const DONE = new Set(["completed", "failed", "cancelled", "escalated"]);

function stepIcon(sp: S["SpanOut"]) {
  if (sp.kind === "handoff") return ArrowRightLeft;
  if (sp.kind === "decision") return sp.name.includes("would ask a person") ? CircleHelp : ShieldQuestion;
  if (sp.output && (sp.output as { practice?: boolean }).practice) return Eye;
  return Wrench;
}

function stepText(sp: S["SpanOut"]): { title: string; tag?: string } {
  const out = (sp.output ?? {}) as Record<string, unknown>;
  if (sp.kind === "decision") return { title: sp.name.replace(/^practice: /, "").replace(/^would/, "Would") };
  if (sp.kind === "handoff") return { title: `Handed off: ${sp.name}` };
  if (out.practice) return { title: sp.name, tag: "would do" };
  return { title: sp.name, tag: sp.status === "error" ? "failed" : "read" };
}

/** Try the agent on a goal: it reads real data, but nothing it would change is changed. */
export function PracticePanel({ agent, example, onSaveAsTest }: { agent: S["AgentOut"]; example?: string; onSaveAsTest?: (p: TestPrefill) => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [goal, setGoal] = useState(example ?? "");
  const [details, setDetails] = useState("");
  const [runId, setRunId] = useState<string | null>(null);
  let parsed: Record<string, unknown> | null = {};
  try {
    parsed = details.trim() ? (JSON.parse(details) as Record<string, unknown>) : {};
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) parsed = null;
  } catch {
    parsed = null;
  }
  const start = useMutation({
    mutationFn: () => api.post<S["PracticeOut"]>(`/api/agents/${agent.id}/practice`, { goal, details: parsed ?? {} }),
    onSuccess: (r) => setRunId(r.run_id),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.get<S["RunDetail"]>(`/api/runs/${runId}`),
    enabled: !!runId,
    refetchInterval: (q) => (q.state.data && DONE.has(q.state.data.status) ? false : 1000),
  });
  const finished = !!run.data && DONE.has(run.data.status);
  const spans = useQuery({
    queryKey: ["run-spans", runId, finished],
    queryFn: () => api.get<S["SpanOut"][]>(`/api/runs/${runId}/spans`),
    enabled: !!runId,
    refetchInterval: finished ? false : 1500,
    placeholderData: (previous) => previous, // keep the steps on screen while the final list loads
  });
  useEffect(() => {
    if (finished) qc.invalidateQueries({ queryKey: ["agent-stats", agent.id] });
  }, [finished, qc, agent.id]);
  const steps = (spans.data ?? []).filter((sp) => ["tool_call", "decision", "handoff"].includes(sp.kind));
  const asTest = useMutation({
    mutationFn: () => api.post<S["SuggestOut"]>(`/api/agents/${agent.id}/tests/suggest`, { run_id: runId }),
    onSuccess: (r) => onSaveAsTest?.({ name: goal.trim().slice(0, 80), goal, details: parsed ?? {}, expectations: r.expectations }),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const canRun = can("operator") && agent.enabled && goal.trim().length >= 3 && parsed !== null && !start.isPending;
  return (
    <Section
      title={
        <span className="inline-flex items-center gap-2 whitespace-nowrap">
          <FlaskConical size={15} aria-hidden /> Try it
        </span>
      }
      aside="Reads real data · sends, books and changes nothing"
    >
      {DEMO ? (
        <p className="text-sm text-ink-3">Practice runs need the real system; this hosted demo replays a recording.</p>
      ) : (
        <div className="space-y-3">
          <label className="block text-sm">
            <span className="font-medium">Goal</span>
            <textarea rows={2} className="mt-1 w-full field" value={goal} onChange={(e) => setGoal(e.target.value)} placeholder="What should it do?" />
          </label>
          <label className="block text-sm">
            <span className="font-medium">What came in</span>
            <span className="ml-2 text-ink-3">Optional, as JSON: the lead, ticket or invoice it's working from</span>
            <textarea
              rows={3}
              className="mt-1 w-full field font-mono text-[12.5px]"
              value={details}
              aria-invalid={parsed === null}
              onChange={(e) => setDetails(e.target.value)}
              placeholder='{"name": "Dana Reyes", "email": "dana@example.com", "need": "heat pump install"}'
            />
            {parsed === null && <span className="mt-1 block text-[12.5px] text-fail">That isn't a JSON object yet.</span>}
          </label>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="primary" onClick={() => start.mutate()} disabled={!canRun}>
              {start.isPending ? "Starting…" : runId ? "Try again" : "Run a practice"}
            </Button>
            {!agent.enabled && <span className="text-[13px] text-ink-3">Turn it on to try it.</span>}
            {!can("operator") && <span className="text-[13px] text-ink-3">Operators and above can run practices.</span>}
          </div>
          {runId && (
            <div className="rounded-xl border border-line p-4" aria-live="polite">
              <div className="flex flex-wrap items-center justify-between gap-2">
                {run.data ? <StatusPill status={run.data.status} /> : <Skeleton className="h-5 w-24" />}
                <span className="text-[13px] text-ink-3">
                  {run.data && Number(run.data.total_cost_usd) > 0 && `${cost(run.data.total_cost_usd)} · `}
                  <Link className="text-accent hover:underline" to={`/runs/${runId}`}>
                    Open the full trace
                  </Link>
                </span>
              </div>
              {steps.length > 0 && (
                <ol className="mt-3 space-y-1.5 text-sm">
                  {steps.map((sp) => {
                    const Icon = stepIcon(sp);
                    const t = stepText(sp);
                    return (
                      <li key={sp.id} className="flex items-start gap-2.5">
                        <Icon size={15} className="mt-0.5 shrink-0 text-ink-3" aria-hidden />
                        <span className="min-w-0 flex-1 break-words">{t.title}</span>
                        {t.tag && <Tag tone={t.tag === "would do" ? "accent" : t.tag === "failed" ? "fail" : "neutral"}>{t.tag}</Tag>}
                      </li>
                    );
                  })}
                </ol>
              )}
              {finished && onSaveAsTest && can("admin") && (
                <div className="mt-3 flex items-center gap-2">
                  <Button size="sm" onClick={() => asTest.mutate()} disabled={asTest.isPending}>
                    <ListChecks size={14} aria-hidden /> Save as a test
                  </Button>
                  <span className="text-[12.5px] text-ink-3">Keeps this goal and what happened, to check after every change.</span>
                </div>
              )}
              {finished && run.data?.outcome_summary && (
                <p className="mt-3 flex items-start gap-2 text-sm text-ink-2">
                  <Sparkles size={15} className="mt-0.5 shrink-0 text-ink-3" aria-hidden />
                  <span>
                    <span className="font-medium text-ink">How it would have ended: </span>
                    {run.data.outcome_summary}
                    <span className="block text-[12.5px] text-ink-3">Practice only: nothing above was sent, booked or changed.</span>
                  </span>
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </Section>
  );
}

/** Every saved state of its settings: what changed, who changed it, and a way back. */
export function History({ agent }: { agent: S["AgentOut"] }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["agent-versions", agent.id, agent.updated_at], queryFn: () => api.get<S["AgentVersionOut"][]>(`/api/agents/${agent.id}/versions`) });
  const restore = useMutation({
    mutationFn: (v: number) => api.post<S["AgentOut"]>(`/api/agents/${agent.id}/versions/${v}/restore`),
    onSuccess: (_, v) => {
      toast(`Restored version ${v}`);
      qc.invalidateQueries({ queryKey: ["agents"] });
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <Section title="History" aside={q.data ? `${q.data.length} version${q.data.length === 1 ? "" : "s"}` : undefined}>
      <ErrorNote error={q.error} what="The history" onRetry={q.refetch} />
      {q.isLoading ? (
        <Skeleton className="h-16" />
      ) : q.data?.length ? (
        <ol className="divide-y divide-line">
          {q.data.map((v, i) => (
            <li key={v.version} className="flex items-start justify-between gap-3 py-2.5 text-sm">
              <div className="min-w-0">
                <p className="font-medium">
                  Version {v.version}
                  {i === 0 && (
                    <span className="ml-2">
                      <Tag tone="clear">current</Tag>
                    </span>
                  )}
                </p>
                <ul className="mt-0.5 text-ink-2">
                  {v.changes.map((c) => (
                    <li key={c}>{c}</li>
                  ))}
                </ul>
                <p className="mt-0.5 text-[12.5px] text-ink-3">
                  {ago(v.created_at)}
                  {v.created_by && ` · ${v.created_by}`}
                  {v.note && v.note !== "Created" && ` · ${v.note}`}
                </p>
              </div>
              {i > 0 && can("admin") && (
                <Button size="sm" onClick={() => restore.mutate(v.version)} disabled={restore.isPending} aria-label={`Restore version ${v.version}`}>
                  Restore
                </Button>
              )}
            </li>
          ))}
        </ol>
      ) : q.error ? null : (
        <Empty title="No history yet">Each save is kept here, so a change can be undone.</Empty>
      )}
    </Section>
  );
}

/** The workflows and scheduled tasks that call this agent. */
export function UsedBy({ agent }: { agent: S["AgentOut"] }) {
  const q = useQuery({ queryKey: ["agent-usage", agent.id], queryFn: () => api.get<S["AgentUsage"][]>(`/api/agents/${agent.id}/usage`) });
  return (
    <Section title="Used by">
      <ErrorNote error={q.error} what="What uses it" onRetry={q.refetch} />
      {q.isLoading ? (
        <Skeleton className="h-10" />
      ) : q.data?.length ? (
        <ul className="divide-y divide-line text-sm">
          {q.data.map((u) => (
            <li key={`${u.kind}:${u.id}`} className="flex items-center justify-between gap-3 py-2">
              <Link className="min-w-0 truncate font-medium hover:text-accent" to={u.kind === "workflow" ? `/workflows/${u.id}` : `/schedules/${u.id}`}>
                {u.name}
              </Link>
              <span className="shrink-0 text-[12.5px] text-ink-3">
                {humanize(u.kind)} · {u.detail}
              </span>
            </li>
          ))}
        </ul>
      ) : q.error ? null : (
        <p className="text-sm text-ink-3">
          No workflow or scheduled task calls it yet. In a workflow, write "have the {agent.name.toLowerCase()} agent …" or use the key{" "}
          <code className="rounded-md bg-sunk px-1.5 py-0.5 text-ink-2">{agent.key}</code>.
        </p>
      )}
    </Section>
  );
}
