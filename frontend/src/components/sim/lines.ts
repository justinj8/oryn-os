import { useQuery } from "@tanstack/react-query";
import { api, type S } from "@/api/client";

export type Line = { who: "you" | "agent"; text: string; status?: string; at: number };
type Said = { body: string; sent_at: string };

/** The conversation with what the business said afterwards, unprompted: a manager's decision comes after the reply. */
export function withLater(lines: Line[], said: Said[]): Line[] {
  const known = lines.filter((l) => l.who === "agent").map((l) => l.text);
  const later = said.filter(({ body }) => {
    const i = known.indexOf(body);
    if (i >= 0) known.splice(i, 1);
    return i < 0;
  });
  return [...lines, ...later.map((s): Line => ({ who: "agent", text: s.body, at: Date.parse(s.sent_at) }))].sort((a, b) => a.at - b.at);
}

/** Messages the business sent to an address since a moment. New ones arrive with the page's live updates. */
export function useSentTo(address: string, channel: string, since: number | null): Said[] {
  const { data } = useQuery({
    queryKey: ["sandbox", "sent", address, channel],
    queryFn: () => api.get<S["SandboxPage"]>("/api/sandbox/messages", { limit: 50 }),
    enabled: since !== null,
  });
  if (since === null) return [];
  const mine = (m: Record<string, unknown>) => m.direction === "out" && m.channel === channel && m.to_addr === address && Date.parse(String(m.sent_at)) >= since;
  return (data?.items ?? []).filter(mine) as Said[];
}
