import { useQuery } from "@tanstack/react-query";
import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { canDecide, type Request } from "@/lib/requests";

const MOST = 500; // what the server gives at once, the longest waiting first
/** Shown newest first. */
const newestFirst = (rows: Request[]) => rows.toSorted((a, b) => Date.parse(b.requested_at) - Date.parse(a.requested_at));

/**
 * Requests waiting for a decision: all of them, and the ones this person can decide. Every "waiting on you" counts
 * ``mine``, and says it with ``count``: "500+" when there are more than fit.
 */
export function useWaiting(enabled = true) {
  const { tenant, can } = useAuth();
  const query = useQuery({
    queryKey: ["approvals", "pending", tenant?.tenant_id],
    queryFn: () => api.get<Request[]>("/api/approvals", { status: "pending", limit: MOST }),
    select: newestFirst,
    enabled: enabled && !!tenant,
  });
  const all = query.data ?? [];
  const mine = all.filter((a) => canDecide(a, can));
  return { query, all, mine, count: `${mine.length}${all.length >= MOST ? "+" : ""}` };
}
