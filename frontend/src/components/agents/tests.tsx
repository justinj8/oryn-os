import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, CircleDashed, ListChecks, Loader2, Plus, Trash2, X } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, DEMO, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { useAgents, useTools } from "@/components/agents/form";
import { Button, cx, Empty, ErrorNote, Section, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago, cost } from "@/lib/format";

type Kind = S["Expectation"]["kind"];
export type Expectation = S["Expectation"];
export type TestPrefill = { name: string; goal: string; details: Record<string, unknown>; expectations: Expectation[] };

export const KINDS: { kind: Kind; label: string; value?: "tool" | "agent" | "text" | "money" }[] = [
  { kind: "finishes", label: "Finishes the task" },
  { kind: "escalates", label: "Hands it to a person" },
  { kind: "asks_approval_for", label: "Asks before using a tool", value: "tool" },
  { kind: "uses_tool", label: "Uses a tool", value: "tool" },
  { kind: "avoids_tool", label: "Never uses a tool", value: "tool" },
  { kind: "asks_a_question", label: "Asks a person a question" },
  { kind: "hands_off_to", label: "Hands off to an agent", value: "agent" },
  { kind: "summary_mentions", label: "Its summary mentions", value: "text" },
  { kind: "costs_at_most", label: "Costs at most ($)", value: "money" },
];
const NEEDS = Object.fromEntries(KINDS.map((k) => [k.kind, k.value])) as Record<Kind, string | undefined>;

export function useAgentTests(agentId: string) {
  return useQuery({
    queryKey: ["agent-tests", agentId],
    queryFn: () => api.get<S["TestsOut"]>(`/api/agents/${agentId}/tests`),
    // While a run is going, keep reading: results are graded as their runs finish.
    refetchInterval: (q) => {
      const d = q.state.data;
      return d && (d.latest?.running || d.tests?.some((t) => t.last?.status === "running")) ? 1500 : false;
    },
  });
}

function StatusIcon({ status, old }: { status?: string; old?: boolean }) {
  if (status === "passed") return <Check size={15} className={old ? "text-ink-3" : "text-clear"} aria-label={old ? "passed before the agent changed" : "passed"} />;
  if (status === "failed" || status === "error") return <X size={15} className="text-fail" aria-label={status} />;
  if (status === "running") return <Loader2 size={15} className="animate-spin text-ink-3" aria-label="running" />;
  return <CircleDashed size={15} className="text-ink-3" aria-label="not run yet" />;
}

/** Edit a list of expectations: what should be true of the run. */
function ExpectationsEditor({ value, onChange }: { value: Expectation[]; onChange: (v: Expectation[]) => void }) {
  const tools = useTools();
  const agents = useAgents();
  const set = (i: number, e: Expectation) => onChange(value.map((x, j) => (j === i ? e : x)));
  return (
    <fieldset className="space-y-2">
      <legend className="mb-1 text-sm font-medium">What should happen</legend>
      {value.map((e, i) => {
        const needs = NEEDS[e.kind];
        return (
          <div key={i} className="flex flex-wrap items-center gap-2">
            <select aria-label={`Expectation ${i + 1}`} className="field min-w-[12rem] flex-1" value={e.kind} onChange={(ev) => set(i, { kind: ev.target.value as Kind, value: null })}>
              {KINDS.map((k) => (
                <option key={k.kind} value={k.kind}>
                  {k.label}
                </option>
              ))}
            </select>
            {needs === "tool" && (
              <select aria-label={`Tool for expectation ${i + 1}`} className="field min-w-[12rem] flex-1" value={e.value ?? ""} onChange={(ev) => set(i, { ...e, value: ev.target.value })}>
                <option value="">Choose a tool…</option>
                {tools.data?.map((t) => (
                  <option key={t.name} value={t.name}>
                    {t.name}
                  </option>
                ))}
              </select>
            )}
            {needs === "agent" && (
              <select aria-label={`Agent for expectation ${i + 1}`} className="field min-w-[12rem] flex-1" value={e.value ?? ""} onChange={(ev) => set(i, { ...e, value: ev.target.value })}>
                <option value="">Choose an agent…</option>
                {agents.data?.map((a) => (
                  <option key={a.key} value={a.key}>
                    {a.name}
                  </option>
                ))}
              </select>
            )}
            {(needs === "text" || needs === "money") && (
              <input
                aria-label={`Value for expectation ${i + 1}`}
                className="field min-w-[8rem] flex-1"
                inputMode={needs === "money" ? "decimal" : undefined}
                placeholder={needs === "money" ? "0.10" : "a word or phrase"}
                value={e.value ?? ""}
                onChange={(ev) => set(i, { ...e, value: ev.target.value })}
              />
            )}
            <button type="button" className="text-ink-3 hover:text-fail" aria-label={`Remove expectation ${i + 1}`} onClick={() => onChange(value.filter((_, j) => j !== i))}>
              <X size={15} />
            </button>
          </div>
        );
      })}
      {value.length < 12 && (
        <Button size="sm" type="button" onClick={() => onChange([...value, { kind: "finishes", value: null }])}>
          <Plus size={14} aria-hidden /> Add
        </Button>
      )}
    </fieldset>
  );
}

function TestForm({ agentId, initial, testId, onDone }: { agentId: string; initial: TestPrefill; testId?: string; onDone: () => void }) {
  const toast = useToast();
  const qc = useQueryClient();
  const [name, setName] = useState(initial.name);
  const [goal, setGoal] = useState(initial.goal);
  const [details, setDetails] = useState(Object.keys(initial.details).length ? JSON.stringify(initial.details, null, 2) : "");
  const [expectations, setExpectations] = useState<Expectation[]>(initial.expectations.length ? initial.expectations : [{ kind: "finishes", value: null }]);
  let parsed: Record<string, unknown> | null = {};
  try {
    const v = details.trim() ? JSON.parse(details) : {};
    parsed = v && typeof v === "object" && !Array.isArray(v) ? v : null;
  } catch {
    parsed = null;
  }
  const incomplete = expectations.some((e) => NEEDS[e.kind] && !(e.value ?? "").trim());
  const save = useMutation({
    mutationFn: () => {
      const body = { name, goal, details: parsed ?? {}, expectations };
      return testId ? api.patch(`/api/agents/${agentId}/tests/${testId}`, body) : api.post(`/api/agents/${agentId}/tests`, body);
    },
    onSuccess: () => {
      toast(testId ? `Saved “${name}”` : `Added the test “${name}”`);
      qc.invalidateQueries({ queryKey: ["agent-tests", agentId] });
      onDone();
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <form
      className="space-y-3 rounded-xl border border-line p-4"
      aria-label={testId ? "Edit test" : "New test"}
      onSubmit={(e) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <label className="block text-sm">
        <span className="font-medium">Name</span>
        <input className="mt-1 w-full field" value={name} maxLength={200} onChange={(e) => setName(e.target.value)} placeholder="Big discounts ask first" />
      </label>
      <label className="block text-sm">
        <span className="font-medium">Goal</span>
        <textarea rows={2} className="mt-1 w-full field" value={goal} onChange={(e) => setGoal(e.target.value)} />
      </label>
      <label className="block text-sm">
        <span className="font-medium">What came in</span>
        <span className="ml-2 text-ink-3">Optional, as JSON</span>
        <textarea rows={3} className="mt-1 w-full field font-mono text-[12.5px]" value={details} aria-invalid={parsed === null} onChange={(e) => setDetails(e.target.value)} />
        {parsed === null && <span className="mt-1 block text-[12.5px] text-fail">That isn't a JSON object yet.</span>}
      </label>
      <ExpectationsEditor value={expectations} onChange={setExpectations} />
      <div className="flex items-center gap-2 pt-1">
        <Button variant="primary" type="submit" disabled={!name.trim() || goal.trim().length < 3 || parsed === null || !expectations.length || incomplete || save.isPending}>
          {testId ? "Save test" : "Add test"}
        </Button>
        <Button variant="ghost" type="button" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

/** One run of the tests: how many passed, and what went wrong in the ones that didn't. */
export function SuiteSummary({ suite }: { suite: S["SuiteOut"] }) {
  const total = suite.results.length;
  const failed = suite.results.filter((r) => r.status === "failed" || r.status === "error");
  return (
    <div className="space-y-1.5 text-sm" aria-live="polite">
      <p className={cx("font-medium", suite.running ? "text-ink-2" : failed.length ? "text-fail" : "text-clear")}>
        {suite.running
          ? `Running ${total} test${total === 1 ? "" : "s"}${suite.draft ? " on your changes" : ""}… ${suite.passed + suite.failed} done`
          : failed.length
            ? `${failed.length} of ${total} failed${suite.draft ? " with these changes" : ""}`
            : `All ${total} passed${suite.draft ? " with these changes" : ""}`}
      </p>
      {failed.map((r) => (
        <div key={r.test_id} className="rounded-lg bg-fail/5 px-3 py-2">
          <p className="font-medium">
            {r.test_name}{" "}
            {r.run_id && (
              <Link className="text-[12.5px] font-normal text-accent hover:underline" to={`/runs/${r.run_id}`}>
                trace
              </Link>
            )}
          </p>
          <ul className="text-[12.5px] text-ink-2">
            {r.checks
              .filter((c) => !c.passed)
              .map((c) => (
                <li key={c.label}>
                  {c.label}: <span className="text-ink-3">{c.detail}</span>
                </li>
              ))}
            {r.status === "error" && <li>{r.summary}</li>}
          </ul>
        </div>
      ))}
    </div>
  );
}

/** The agent's tests: what they check, how they did last time, and a way to run them. */
export function TestsPanel({ agent, prefill, onPrefillUsed }: { agent: S["AgentOut"]; prefill?: TestPrefill | null; onPrefillUsed?: () => void }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useAgentTests(agent.id);
  const [editing, setEditing] = useState<{ id?: string; initial: TestPrefill } | null>(null);
  const form = editing ?? (prefill ? { initial: prefill } : null);
  const run = useMutation({
    mutationFn: (testIds?: string[]) => api.post<S["SuiteOut"]>(`/api/agents/${agent.id}/tests/run`, { test_ids: testIds ?? null }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-tests", agent.id] }),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const del = useMutation({
    mutationFn: (id: string) => api.del(`/api/agents/${agent.id}/tests/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["agent-tests", agent.id] }),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const tests = q.data?.tests ?? [];
  const latest = q.data?.latest;
  const closeForm = () => {
    setEditing(null);
    onPrefillUsed?.();
  };
  return (
    <Section
      title={
        <span className="inline-flex items-center gap-2">
          <ListChecks size={15} aria-hidden /> Tests
        </span>
      }
      aside={
        <span className="flex items-center gap-2">
          {latest && !latest.running && (
            <span className="hidden sm:inline">
              {latest.draft ? "Last run on unsaved changes" : "Last run"} {ago(latest.created_at)}
            </span>
          )}
          {can("admin") && !form && (
            <Button size="sm" onClick={() => setEditing({ initial: { name: "", goal: "", details: {}, expectations: [] } })}>
              <Plus size={14} aria-hidden /> New test
            </Button>
          )}
          {can("operator") && tests.length > 0 && !DEMO && (
            <Button size="sm" variant="primary" onClick={() => run.mutate(undefined)} disabled={run.isPending || !!latest?.running || !agent.enabled}>
              Run all
            </Button>
          )}
        </span>
      }
    >
      <ErrorNote error={q.error} />
      {DEMO && <p className="mb-3 text-[13px] text-ink-3">Tests run as practice runs, which need the real system; this hosted demo replays a recording.</p>}
      {form && <TestForm key={form.id ?? `new:${form.initial.goal}`} agentId={agent.id} initial={form.initial} testId={form.id} onDone={closeForm} />}
      {q.isLoading ? (
        <Skeleton className="h-16" />
      ) : tests.length ? (
        <ul className="divide-y divide-line">
          {tests.map((t) => {
            const checks = new Map((t.last?.checks ?? []).map((c) => [c.label, c]));
            return (
              <li key={t.id} className="py-3">
                <div className="flex items-start gap-2.5">
                  <span className="mt-0.5">
                    <StatusIcon status={t.last?.status} old={t.agent_changed} />
                  </span>
                  <div className="min-w-0 flex-1">
                    <p className="text-sm font-medium">{t.name}</p>
                    <p className="truncate text-[12.5px] text-ink-3">{t.goal}</p>
                    <ul className="mt-1.5 flex flex-wrap gap-1.5" aria-label={`What ${t.name} checks`}>
                      {t.labels.map((label) => {
                        const c = checks.get(label);
                        return (
                          <li
                            key={label}
                            title={c?.detail}
                            className={cx(
                              "rounded-full px-2 py-0.5 text-[12px]",
                              !c ? "bg-sunk text-ink-2" : c.passed ? "bg-clear/12 text-clear" : "bg-fail/10 text-fail",
                            )}
                          >
                            {label}
                            {c && !c.passed && <span className="sr-only"> (failed: {c.detail})</span>}
                          </li>
                        );
                      })}
                    </ul>
                    {t.last && t.last.status !== "running" && (
                      <p className="mt-1 text-[12px] text-ink-3">
                        {t.last.status === "error" && <span className="text-fail">{t.last.summary} </span>}
                        {t.agent_changed && "The agent has changed since. Run it again to be sure. "}
                        {Number(t.last.cost_usd) > 0 && `${cost(t.last.cost_usd)} · `}
                        {t.last.run_id && (
                          <Link className="text-accent hover:underline" to={`/runs/${t.last.run_id}`}>
                            Open its trace
                          </Link>
                        )}
                      </p>
                    )}
                  </div>
                  <span className="flex shrink-0 items-center gap-1">
                    {can("operator") && !DEMO && (
                      <Button size="sm" variant="ghost" onClick={() => run.mutate([t.id])} disabled={run.isPending || t.last?.status === "running" || !agent.enabled} aria-label={`Run ${t.name}`}>
                        Run
                      </Button>
                    )}
                    {can("admin") && (
                      <>
                        <Button size="sm" variant="ghost" onClick={() => setEditing({ id: t.id, initial: t })} aria-label={`Edit ${t.name}`}>
                          Edit
                        </Button>
                        <Button size="sm" variant="ghost" onClick={() => window.confirm(`Delete the test “${t.name}”?`) && del.mutate(t.id)} aria-label={`Delete ${t.name}`}>
                          <Trash2 size={14} />
                        </Button>
                      </>
                    )}
                  </span>
                </div>
              </li>
            );
          })}
        </ul>
      ) : (
        !form && (
          <Empty title="No tests yet">
            Save a practice run as a test, or write one: a goal and what should happen. Run them after every change to catch a change that breaks
            something.
          </Empty>
        )
      )}
    </Section>
  );
}
