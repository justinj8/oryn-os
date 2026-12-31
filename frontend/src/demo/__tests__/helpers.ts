import type { S } from "@/api/client";
import { demoRequest, resetDemo } from "@/demo/server";

const realTimeout = vi.isFakeTimers() ? null : setTimeout;
/** Scrambling a password takes real time, which moving the clock doesn't give it. */
const breathe = () => new Promise<void>((r) => (realTimeout ? realTimeout(r, 5) : r()));

/** Sends a request and moves the clock until it's answered. */
async function ask<T>(method: string, path: string, body?: unknown, query?: Record<string, string | number>): Promise<T> {
  let done = false;
  const answer = demoRequest(method, path, query, body).finally(() => (done = true));
  answer.catch(() => {}); // it may fail while the clock is still moving
  for (let i = 0; i < 100 && !done; i++) {
    await vi.advanceTimersByTimeAsync(200);
    if (!done && i) await breathe();
  }
  if (!done) throw new Error(`${method} ${path} was never answered`);
  return (await answer) as T;
}
export const get = <T>(path: string, query?: Record<string, string | number>) => ask<T>("GET", path, undefined, query);
export const post = <T>(path: string, body: unknown = {}) => ask<T>("POST", path, body);
export const patch = <T>(path: string, body: unknown) => ask<T>("PATCH", path, body);
export const del = (path: string) => ask<void>("DELETE", path);

export const remember = (s: S["SessionOut"]) => localStorage.setItem("oryn.session", JSON.stringify(s));
export async function signIn(role: "owner" | "admin" | "operator" | "viewer") {
  remember(await post<S["SessionOut"]>("/api/auth/login", { email: `${role}@northwind.test`, password: "x" }));
}

/** A Wednesday afternoon, with the demo as a first-time visitor finds it. */
export function freshDemo() {
  vi.useFakeTimers({ now: new Date("2027-01-13T15:20:00Z") });
  resetDemo();
}

export const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);
export const run = (id: string) => get<S["RunDetail"]>(`/api/runs/${id}`);
export const steps = async (id: string) => (await get<S["SpanOut"][]>(`/api/runs/${id}/spans`)).map((s) => s.name);
export const fire = async (type: string, payload: Record<string, unknown>) => (await post<S["IngestOut"]>("/api/simulate/events", { type, payload })).run_ids[0];
/** Waits until a run stops to ask someone, and returns what it asks. */
export async function request(runId: string): Promise<S["ApprovalOut"]> {
  for (let i = 0; i < 60; i++) {
    const a = (await run(runId)).approvals.find((x) => x.status === "pending");
    if (a) return a;
    await wait(500);
  }
  throw new Error(`the run never asked anyone: ${JSON.stringify(await run(runId))}`);
}
/** Waits until a run is over. */
export async function finished(runId: string): Promise<S["RunDetail"]> {
  for (let i = 0; i < 60; i++) {
    const r = await run(runId);
    if (r.status !== "running") return r;
    await wait(500);
  }
  throw new Error("the run is still going");
}
export const decide = (a: S["ApprovalOut"], body: Record<string, unknown>) => post<S["ApprovalOut"]>(`/api/approvals/${a.id}/decision`, body);
