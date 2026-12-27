import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { useLiveEvents } from "@/hooks/useLiveEvents";
import { mockApi } from "@/test/render";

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

/** Answers each request for a ticket with a new one. */
function mockTickets() {
  let n = 0;
  return mockApi({}).mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ ticket: `one-time-${++n}` }))));
}

test("invalidates runs and metrics on run.updated, and closes on unmount", async () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  FakeEventSource.last = null;
  mockTickets();
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const onEvent = vi.fn();
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { unmount } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "tok", onEvent }), { wrapper });
  await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
  const es = FakeEventSource.last!;
  es.emit("run.updated", { type: "run.updated", run_id: "r1", data: { status: "completed" } });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["runs"] });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["run", "r1"] });
  expect(spy).toHaveBeenCalledWith({ queryKey: ["metrics"] });
  expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: "run.updated" }));
  unmount();
  expect(es.closed).toBe(true);
  vi.unstubAllGlobals();
});

test("connects with a new one-time ticket each time, never with the sign-in token", async () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  vi.useFakeTimers({ shouldAdvanceTime: true });
  FakeEventSource.last = null;
  mockTickets();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
  );
  const { unmount } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "my-sign-in" }), { wrapper });
  await waitFor(() => expect(FakeEventSource.last).not.toBeNull());
  const first = FakeEventSource.last!;
  expect(first.url).toBe("/api/events/stream?ticket=one-time-1");
  first.emit("error", {});
  expect(first.closed).toBe(true);
  await vi.advanceTimersByTimeAsync(1000);
  await waitFor(() => expect(FakeEventSource.last!.url).toBe("/api/events/stream?ticket=one-time-2"));
  unmount();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("leaves nothing open when the page goes away while a ticket is on its way", async () => {
  vi.stubGlobal("EventSource", FakeEventSource);
  FakeEventSource.last = null;
  const asked = mockTickets();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
  );
  const { unmount } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "tok" }), { wrapper });
  unmount();
  await waitFor(() => expect(asked).toHaveBeenCalled());
  await new Promise((r) => setTimeout(r, 20));
  expect(FakeEventSource.last).toBeNull();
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
  mockTickets();
  const qc = new QueryClient();
  const spy = vi.spyOn(qc, "invalidateQueries");
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  const { result } = renderHook(() => useLiveEvents({ tenantId: "t1", token: "tok" }), { wrapper });
  await act(() => vi.advanceTimersByTimeAsync(1)); // each connection fetches its ticket first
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
