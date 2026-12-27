import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, ChevronLeft, FlaskConical } from "lucide-react";
import { useDeferredValue, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { PausedHere } from "@/components/agents/pause";
import { Button, cx, ErrorNote, Json, PageHeader, Section, Tag } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { Findings, HealthCheck, PathPreview, VersionHistory } from "@/components/workflow/BuilderTools";
import { hasWork, useDraft, type Draft } from "@/components/workflow/draft";
import { agentsIn } from "@/components/workflow/edit";
import { Field } from "@/components/workflow/Field";
import { LeftOut, ReadBack } from "@/components/workflow/ReadBack";
import { Rehearsal } from "@/components/workflow/Rehearsal";
import { StepEditor } from "@/components/workflow/StepEditor";
import { isScheduled, Timetable } from "@/components/workflow/Timetable";
import { WorkflowGraph, type Definition } from "@/components/workflow/WorkflowGraph";
import { ago } from "@/lib/format";

type Tab = "graph" | "json" | "preview" | "history";
const TAB_LABEL: Record<Tab, string> = { graph: "Graph", json: "JSON", preview: "Preview", history: "History" };

export default function WorkflowBuilder() {
  const { workflowId } = useParams();
  const { tenant, user } = useAuth();
  const draftKey = (id: string) => `oryn.workflow-draft.${user?.id}.${tenant?.tenant_id}.${id}`;
  return <Builder key={draftKey(workflowId ?? "new")} draftKey={draftKey} workflowId={workflowId} />;
}

function Builder({ workflowId, draftKey }: { workflowId?: string; draftKey: (id: string) => string }) {
  const { can } = useAuth();
  const toast = useToast();
  const nav = useNavigate();
  const qc = useQueryClient();
  const { draft, update, discard, settle, restored } = useDraft(draftKey(workflowId ?? "new"));
  const { text, built, result, edited } = draft;
  const [tab, setTab] = useState<Tab>("graph");
  const [selected, setSelected] = useState<string | null>(null);
  const [asking, setAsking] = useState<"rebuild" | "archive" | null>(null);
  const [rehearsing, setRehearsing] = useState(false);
  const existing = useQuery({
    queryKey: ["workflow", workflowId],
    queryFn: () => api.get<S["WorkflowDetail"]>(`/api/workflows/${workflowId}`),
    enabled: !!workflowId,
  });
  const examples = useQuery({ queryKey: ["workflow-examples"], queryFn: () => api.get<string[]>("/api/workflows/examples") });
  const version = existing.data?.current_version ?? null;
  const setEdited = (d: Definition | null) => update({ edited: d }, version);
  const refresh = (id: string) => {
    qc.invalidateQueries({ queryKey: ["workflows"] });
    qc.invalidateQueries({ queryKey: ["workflow", id] });
  };
  const [unread, setUnread] = useState<S["DraftOut"] | null>(null);
  const build = useMutation({
    mutationFn: (t: string) => api.post<S["DraftOut"]>("/api/workflows/draft", { text: t, workflow_id: workflowId ?? null }),
    onSuccess: (r, t) => {
      // Nothing understood: say so, but keep what's already there.
      if (!r.definition) return setUnread(r);
      update({ result: r, built: t, edited: null, handled: [] }, version);
      setSelected(null);
    },
  });
  const save = useMutation({
    mutationFn: ({ definition, sent }: { definition: Definition; sent: Draft }) => {
      const body = { definition, source_text: sent.built ?? existing.data?.source_text ?? null }; // never words it wasn't built from
      return api.post<S["WorkflowDetail"]>(workflowId ? `/api/workflows/${workflowId}/versions` : "/api/workflows", body);
    },
    onSuccess: (w, { sent }) => {
      toast(workflowId ? `Saved version ${w.current_version}` : `Created “${w.name}”`);
      if (!settle(sent, w.current_version, draftKey(w.id))) setSelected(null);
      qc.setQueryData(["workflow", w.id], w);
      refresh(w.id);
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const putAway = useMutation({
    mutationFn: (archived: boolean) => api.patch<S["WorkflowDetail"]>(`/api/workflows/${workflowId}`, { archived }),
    onSuccess: (w, archived) => {
      setAsking(null);
      refresh(w.id);
      toast(archived ? `Archived “${w.name}”` : `“${w.name}” is back. It's off until you turn it on.`);
      if (archived) nav("/workflows");
    },
    onError: (e) => toast((e as Error).message, "error"),
  });

  const archived = !!existing.data?.archived_at;
  const canEdit = can("admin") && !archived;
  const base = (result?.definition ?? existing.data?.definition) as Definition | undefined;
  const shown = edited ?? base;
  const drafted = !!result?.definition;
  // Every change is checked by the same rules as saving, a moment after typing stops.
  const pending = useDeferredValue(edited);
  const check = useQuery({
    queryKey: ["workflow-check-edit", workflowId, JSON.stringify(pending)],
    queryFn: () => api.post<S["CheckResult"]>("/api/workflows/check", { definition: pending, workflow_id: workflowId ?? null }),
    enabled: !!pending,
    placeholderData: (previous) => previous, // keep the sentences on screen while the new ones load
  });
  const checked = edited && check.data && !check.isPlaceholderData && pending === edited ? check.data : null;
  const errors = checked?.errors ?? [];
  const canSave = canEdit && (edited ? !!checked && checked.errors.length === 0 : drafted && result.errors.length === 0);
  const canRehearse = canEdit && !!shown && (edited ? errors.length === 0 : !drafted || result.errors.length === 0);
  const leftOut = (result?.left_out ?? []).filter((x) => !draft.handled.includes(x.text));
  const reading = unread ?? result; // what to say about the words in the box
  const said = new Set((reading?.left_out ?? []).map((x) => x.reason)); // these are warnings too: say them once
  const warnings = (reading?.warnings ?? []).filter((w) => !said.has(w));
  const status = !edited
    ? "This draft isn't saved yet"
    : check.error
      ? "Your changes couldn't be checked, so they can't be saved yet"
      : !checked
        ? "Checking your changes…"
        : errors.length
          ? `${errors.length} problem${errors.length > 1 ? "s" : ""} to fix before saving`
          : "Your changes aren't saved yet";
  const unbuilt =
    built !== null && text.trim() !== built.trim()
      ? "The description has changed since this draft was built, and the draft doesn't follow the new words. Saving keeps the draft and the description it was built from. To use the new words, build it again."
      : built === null && text.trim()
        ? "The description you typed hasn't been built, so saving doesn't use it. It stays in the box."
        : null;
  const start = () => {
    setAsking(null);
    setUnread(null);
    build.mutate(text);
  };

  return (
    <>
      <PageHeader
        leading={
          <Link to="/workflows" aria-label="All workflows" title="All workflows" className="-ml-1.5 flex h-7 w-7 items-center justify-center rounded-md text-ink-2 hover:bg-fill hover:text-ink">
            <ChevronLeft size={17} aria-hidden />
          </Link>
        }
        title={existing.data?.name ?? "New workflow"}
        sub={
          existing.data
            ? `Version ${existing.data.current_version}, ${isScheduled(existing.data.trigger_event) ? "runs on its days and times" : `starts when ${existing.data.trigger_event} arrives`}.${existing.data.enabled ? "" : " It's off."}`
            : "Describe what should happen in a sentence or two."
        }
        actions={
          <>
            {canRehearse && !rehearsing && (
              <Button size="sm" onClick={() => setRehearsing(true)}>
                <FlaskConical size={14} className="max-sm:hidden" aria-hidden /> Rehearse
              </Button>
            )}
            {existing.data && canEdit && (
              <Button size="sm" variant="ghost" onClick={() => setAsking("archive")}>
                <Archive size={14} aria-hidden /> <span className="max-sm:sr-only">Archive</span>
              </Button>
            )}
          </>
        }
      />
      {asking === "archive" && (
        <Notice>
          <span className="flex-1 basis-60">Archive this workflow? It turns off and leaves the list. Its versions and past runs stay, and you can bring it back.</span>
          <Button size="sm" onClick={() => setAsking(null)}>
            Cancel
          </Button>
          <Button size="sm" variant="danger" onClick={() => putAway.mutate(true)} disabled={putAway.isPending}>
            Archive it
          </Button>
        </Notice>
      )}
      {archived && (
        <Notice>
          <span className="flex-1 basis-60">This workflow is archived. It's off, and it can't be changed until it's brought back.</span>
          {can("admin") && (
            <Button size="sm" onClick={() => putAway.mutate(false)} disabled={putAway.isPending}>
              <ArchiveRestore size={14} aria-hidden /> Bring it back
            </Button>
          )}
        </Notice>
      )}
      {shown && !archived && <PausedHere roles={agentsIn(shown)} />}
      {rehearsing && canEdit && shown && (
        <Rehearsal definition={shown} workflowId={workflowId} unsaved={!!edited || drafted} onClose={() => setRehearsing(false)} />
      )}
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        <Section title={workflowId ? "Describe a new version" : "Describe it"}>
          {restored && hasWork(draft) && (
            <p className="mb-3 text-[13px] text-ink-2">
              Your unsaved draft from {ago(draft.at)}.
              {version !== null && draft.base !== null && draft.base !== version && (
                <span className="text-hold">
                  {" "}
                  It started from version {draft.base}, and the workflow is now at version {version}. Saving replaces version {version}.
                </span>
              )}
            </p>
          )}
          <label htmlFor="nl" className="sr-only">
            Workflow description
          </label>
          <textarea
            id="nl"
            rows={7}
            maxLength={4000}
            value={text}
            disabled={archived}
            placeholder={existing.data?.source_text || "When a new lead arrives, have the sales agent qualify the lead…"}
            onChange={(e) => update({ text: e.target.value }, version)}
            className="w-full field"
          />
          <div className="mt-3 flex flex-wrap gap-2">
            <Button variant="primary" onClick={() => (edited ? setAsking("rebuild") : start())} disabled={!text.trim() || build.isPending || !canEdit}>
              {build.isPending ? "Building…" : "Build workflow"}
            </Button>
            {hasWork(draft) && (
              <Button
                variant="ghost"
                disabled={build.isPending}
                onClick={() => {
                  discard();
                  setUnread(null);
                  setSelected(null);
                  setAsking(null);
                }}
              >
                Discard draft
              </Button>
            )}
          </div>
          {asking === "rebuild" && (
            <Notice className="mt-3">
              <span className="flex-1 basis-60">Building from the text replaces the changes you made by hand.</span>
              <Button size="sm" onClick={() => setAsking(null)}>
                Keep my changes
              </Button>
              <Button size="sm" variant="danger" onClick={start}>
                Replace them
              </Button>
            </Notice>
          )}
          {!can("admin") && <p className="mt-2 text-sm text-ink-3">Only admins can change workflows.</p>}
          <ErrorNote error={build.error} />
          {reading && (
            <div className="mt-4 space-y-2 text-sm">
              {[...new Set([...reading.errors, ...(result?.errors ?? [])])].map((e) => (
                <p key={e} className="text-fail">
                  {e}
                </p>
              ))}
              {warnings.map((w) => (
                <p key={w} className="text-hold">
                  {w}
                </p>
              ))}
              {reading.clauses.length > 0 && (
                <details>
                  <summary className="cursor-pointer text-[13px] text-ink-3">How each part was read</summary>
                  <ul className="mt-2 space-y-1">
                    {reading.clauses.map((c, i) => (
                      <li key={i} className="flex items-start gap-2">
                        <Tag tone={c.rule ? "clear" : "fail"}>{c.rule ?? "not understood"}</Tag>
                        <span className="min-w-0 break-words text-ink-2">{c.text}</span>
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </div>
          )}
          {/* Picking an example replaces the text, so they're only offered when there's nothing to lose. */}
          {!archived && (!text.trim() || examples.data?.includes(text)) && (
            <details open={!workflowId} className="mt-5 border-t border-line pt-3">
              <summary className="mb-2 cursor-pointer text-sm text-ink-3">Try one of these</summary>
              <div className="flex flex-col gap-1.5">
                {examples.data?.map((ex) => (
                  <button key={ex} onClick={() => update({ text: ex }, version)} className="rounded-md border border-line px-3 py-2 text-left text-sm text-ink-2 hover:border-ink-3">
                    {ex}
                  </button>
                ))}
              </div>
            </details>
          )}
        </Section>
        <Section
          title={drafted || !workflowId ? "Draft" : edited ? "Your changes" : "Current version"}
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
            // Building replaces what is here, so nothing can be changed until it has.
            <fieldset disabled={build.isPending} className="min-w-0">
              <div className="mb-4 space-y-3">
                {canEdit && (
                  <div className="flex flex-wrap items-end gap-3">
                    <div className="min-w-0 flex-1 basis-60">
                      <Field label="Name">
                        <input className="field w-full" maxLength={200} value={shown.name} onChange={(e) => setEdited({ ...shown, name: e.target.value })} />
                      </Field>
                    </div>
                    {isScheduled(shown.trigger.event) && <Timetable definition={shown} onChange={setEdited} />}
                  </div>
                )}
                {edited ? (
                  <>
                    <ReadBack lines={check.data?.explanation} />
                    {errors.length > 0 && (
                      <ul className="space-y-1 text-sm text-fail">
                        {errors.map((e) => (
                          <li key={e}>{e}</li>
                        ))}
                      </ul>
                    )}
                  </>
                ) : drafted ? (
                  <ReadBack lines={result.explanation} />
                ) : (
                  existing.data && <HealthCheck workflowId={existing.data.id} definition={shown} />
                )}
                {(edited || drafted) && (
                  <>
                    <LeftOut items={leftOut} onHandled={(t) => update({ handled: [...draft.handled, t] })} />
                    <Findings findings={edited ? checked?.findings : result?.findings} />
                    <Notice role="status" className="mb-0">
                      <span className="flex-1 basis-60">
                        {status}
                        {unbuilt && <span className="mt-1 block text-ink-2">{unbuilt}</span>}
                      </span>
                      {edited && (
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
                      )}
                      {edited && check.error && (
                        <Button size="sm" onClick={() => check.refetch()} disabled={check.isFetching}>
                          Try again
                        </Button>
                      )}
                      <Button
                        size="sm"
                        variant="primary"
                        // Only while this page is still open: a save that takes long doesn't pull anyone back.
                        onClick={() => save.mutate({ definition: shown, sent: draft }, { onSuccess: (w) => nav(`/workflows/${w.id}`) })}
                        disabled={!canSave || save.isPending}
                      >
                        {leftOut.length ? "Save without these" : workflowId ? "Save as new version" : "Save workflow"}
                      </Button>
                    </Notice>
                  </>
                )}
              </div>
              {tab === "graph" ? (
                <>
                  <WorkflowGraph definition={shown} onSelect={canEdit ? setSelected : undefined} selected={selected} />
                  {canEdit && !selected && <p className="mt-3 text-[13px] text-ink-3">Click a step to change it, add one after it, or remove it.</p>}
                  {canEdit && selected && (
                    <StepEditor key={selected} definition={shown} stepId={selected} onChange={setEdited} onSelect={setSelected} onClose={() => setSelected(null)} />
                  )}
                </>
              ) : tab === "json" ? (
                <Json value={shown} />
              ) : (
                <PathPreview definition={shown} />
              )}
            </fieldset>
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

function Notice({ children, className, role }: { children: React.ReactNode; className?: string; role?: "status" }) {
  return (
    <div role={role} className={cx("flex flex-wrap items-center gap-2 rounded-xl bg-hold/10 px-3.5 py-2.5 text-sm", className ?? "mb-4")}>
      {children}
    </div>
  );
}
