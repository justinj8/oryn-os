import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveRestore, Plus } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, Empty, ErrorNote, PageHeader, Skeleton, Switch } from "@/components/ui";
import { useToast } from "@/components/ui/toast";
import { isScheduled } from "@/components/workflow/Timetable";
import { ago, num } from "@/lib/format";

export default function Workflows() {
  const { can, tenant } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["workflows", tenant?.tenant_id], queryFn: () => api.get<S["WorkflowOut"][]>("/api/workflows") });
  const rows = q.data?.filter((w) => !w.archived_at);
  const toggle = useMutation({
    mutationFn: (w: S["WorkflowOut"]) => api.patch(`/api/workflows/${w.id}`, { enabled: !w.enabled }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["workflows"] }),
    onError: (e) => toast((e as Error).message, "error"),
  });
  return (
    <>
      <PageHeader
        title="Workflows"
        sub="What happens when an event arrives. Describe a workflow in plain English and Oryn builds it."
        actions={
          can("admin") && (
            <Link to="/workflows/new" className="inline-flex h-8.5 items-center gap-1.5 rounded-lg bg-ink px-3.5 text-sm font-medium whitespace-nowrap text-paper hover:bg-ink/85">
              <Plus size={15} aria-hidden /> New workflow
            </Link>
          )
        }
      />
      <ErrorNote error={q.error} what="The workflows" onRetry={q.refetch} />
      {q.isLoading ? (
        <Skeleton className="h-40" />
      ) : rows?.length ? (
        <div className="card overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="text-left text-[13px] text-ink-3">
              <tr>
                <th className="px-5 py-2.5 font-normal">Workflow</th>
                <th className="px-5 py-2.5 font-normal">Starts when</th>
                <th className="hidden px-5 py-2.5 text-right font-normal sm:table-cell">Version</th>
                <th className="hidden px-5 py-2.5 text-right font-normal sm:table-cell">Runs</th>
                <th className="hidden px-5 py-2.5 font-normal sm:table-cell">Updated</th>
                <th className="px-5 py-2.5 font-normal">On</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((w) => (
                <tr key={w.id} className="border-t border-line/70 transition-colors hover:bg-sunk/50">
                  <td className="px-5 py-3.5">
                    <Link to={`/workflows/${w.id}`} className="font-medium hover:text-accent">
                      {w.name}
                    </Link>
                  </td>
                  <td className="px-5 py-3.5">
                    {isScheduled(w.trigger_event) ? (
                      <span className="text-ink-2">On its days and times</span>
                    ) : (
                      <code className="rounded-md bg-sunk px-1.5 py-0.5 text-[13px] text-ink-2">{w.trigger_event}</code>
                    )}
                  </td>
                  <td className="hidden px-5 py-3.5 text-right sm:table-cell">v{w.current_version}</td>
                  <td className="hidden px-5 py-3.5 text-right sm:table-cell">{num(w.runs_total)}</td>
                  <td className="hidden px-5 py-3.5 text-ink-3 sm:table-cell">{ago(w.updated_at)}</td>
                  <td className="px-5 py-3.5">
                    <Switch label={`${w.name} is ${w.enabled ? "on" : "off"}`} checked={w.enabled} disabled={!can("admin") || toggle.isPending} onChange={() => toggle.mutate(w)} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : q.error ? null : (
        <Empty title="No workflows yet">Create one by describing it — for example, “When a new lead arrives, have the sales agent qualify it.”</Empty>
      )}
      <Archived />
    </>
  );
}

/** Workflows put away. Their versions and past runs are still there. */
function Archived() {
  const { can, tenant } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const q = useQuery({
    queryKey: ["workflows", tenant?.tenant_id, "archived"],
    queryFn: () => api.get<S["WorkflowOut"][]>("/api/workflows", { archived: true }),
    enabled: open,
  });
  const restore = useMutation({
    mutationFn: (w: S["WorkflowOut"]) => api.patch(`/api/workflows/${w.id}`, { archived: false }),
    onSuccess: (_, w) => {
      toast(`“${w.name}” is back. It's off until you turn it on.`);
      qc.invalidateQueries({ queryKey: ["workflows"] });
      qc.invalidateQueries({ queryKey: ["workflow", w.id] });
    },
    onError: (e) => toast((e as Error).message, "error"),
  });
  const rows = q.data?.filter((w) => w.archived_at) ?? [];
  return (
    <div className="mt-4">
      <div className="on-scene">
        <Button size="sm" variant="ghost" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "Hide archived" : "Show archived"}
        </Button>
      </div>
      <ErrorNote error={q.error} what="The archived workflows" onRetry={q.refetch} />
      {open && q.data && !rows.length && <p className="on-scene mt-2 px-3 text-sm text-ink-3">Nothing is archived.</p>}
      {rows.length > 0 && (
        <ul className="card mt-2 divide-y divide-line/70" aria-label="Archived workflows">
          {rows.map((w) => (
            <li key={w.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 px-5 py-3 text-sm">
              <Link to={`/workflows/${w.id}`} className="min-w-0 flex-1 basis-40 font-medium hover:text-accent">
                {w.name}
              </Link>
              <span className="text-ink-3">Archived {ago(w.archived_at)}</span>
              {can("admin") && (
                <Button size="sm" onClick={() => restore.mutate(w)} disabled={restore.isPending}>
                  <ArchiveRestore size={14} aria-hidden /> Bring back
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
