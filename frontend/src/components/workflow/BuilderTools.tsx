import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Info, RotateCcw, TriangleAlert } from "lucide-react";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, cx, ErrorNote, Skeleton, Tag } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { ago, humanize } from "@/lib/format";
import { ReadBack } from "./ReadBack";
import type { Definition } from "./WorkflowGraph";

type Finding = S["Finding"];

/** Things that are valid but probably not what was meant. Errors block saving; these don't. */
export function Findings({ findings, title = "Before you save" }: { findings?: Finding[]; title?: string }) {
  if (!findings?.length) return null;
  return (
    <div className="mt-4 rounded-xl bg-group p-3 shadow-[inset_0_0_0_0.5px_var(--line)]" aria-label={title} role="region">
      <p className="px-1 pb-1.5 text-[11.5px] font-semibold text-ink-3">{title}</p>
      <ul className="space-y-1.5">
        {findings.map((f) => (
          <li key={`${f.step_id}:${f.message}`} className="flex items-start gap-2 px-1 text-[13px] text-ink-2">
            {f.level === "warning" ? (
              <TriangleAlert size={14} className="mt-0.5 shrink-0 text-hold" aria-label="Warning" />
            ) : (
              <Info size={14} className="mt-0.5 shrink-0 text-ink-3" aria-label="Note" />
            )}
            <span>
              {f.step_id && <code className="mr-1.5 rounded bg-sunk px-1 py-px text-[12px]">{f.step_id}</code>}
              {f.message}
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The health of a saved workflow, checked against the workspace as it is now. */
export function HealthCheck({ workflowId, definition }: { workflowId: string; definition: Definition }) {
  const q = useQuery({
    queryKey: ["workflow-check", workflowId, JSON.stringify(definition)],
    queryFn: () => api.post<S["CheckResult"]>("/api/workflows/check", { definition, workflow_id: workflowId }),
  });
  if (!q.data) return null;
  return (
    <>
      <ReadBack lines={q.data.explanation} title="What it does" />
      {!q.data.findings.length && !q.data.errors.length && <p className="mt-3 text-[13px] text-clear">Checked against this workspace: nothing looks off.</p>}
      {q.data.errors.map((e) => (
        <p key={e} className="mt-2 text-sm text-fail">
          {e}
        </p>
      ))}
      <Findings findings={q.data.findings} title="Worth a look" />
    </>
  );
}

/** Which way recent real events would go through this definition. Nothing runs. */
export function PathPreview({ definition }: { definition: Definition }) {
  const q = useQuery({
    queryKey: ["workflow-preview", JSON.stringify(definition)],
    queryFn: () => api.post<S["PreviewResult"]>("/api/workflows/preview", { definition, limit: 50 }),
  });
  if (q.isLoading) return <Skeleton className="h-32" />;
  if (q.error) return <ErrorNote error={q.error} />;
  const r = q.data!;
  const counted = r.sampled - r.skipped_by_filter;
  return (
    <div aria-label="Path preview" role="region">
      {r.message && <p className="text-[13px] text-ink-3">{r.message}</p>}
      {r.paths.length > 0 && (
        <>
          <p className="text-[13px] text-ink-2">
            Against the last {r.sampled} <code className="rounded bg-sunk px-1 text-[12px]">{definition.trigger.event}</code> events:
          </p>
          <ul className="mt-3 space-y-3">
            {r.paths.map((p) => {
              const pct = counted ? Math.round((p.count / counted) * 100) : 0;
              return (
                <li key={p.steps.join(">")}>
                  <div className="flex items-baseline justify-between gap-3">
                    <span className="flex min-w-0 flex-wrap items-center gap-1 text-[13px]">
                      {p.steps.map((s, i) => (
                        <span key={s} className="flex items-center gap-1">
                          {i > 0 && <ArrowRight size={11} className="text-ink-3" aria-hidden />}
                          <span className="rounded bg-sunk px-1.5 py-px">{humanize(s)}</span>
                        </span>
                      ))}
                    </span>
                    <span className="shrink-0 font-figure text-[13px]">
                      {p.count} <span className="text-ink-3">({pct}%)</span>
                    </span>
                  </div>
                  <div className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-sunk">
                    <div className="h-full rounded-full bg-accent" style={{ width: `${pct}%` }} />
                  </div>
                  {p.guessed > 0 && (
                    <p className="mt-1 text-[12px] text-ink-3">
                      {p.guessed === p.count ? (p.count === 1 ? "This event hasn't" : "None of these have") : `${p.guessed} of these haven't`} finished a run yet, so
                      {p.guessed === 1 ? " its" : " their"} branch is a guess.
                    </p>
                  )}
                  {p.notes.map((n) => (
                    <p key={n} className="mt-1 text-[12px] text-ink-3">
                      {n}
                    </p>
                  ))}
                </li>
              );
            })}
          </ul>
        </>
      )}
      {r.skipped_by_filter > 0 && r.paths.length > 0 && (
        <p className="mt-3 text-[12.5px] text-ink-3">{r.skipped_by_filter} of them don't pass the trigger filter, so they wouldn't start a run.</p>
      )}
      {r.sampled > 0 && (
        <p className="mt-3 text-[12px] text-ink-3">An estimate: conditions use what the agents recorded when those events last ran, and every step is assumed to succeed.</p>
      )}
    </div>
  );
}

const CHANGE_TONE = { added: "clear", removed: "fail", changed: "accent", moved: "neutral" } as const;

/** Every saved version, what changed since, and a way back. Restoring adds a version; nothing is rewritten. */
export function VersionHistory({ workflow }: { workflow: S["WorkflowDetail"] }) {
  const { can } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const current = workflow.current_version ?? 1;
  const older = workflow.versions.filter((v) => v.version !== current);
  const [picked, setPicked] = useState<number | null>(older[0]?.version ?? null);
  const diff = useQuery({
    queryKey: ["workflow-diff", workflow.id, picked, current],
    queryFn: () => api.get<S["DiffOut"]>(`/api/workflows/${workflow.id}/diff`, { from_version: picked!, to_version: current }),
    enabled: picked !== null,
  });
  const restore = useMutation({
    mutationFn: (version: number) => api.post<S["WorkflowDetail"]>(`/api/workflows/${workflow.id}/rollback`, { version }),
    onSuccess: (w, version) => {
      toast(`Restored version ${version} as version ${w.current_version}`);
      qc.invalidateQueries({ queryKey: ["workflow", workflow.id] });
      qc.invalidateQueries({ queryKey: ["workflows"] });
      setPicked(current);
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  if (!older.length) return <p className="text-[13px] text-ink-3">This is the first version. Each save adds one, and you can come back to any of them.</p>;
  return (
    <div className="grid gap-4 sm:grid-cols-[180px_minmax(0,1fr)]" role="region" aria-label="Version history">
      <ul className="space-y-1" aria-label="Versions">
        {workflow.versions.map((v) => (
          <li key={v.id}>
            <button
              type="button"
              disabled={v.version === current}
              onClick={() => setPicked(v.version)}
              aria-pressed={picked === v.version}
              className={cx("w-full rounded-lg px-2.5 py-1.5 text-left text-[13px]", picked === v.version ? "bg-select text-white" : "hover:bg-fill", v.version === current && "cursor-default")}
            >
              <span className="font-medium">v{v.version}</span>
              {v.version === current && <span className="ml-1.5 text-[12px] opacity-75">current</span>}
              <span className="block truncate text-[12px] opacity-75">{v.source_text || ago(v.created_at)}</span>
            </button>
          </li>
        ))}
      </ul>
      <div className="min-w-0">
        {picked !== null && (
          <>
            <p className="text-[13px] text-ink-2">
              From v{picked} to v{current} (current)
            </p>
            <ErrorNote error={diff.error} />
            {diff.data && (
              <ul className="mt-2 space-y-1.5">
                {diff.data.changes.length === 0 && <li className="text-[13px] text-ink-3">No differences.</li>}
                {diff.data.changes.map((c) => (
                  <li key={`${c.kind}:${c.path}`} className="flex items-start gap-2 text-[13px]">
                    <Tag tone={CHANGE_TONE[c.kind]}>{c.kind}</Tag>
                    <span className="min-w-0 text-ink-2">{c.summary}</span>
                  </li>
                ))}
              </ul>
            )}
            {can("admin") && (
              <Button className="mt-4" onClick={() => restore.mutate(picked)} disabled={restore.isPending}>
                <RotateCcw size={14} aria-hidden /> Restore v{picked}
              </Button>
            )}
            <p className="mt-2 text-[12px] text-ink-3">Restoring saves it as a new version. Runs already in progress keep the version they started with.</p>
          </>
        )}
      </div>
    </div>
  );
}
