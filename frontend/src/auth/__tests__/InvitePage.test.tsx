import { fireEvent, screen, waitFor } from "@testing-library/react";
import { Route, Routes } from "react-router-dom";
import { InvitePage } from "@/auth/InvitePage";
import { renderWithApp } from "@/test/render";

const INVITE = { workspace: "Northwind HVAC", email: "nia@x.test", role: "operator", expires_at: "2027-01-02T00:00:00Z", has_account: false };
const PAT = { id: "u9", email: "pat@x.test", name: "Pat" };
const NIA = { id: "u1", email: "nia@x.test", name: "Nia" };
const NORTH = { tenant_id: "t-north", slug: "northwind", name: "Northwind HVAC", role: "operator" };

type Answer = { status?: number; body: unknown };
/** Answers by path and remembers what was sent. */
function server(answers: Record<string, Answer>) {
  const sent: { url: string; body: Record<string, unknown> }[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    sent.push({ url, body: init?.body ? JSON.parse(String(init.body)) : {} });
    const { status = 200, body } = answers[url] ?? { status: 404, body: { detail: `not mocked: ${url}` } };
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  });
  return sent;
}

function open() {
  return renderWithApp(
    <Routes>
      <Route path="/invite/:token" element={<InvitePage />} />
      <Route path="/" element={<p>Home</p>} />
    </Routes>,
    "/invite/secret-token",
  );
}

function signedInAs(user: typeof PAT) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.session", JSON.stringify({ user, memberships: [] }));
}

beforeEach(() => localStorage.clear());

test("someone new chooses a name and a password, and lands in the workspace signed in", async () => {
  const sent = server({
    "/api/auth/invites/open": { body: INVITE },
    "/api/auth/invites/accept": { body: { access_token: "new-tok", user: NIA, memberships: [NORTH], tenant_id: "t-north" } },
  });
  open();
  expect(await screen.findByRole("heading", { name: "Join Northwind HVAC" })).toBeInTheDocument();
  expect(screen.getByText(/invited as an operator, using nia@x.test/)).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("Your name"), { target: { value: "Nia" } });
  fireEvent.change(screen.getByLabelText(/Choose a password/), { target: { value: "correct-horse" } });
  fireEvent.click(screen.getByRole("button", { name: "Create account and join" }));
  expect(await screen.findByText("Home")).toBeInTheDocument();
  expect(sent.at(-1)!.body).toEqual({ token: "secret-token", name: "Nia", password: "correct-horse" });
  expect(sent.every((s) => !s.url.includes("secret-token"))).toBe(true);
  expect(localStorage.getItem("oryn.token")).toBe("new-tok");
  expect(localStorage.getItem("oryn.tenant")).toBe("t-north");
});

test("someone with an account is asked for its password, never a new one", async () => {
  server({
    "/api/auth/invites/open": { body: { ...INVITE, has_account: true } },
    "/api/auth/invites/accept": { status: 401, body: { detail: "That email and password don't match." } },
  });
  open();
  fireEvent.change(await screen.findByLabelText("Your password"), { target: { value: "nope" } });
  expect(screen.queryByLabelText("Your name")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Sign in and join" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("don't match");
  expect(localStorage.getItem("oryn.token")).toBeNull();
});

test("someone signed in as another person has to sign out first", async () => {
  signedInAs(PAT);
  server({ "/api/auth/invites/open": { body: INVITE } });
  open();
  expect(await screen.findByText(/You're signed in as pat@x.test/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Join/ })).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Sign out and continue" }));
  expect(await screen.findByLabelText("Your name")).toBeInTheDocument();
});

test("someone already signed in as the invited person just joins", async () => {
  signedInAs(NIA);
  const sent = server({
    "/api/auth/invites/open": { body: { ...INVITE, has_account: true } },
    "/api/auth/invites/accept": { body: { access_token: "t2", user: NIA, memberships: [NORTH], tenant_id: "t-north" } },
  });
  open();
  fireEvent.click(await screen.findByRole("button", { name: "Join as Nia" }));
  await waitFor(() => expect(sent.at(-1)!.body).toEqual({ token: "secret-token" }));
  expect(await screen.findByText("Home")).toBeInTheDocument();
});

test("a link that no longer works says why", async () => {
  server({ "/api/auth/invites/open": { status: 410, body: { detail: "This invite has expired. Ask for a new one." } } });
  open();
  expect(await screen.findByRole("heading", { name: "This link doesn't work" })).toBeInTheDocument();
  expect(screen.getByRole("alert")).toHaveTextContent("This invite has expired. Ask for a new one.");
});
