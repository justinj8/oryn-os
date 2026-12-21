import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronLeft } from "lucide-react";
import { useDeferredValue, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, cx, ErrorNote, Json, PageHeader, Section, Tag } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { Findings, HealthCheck, PathPreview, VersionHistory } from "@/components/workflow/BuilderTools";
import { StepEditor } from "@/components/workflow/StepEditor";
import { WorkflowGraph, type Definition } from "@/components/workflow/WorkflowGraph";

type Tab = "graph" | "json" | "preview" | "history";
const TAB_LABEL: Record<Tab, string> = { graph: "Graph", json: "JSON", preview: "Preview", history: "History" };

export default function WorkflowBuilder() {
  const { workflowId } = useParams();
  const { can } = useAuth();
  const toast = useToast();
  const nav = useNavigate();
  const qc = useQueryClient();
  const [text, setText] = useState("");
  const [tab, setTab] = useState<Tab>("graph");
  // Changes made step by step on the diagram, on top of the draft or the saved version.
  const [edited, setEdited] = useState<Definition | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const existing = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: () => api.get<S["WorkflowDetail"]>(`/api/workflows/${workflowId}`),
    enabled: !!workflowId,
  });
  const examples = useQuery({ queryKey: ["workflow-examples"], queryFn: () => api.get<string[]>("/api/workflows/examples") });
  const draft = useMutation({
    mutationFn: (t: string) => api.post<S["DraftOut"]>("/api/workflows/draft", { text: t, workflow_id: workflowId ?? null }),
    onSuccess: () => {
      setEdited(null);
      setSelected(null);
    },
  });
  const save = useMutation({
    mutationFn: (d: Definition) =>
      workflowId
        ? api.post<S["WorkflowDetail"]>(`/api/workflows/${workflowId}/versions`, { definition: d, source_text: text })
        : api.post<S["WorkflowDetail"]>("/api/workflows", { definition: d, source_text: text }),
    onSuccess: (w) => {
      toast(workflowId ? `Saved version ${w.current_version}` : `Created “${w.name}”`);
      setEdited(null);
      setSelected(null);
      qc.invalidateQueries({ queryKey: ["workflows"] });
      qc.invalidateQueries({ queryKey: ["workflow", w.id] });
      draft.reset();
      nav(`/workflows/${w.id}`);
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  const result = draft.data;
  const base = (result?.definition ?? existing.data?.definition) as Definition | undefined;
  const shown = edited ?? base;
  // Every change is checked by the same rules as saving, a moment after typing stops.
  const pending = useDeferredValue(edited);
  const check = useQuery({
    queryKey: ["workflow-check-edit", workflowId, JSON.stringify(pending)],
    queryFn: () => api.post<S["CheckResult"]>("/api/workflows/check", { definition: pending, workflow_id: workflowId ?? null }),
    enabled: !!pending,
  });
  const checked = edited && check.data && pending === edited ? check.data : null;
  const canSave = can("admin") && (edited ? !!checked && checked.errors.length === 0 : !!result?.definition && result.errors.length === 0);

  return (
    <>
      <PageHeader
        leading={
          <Link to="/workflows" aria-label="All workflows" title="All workflows" className="-ml-1.5 flex h-7 w-7 items-center justify-center rounded-md text-ink-2 hover:bg-fill hover:text-ink">
            <ChevronLeft size={17} aria-hidden />
          </Link>
        }
        title={existing.data?.name ?? "New workflow"}
        sub={existing.data ? `Version ${existing.data.current_version}, starts when ${existing.data.trigger_event} arrives.` : "Describe what should happen in a sentence or two."}
      />
      <div className="grid gap-4 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <Section title={workflowId ? "Describe a new version" : "Describe it"}>
          <label htmlFor="nl" className="sr-only">
            Workflow description
          </label>
          <textarea
            id="nl"
            rows={7}
            value={text}
            placeholder={existing.data?.source_text ?? "When a new lead arrives, have the sales agent qualify the lead…"}
            onChange={(e) => setText(e.target.value)}
            className="w-full field"
          />
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="primary" onClick={() => draft.mutate(text)} disabled={!text.trim() || draft.isPending || !can("admin")}>
              {draft.isPending ? "Building…" : "Build workflow"}
            </Button>
            {canSave && !edited && (
              <Button onClick={() => shown && save.mutate(shown)} disabled={save.isPending}>
                {workflowId ? "Save as new version" : "Save workflow"}
              </Button>
            )}
          </div>
          {!can("admin") && <p className="mt-2 text-sm text-ink-3">Only admins can change workflows.</p>}
          <ErrorNote error={draft.error} />
          {result && result.errors.length === 0 && <Findings findings={result.findings} />}
          {!result && !edited && existing.data?.definition && (
            <HealthCheck workflowId={existing.data.id} definition={existing.data.definition as unknown as Definition} />
          )}
          {result && (
            <div className="mt-4 space-y-2 text-sm">
              {result.errors.map((e) => (
                <p key={e} className="text-fail">
                  {e}
                </p>
              ))}
              {result.warnings.map((w) => (
                <p key={w} className="text-hold">
                  {w}
                </p>
              ))}
              {result.clauses.length > 0 && (
                <ul className="space-y-1">
                  {result.clauses.map((c, i) => (
                    <li key={i} className="flex items-start gap-2">
                      <Tag tone={c.rule ? "clear" : "fail"}>{c.rule ?? "not understood"}</Tag>
                      <span className="text-ink-2">{c.text}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          <div className="mt-5 border-t border-line pt-3">
            <p className="mb-2 text-sm text-ink-3">Try one of these</p>
            <div className="flex flex-col gap-1.5">
              {examples.data?.map((ex) => (
                <button key={ex} onClick={() => setText(ex)} className="rounded-md border border-line px-3 py-2 text-left text-sm text-ink-2 hover:border-ink-3">
                  {ex}
                </button>
              ))}
            </div>
          </div>
        </Section>
        <Section
          title={result ? "Draft" : "Current version"}
          aside={
            <div className="inline-flex rounded-md border border-line p-0.5 text-sm" role="tablist" aria-label="View">
              {(["graph", "json", "preview", ...(existing.data ? (["history"] as const) : [])] as Tab[]).map((t) => (
                <button
                  key={t}
                  role="tab"
                  aria-selected={tab === t}
                  onClick={() => setTab(t)}
                  className={cx("rounded px-2 py-0.5", tab === t ? "bg-ink text-paper" : "text-ink-2")}
                >
                  {TAB_LABEL[t]}
                </button>
              ))}
            </div>
          }
        >
          {tab === "history" && existing.data ? (
            <VersionHistory workflow={existing.data} />
          ) : shown ? (
            tab === "graph" ? (
              <>
                {edited && (
                  <div className="mb-3 flex flex-wrap items-center gap-2 rounded-xl bg-hold/10 px-3.5 py-2.5 text-sm" role="status">
                    <span className="flex-1">
                      {checked ? (checked.errors.length ? `${checked.errors.length} problem${checked.errors.length > 1 ? "s" : ""} to fix before saving` : "Your changes aren't saved yet") : "Checking your changes…"}
                    </span>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => {
                        setEdited(null);
                        setSelected(null);
                      }}
                    >
                      Discard changes
                    </Button>
                    <Button size="sm" variant="primary" onClick={() => save.mutate(edited)} disabled={!canSave || save.isPending}>
                      {workflowId ? "Save as new version" : "Save workflow"}
                    </Button>
                  </div>
                )}
                {checked && checked.errors.length > 0 && (
                  <ul className="mb-3 space-y-1 text-sm text-fail">
                    {checked.errors.map((e) => (
                      <li key={e}>{e}</li>
                    ))}
                  </ul>
                )}
                {checked && checked.errors.length === 0 && checked.findings.length > 0 && <Findings findings={checked.findings} />}
                <WorkflowGraph definition={shown} onSelect={can("admin") ? setSelected : undefined} selected={selected} />
                {can("admin") && !selected && <p className="mt-3 text-[13px] text-ink-3">Click a step to change it, add one after it, or remove it.</p>}
                {selected && (
                  <StepEditor key={selected} definition={shown} stepId={selected} onChange={setEdited} onSelect={setSelected} onClose={() => setSelected(null)} />
                )}
              </>
            ) : tab === "json" ? (
              <Json value={shown} />
            ) : (
              <PathPreview definition={shown} />
            )
          ) : (
            <p className="text-sm text-ink-3">Build a workflow to see it here.</p>
          )}
          {existing.data && existing.data.versions.length > 1 && tab !== "history" && (
            <p className="mt-3 text-sm text-ink-3">
              Earlier versions: {existing.data.versions.slice(1).map((v) => `v${v.version}`).join(", ")}. Runs already in progress keep the version they started with.
            </p>
          )}
        </Section>
      </div>
    </>
  );
}
