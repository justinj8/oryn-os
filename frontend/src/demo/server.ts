/**
 * Demo mode: the whole API, answered in the browser.
 *
 * The hosted build (VITE_DEMO=1) has no backend. What it starts from was recorded on a running Oryn OS (snapshot.json);
 * what you do from there is played by small copies of the real rules: engine.ts keeps runs going, flow.ts plays a
 * workflow, scripts.ts decides what an agent does next, approvals.ts who may decide what. Each area lists the requests
 * it answers, and a request nobody answers fails: it must never look as if something was saved when it wasn't.
 *
 * To answer a new endpoint, add a line to the list of routes in its area's file (router.ts says how they're matched).
 * __tests__/coverage.test.ts fails for as long as a screen asks for something that has no line.
 */
import { agentRoutes } from "./agents";
import { alertRoutes } from "./alerts";
import { auditRoutes } from "./audit";
import { channelRoutes } from "./channels";
import { open } from "./engine";
import { lessonRoutes } from "./lessons";
import { metricRoutes } from "./metrics";
import { peopleRoutes } from "./people";
import { practiceRoutes } from "./practice";
import { match, type Query, type Route } from "./router";
import { rehearsalRoutes } from "./rehearsals";
import { flow, runRoutes } from "./runs";
import { scheduleRoutes, tick } from "./scheduling";
import "./seeds";
import { workflowRoutes } from "./workflows";
import { workspaceRoutes } from "./workspace";
import { DemoError, forget, isStranger, need, settle, type Json } from "./world";

export { DemoError, onDemoEvent, type DemoEvent } from "./world";

const routes: Route[] = [...peopleRoutes, ...alertRoutes, ...auditRoutes, ...workspaceRoutes, ...runRoutes(settle), ...metricRoutes, ...practiceRoutes, ...agentRoutes, ...lessonRoutes, ...rehearsalRoutes, ...workflowRoutes, ...scheduleRoutes, ...channelRoutes];

/** The route that answers this request, for the test that looks for screens the demo can't fill. */
export const answeredBy = (method: string, path: string) => match(routes, method, path)?.route[1] ?? null;
/** Requests from people who aren't signed in: a sign-in, an invite, a customer writing in. */
const PUBLIC = /^\/api\/(auth\/(login|invites)|chat|webhooks)\b/;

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
  if (isStranger() && !PUBLIC.test(path)) throw new DemoError(401, "Sign in again.");
  if (role) need(role);
  const out = structuredClone(await answer({ id: hit.id, part: hit.part, query, body: (body ?? {}) as Json }));
  if (method !== "GET") settle();
  return out;
}
