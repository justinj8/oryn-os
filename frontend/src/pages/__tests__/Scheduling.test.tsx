import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import Agents from "@/pages/Agents";
import Calendar from "@/pages/Calendar";
import Schedules from "@/pages/Schedules";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

type Handler = (url: URL, init?: RequestInit) => unknown;
function respond(handler: Handler) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const body = handler(new URL(String(input), "http://t"), init);
    return Promise.resolve(new Response(JSON.stringify(body ?? {}), { status: 200, headers: { "content-type": "application/json" } }));
  });
}
const posts = (spy: ReturnType<typeof respond>, path: string) =>
  spy.mock.calls.filter(([u, init]) => init?.method && init.method !== "GET" && String(u).includes(path)).map(([, init]) => JSON.parse(String(init!.body ?? "{}")));

const today = new Date();
const at = (h: number, m = 0) => new Date(today.getFullYear(), today.getMonth(), today.getDate(), h, m).toISOString();

test("the calendar draws each layer and a scheduled run can be skipped", async () => {
  signInAs("operator");
  const item = { ends_at: null, status: "upcoming", href: "/schedules/s1", run_id: null, approval_id: null, skipped: false, subtitle: "Weekdays at 08:30" };
  const spy = respond((url) =>
    url.pathname === "/api/calendar"
      ? {
          start: at(0),
          end: at(23),
          timezone: "UTC",
          days: [],
          items: [
            { ...item, id: "scheduled:s1:x", kind: "scheduled", title: "Morning invoice sweep", starts_at: at(8, 30), schedule_id: "s1" },
            { ...item, id: "block:b1", kind: "block", title: "Team offsite", starts_at: at(13), ends_at: at(15), href: null, schedule_id: null },
            { ...item, id: "deadline:a1", kind: "deadline", title: "Which invoice?", starts_at: at(11), href: "/approvals/a1", schedule_id: null },
          ],
        }
      : {},
  );
  renderWithApp(<Calendar />);
  const chip = await screen.findByRole("button", { name: /Morning invoice sweep/ });
  expect(screen.getByRole("button", { name: /Team offsite/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Which invoice\?/ })).toBeInTheDocument();
  await act(() => userEvent.click(chip));
  const dialog = screen.getByRole("dialog", { name: "Morning invoice sweep" });
  await act(() => userEvent.click(within(dialog).getByRole("button", { name: "Skip this run" })));
  await waitFor(() => expect(posts(spy, "/api/schedules/s1/skip")).toEqual([{ occurrence: at(8, 30), skip: true }]));

  await act(() => userEvent.click(screen.getByRole("button", { name: "Deadlines" })));
  await waitFor(() => {
    const last = spy.mock.calls.map(([u]) => new URL(String(u), "http://t")).filter((u) => u.pathname === "/api/calendar").pop()!;
    expect(last.searchParams.get("layers")).toBe("scheduled,runs,bookings,timers");
  });
});

test("an empty slot offers to schedule a task or block the time", async () => {
  signInAs("admin");
  const spy = respond((url) => (url.pathname === "/api/calendar" ? { start: at(0), end: at(23), timezone: "UTC", days: [], items: [] } : { id: "b1", overlaps: 0 }));
  renderWithApp(<Calendar />);
  const cell = (await screen.findAllByRole("gridcell"))[0];
  await act(() => userEvent.click(cell));
  const dialog = screen.getByRole("dialog");
  expect(within(dialog).getByRole("button", { name: /Schedule a task here/ })).toBeInTheDocument();
  await act(() => userEvent.click(within(dialog).getByRole("button", { name: "Block" })));
  await waitFor(() => expect(posts(spy, "/api/calendar/blocks")).toHaveLength(1));
  const block = posts(spy, "/api/calendar/blocks")[0];
  expect(new Date(block.ends_at).getTime() - new Date(block.starts_at).getTime()).toBe(3600_000);
});

test("a new scheduled task previews its cadence and saves every option", async () => {
  signInAs("admin");
  const spy = respond((url, init) => {
    if (url.pathname === "/api/schedules/defaults") return { timezone: "America/New_York" };
    if (url.pathname === "/api/schedules/preview") return { description: "Weekdays at 08:30", next_runs: [at(8, 30)], errors: [] };
    if (url.pathname === "/api/schedules" && init?.method === "POST") return { id: "s9", name: "Sweep", next_runs: [], timezone: "UTC" };
    if (url.pathname === "/api/schedules") return [];
    if (url.pathname === "/api/models") return [];
    return [];
  });
  renderWithApp(
    <Routes>
      <Route path="/schedules/new" element={<Schedules />} />
      <Route path="/schedules/:scheduleId" element={<p>saved</p>} />
    </Routes>,
    "/schedules/new",
  );
  const name = await screen.findByLabelText("Name");
  await act(() => userEvent.type(name, "Sweep"));
  await act(() => userEvent.type(screen.getByLabelText("Goal"), "Chase overdue invoices"));
  const times = screen.getByLabelText(/^At \(24-hour/);
  await act(async () => {
    await userEvent.clear(times);
    await userEvent.type(times, "08:30");
  });
  await act(() => userEvent.click(screen.getByRole("button", { name: "Weekdays" })));
  expect(await screen.findByText("Weekdays at 08:30")).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "More options" })));
  await act(() => userEvent.selectOptions(screen.getByLabelText("If the last run is still going"), "allow"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Schedule it" })));
  await waitFor(() => expect(posts(spy, "/api/schedules").filter((b) => b.name)).toHaveLength(1));
  const body = posts(spy, "/api/schedules").find((b) => b.name)!;
  expect(body).toMatchObject({ name: "Sweep", target: "agent_task", agent_role: "ops", goal: "Chase overdue invoices", overlap: "allow", timezone: "America/New_York" });
  expect(body.cadence).toEqual({ kind: "daily", times: ["08:30"], weekdays: [0, 1, 2, 3, 4] });
  expect(await screen.findByText("saved")).toBeInTheDocument();
});

test("an agent's model and fallbacks are chosen from every provider", async () => {
  signInAs("admin");
  const model = (id: string, provider_label: string, label: string) => ({ id, provider: id, provider_label, label, input_usd_per_mtok: "2", output_usd_per_mtok: "10", status: "offline", setting: "KEY", note: "", context_tokens: 1, vision: true, open_weights: false });
  const agent = { id: "a1", name: "Sales", role: "sales", channels: [], model: "claude-opus-5-5", fallback_models: [], system_prompt: "", allowed_tools: [], autonomy: "autonomous", max_tokens_per_run: 20000, max_cost_usd_per_run: "0.5", enabled: true, updated_at: new Date().toISOString() };
  const spy = respond((url) => {
    if (url.pathname === "/api/agents") return [agent];
    if (url.pathname === "/api/models") return [model("claude-opus-5-5", "Anthropic (Claude)", "Claude Opus 5.5"), model("grok-4.7", "xAI (Grok)", "Grok 4.7"), model("open/gpt-oss-20b", "Open-weight models", "gpt-oss 20B")];
    if (url.pathname === "/api/agents/templates") return [];
    if (url.pathname.endsWith("/versions") || url.pathname.endsWith("/usage")) return [];
    if (url.pathname.endsWith("/stats")) return { days: 30, runs: 0, finished: 0, failed: 0, asked_a_person: 0, declined: 0, cost_usd: "0", avg_cost_usd: null, last_run_at: null, memories: 0, practice_runs: 0 };
    if (url.pathname.startsWith("/api/agents/")) return agent;
    return [];
  });
  renderWithApp(<Agents />);
  const add = await screen.findByLabelText("Add a fallback model");
  await waitFor(() => expect(within(add).getByRole("group", { name: "xAI (Grok)" })).toBeInTheDocument());
  await act(() => userEvent.selectOptions(add, "grok-4.7"));
  await act(() => userEvent.selectOptions(screen.getByLabelText("Add a fallback model"), "open/gpt-oss-20b"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Move open/gpt-oss-20b up" })));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Save changes" })));
  await waitFor(() => expect(posts(spy, "/api/agents/a1")[0]).toMatchObject({ model: "claude-opus-5-5", fallback_models: ["open/gpt-oss-20b", "grok-4.7"] }));
});
