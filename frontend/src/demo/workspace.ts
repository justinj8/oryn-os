/** The workspace's own things: connectors, the sandbox's records, and what the agents remember. */
import { DEMO_MODELS } from "./models";
import type { Req, Route } from "./router";
import { DemoError, TOOLS, audit, db, newestFirst, omit, type Json, type Message } from "./world";

// ---- connectors and what they hold ------------------------------------------------------------------

function patchConnector({ id, body }: Req) {
  const c = db.connectors.get(id);
  if (!c) throw new DemoError(404, "connector not found");
  const settings = { ...c.settings, ...(body.settings as Json) };
  audit("connector.updated", "connector", id, c.settings, settings);
  return db.connectors.put({ ...c, settings });
}

const SANDBOX = ["contacts", "deals", "calendar", "messages", "invoices", "tickets", "documents"] as const;
function browse({ id, query }: Req) {
  const kind = SANDBOX.find((k) => k === id);
  if (!kind) throw new DemoError(404, `unknown sandbox resource '${id}'`);
  const rows = newestFirst(db[kind].all() as { created_at: string }[]);
  const from = Number(query.offset ?? 0);
  return { items: rows.slice(from, from + Number(query.limit ?? 50)).map((r) => omit(r as Message, "person")), total: rows.length };
}

function forgetMemory({ id }: Req) {
  const m = db.memories.get(id);
  if (!m) throw new DemoError(404, "memory not found");
  audit("memory.deleted", "memory", id, { content: m.content });
  db.memories.remove(id);
}

export const workspaceRoutes: Route[] = [
  ["GET", "/api/connectors", null, () => db.connectors.all()],
  ["PATCH", "/api/connectors/:id", "admin", patchConnector],
  ["GET", "/api/sandbox/:id", null, browse],
  ["GET", "/api/memories", null, (r) => newestFirst(db.memories.all()).filter((m) => !r.query.subject_key || m.subject_key === r.query.subject_key).slice(0, Number(r.query.limit ?? 200))],
  ["DELETE", "/api/memories/:id", "admin", forgetMemory],
  ["GET", "/api/tools", null, () => TOOLS],
  ["GET", "/api/models", null, () => DEMO_MODELS],
];
