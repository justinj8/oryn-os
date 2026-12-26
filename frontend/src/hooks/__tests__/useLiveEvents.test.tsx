import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { useLiveEvents } from "@/hooks/useLiveEvents";

class FakeEventSource {
  static last: FakeEventSource | null = null;
  listeners: Record<string, ((e: MessageEvent) => void)[]> = {};
  closed = false;
  constructor(public url: string) {
    FakeEventSource.last = this;
  }
  addEventListener(type: string, fn: (e: MessageEvent) => void) {
    (this.listeners[type] ??= []).push(fn);
  }
  emit(type: string, data: unknown) {
    for (const fn of this.listeners[type] ?? []) fn(new MessageEvent(type, { data: JSON.stringify(data) }));
  }
  close() {
    this.closed = true;
  }
}

test("invalidates runs and metrics on run.updated, and closes on unmount", () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const onEvent = vi.fn();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { unmount } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "tok", onEvent }), { wrapper });
  const es = FakeEventSource.last!;
  expect(es.url).toContain("tenant_id=t1");
  es.emit("run.updated", { type: "run.updated", run_id: "r1", data: { status: "completed" } });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["runs"] });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["run", "r1"] });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["metrics"] });
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: "run.updated" }));
  unmount();
  expect(es.closed).toBe(true);
  vi.unstubAllGlobals();
});

test("does nothing without a tenant", () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  FakeEventSource.last = null;
  const qc = new QueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  renderHook(() => useLiveEvents({ tenantId: null, token: "tok" }), { wrapper });
  expect(FakeEventSource.last).toBeNull();
  vi.unstubAllGlobals();
});

test("after a dropped connection comes back, what's on screen is fetched again", async () => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", FakeEventSource);
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "tok" }), { wrapper });
  await act(async () => {}); // the address may be fetched before connecting
  act(() => FakeEventSource.last!.emit("ready", {}));
  expect(result.current.connected).toBe(true);
  expect(spy).not.toHaveBeenCalled(); // the page has only just loaded
  const dropped = FakeEventSource.last!;
  act(() => dropped.emit("error", {}));
  expect(result.current.connected).toBe(false);
  await act(() => vi.advanceTimersByTimeAsync(1500));
  expect(FakeEventSource.last).not.toBe(dropped);
  act(() => FakeEventSource.last!.emit("ready", {}));
  expect(result.current.connected).toBe(true);
  expect(spy).toHaveBeenCalledWith(); // everything on screen, since anything may have happened meanwhile
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
