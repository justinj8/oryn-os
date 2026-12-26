import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth, type S } from "@/api/client";
import Runs from "@/pages/Runs";
import Schedules from "@/pages/Schedules";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

const NEXT = "2027-01-04T08:30:00Z";
const sweep = {
  id: "s1",
  name: "Morning invoice sweep",
  enabled: true,
  target: "agent_task",
  workflow_id: null,
  workflow_name: null,
  payload: {},
  agent_role: "ops",
  goal: "Chase overdue invoices",
  model: null,
  on_failure: null,
  cadence: { kind: "daily", times: ["08:30"] },
  description: "Every day at 08:30",
  timezone: "UTC",
  starts_at: null,
  ends_at: null,
  max_runs: null,
  overlap: "skip",
  catch_up: true,
  jitter_seconds: 0,
  require_approval: false,
  approval_role: "operator",
  skip_occurrences: [],
  run_count: 3,
  last_fired_at: null,
  last_run_id: null,
  last_outcome: null,
  next_runs: [NEXT],
  created_at: NEXT,
};

/** A little server: the schedule can be paused, resumed, and refuses to be deleted when told to. */
function serve(over: Partial<S["ScheduleOut"]> = {}, refuse?: string) {
  let s = { ...sweep, ...over };
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const { pathname } = new URL(String(input), "http://t");
    const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
    if (refuse && init?.method === "DELETE") return json({ detail: refuse }, 409);
    if (pathname.endsWith("/pause")) return json((s = { ...s, enabled: false, next_runs: [] }));
    if (pathname.endsWith("/resume")) return json((s = { ...s, enabled: true, next_runs: [NEXT] }));
    if (pathname.endsWith("/run-now")) return json({ run_id: null });
    if (pathname === "/api/schedules") return json([s]);
    if (pathname.startsWith("/api/schedules/s1")) return json(s);
    return json(pathname.endsWith("/defaults") ? { timezone: "UTC" } : pathname.endsWith("/preview") ? { description: s.description, next_runs: [], errors: [] } : []);
  });
}
const sent = (spy: ReturnType<typeof serve>, path: string) => spy.mock.calls.filter(([u, init]) => init?.method === "POST" && String(u).includes(path));

function openSchedule() {
  renderWithApp(
    <Routes>
      <Route path="/schedules/:scheduleId" element={<Schedules />} />
      <Route path="*" element={<p>elsewhere</p>} />
    </Routes>,
    "/schedules/s1",
  );
}

test("an operator can run a schedule now and skip its next run, but not change it", async () => {
  signInAs("operator");
  const spy = serve();
  openSchedule();
  const run = await screen.findByRole("button", { name: "Run now" });
  expect(run).toBeEnabled();
  await act(() => userEvent.click(run));
  await waitFor(() => expect(sent(spy, "/s1/run-now")).toHaveLength(1));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Skip this one" })));
  await waitFor(() => expect(sent(spy, "/s1/skip")).toHaveLength(1));
  expect(screen.getByLabelText("Name")).toBeDisabled();
  expect(screen.queryByRole("button", { name: "Delete" })).not.toBeInTheDocument();
});

test("an operator can pause a schedule and resume it", async () => {
  signInAs("operator");
  const spy = serve();
  openSchedule();
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Pause" })));
  expect(await screen.findByText(/Paused\. Nothing runs until someone resumes it/)).toBeInTheDocument();
  expect(sent(spy, "/s1/pause")).toHaveLength(1);
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Resume" })));
  expect(await screen.findByRole("button", { name: "Pause" })).toBeInTheDocument();
  expect(sent(spy, "/s1/resume")).toHaveLength(1);
});

test("a schedule whose workflow is off says so, links to it, and can't be run", async () => {
  signInAs("operator");
  const spy = serve({ target: "workflow", workflow_id: "w1", workflow_name: "Monday sweep", workflow_state: "off", next_runs: [], last_fired_at: new Date().toISOString(), last_outcome: "workflow_off" });
  openSchedule();
  const run = await screen.findByRole("button", { name: "Run now" });
  expect(run).toBeDisabled();
  expect(run).toHaveAccessibleDescription("Nothing runs while the workflow “Monday sweep” is off.");
  expect(screen.getByRole("link", { name: "Open the workflow" })).toHaveAttribute("href", "/workflows/w1");
  expect(screen.getByText(/didn't run: its workflow is turned off/)).toBeInTheDocument();
  expect(screen.queryByText("No more runs.")).not.toBeInTheDocument();
  await act(() => userEvent.click(run));
  expect(sent(spy, "/run-now")).toHaveLength(0);
});

test("a schedule put away with its workflow still opens from its address, and one that is gone says so", async () => {
  signInAs("operator");
  serve({ id: "s1x", target: "workflow", workflow_id: "w1", workflow_name: "Monday sweep", workflow_state: "archived", next_runs: [] });
  openSchedule();
  expect(await screen.findByText(/Nothing runs while the workflow “Monday sweep” is archived\./)).toBeInTheDocument();
  vi.mocked(globalThis.fetch).mockImplementation((input) =>
    Promise.resolve(String(input).endsWith("/s2") ? new Response(JSON.stringify({ detail: "scheduled task not found" }), { status: 404 }) : new Response("[]", { status: 200 })),
  );
  renderWithApp(
    <Routes>
      <Route path="/schedules/:scheduleId" element={<Schedules />} />
    </Routes>,
    "/schedules/s2",
  );
  expect(await screen.findByText("This scheduled task doesn't exist any more.")).toBeInTheDocument();
});

test("saving a schedule never undoes someone else's pause", async () => {
  signInAs("admin");
  const spy = serve();
  openSchedule();
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Pause" })));
  await screen.findByRole("button", { name: "Resume" });
  await act(() => userEvent.click(screen.getByRole("button", { name: "Save changes" })));
  await waitFor(() => expect(spy.mock.calls.some(([, i]) => i?.method === "PATCH")).toBe(true));
  const patch = JSON.parse(String(spy.mock.calls.find(([, i]) => i?.method === "PATCH")![1]!.body));
  expect(patch).not.toHaveProperty("enabled");
});

test("a schedule that can't be deleted says so", async () => {
  signInAs("admin");
  serve({}, "This schedule is in use.");
  vi.spyOn(window, "confirm").mockReturnValue(true);
  openSchedule();
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Delete" })));
  expect(await screen.findByText("This schedule is in use.")).toBeInTheDocument();
});

test("a viewer is offered none of it", async () => {
  signInAs("viewer");
  serve();
  openSchedule();
  await screen.findByLabelText("Name");
  for (const name of ["Run now", "Pause", "Skip this one", "Delete"]) expect(screen.queryByRole("button", { name })).not.toBeInTheDocument();
});

test("the runs list leads with what went wrong, and an empty search names what was searched", async () => {
  signInAs("operator");
  vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
    const { pathname } = new URL(String(input), "http://t");
    return Promise.resolve(new Response(JSON.stringify(pathname.endsWith("/counts") ? { all: 0 } : { items: [], next_cursor: null }), { status: 200, headers: { "content-type": "application/json" } }));
  });
  renderWithApp(<Runs />, "/runs?status=failed&q=ann%20lee");
  const chips = within(screen.getByRole("radiogroup", { name: "Filter by status" })).getAllByRole("radio");
  expect(chips.map((c) => c.textContent).slice(0, 3)).toEqual(["All", "Failed", "Escalated"]);
  expect(await screen.findByText("No failed runs match “ann lee”")).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "Search every status" })));
  expect(await screen.findByText("No runs match “ann lee”")).toBeInTheDocument();
});
