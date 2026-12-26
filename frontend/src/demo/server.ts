/**
 * Demo mode: the whole API, answered in the browser.
 *
 * The hosted build (VITE_DEMO=1) has no backend. What it starts from was recorded on a running Oryn OS (snapshot.json);
 * what you do from there is played by small copies of the real rules: engine.ts keeps runs going, flow.ts plays a
 * workflow, scripts.ts decides what an agent does next, approvals.ts who may decide what. Each area lists the requests
 * it answers, and a request nobody answers fails: it must never look as if something was saved when it wasn't.
 */
import { agentRoutes } from "./agents";
import { channelRoutes } from "./channels";
import { open } from "./engine";
import { metricRoutes } from "./metrics";
import { practiceRoutes } from "./practice";
import { match, type Query, type Route } from "./router";
import { flow, runRoutes } from "./runs";
import { scheduleRoutes, tick } from "./scheduling";
import "./seeds";
import { workflowRoutes } from "./workflows";
import { workspaceRoutes } from "./workspace";
import { DemoError, forget, need, settle, type Json } from "./world";

export { DemoError, onDemoEvent, type DemoEvent } from "./world";

const routes: Route[] = [...workspaceRoutes, ...runRoutes(settle), ...metricRoutes, ...practiceRoutes, ...agentRoutes, ...workflowRoutes, ...scheduleRoutes, ...channelRoutes];

let ready = false;
function begin() {
  ready = true;
  open();
  tick(settle);
  flow(settle);
}
/** Forgets everything this visitor changed and starts again from the recording. */
export function resetDemo() {
  forget();
  begin();
}

export async function demoRequest(method: string, path: string, query: Query = {}, body: unknown = undefined): Promise<unknown> {
  await new Promise((r) => setTimeout(r, 80 + Math.random() * 120)); // the feel of a network, not the wait
  if (!ready) begin();
  const hit = match(routes, method, path);
  if (!hit) {
    if (method === "GET") throw new DemoError(404, "This isn't part of the hosted demo.");
    throw new DemoError(405, "The hosted demo can't do this, so nothing was changed. It works when you run Oryn OS yourself.");
  }
  const [, , role, answer] = hit.route;
  if (role) need(role);
  const out = structuredClone(await answer({ id: hit.id, part: hit.part, query, body: (body ?? {}) as Json }));
  if (method !== "GET") settle();
  return out;
}
