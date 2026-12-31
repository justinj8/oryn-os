import { useQueryClient } from "@tanstack/react-query";
import { api, DEMO } from "@/api/client";
import { useEffect, useRef, useState } from "react";

export type LiveEvent = { type: string; tenant_id: string; run_id: string | null; data: Record<string, unknown>; ts: string };

const TYPES = [
  "run.started",
  "run.updated",
  "span.started",
  "span.ended",
  "approval.requested",
  "approval.decided",
  "message.sent",
  "event.received",
  "schedule.fired",
  "agent.updated",
] as const;

/** Subscribes to the tenant's live event stream (SSE) and keeps cached queries fresh. Returns whether the stream is connected. */
export function useLiveEvents({
  tenantId,
  token,
  onEvent,
}: {
  tenantId: string | null;
  token: string | null;
  onEvent?: (e: LiveEvent) => void;
}): { connected: boolean } {
  const qc = useQueryClient();
  const [connected, setConnected] = useState(false);
  const handler = useRef(onEvent);
  useEffect(() => {
    handler.current = onEvent;
  }, [onEvent]);

  useEffect(() => {
    if (!tenantId || !token) return;
    const apply = (ev: LiveEvent) => {
      if (ev.type.startsWith("run.") || ev.type.startsWith("span.")) {
        qc.invalidateQueries({ queryKey: ["runs"] });
        if (ev.run_id) qc.invalidateQueries({ queryKey: ["run", ev.run_id] });
      }
      if (ev.type.startsWith("approval.")) qc.invalidateQueries({ queryKey: ["approvals"] });
      if (ev.type === "run.updated" || ev.type.startsWith("approval.")) {
        qc.invalidateQueries({ queryKey: ["metrics"] });
        qc.invalidateQueries({ queryKey: ["activity"] });
      }
      if (ev.type === "message.sent") qc.invalidateQueries({ queryKey: ["sandbox"] });
      if (ev.type === "message.sent" || ev.type.startsWith("approval.")) qc.invalidateQueries({ queryKey: ["chat"] });
      // A paused agent's page says how many runs are waiting for it.
      if (ev.type === "agent.updated" || ev.type === "run.updated") qc.invalidateQueries({ queryKey: ["agents"] });
      if (ev.type === "schedule.fired" || ev.type.startsWith("run.") || ev.type.startsWith("approval.")) {
        qc.invalidateQueries({ queryKey: ["calendar"] });
        if (ev.type === "schedule.fired") qc.invalidateQueries({ queryKey: ["schedules"] });
      }
      handler.current?.(ev);
    };
    if (DEMO) {
      // The demo engine runs in this page, so its events arrive directly instead of over SSE.
      let off: (() => void) | undefined;
      let alive = true;
      import("@/demo/server").then(({ onDemoEvent }) => {
        if (!alive) return;
        setConnected(true);
        off = onDemoEvent((ev) => apply({ type: ev.type, tenant_id: tenantId, run_id: ev.run_id, data: {}, ts: new Date().toISOString() }));
      });
      return () => {
        alive = false;
        off?.();
        setConnected(false);
      };
    }
    if (typeof EventSource === "undefined") return;
    let es: EventSource | null = null;
    let retry = 1000;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let stopped = false;
    let dropped = false;

    // The server is listening. After a gap, anything on screen may have changed without us hearing about it.
    const ready = () => {
      retry = 1000;
      setConnected(true);
      if (dropped) qc.invalidateQueries();
      dropped = false;
    };
    const handle = (raw: MessageEvent) => {
      let ev: LiveEvent;
      try {
        ev = JSON.parse(raw.data);
      } catch {
        return;
      }
      retry = 1000;
      apply(ev);
    };

    const again = () => {
      setConnected(false);
      dropped = true;
      es?.close();
      if (stopped) return;
      timer = setTimeout(connect, retry);
      retry = Math.min(retry * 2, 30000);
    };

    const connect = async () => {
      let ticket: string;
      try {
        // Each connection needs its own: a ticket works once. The sign-in token never goes in an address.
        ticket = (await api.post<{ ticket: string }>("/api/events/ticket")).ticket;
      } catch {
        return again();
      }
      if (stopped) return;
      es = new EventSource(`/api/events/stream?ticket=${encodeURIComponent(ticket)}`);
      TYPES.forEach((t) => es!.addEventListener(t, handle as EventListener));
      es.addEventListener("ready", ready);
      es.addEventListener("error", again);
    };
    connect();
    return () => {
      stopped = true;
      clearTimeout(timer);
      es?.close();
      setConnected(false);
    };
  }, [tenantId, token, qc]);
  return { connected };
}
