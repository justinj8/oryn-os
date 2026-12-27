import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import Settings from "@/pages/Settings";
import { renderWithApp } from "@/test/render";

const TENANT = "t-north";
const PEOPLE = [
  { user_id: "u-owner", email: "olivia@x.test", name: "Olivia", role: "owner" },
  { user_id: "u-admin", email: "ada@x.test", name: "Ada", role: "admin" },
  { user_id: "u-op", email: "pat@x.test", name: "Pat", role: "operator" },
];
const INVITE = { id: "i1", email: "nia@x.test", role: "operator", invited_by: "Olivia", created_at: "2026-12-26T00:00:00Z", expires_at: "2027-01-02T12:00:00Z" };
const entry = (id: string, who: string, what: string) => ({ id, who, what, action: "x.y", created_at: "2026-12-26T00:00:00Z" });

type Call = { method: string; url: string; body: Record<string, unknown> };

/** Signs in as this person and answers their requests. ``routes`` are "METHOD /path" and win over the defaults. */
function signIn(id: string, routes: Record<string, unknown | (() => unknown)> = {}) {
  const me = PEOPLE.find((p) => p.user_id === id)!;
  const memberships = [{ tenant_id: TENANT, slug: "northwind", name: "Northwind HVAC", role: me.role }];
  const session = { user: { id, email: me.email, name: me.name }, memberships };
  localStorage.setItem("oryn.token", "old-token");
  localStorage.setItem("oryn.tenant", TENANT);
  localStorage.setItem("oryn.session", JSON.stringify(session));
  const calls: Call[] = [];
  const answers: Record<string, unknown> = {
    "GET /api/auth/me": { access_token: "", ...session },
    "GET /api/members": PEOPLE,
    "GET /api/invites": [INVITE],
    "GET /api/api-keys": [],
    "GET /api/audit": { items: [], next_cursor: null },
    ...routes,
  };
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const method = init?.method ?? "GET";
    const url = String(input);
    calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : {} });
    const found = answers[`${method} ${url}`] ?? answers[`${method} ${url.split("?")[0]}`];
    if (found instanceof Response) return Promise.resolve(found.clone());
    if (found === undefined) return Promise.resolve(new Response(null, { status: 204 }));
    return Promise.resolve(new Response(JSON.stringify(typeof found === "function" ? found() : found)));
  });
  renderWithApp(<Settings />, "/settings");
  return calls;
}

beforeEach(() => localStorage.clear());

const rowOf = async (name: string) => (await within(await screen.findByRole("list", { name: "People in this workspace" })).findByText(name)).closest("li")!;

test("an admin can act on people up to their own role, and never on themselves", async () => {
  signIn("u-admin");
  const pat = within(await rowOf("Pat"));
  expect(within(pat.getByRole("combobox")).getAllByRole("option").map((o) => o.textContent)).toEqual(["viewer", "operator", "admin"]);
  expect(pat.getByRole("button", { name: "Remove Pat" })).toBeInTheDocument();
  for (const name of ["Olivia", "Ada"]) {
    const row = within(await rowOf(name));
    expect(row.queryByRole("combobox")).toBeNull();
    expect(row.queryByRole("button")).toBeNull();
  }
});

test("someone who isn't an admin sees people but no controls", async () => {
  signIn("u-op");
  expect(within(await rowOf("Ada")).queryByRole("button")).toBeNull();
  expect(screen.queryByText("Invite someone")).toBeNull();
  expect(screen.queryByText("Audit log")).toBeNull();
  expect(screen.getByText("Your password")).toBeInTheDocument();
});

test("removing someone asks first and says what it doesn't do", async () => {
  const calls = signIn("u-owner");
  const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  const button = within(await rowOf("Pat")).getByRole("button", { name: "Remove Pat" });
  fireEvent.click(button);
  expect(ask.mock.calls[0][0]).toMatch(/lose access at once.*API keys they made keep working/);
  expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  fireEvent.click(button);
  await waitFor(() => expect(calls.find((c) => c.method === "DELETE")?.url).toBe("/api/members/u-op"));
});

test("an invite gives a link to pass on, once, and can be revoked", async () => {
  const calls = signIn("u-owner", { "POST /api/invites": { ...INVITE, path: "/invite/one-time" } });
  fireEvent.change(await screen.findByLabelText("Email to invite"), { target: { value: "nia@x.test" } });
  fireEvent.click(screen.getByRole("button", { name: "Create link" }));
  expect(await screen.findByLabelText("Invite link")).toHaveValue(`${window.location.origin}/invite/one-time`);
  expect(screen.getByText(/Oryn doesn't email invites/)).toBeInTheDocument();
  expect(calls.find((c) => c.method === "POST")!.body).toEqual({ email: "nia@x.test", role: "operator" });
  fireEvent.click(screen.getByRole("button", { name: "Revoke the invite for nia@x.test" }));
  await waitFor(() => expect(calls.find((c) => c.method === "DELETE")?.url).toBe("/api/invites/i1"));
  await waitFor(() => expect(screen.queryByLabelText("Invite link")).toBeNull());
});

function changePassword() {
  fireEvent.change(screen.getByLabelText("Current password"), { target: { value: "old-password" } });
  fireEvent.change(screen.getByLabelText(/New password/), { target: { value: "new-password" } });
  fireEvent.click(screen.getByRole("button", { name: "Change password" }));
}

test("changing your password keeps you signed in here", async () => {
  const calls = signIn("u-op", { "POST /api/auth/password": { access_token: "new-token" } });
  changePassword();
  await waitFor(() => expect(localStorage.getItem("oryn.token")).toBe("new-token"));
  expect(calls.find((c) => c.method === "POST")!.body).toEqual({ current_password: "old-password", new_password: "new-password" });
  expect(screen.getByLabelText("Current password")).toHaveValue("");
});

test("a wrong current password is explained and doesn't sign you out", async () => {
  signIn("u-op", { "POST /api/auth/password": new Response(JSON.stringify({ detail: "That isn't your current password." }), { status: 400 }) });
  changePassword();
  expect(await screen.findByText("That isn't your current password.")).toBeInTheDocument();
  expect(localStorage.getItem("oryn.token")).toBe("old-token");
});

test("the audit log reads as sentences, filters, and goes further back", async () => {
  const calls = signIn("u-owner", {
    "GET /api/audit?limit=25": { items: [entry("a1", "Olivia", "removed Sam")], next_cursor: "c1" },
    "GET /api/audit?limit=25&cursor=c1": { items: [entry("a2", "CRM webhook (API key)", "blocked out time: Closed")], next_cursor: null },
    "GET /api/audit?about=people&limit=25": { items: [], next_cursor: null },
  });
  const log = await screen.findByRole("list", { name: "Audit log entries" });
  await waitFor(() => expect(log).toHaveTextContent("Olivia removed Sam"));
  fireEvent.click(screen.getByRole("button", { name: "Show older" }));
  await waitFor(() => expect(log).toHaveTextContent("CRM webhook (API key) blocked out time: Closed"));
  expect(screen.queryByRole("button", { name: "Show older" })).toBeNull();
  fireEvent.change(screen.getByLabelText("Show entries about"), { target: { value: "people" } });
  expect(await screen.findByText("Nothing here yet.")).toBeInTheDocument();
  expect(calls.at(-1)!.url).toBe("/api/audit?about=people&limit=25");
});
