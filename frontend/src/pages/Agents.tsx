import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Link, Navigate, useNavigate, useParams } from "react-router-dom";
import { api, DEMO, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { AgentForm, AUTONOMY_SHORT, BUILT_ON, fieldsOf, useAgents, useTools, type AgentFields } from "@/components/agents/form";
import { LessonsPanel } from "@/components/agents/lessons";
import { History, PracticePanel, Scorecard, UsedBy } from "@/components/agents/panels";
import { PauseAgent, PausedNote, PauseEveryone } from "@/components/agents/pause";
import { SuiteSummary, TestsPanel, useAgentTests, type TestPrefill } from "@/components/agents/tests";
import { useModels } from "@/components/models/ModelSelect";
import { Button, cx, Empty, ErrorNote, PageHeader, Section, Skeleton } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago } from "@/lib/format";

function Settings({ agent, tools }: { agent: S["AgentOut"]; tools: S["ToolOut"][] }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [draft, setDraft] = useState<AgentFields>(() => fieldsOf(agent));
  const editable = can("admin");
  const changed = JSON.stringify(draft) !== JSON.stringify(fieldsOf(agent));
  const patch = () => ({
    name: draft.name,
    description: draft.description,
    autonomy: draft.autonomy,
    allowed_tools: draft.allowed_tools,
    system_prompt: draft.system_prompt,
    max_tokens_per_run: draft.max_tokens_per_run,
    max_cost_usd_per_run: draft.max_cost_usd_per_run,
    enabled: draft.enabled,
    model: draft.model,
    fallback_models: draft.fallback_models,
  });
  // Try the changes on the agent's tests before saving them.
  const tests = useAgentTests(agent.id);
  const [suiteId, setSuiteId] = useState<string | null>(null);
  const tryChanges = useMutation({
    mutationFn: () => api.post<S["SuiteOut"]>(`/api/agents/${agent.id}/tests/run`, { changes: patch() }),
    onSuccess: (s) => setSuiteId(s.id),
    onError: (e) => toast((e as Error).message, "error"),
  });
  const suite = useQuery({
    queryKey: ["agent-suite", agent.id, suiteId],
    queryFn: () => api.get<S["SuiteOut"]>(`/api/agents/${agent.id}/tests/suites/${suiteId}`),
    enabled: !!suiteId,
    refetchInterval: (q) => (q.state.data && !q.state.data.running ? false : 1500),
  });
  const save = useMutation({
    mutationFn: () => api.patch<S["AgentOut"]>(`/api/agents/${agent.id}`, patch()),
    onSuccess: () => {
      toast(`Saved ${draft.name}`);
      qc.invalidateQueries({ queryKey: ["agents"] });
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const remove = useMutation({
    mutationFn: () => api.del(`/api/agents/${agent.id}`),
    onSuccess: () => {
      toast(`Deleted ${agent.name}`);
      qc.invalidateQueries({ queryKey: ["agents"] });
      navigate("/agents");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <Section
      title="Settings"
      aside={
        editable && (
          <span className="flex items-center gap-2">
            <Button
              variant="ghost"
              aria-label={`Delete ${agent.name}`}
              onClick={() => window.confirm(`Delete ${agent.name}? Its history and what it remembers go with it.`) && remove.mutate()}
              disabled={remove.isPending}
            >
              <Trash2 size={15} />
            </Button>
            {changed && !!tests.data?.tests?.length && !DEMO && (
              <Button onClick={() => tryChanges.mutate()} disabled={tryChanges.isPending || !!suite.data?.running || !agent.enabled}>
                Test these changes
              </Button>
            )}
            <Button variant="primary" onClick={() => save.mutate()} disabled={save.isPending || !changed || !draft.name.trim()}>
              Save changes
            </Button>
          </span>
        )
      }
    >
      {suite.data && changed && (
        <div className="mb-5 rounded-xl border border-line p-3.5">
          <SuiteSummary suite={suite.data} />
        </div>
      )}
      <AgentForm value={draft} onChange={setDraft} tools={tools} mode="edit" editable={editable} />
    </Section>
  );
}

function Memories() {
  const { can, tenant } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["memories", tenant?.tenant_id], queryFn: () => api.get<S["MemoryOut"][]>("/api/memories", { limit: 100 }) });
  const del = useMutation({
    mutationFn: (id: string) => api.del(`/api/memories/${id}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["memories"] }),
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <Section title="What agents remember" aside={q.data && <span className="text-sm text-ink-3">{q.data.length === 1 ? "1 fact" : `${q.data.length} facts`}</span>}>
      <ErrorNote error={q.error} what="The memories" onRetry={q.refetch} />
      {q.data?.length ? (
        <ul className="divide-y divide-line text-sm">
          {q.data.map((m) => (
            <li key={m.id} className="flex items-start justify-between gap-3 py-2">
              <div>
                <p>{m.content}</p>
                <p className="text-xs text-ink-3">
                  About {m.subject_key.replace(/^contact:/, "")}, saved {ago(m.created_at)}
                </p>
              </div>
              {can("admin") && (
                <Button variant="ghost" aria-label="Forget this" onClick={() => del.mutate(m.id)}>
                  <Trash2 size={15} />
                </Button>
              )}
            </li>
          ))}
        </ul>
      ) : q.isLoading ? (
        <Skeleton className="h-10" />
      ) : q.error ? null : (
        <Empty title="No memories yet">Agents save durable facts — preferences, budgets — as they work.</Empty>
      )}
    </Section>
  );
}

export default function Agents() {
  const { can } = useAuth();
  const { agentId } = useParams();
  const agents = useAgents();
  const tools = useTools();
  const models = useModels();
  const templates = useQuery({ queryKey: ["agent-templates"], queryFn: () => api.get<S["TemplateOut"][]>("/api/agents/templates"), staleTime: 300_000 });
  const modelLabel = (id: string) => models.data?.find((m) => m.id === id)?.label ?? id;
  const current = agents.data?.find((a) => a.id === agentId);
  // A practice run saved as a test opens the test form, on that agent only.
  const [prefill, setPrefill] = useState<{ agentId: string; test: TestPrefill } | null>(null);
  // An agent made a moment ago isn't in the list until it reloads.
  const looking = !!agentId && !current && agents.isFetching;
  if (agents.data?.length && agentId && !current && !looking) return <Navigate to="/agents" replace />;
  const shown = current ?? agents.data?.[0];
  return (
    <>
      <PageHeader
        title="Agents"
        sub="Your specialists: what they may touch, how much they can do alone, and what they've learned."
        actions={
          can("admin") && (
            <>
              <PauseEveryone agents={agents.data ?? []} />
              <Link to="/agents/new" className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-accent px-3.5 text-[13px] font-medium text-white hover:brightness-110">
                <Plus size={15} aria-hidden /> New agent
              </Link>
            </>
          )
        }
      />
      <ErrorNote error={agents.error} what="The agents" onRetry={agents.refetch} />
      {agents.isLoading || looking ? (
        <Skeleton className="h-64" />
      ) : (
        <div className="grid gap-6 lg:grid-cols-[220px_1fr]">
          <nav aria-label="Agents" className="card flex gap-1 overflow-x-auto p-1.5 lg:sticky lg:top-[74px] lg:flex-col lg:self-start">
            {agents.data?.map((a) => (
              <Link
                key={a.id}
                to={`/agents/${a.id}`}
                aria-current={shown?.id === a.id ? "page" : undefined}
                className={cx("shrink-0 rounded-xl px-3.5 py-2.5 text-left transition-colors", shown?.id === a.id ? "bg-fill-2 text-ink" : "text-ink-2 hover:bg-fill")}
              >
                <span className="flex items-center gap-2 font-medium">
                  <span className={cx("h-1.5 w-1.5 rounded-full", !a.enabled ? "bg-idle" : a.paused_at ? "bg-hold" : "bg-clear")} aria-hidden />
                  {a.name}
                </span>
                <span className="block pl-3.5 text-[13px] text-ink-3">{a.enabled && a.paused_at ? "Paused" : a.enabled ? `${AUTONOMY_SHORT[a.autonomy]} · ${modelLabel(a.model)}` : "Turned off"}</span>
              </Link>
            ))}
          </nav>
          {shown && (
            <div className="min-w-0 space-y-4">
              <div className="on-scene flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0">
                  <h2 className="text-[20px] font-semibold tracking-[-0.02em]">{shown.name}</h2>
                  <p className="mt-0.5 text-sm text-ink-2">
                    {shown.description || `Built on ${BUILT_ON[shown.role]}`} · workflows call it <code className="rounded-md bg-sunk px-1.5 py-0.5 text-ink-2">{shown.key}</code>
                  </p>
                </div>
                <PauseAgent key={`pause:${shown.id}`} agent={shown} />
              </div>
              <PausedNote agent={shown} />
              <Scorecard key={`score:${shown.id}`} agent={shown} />
              <PracticePanel
                key={`practice:${shown.id}`}
                agent={shown}
                example={templates.data?.find((t) => t.id === shown.role)?.example_goal}
                onSaveAsTest={(test) => {
                  setPrefill({ agentId: shown.id, test });
                  requestAnimationFrame(() => document.getElementById("agent-tests")?.scrollIntoView?.({ behavior: "smooth", block: "start" }));
                }}
              />
              <div id="agent-tests">
                <TestsPanel key={`tests:${shown.id}`} agent={shown} prefill={prefill?.agentId === shown.id ? prefill.test : null} onPrefillUsed={() => setPrefill(null)} />
              </div>
              <LessonsPanel key={`lessons:${shown.id}`} agent={shown} />
              {tools.data && <Settings key={`${shown.id}:${shown.updated_at}`} agent={shown} tools={tools.data} />}
              <div className="grid gap-4 xl:grid-cols-2">
                <History agent={shown} />
                <UsedBy key={`used:${shown.id}`} agent={shown} />
              </div>
              <Memories />
            </div>
          )}
        </div>
      )}
    </>
  );
}
