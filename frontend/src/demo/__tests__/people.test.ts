import type { S } from "@/api/client";
import { resetDemo } from "@/demo/server";
import { del, freshDemo, get, patch, post, remember, signIn } from "./helpers";

beforeEach(async () => {
  freshDemo();
  await signIn("owner");
});
afterEach(() => {
  vi.useRealTimers();
  localStorage.clear();
});

const members = () => get<S["MemberOut"][]>("/api/members");
const member = async (role: string) => (await members()).find((m) => m.role === role)!;
const log = async (query = {}) => (await get<S["AuditPage"]>("/api/audit", { limit: 200, ...query })).items.map((e) => `${e.who} ${e.what}`);
const invite = (email: string, role = "operator") => post<S["InviteCreated"]>("/api/invites", { email, role });
const tokenOf = (i: S["InviteCreated"]) => i.path.replace("/invite/", "");
const accept = (body: Record<string, unknown>) => post<S["JoinedOut"]>("/api/auth/invites/accept", body);
const signOut = () => localStorage.removeItem("oryn.session");

test("an invited person opens the link, picks a password, and is one of the team", async () => {
  const made = await invite("Sam.Ortiz@example.com", "operator");
  expect(await get<S["InviteOut"][]>("/api/invites")).toEqual([expect.not.objectContaining({ path: expect.anything(), token: expect.anything() })]);
  signOut();
  const token = tokenOf(made);
  expect(await post("/api/auth/invites/open", { token })).toMatchObject({ workspace: "Northwind HVAC", email: "sam.ortiz@example.com", role: "operator", has_account: false });
  await expect(accept({ token, name: "Sam Ortiz", password: "short" })).rejects.toThrow("at least 10 characters");
  const joined = await accept({ token, name: "Sam Ortiz", password: "long enough one" });
  remember(joined);
  await expect(accept({ token, name: "Sam", password: "long enough one" })).rejects.toThrow("already been used");
  await expect(get("/api/audit")).rejects.toThrow("needs the admin role");
  expect((await members()).map((m) => m.name)).toContain("Sam Ortiz");
  expect(localStorage.getItem("oryn.demo")).not.toContain("long enough one");
  await expect(post("/api/auth/login", { email: "sam.ortiz@example.com", password: "a guess" })).rejects.toThrow("given a new password");
  await signIn("owner");
  expect(await log({ about: "people" })).toEqual(expect.arrayContaining(["Olivia Owner invited sam.ortiz@example.com as an operator", "Sam Ortiz joined as an operator"]));
  expect(await get("/api/invites")).toEqual([]);
});

test("a link that was withdrawn, or made in another browser, says so", async () => {
  const made = await invite("sam.ortiz@example.com");
  await expect(invite("admin@northwind.test")).rejects.toThrow("already in this workspace");
  await del(`/api/invites/${made.id}`);
  signOut();
  await expect(post("/api/auth/invites/open", { token: tokenOf(made) })).rejects.toThrow("This invite was withdrawn");
  await expect(post("/api/auth/invites/open", { token: "nope" })).rejects.toThrow("only opens in the browser that made it");
});

test("roles change and people leave, up to your own role and never yourself", async () => {
  const [owner, admin, viewer] = [await member("owner"), await member("admin"), await member("viewer")];
  await expect(del(`/api/members/${owner.user_id}`)).rejects.toThrow("You can't change or remove yourself");
  expect(await patch(`/api/members/${viewer.user_id}`, { role: "operator" })).toMatchObject({ name: viewer.name, role: "operator" });
  await signIn("admin");
  await expect(patch(`/api/members/${owner.user_id}`, { role: "viewer" })).rejects.toThrow("Only an owner can change or remove an owner.");
  await expect(patch(`/api/members/${viewer.user_id}`, { role: "owner" })).rejects.toThrow("only give roles up to your own");
  const made = await invite("pat@example.com");
  await signIn("owner");
  await del(`/api/members/${admin.user_id}`);
  expect((await members()).some((m) => m.user_id === admin.user_id)).toBe(false);
  expect(await get("/api/invites")).toEqual([]);
  expect((await log()).slice(0, 3)).toEqual(expect.arrayContaining([`Olivia Owner removed ${admin.name}`, "Olivia Owner withdrew the invite for pat@example.com"]));
  await expect(post("/api/auth/login", { email: admin.email, password: "x" })).rejects.toThrow(`${admin.name} was removed from Northwind HVAC`);
  signOut();
  await expect(post("/api/auth/invites/open", { token: tokenOf(made) })).rejects.toThrow("withdrawn");
});

test("a new password is the only one that works afterwards, and Reset clears it", async () => {
  await expect(post("/api/auth/password", { current_password: "x", new_password: "short" })).rejects.toThrow("at least 10 characters");
  await post("/api/auth/password", { current_password: "oryn-demo", new_password: "a better password" });
  await expect(post("/api/auth/password", { current_password: "oryn-demo", new_password: "another password" })).rejects.toThrow("That isn't your current password.");
  await expect(signIn("owner")).rejects.toThrow("given a new password");
  expect(await post("/api/auth/login", { email: "owner@northwind.test", password: "a better password" })).toMatchObject({ user: { name: "Olivia Owner" } });
  resetDemo();
  await signIn("owner");
});

test("someone who joined in a demo that was reset has to sign in again", async () => {
  const token = tokenOf(await invite("sam.ortiz@example.com"));
  await expect(accept({ token })).rejects.toThrow("you're signed in as owner@northwind.test");
  signOut();
  remember(await accept({ token, name: "Sam", password: "long enough one" }));
  resetDemo();
  await expect(get("/api/runs")).rejects.toMatchObject({ status: 401 });
});

test("the log can be read by subject, by person and a page at a time", async () => {
  const first = await get<S["AuditPage"]>("/api/audit", { limit: 10 });
  const next = await get<S["AuditPage"]>("/api/audit", { limit: 10, cursor: first.next_cursor! });
  expect(new Set([...first.items, ...next.items].map((e) => e.id)).size).toBe(20);
  expect(next.items[0].created_at <= first.items[9].created_at).toBe(true);
  for (const about of ["people", "approvals", "agents", "workflows"]) expect((await log({ about })).length).toBeGreaterThan(0);
  const { user_id, name } = await member("operator");
  expect((await log({ who: user_id })).every((line) => line.startsWith(name))).toBe(true);
  // Every entry reads as a sentence: no codes, no gaps where a name should be.
  for (const line of await log()) expect(line).not.toMatch(/undefined|null|\w\.\w+ed\b|Someone|\bit$/);
  expect((await get<S["AuditPage"]>("/api/audit", { limit: 200 })).next_cursor).toBeNull();
});

test("a new API key is shown once, and listed by its start", async () => {
  await signIn("owner");
  const made = await post<S["ApiKeyCreated"]>("/api/api-keys", { name: "Website" });
  expect(made.key).toMatch(new RegExp(`^oryn_${made.prefix}_\\w{20,}$`));
  const [listed] = await get<S["ApiKeyOut"][]>("/api/api-keys");
  expect(listed).toMatchObject({ name: "Website", prefix: made.prefix, last_used_at: null });
  expect(JSON.stringify(listed)).not.toContain(made.key);
});

test("an invite needs one real address", async () => {
  await signIn("owner");
  for (const email of ["a@b", "a,b@example.test", "<a@example.test>", "a@example..test"]) await expect(post("/api/invites", { email, role: "viewer" })).rejects.toMatchObject({ status: 422 });
});
