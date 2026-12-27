import { useQuery } from "@tanstack/react-query";
import { api } from "@/api/client";
import { useAuth } from "@/auth/AuthProvider";
import { canDecide, type Request } from "@/lib/requests";

/** Requests waiting for a decision: all of them, and the ones this person can decide. Every "waiting on you" counts ``mine``. */
export function useWaiting(enabled = true) {
  const { tenant, can } = useAuth();
  const query = useQuery({
    queryKey: ["approvals", "pending", tenant?.tenant_id],
    queryFn: () => api.get<Request[]>("/api/approvals", { status: "pending" }),
    enabled: enabled && !!tenant,
  });
  const all = query.data ?? [];
  return { query, all, mine: all.filter((a) => canDecide(a, can)) };
}
