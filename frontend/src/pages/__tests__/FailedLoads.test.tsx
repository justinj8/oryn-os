import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { setAuth } from "@/api/client";
import { ActivityButton, StatusButton } from "@/components/chrome/Popovers";
import Agents from "@/pages/Agents";
import Calendar from "@/pages/Calendar";
import Connectors from "@/pages/Connectors";
import Runs from "@/pages/Runs";
import Schedules from "@/pages/Schedules";
import Settings from "@/pages/Settings";
import Workflows from "@/pages/Workflows";
import { renderWithApp } from "@/test/render";

const signInAs = (role: string) =>
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));

/** These answers, and nothing else gets through. */
function only(answers: Record<string, unknown>) {
  vi.mocked(fetch).mockImplementation((input, init) => {
    const found = answers[`${init?.method ?? "GET"} ${String(input).split("?")[0]}`];
    return Promise.resolve(found ? new Response(JSON.stringify(found)) : new Response(JSON.stringify({ detail: "The database is busy" }), { status: 503 }));
  });
}

beforeEach(() => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  signInAs("operator");
  setAuth({ token: "tok", tenantId: "t1" });
  vi.spyOn(globalThis, "fetch").mockImplementation(() => Promise.resolve(new Response("<html>Bad gateway</html>", { status: 502 })));
});

const pages: [string, ReactElement, RegExp, RegExp][] = [
  ["runs", <Runs />, /The runs didn't load/, /No runs/],
  ["schedules", <Schedules />, /The scheduled tasks didn't load/, /Nothing scheduled yet/],
  ["calendar", <Calendar />, /The calendar didn't load/, /Nothing in the next two weeks/],
  ["connectors", <Connectors />, /The connectors didn't load/, /No contacts yet/],
  ["workflows", <Workflows />, /The workflows didn't load/, /No workflows yet/],
  ["agents", <Agents />, /The agents didn't load/, /No memories yet/],
];
test.each(pages)("when %s can't load, the page says so and offers another try", async (_, page, failed, empty) => {
  if (failed.source.includes("calendar")) vi.stubGlobal("innerWidth", 390); // the agenda
  renderWithApp(page);
  expect(await screen.findByText(failed)).toBeInTheDocument();
  expect(screen.queryByText(empty)).not.toBeInTheDocument();
  const before = vi.mocked(fetch).mock.calls.length;
  await act(async () => userEvent.click(screen.getAllByRole("button", { name: "Try again" })[0]));
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.length).toBeGreaterThan(before));
  vi.unstubAllGlobals();
});

test("the activity and status menus never report calm when they couldn't ask", async () => {
  renderWithApp(
    <>
      <ActivityButton />
      <StatusButton />
    </>,
  );
  await act(() => userEvent.click(screen.getByRole("button", { name: "Activity" })));
  expect(await screen.findByText(/Activity didn't load/)).toBeInTheDocument();
  expect(screen.queryByText("Nothing to report")).not.toBeInTheDocument();
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "System status: Can't check systems" })));
  expect(await screen.findByText(/couldn't be reached/)).toBeInTheDocument();
});

const agent = { id: "a1", key: "sales", name: "Sales", role: "sales", description: "", enabled: true, autonomy: "act_with_approval", allowed_tools: [], fallback_models: [], paused_at: null, model: "m", updated_at: "2026-12-26T00:00:00Z" };

test("an agent whose uses and memories can't be read isn't said to have none", async () => {
  only({ "GET /api/agents": [agent] });
  renderWithApp(<Agents />);
  for (const [section, failed] of [["Used by", /What uses it didn't load/], ["What agents remember", /The memories didn't load/]] as const) {
    const part = within((await screen.findByRole("heading", { name: section })).closest("section")!);
    expect(await part.findByText(failed)).toBeInTheDocument();
    expect(part.getByRole("button", { name: "Try again" })).toBeInTheDocument();
    expect(part.queryByText(/calls it yet|No memories yet|0 facts/)).not.toBeInTheDocument();
  }
});

test("API keys and invites that can't be read are not left out in silence", async () => {
  signInAs("owner");
  only({ "GET /api/members": [] });
  renderWithApp(<Settings />, "/settings");
  expect(await screen.findByText(/The API keys didn't load/)).toBeInTheDocument();
  expect(await screen.findByText(/The open invites didn't load/)).toBeInTheDocument();
});

const workflow = { id: "w1", name: "New lead", trigger_event: "lead.created", enabled: true, archived_at: null, current_version: 1, runs_total: 0, updated_at: "2026-12-26T00:00:00Z" };
const failing: [string, ReactElement, Record<string, unknown>, string, string][] = [
  ["turning a workflow off", <Workflows />, { "GET /api/workflows": [workflow] }, "switch", "New lead is on"],
  ["revoking a key", <Settings />, { "GET /api/api-keys": [{ id: "k1", name: "CRM", prefix: "ab", revoked_at: null, last_used_at: null }] }, "button", "Revoke"],
  ["forgetting something", <Agents />, { "GET /api/agents": [agent], "GET /api/memories": [{ id: "m1", content: "Prefers email", subject_key: "contact:x", created_at: "2026-12-26T00:00:00Z" }] }, "button", "Forget this"],
];
test.each(failing)("when %s fails, the person is told", async (_, page, answers, role, name) => {
  signInAs("owner");
  only(answers);
  renderWithApp(page);
  const control = await screen.findByRole(role, { name });
  await act(() => userEvent.click(control));
  expect(await screen.findByText("The database is busy", { selector: '[role="alert"], [role="status"], [role="alert"] *, [role="status"] *' })).toBeInTheDocument();
});
