import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { api } from "@/api/client";
import { AuthProvider, useAuth } from "@/auth/AuthProvider";

const session = {
  access_token: "tok-123",
  user: { id: "u1", email: "owner@northwind.test", name: "Olivia Owner" },
  memberships: [
    { tenant_id: "t-north", slug: "northwind", name: "Northwind HVAC", role: "owner" },
    { tenant_id: "t-bright", slug: "brightsmile", name: "Brightsmile Dental", role: "viewer" },
  ],
};

function json(body: unknown, status = 200) {
  return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
}

let qc: QueryClient;
beforeEach(() => (qc = new QueryClient()));
const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={qc}>
    <AuthProvider>{children}</AuthProvider>
  </QueryClientProvider>
);

/** Signed in as Olivia, with something of theirs already loaded. */
async function signedIn() {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await act(() => result.current.login("owner@northwind.test", "oryn-demo"));
  qc.setQueryData(["run", "r1"], { title: "Refund for Dana Whitfield" });
  return { fetchMock, result };
}
const loaded = () => qc.getQueryData(["run", "r1"]) !== undefined;
/** What another tab wrote, and this one being told about it. */
function otherTab(saved: { token: string | null; session?: unknown; tenant?: string }) {
  if (saved.tenant) localStorage.setItem("oryn.tenant", saved.tenant);
  if (saved.session) localStorage.setItem("oryn.session", JSON.stringify(saved.session));
  if (saved.token) localStorage.setItem("oryn.token", saved.token);
  else ["oryn.token", "oryn.tenant", "oryn.session"].forEach((k) => localStorage.removeItem(k));
}
const told = () => act(() => void window.dispatchEvent(new StorageEvent("storage", { key: "oryn.token" })));

test("login stores token and memberships and selects the first tenant", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await act(() => result.current.login("owner@northwind.test", "oryn-demo"));
  expect(result.current.user?.name).toBe("Olivia Owner");
  expect(result.current.tenant?.slug).toBe("northwind");
  expect(result.current.role).toBe("owner");
  expect(localStorage.getItem("oryn.token")).toBe("tok-123");
});

test("setTenant persists and is sent as X-Tenant-Id", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await act(() => result.current.login("owner@northwind.test", "oryn-demo"));
  act(() => result.current.setTenant("t-bright"));
  expect(localStorage.getItem("oryn.tenant")).toBe("t-bright");
  expect(result.current.role).toBe("viewer");
  fetchMock.mockImplementation(() => json([]));
  await api.get("/api/agents");
  const headers = new Headers(fetchMock.mock.calls.at(-1)![1]!.headers);
  expect(headers.get("X-Tenant-Id")).toBe("t-bright");
  expect(headers.get("Authorization")).toBe("Bearer tok-123");
});

test("a 401 logs the user out", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await act(() => result.current.login("owner@northwind.test", "oryn-demo"));
  fetchMock.mockImplementation(() => json({ detail: "invalid token" }, 401));
  await expect(api.get("/api/agents")).rejects.toThrow();
  await waitFor(() => expect(result.current.user).toBeNull());
  expect(localStorage.getItem("oryn.token")).toBeNull();
});

test("login failure surfaces the API message", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => json({ detail: "invalid email or password" }, 401));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await expect(act(() => result.current.login("x@y.z", "nope"))).rejects.toThrow("invalid email or password");
});

test("a token refused here is replaced by the one another tab saved, instead of signing everyone out", async () => {
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await act(() => result.current.login("owner@northwind.test", "oryn-demo"));
  localStorage.setItem("oryn.token", "from-the-other-tab");
  fetchMock.mockImplementation(() => json({ detail: "your password was changed, so sign in again" }, 401));
  await expect(api.get("/api/agents")).rejects.toThrow();
  await waitFor(() => expect(result.current.token).toBe("from-the-other-tab"));
  expect(result.current.user?.name).toBe("Olivia Owner");
  await expect(api.get("/api/agents")).rejects.toThrow();
  await waitFor(() => expect(result.current.user).toBeNull());
});

test("a role changed since the last visit shows as soon as the app loads", async () => {
  vi.spyOn(globalThis, "fetch").mockImplementation(() => json(session));
  const first = renderHook(() => useAuth(), { wrapper });
  await act(() => first.result.current.login("owner@northwind.test", "oryn-demo"));
  first.unmount();
  const fewer = { ...session, access_token: "", memberships: [{ ...session.memberships[1], role: "admin" }] };
  vi.spyOn(globalThis, "fetch").mockImplementation(() => json(fewer));
  const { result } = renderHook(() => useAuth(), { wrapper });
  await waitFor(() => expect(result.current.tenant?.slug).toBe("brightsmile"));
  expect(result.current.role).toBe("admin");
  expect(localStorage.getItem("oryn.token")).toBe("tok-123");
});

test("signing out, signing in and a session that ended all forget what was loaded", async () => {
  const { fetchMock, result } = await signedIn();
  act(() => result.current.logout());
  expect(loaded()).toBe(false);

  qc.setQueryData(["run", "r1"], {});
  act(() => result.current.begin(session as never));
  expect(loaded()).toBe(false);

  qc.setQueryData(["run", "r1"], {});
  fetchMock.mockImplementation(() => json({ detail: "invalid token" }, 401));
  await act(() => api.get("/api/agents").catch(() => {}));
  expect(result.current.user).toBeNull();
  expect(loaded()).toBe(false);
});

test("signing out in one tab signs out the others, and forgets what they had loaded", async () => {
  const { result } = await signedIn();
  otherTab({ token: null });
  told();
  expect(result.current.user).toBeNull();
  expect(loaded()).toBe(false);
});

test("signing in as someone else in one tab does so in the others, with nothing left of the last person", async () => {
  const { result } = await signedIn();
  const bea = { user: { id: "u2", email: "bea@x.test", name: "Bea" }, memberships: [{ ...session.memberships[1] }] };
  otherTab({ token: "bea", session: bea, tenant: "t-bright" });
  told();
  expect(result.current.user?.name).toBe("Bea");
  expect(result.current.tenant?.slug).toBe("brightsmile");
  expect(loaded()).toBe(false);
});

test("a new password in another tab changes nothing here but the token", async () => {
  const { result } = await signedIn();
  otherTab({ token: "new", session: { user: session.user, memberships: session.memberships }, tenant: "t-bright" });
  told();
  expect(result.current.token).toBe("new");
  expect(result.current.tenant?.slug).toBe("northwind"); // the other tab may be in another workspace
  expect(loaded()).toBe(true);
});

test("a password changed in another tab keeps this one signed in, however many requests were on their way", async () => {
  const { fetchMock, result } = await signedIn();
  let n = 0;
  fetchMock.mockImplementation(async (_url, init) => {
    const sent = new Headers(init!.headers).get("Authorization");
    await new Promise((r) => setTimeout(r, 15 * ++n));
    return sent === "Bearer new" ? json([]) : json({ detail: "your password was changed, so sign in again" }, 401);
  });
  localStorage.setItem("oryn.token", "new");
  // Outside act(), so the app settles between two answers as it does in a browser.
  const env = globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean };
  env.IS_REACT_ACT_ENVIRONMENT = false;
  await Promise.allSettled([api.get("/api/approvals"), api.get("/api/runs"), api.get("/api/agents")]);
  env.IS_REACT_ACT_ENVIRONMENT = true;
  expect(result.current.user?.name).toBe("Olivia Owner");
  expect(localStorage.getItem("oryn.token")).toBe("new");
});

test("a request sent before the password changed can't sign the person out after it", async () => {
  const { fetchMock, result } = await signedIn();
  let answer: (r: Response) => void = () => {};
  fetchMock.mockImplementation(() => new Promise((r) => (answer = r)));
  const slow = api.get("/api/system/status").catch(() => {});
  act(() => result.current.renew("new"));
  await act(async () => {
    answer(await json({ detail: "your password was changed, so sign in again" }, 401));
    await slow;
  });
  expect(result.current.user?.name).toBe("Olivia Owner");
  expect(localStorage.getItem("oryn.token")).toBe("new");
});

test("the first check of who is signed in is ignored once they have signed out", async () => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.session", JSON.stringify(session));
  let answer: (r: Response) => void = () => {};
  vi.spyOn(globalThis, "fetch").mockImplementation(() => new Promise((r) => (answer = r)));
  const { result } = renderHook(() => useAuth(), { wrapper });
  act(() => result.current.logout());
  await act(async () => answer(await json(session)));
  expect(localStorage.getItem("oryn.session")).toBeNull();
});
