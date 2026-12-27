import { useQuery } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { api, type S } from "@/api/client";

export type Line = { who: "you" | "agent"; text: string; status?: string; at: number };
type Said = { body: string; sent_at: string };

/*
 * What was said in a simulator, kept while the page is open: you leave it to decide a request, and come back to see what
 * the customer was told. A reply that arrives while you're away is kept too.
 */
const kept = new Map<string, unknown>();
const readers = new Set<() => void>();
const changed = () => readers.forEach((r) => r());
const listen = (r: () => void) => {
  readers.add(r);
  return () => void readers.delete(r);
};

export function useKept<T>(key: string, initial: T): [T, (next: T | ((now: T) => T)) => void] {
  const read = () => (kept.has(key) ? (kept.get(key) as T) : initial);
  const set = (next: T | ((now: T) => T)) => {
    kept.set(key, typeof next === "function" ? (next as (now: T) => T)(read()) : next);
    changed();
  };
  return [useSyncExternalStore(listen, () => kept.get(key) as T | undefined) ?? initial, set];
}

export function clearSimulators() {
  kept.clear();
  for (const key of Object.keys(localStorage)) if (key.startsWith("oryn.chat.")) localStorage.removeItem(key); // ChatSim's
  changed();
}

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
