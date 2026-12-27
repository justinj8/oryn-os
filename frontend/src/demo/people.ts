/** Signing in, and who is in the workspace: members, invites, passwords and API keys (backend/oryn/api/routes/auth.py, admin.py). */
import type { S } from "@/api/client";
import type { Req, Route } from "./router";
import { DemoError, TENANT, audit, db, me, newestFirst, now, nowMs, omit, rank, signIn, uuid, type Invite, type Member, type Role } from "./world";

const INVITE_LIFE_MS = 7 * 86_400_000;
const MIN_PASSWORD = 10;
const a = (role: string) => `${/^[aeiou]/.test(role) ? "an" : "a"} ${role}`;
const clean = (email: unknown) => String(email ?? "").trim().toLowerCase();

// ---- signing in ---------------------------------------------------------------------------------------

/** What is kept of a password someone typed here: enough to recognise it, never the password. */
async function scramble(password: string, salt = uuid()): Promise<string> {
  if (!crypto.subtle) throw new DemoError(409, "This browser can't keep a password safely on this page, so nothing was changed.");
  const text = new TextEncoder();
  const key = await crypto.subtle.importKey("raw", text.encode(password), "PBKDF2", false, ["deriveBits"]);
  const bits = await crypto.subtle.deriveBits({ name: "PBKDF2", hash: "SHA-256", salt: text.encode(salt), iterations: 100_000 }, key, 256);
  return `${salt}:${[...new Uint8Array(bits)].map((b) => b.toString(16).padStart(2, "0")).join("")}`;
}
/** The demo accounts open with any password until someone gives them one. */
const matches = async (m: Member, password: unknown) => !m.password || m.password === (await scramble(String(password ?? ""), m.password.split(":")[0]));

function session(m: Member): S["SessionOut"] {
  const user = { id: m.id, email: m.email, name: m.name };
  signIn({ ...user, role: m.role });
  return { access_token: `demo-${uuid()}`, user, memberships: [{ ...TENANT, role: m.role }] };
}

function signedIn(): Member {
  const m = db.members.get(me().id);
  if (!m) throw new DemoError(401, "Sign in again.");
  return m;
}

async function login({ body }: Req): Promise<S["SessionOut"]> {
  const m = db.members.all().find((x) => x.email === clean(body.email));
  if (!m) throw new DemoError(401, "Use one of the demo accounts listed on this page.");
  if (!(await matches(m, body.password))) throw new DemoError(401, "This account was given a new password in this demo. Use that one, or sign in as someone else and reset the demo in Settings.");
  if (m.left) throw new DemoError(401, `${m.name} was removed from ${TENANT.name}. Sign in as an admin to invite them again.`);
  return session(m);
}

async function changePassword({ body }: Req): Promise<S["PasswordOut"]> {
  const m = signedIn();
  const next = String(body.new_password ?? "");
  if (!(await matches(m, body.current_password))) throw new DemoError(400, "That isn't your current password.");
  if (next.length < MIN_PASSWORD) throw new DemoError(422, `Use a password of at least ${MIN_PASSWORD} characters.`);
  if (next === body.current_password) throw new DemoError(422, "Choose a password that's different from your current one.");
  db.members.put({ ...m, password: await scramble(next) });
  audit("password.changed", "user", m.id);
  return { access_token: `demo-${uuid()}` };
}

// ---- members --------------------------------------------------------------------------------------------

const memberOut = (m: Member): S["MemberOut"] => omit(m, "id", "left", "password");
const present = () => db.members.all().filter((m) => !m.left);

/** The person to change or remove: nobody acts on themselves or on someone above them. */
function inReach(id: string): Member {
  if (id === me().id) throw new DemoError(400, "You can't change or remove yourself. Ask another owner.");
  const m = present().find((x) => x.id === id);
  if (!m) throw new DemoError(404, "This person isn't in the workspace any more.");
  reach(m.role, `Only ${a(m.role)} can change or remove ${a(m.role)}.`);
  return m;
}
function reach(theirs: string, why: string) {
  if (rank(me().role) < rank(theirs)) throw new DemoError(403, why);
}

/** Withdraws the open invites this person made that they could no longer make (a null role: they have left). */
function revokeBeyond(id: string, role: Role | null) {
  for (const i of open().filter((x) => x.created_by === id)) if (!role || rank(role) < rank("admin") || rank(role) < rank(i.role)) withdraw(i);
}

function changeRole({ id, body }: Req): S["MemberOut"] {
  const m = inReach(id);
  const role = body.role as Role;
  reach(role, "You can only give roles up to your own.");
  if (role !== m.role) {
    revokeBeyond(id, role);
    audit("member.role_changed", "user", id, { role: m.role }, { role });
  }
  return memberOut(db.members.put({ ...m, role }));
}

function removeMember({ id }: Req) {
  const m = inReach(id);
  revokeBeyond(id, null);
  audit("member.removed", "user", id, { role: m.role });
  db.members.put({ ...m, left: true });
}

// ---- invites --------------------------------------------------------------------------------------------

/** Links nobody has used or withdrawn yet. */
const open = () => db.invites.all().filter((i) => !i.accepted_at && !i.revoked_at);
const facts = (i: Invite) => ({ email: i.email, role: i.role });
const inviteOut = (i: Invite): S["InviteOut"] => ({ id: i.id, email: i.email, role: i.role, invited_by: db.members.get(i.created_by)?.name ?? null, created_at: i.created_at, expires_at: i.expires_at });
function withdraw(i: Invite) {
  db.invites.put({ ...i, revoked_at: now() });
  audit("invite.revoked", "invite", i.id, facts(i));
}

function invite({ body }: Req): S["InviteCreated"] {
  const [email, role] = [clean(body.email), body.role as Role];
  if (!/^[^@\s,;<>]+@[^@\s,;<>.]+(\.[^@\s,;<>.]+)+$/.test(email)) throw new DemoError(422, "That isn't an email address.");
  reach(role, "You can only invite people up to your own role.");
  if (present().some((m) => m.email === email)) throw new DemoError(409, `${email} is already in this workspace.`);
  const old = open().filter((i) => i.email === email);
  for (const i of old) reach(i.role, `There's already an open invite for ${email} that only an owner can replace.`);
  for (const i of old) db.invites.put({ ...i, revoked_at: now() });
  const made = db.invites.put({ id: uuid(), token: uuid().replace(/-/g, ""), email, role, created_by: me().id, created_at: now(), expires_at: new Date(nowMs() + INVITE_LIFE_MS).toISOString(), accepted_at: null, revoked_at: null });
  audit("invite.created", "invite", made.id, null, facts(made));
  return { ...inviteOut(made), path: `/invite/${made.token}` };
}

function revokeInvite({ id }: Req) {
  const i = db.invites.get(id);
  if (!i) throw new DemoError(404, "invite not found");
  reach(i.role, "Only an owner can revoke an owner's invite.");
  if (i.accepted_at) throw new DemoError(409, `${i.email} has already joined. Remove them instead.`);
  if (!i.revoked_at) withdraw(i);
}

function usable(token: unknown): Invite {
  const i = db.invites.all().find((x) => x.token === token);
  if (!i) throw new DemoError(404, "This demo keeps everything in the browser it's used in, so an invite only opens in the browser that made it. In your own Oryn OS it opens anywhere.");
  if (i.accepted_at) throw new DemoError(410, "This invite has already been used. If you used it, sign in.");
  if (i.revoked_at) throw new DemoError(410, "This invite was withdrawn. Ask for a new one.");
  if (i.expires_at <= now()) throw new DemoError(410, "This invite has expired. Ask for a new one.");
  return i;
}
const account = (email: string) => db.members.all().find((m) => m.email === email);

async function accept({ body }: Req): Promise<S["JoinedOut"]> {
  const i = usable(body.token);
  let m = account(i.email);
  const { password } = body;
  if (!password) {
    if (!me().id) throw new DemoError(401, "not authenticated");
    if (me().email !== i.email) throw new DemoError(403, `This invite is for ${i.email}, and you're signed in as ${me().email}. Sign out, then open the link again.`);
  } else if (m) {
    if (!(await matches(m, password))) throw new DemoError(401, "That email and password don't match. Check them and try again.");
  } else {
    const name = String(body.name ?? "").trim();
    if (!name) throw new DemoError(422, "Enter your name.");
    if (String(password).length < MIN_PASSWORD) throw new DemoError(422, `Use a password of at least ${MIN_PASSWORD} characters.`);
    const id = uuid();
    m = { id, user_id: id, email: i.email, name, role: i.role, left: true, password: await scramble(String(password)) };
  }
  db.invites.put({ ...i, accepted_at: now() });
  if (m!.left) {
    m = db.members.put({ ...m!, role: i.role, left: false });
    audit("member.joined", "user", m.id, null, { role: i.role }, m.id);
  }
  return { ...session(m!), tenant_id: TENANT.tenant_id };
}

// ---- API keys -------------------------------------------------------------------------------------------

function addKey({ body }: Req): S["ApiKeyCreated"] {
  const prefix = uuid().slice(0, 8);
  const secret = `oryn_${prefix}_${uuid().replace(/-/g, "")}`;
  const key = db.keys.put({ id: uuid(), name: String(body.name || "Key"), prefix, created_at: now(), last_used_at: null, revoked_at: null });
  audit("api_key.created", "api_key", key.id, null, { name: key.name });
  return { ...key, key: secret };
}

function revokeKey({ id }: Req) {
  const key = db.keys.get(id);
  if (!key) throw new DemoError(404, "api key not found");
  db.keys.put({ ...key, revoked_at: now() });
  audit("api_key.revoked", "api_key", id);
}

export const peopleRoutes: Route[] = [
  ["POST", "/api/auth/login", null, login],
  // Live updates come from the demo itself (hooks/useLiveEvents.ts); a ticket for them opens nothing.
  ["POST", "/api/events/ticket", "viewer", (): S["TicketOut"] => ({ ticket: uuid() })],
  ["GET", "/api/auth/me", null, () => omit(session(signedIn()), "access_token")],
  ["POST", "/api/auth/password", "viewer", changePassword],
  [
    "POST",
    "/api/auth/invites/open",
    null,
    ({ body }): S["InviteView"] => {
      const i = usable(body.token);
      return { workspace: TENANT.name, email: i.email, role: i.role, expires_at: i.expires_at, has_account: !!account(i.email) };
    },
  ],
  ["POST", "/api/auth/invites/accept", null, accept],
  ["GET", "/api/members", null, () => present().sort((x, y) => x.name.localeCompare(y.name)).map(memberOut)],
  ["PATCH", "/api/members/:id", "admin", changeRole],
  ["DELETE", "/api/members/:id", "admin", removeMember],
  ["GET", "/api/invites", "admin", () => newestFirst(open()).map(inviteOut)],
  ["POST", "/api/invites", "admin", invite],
  ["DELETE", "/api/invites/:id", "admin", revokeInvite],
  ["GET", "/api/api-keys", "owner", () => newestFirst(db.keys.all())],
  ["POST", "/api/api-keys", "owner", addKey],
  ["DELETE", "/api/api-keys/:id", "owner", revokeKey],
];
