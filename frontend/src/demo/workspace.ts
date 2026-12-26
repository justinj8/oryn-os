/** Signing in, and the workspace's own things: people, keys, the audit log, connectors, the sandbox's records, memories. */
import type { S } from "@/api/client";
import { DEMO_MODELS } from "./models";
import type { Req, Route } from "./router";
import { DemoError, TENANT, TOOLS, audit, db, me, now, omit, signIn, uuid, type Json, type Role } from "./world";

const newestFirst = <T extends { created_at: string }>(rows: T[]) => rows.sort((a, b) => b.created_at.localeCompare(a.created_at));

function login({ body }: Req): S["SessionOut"] {
  const m = db.members.all().find((x) => x.email === String(body.email ?? "").trim().toLowerCase());
  if (!m) throw new DemoError(401, "Use one of the demo accounts listed on this page.");
  const user = { id: m.id, email: m.email, name: m.name };
  signIn({ ...user, role: m.role });
  return { access_token: "demo", user, memberships: [{ ...TENANT, role: m.role }] };
}

// ---- people and keys --------------------------------------------------------------------------------

const memberOut = (m: S["MemberOut"] & { id: string }): S["MemberOut"] => omit(m, "id");
const members = () => db.members.all().sort((a, b) => a.name.localeCompare(b.name)).map(memberOut);

function invite({ body }: Req) {
  const email = String(body.email ?? "").trim().toLowerCase();
  if (!/^\S+@\S+\.\S+$/.test(email)) throw new DemoError(422, "that isn't an email address");
  if (db.members.all().some((m) => m.email === email)) throw new DemoError(409, "already a member");
  const id = uuid();
  const m = db.members.put({ id, user_id: id, email, name: String(body.name || email.split("@")[0]), role: (body.role as Role) ?? "viewer" });
  audit("member.created", "user", id, null, { role: m.role });
  return memberOut(m);
}

function changeRole({ id, body }: Req) {
  const m = db.members.get(id);
  if (!m) throw new DemoError(404, "member not found");
  if (id === me().id && body.role !== "owner") throw new DemoError(400, "owners cannot demote themselves");
  audit("member.role_changed", "user", id, { role: m.role }, { role: body.role });
  return memberOut(db.members.put({ ...m, role: body.role as Role }));
}

function addKey({ body }: Req): S["ApiKeyCreated"] {
  const secret = `oryn_demo_${uuid().replace(/-/g, "")}`;
  const key = db.keys.put({ id: uuid(), name: String(body.name || "Key"), prefix: secret.slice(0, 14), created_at: now(), last_used_at: null, revoked_at: null });
  audit("api_key.created", "api_key", key.id, null, { name: key.name });
  return { ...key, key: secret };
}

function revokeKey({ id }: Req) {
  const key = db.keys.get(id);
  if (!key) throw new DemoError(404, "api key not found");
  db.keys.put({ ...key, revoked_at: now() });
  audit("api_key.revoked", "api_key", id);
}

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
  return { items: rows.slice(from, from + Number(query.limit ?? 50)), total: rows.length };
}

function forgetMemory({ id }: Req) {
  const m = db.memories.get(id);
  if (!m) throw new DemoError(404, "memory not found");
  audit("memory.deleted", "memory", id, { content: m.content });
  db.memories.remove(id);
}

export const workspaceRoutes: Route[] = [
  ["POST", "/api/auth/login", null, login],
  ["GET", "/api/members", null, members],
  ["POST", "/api/members", "owner", invite],
  ["PATCH", "/api/members/:id", "owner", changeRole],
  ["GET", "/api/api-keys", "owner", () => newestFirst(db.keys.all())],
  ["POST", "/api/api-keys", "owner", addKey],
  ["DELETE", "/api/api-keys/:id", "owner", revokeKey],
  ["GET", "/api/audit", "admin", (r) => newestFirst(db.audit.all()).slice(0, Number(r.query.limit ?? 100))],
  ["GET", "/api/connectors", null, () => db.connectors.all()],
  ["PATCH", "/api/connectors/:id", "admin", patchConnector],
  ["GET", "/api/sandbox/:id", null, browse],
  ["GET", "/api/memories", null, (r) => newestFirst(db.memories.all()).filter((m) => !r.query.subject_key || m.subject_key === r.query.subject_key).slice(0, Number(r.query.limit ?? 200))],
  ["DELETE", "/api/memories/:id", "admin", forgetMemory],
  ["GET", "/api/tools", null, () => TOOLS],
  ["GET", "/api/models", null, () => DEMO_MODELS],
];
