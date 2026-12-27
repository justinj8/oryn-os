import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api, type S } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { Button, ErrorNote, Section } from "@/components/ui";
import { ago } from "@/lib/format";

const ABOUT: { value: S["AuditAbout"]; label: string }[] = [
  { value: "people", label: "People and passwords" },
  { value: "approvals", label: "Approvals" },
  { value: "agents", label: "Agents" },
  { value: "workflows", label: "Workflows and calendar" },
  { value: "runs", label: "Runs" },
  { value: "connections", label: "API keys and connections" },
];

export function AuditLog() {
  const { can, tenant } = useAuth();
  const [about, setAbout] = useState("");
  const [who, setWho] = useState("");
  const members = useQuery({ queryKey: ["members", tenant?.tenant_id], queryFn: () => api.get<S["MemberOut"][]>("/api/members") });
  const keys = useQuery({ queryKey: ["api-keys", tenant?.tenant_id], queryFn: () => api.get<S["ApiKeyOut"][]>("/api/api-keys"), enabled: can("owner") });
  const log = useInfiniteQuery({
    queryKey: ["audit", tenant?.tenant_id, about, who],
    queryFn: ({ pageParam }) => api.get<S["AuditPage"]>("/api/audit", { about, who, limit: 25, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor ?? undefined,
  });
  const items = log.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Section title="Audit log" className="lg:col-span-2">
      <div className="mb-3 flex flex-wrap gap-2 text-sm">
        <select aria-label="Show entries about" value={about} onChange={(e) => setAbout(e.target.value)} className="field">
          <option value="">Everything</option>
          {ABOUT.map((a) => (
            <option key={a.value} value={a.value}>
              {a.label}
            </option>
          ))}
        </select>
        <select aria-label="Show entries by" value={who} onChange={(e) => setWho(e.target.value)} className="field">
          <option value="">Anyone</option>
          {members.data?.map((m) => (
            <option key={m.user_id} value={m.user_id}>
              {m.name}
            </option>
          ))}
          {keys.data?.map((k) => (
            <option key={k.id} value={k.id}>
              {k.name} (API key)
            </option>
          ))}
        </select>
      </div>
      <ErrorNote error={log.error} what="The log" onRetry={log.refetch} />
      {log.isSuccess && !items.length && <p className="text-sm text-ink-3">Nothing here yet.</p>}
      <ul aria-label="Audit log entries" className="text-sm">
        {items.map((a) => (
          <li key={a.id} className="flex justify-between gap-4 border-b border-line py-2 last:border-0">
            <span className="min-w-0 break-words">
              <span className="font-medium">{a.who}</span> {a.what}
            </span>
            <time dateTime={a.created_at} title={new Date(a.created_at).toLocaleString("en-US")} className="shrink-0 text-ink-3">
              {ago(a.created_at)}
            </time>
          </li>
        ))}
      </ul>
      {log.hasNextPage && (
        <Button className="mt-3" onClick={() => log.fetchNextPage()} disabled={log.isFetchingNextPage}>
          {log.isFetchingNextPage ? "Loading…" : "Show older"}
        </Button>
      )}
    </Section>
  );
}
