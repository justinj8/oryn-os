import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import Agents from "@/pages/Agents";
import Overview from "@/pages/Overview";
import Runs from "@/pages/Runs";
import Schedules from "@/pages/Schedules";
import WorkflowBuilder from "@/pages/WorkflowBuilder";
import { renderWithApp } from "@/test/render";

const ago = (minutes: number) => new Date(Date.now() - minutes * 60_000).toISOString();
const agent = (key: string, over: object = {}) => ({
  id: key, name: key.charAt(0).toUpperCase() + key.slice(1), key, role: key, description: "", channels: [], model: "m", fallback_models: [], system_prompt: "", allowed_tools: [],
  autonomy: "autonomous", max_tokens_per_run: 20000, max_cost_usd_per_run: "0.5", enabled: true, paused_at: null, paused_by: null, paused_reason: "", waiting_runs: 0, updated_at: ago(60), ...over,
});
const stopped = { paused_at: ago(5), paused_by: "Priya Shah", paused_reason: "Wrong prices", waiting_runs: 2 };
const run = {
  id: "r1", title: "New lead: Dana Reyes", kind: "workflow", status: "running", workflow_id: "w", started_at: ago(3), ended_at: null, duration_s: null, total_input_tokens: 0,
  total_output_tokens: 0, total_cost_usd: "0", simulated_cost: true, outcome_summary: "Waiting for Sales to be resumed.", error: null, temporal_workflow_id: "wf", route: ["Sales"],
  rerunnable: true, blackboard: {}, approvals: [], outcomes: [], live_state: null,
};
const waitSpan = { id: "s1", parent_span_id: null, agent_id: "sales", kind: "wait", name: "Waiting for Sales to be resumed", status: "running", input: {}, output: null, started_at: ago(2), ended_at: null, attempt: 1 };
const sweep = {
  id: "s1", name: "Morning sweep", enabled: true, target: "agent_task", workflow_id: null, payload: {}, agent_role: "sales", goal: "g", cadence: { kind: "daily", times: ["08:30"] },
  description: "Every day at 08:30", timezone: "UTC", overlap: "skip", catch_up: true, jitter_seconds: 0, require_approval: false, approval_role: "operator", skip_occurrences: [],
  run_count: 1, last_fired_at: ago(30), last_run_id: null, last_outcome: "agent_paused", next_runs: ["2027-01-04T08:30:00Z"], created_at: ago(900),
};

const lead = {
  id: "w1", name: "New lead", trigger_event: "lead.created", enabled: true, archived_at: null, current_version: 1, runs_total: 0, updated_at: ago(60), source_text: "", versions: [], warnings: [], steps: [],
  definition: { name: "New lead", trigger: { event: "lead.created", conditions: [] }, steps: [{ id: "a", type: "agent", role: "sales", goal: "Qualify" }, { id: "both", type: "parallel", branches: [{ id: "b", type: "agent", role: "support", goal: "Say hello" }] }] },
};

let agents: ReturnType<typeof agent>[];
let posts: [string, unknown][];
function show(role: string, path: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
  posts = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const { pathname } = new URL(String(input), "http://t");
    const json = (body: unknown, status = 200) => Promise.resolve(new Response(JSON.stringify(body), { status }));
    if (pathname === "/api/workflows/check") return json({ errors: [], findings: [], explanation: [] });
    if (pathname === "/api/schedules/preview") return json({ description: "", next_runs: [], errors: [] });
    if (init?.method === "POST") {
      const body = JSON.parse(String(init.body));
      posts.push([pathname, body]);
      const [, id, what] = pathname.match(/^\/api\/agents\/(?:(\w+)\/)?(pause|resume)$/) ?? [];
      const change = what === "pause" ? { ...stopped, paused_reason: body.reason } : agent("x", { id: undefined });
      agents = agents.map((a) => (!id || a.id === id ? { ...a, paused_at: change.paused_at as null, paused_by: change.paused_by as null, paused_reason: change.paused_reason } : a));
      return json(id ? agents.find((a) => a.id === id) : agents);
    }
    if (pathname === "/api/agents") return json(agents);
    if (pathname === "/api/workflows/w1") return json(lead);
    if (pathname === "/api/runs") return json({ items: [run], next_cursor: null });
    if (pathname === "/api/runs/r1") return json(run);
    if (pathname === "/api/runs/r1/spans") return json([waitSpan]);
    if (pathname === "/api/schedules") return json([sweep]);
    if (pathname === "/api/metrics/agents") return json([{ agent_id: "sales", name: "Sales", role: "sales", runs: 1, completion_rate: 1, cost_usd: "0", avg_llm_calls: 1 }]);
    if (pathname === "/api/runs/counts") return json({});
    return ["/api/tools", "/api/models", "/api/approvals", "/api/memories", "/api/agents/templates"].includes(pathname) ? json([]) : json({ detail: "not here" }, 404);
  });
  return renderWithApp(
    <Routes>
      <Route path="/" element={<Overview />} />
      <Route path="/agents/:agentId?" element={<Agents />} />
      <Route path="/runs/:runId?" element={<Runs />} />
      <Route path="/schedules/:scheduleId?" element={<Schedules />} />
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    path,
  );
}
const click = (el: HTMLElement) => act(() => userEvent.click(el));
beforeEach(() => {
  agents = [agent("sales"), agent("support")];
});

test("an operator pauses one agent with a reason, sees who and why, and resumes it", async () => {
  show("operator", "/agents/sales");
  await click(await screen.findByRole("button", { name: "Pause" }));
  const ask = within(screen.getByRole("dialog", { name: "Pause Sales?" }));
  expect(ask.getByText(/Anything a person has already approved still happens/)).toBeInTheDocument();
  await act(() => userEvent.type(ask.getByLabelText("Why (optional)"), " Wrong prices "));
  await click(ask.getByRole("button", { name: "Pause Sales" }));
  expect(posts).toEqual([["/api/agents/sales/pause", { reason: "Wrong prices" }]]);
  const note = within(await screen.findByRole("region", { name: "Sales is paused" }));
  expect(note.getByText(/Paused by Priya Shah 5m ago: “Wrong prices”/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /^Sales\s*Paused$/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Pause" })).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /all$/ })).not.toBeInTheDocument(); // all of them is for an admin
  await click(note.getByRole("button", { name: "Resume Sales" }));
  await waitFor(() => expect(screen.queryByRole("region", { name: "Sales is paused" })).not.toBeInTheDocument());
  expect(posts[1][0]).toBe("/api/agents/sales/resume");
});

test("a viewer sees that an agent is paused and what waits for it, without buttons", async () => {
  agents = [agent("sales", stopped), agent("support")];
  show("viewer", "/agents/sales");
  const note = within(await screen.findByRole("region", { name: "Sales is paused" }));
  expect(note.getByText(/2 runs are waiting for it/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Pause|Resume/ })).not.toBeInTheDocument();
});

test("an admin pauses every agent after one question, and resumes them together", async () => {
  show("admin", "/agents");
  await click(await screen.findByRole("button", { name: "Pause all" }));
  expect(posts).toEqual([]);
  await click(within(screen.getByRole("dialog", { name: "Pause all agents?" })).getByRole("button", { name: "Pause all agents" }));
  expect(posts).toEqual([["/api/agents/pause", { reason: "" }]]);
  await click(await screen.findByRole("button", { name: "Resume all" }));
  expect(posts[1][0]).toBe("/api/agents/resume");
  expect(await screen.findByRole("button", { name: "Pause all" })).toBeInTheDocument();
});

test("the overview says who is paused and which runs wait for it", async () => {
  agents = [agent("sales", stopped), agent("support")];
  show("viewer", "/");
  expect(await screen.findByRole("link", { name: "Sales is paused" })).toHaveAttribute("href", "/agents/sales");
  expect(await screen.findByText("Waiting for Sales to be resumed.")).toBeInTheDocument();
  expect(within(await screen.findByRole("row", { name: /^Sales/ })).getByText("Paused")).toBeInTheDocument();
});

test("a waiting run says what it waits for and leads to the agent", async () => {
  show("viewer", "/runs/r1");
  expect(await screen.findByText(/Waiting for Sales to be resumed\. It carries on by itself after that\./)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("link", { name: "Open the agent" })).toHaveAttribute("href", "/agents/sales"));
});

test("a scheduled task for a paused agent says that its runs will wait", async () => {
  agents = [agent("sales", stopped), agent("support")];
  show("viewer", "/schedules/s1");
  expect(await screen.findByText(/Sales is paused\. A run that starts now waits until someone resumes it/)).toBeInTheDocument();
  expect(screen.getByText(/an earlier run is still waiting for a paused agent/)).toBeInTheDocument();
});

test("a workflow says when an agent it uses is paused, in any of its steps", async () => {
  const { unmount } = show("viewer", "/workflows/w1");
  expect(await screen.findByRole("heading", { name: "New lead" })).toBeInTheDocument();
  expect(screen.queryByText(/paused/)).not.toBeInTheDocument();
  unmount();
  agents = [agent("sales"), agent("support", stopped), agent("reporting", stopped)];
  show("viewer", "/workflows/w1");
  expect(await screen.findByText(/^Support is paused\. A run that reaches one of its steps waits there until someone resumes it\./)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open Support" })).toHaveAttribute("href", "/agents/support");
  expect(screen.queryByText(/Reporting/)).not.toBeInTheDocument();
});
