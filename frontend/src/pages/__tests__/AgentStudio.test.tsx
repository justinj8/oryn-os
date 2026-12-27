import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import { keyFrom } from "@/components/agents/form";
import AgentNew from "@/pages/AgentNew";
import Agents from "@/pages/Agents";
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
    const url = new URL(String(input), "http://t");
    const body = handler(url, init);
    if (body instanceof Response) return Promise.resolve(body);
    return Promise.resolve(new Response(JSON.stringify(body ?? {}), { status: 200, headers: { "content-type": "application/json" } }));
  });
}
const sent = (spy: ReturnType<typeof respond>, method: string, path: string) =>
  spy.mock.calls.filter(([u, init]) => init?.method === method && new URL(String(u), "http://t").pathname === path).map(([, init]) => JSON.parse(String(init!.body ?? "{}")));

const TOOLS = [
  { name: "billing.list_overdue", description: "", risk: "low", side_effect: false, connector: "billing" },
  { name: "messaging.send_email", description: "", risk: "medium", side_effect: true, connector: "email" },
  { name: "messaging.send_sms", description: "", risk: "medium", side_effect: true, connector: "sms" },
];
const SALES = {
  id: "a1",
  name: "Sales",
  key: "sales",
  role: "sales",
  description: "Qualifies new leads.",
  channels: [],
  model: "claude-opus-5-5",
  fallback_models: [],
  system_prompt: "",
  allowed_tools: ["crm.*"],
  autonomy: "autonomous",
  max_tokens_per_run: 20000,
  max_cost_usd_per_run: "0.5",
  enabled: true,
  updated_at: new Date().toISOString(),
};
const STATS = { days: 30, runs: 12, finished: 9, failed: 3, asked_a_person: 4, declined: 1, cost_usd: "1.20", avg_cost_usd: "0.1000", last_run_at: new Date().toISOString(), memories: 2, practice_runs: 1 };

function common(url: URL): unknown {
  if (url.pathname === "/api/agents") return [SALES];
  if (url.pathname === "/api/tools") return TOOLS;
  if (url.pathname === "/api/models") return [];
  if (url.pathname === "/api/agents/templates")
    return [{ id: "collections", name: "Collections", role: "ops", description: "Follows up on overdue invoices.", allowed_tools: ["billing.list_overdue"], autonomy: "act_with_approval", instructions: "Never threaten.", example_goal: "Chase it." }];
  return undefined;
}

test("keys are made like the server makes them", () => {
  expect(keyFrom("Collections (west)", [])).toBe("collections_west");
  expect(keyFrom("Sales", ["sales", "sales_2"])).toBe("sales_3");
  expect(keyFrom("24/7 desk", [])).toBe("agent_24_7_desk");
});

test("a described agent is drafted, shows what it assumed, and is created as reviewed", async () => {
  signInAs("admin");
  const spy = respond((url, init) => {
    if (url.pathname === "/api/agents/draft")
      return {
        source: "offline",
        notes: ["Built on Collections because you mentioned 'chase'.", "Added messaging.send_email for email."],
        draft: { name: "Dunning", key: "dunning", description: "Chases overdue invoices.", role: "ops", system_prompt: "Never threaten.", allowed_tools: ["billing.list_overdue", "messaging.send_email"], autonomy: "act_with_approval", max_tokens_per_run: 20000, max_cost_usd_per_run: "1.25", model: null, template: "collections" },
      };
    if (url.pathname === "/api/agents" && init?.method === "POST") return { ...SALES, id: "a9", name: "Dunning", key: "dunning" };
    return common(url);
  });
  renderWithApp(
    <Routes>
      <Route path="/agents/new" element={<AgentNew />} />
      <Route path="/agents/:agentId" element={<p>made it</p>} />
    </Routes>,
    "/agents/new",
  );
  await act(() => userEvent.type(screen.getByLabelText("Describe the agent"), "An agent called Dunning that chases overdue invoices by email"));
  await act(() => userEvent.click(screen.getByRole("button", { name: /Draft it/ })));
  expect(await screen.findByText("What the draft assumed")).toBeInTheDocument();
  expect(screen.getByText("Added messaging.send_email for email.")).toBeInTheDocument();
  expect(screen.getByLabelText(/^Key/)).toHaveValue("dunning");
  expect(screen.getByRole("checkbox", { name: /messaging\.send_email/ })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: /messaging\.send_sms/ })).not.toBeChecked();

  await act(() => userEvent.click(screen.getByRole("checkbox", { name: /messaging\.send_sms/ })));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Create agent" })));
  await waitFor(() => expect(sent(spy, "POST", "/api/agents")).toHaveLength(1));
  expect(sent(spy, "POST", "/api/agents")[0]).toMatchObject({
    name: "Dunning",
    key: "dunning",
    role: "ops",
    model: null,
    max_cost_usd_per_run: "1.25",
    allowed_tools: ["billing.list_overdue", "messaging.send_email", "messaging.send_sms"],
    note: "Drafted from a description",
  });
  expect(await screen.findByText("made it")).toBeInTheDocument();
});

test("a template or a copy fills the form, and a taken key blocks creating", async () => {
  signInAs("admin");
  respond((url) => common(url));
  renderWithApp(<Routes><Route path="/agents/new" element={<AgentNew />} /></Routes>, "/agents/new");
  const fromTemplate = await screen.findByRole("radio", { name: "From a template" });
  await act(() => userEvent.click(fromTemplate));
  const collections = await screen.findByRole("button", { name: /Collections/ });
  await act(() => userEvent.click(collections));
  expect(screen.getByLabelText("Name")).toHaveValue("Collections");
  expect(screen.getByLabelText(/^Key/)).toHaveValue("collections");

  await act(() => userEvent.click(screen.getByRole("radio", { name: "Copy an agent" })));
  await act(() => userEvent.selectOptions(screen.getByLabelText("Agent to copy"), "a1"));
  expect(screen.getByLabelText("Name")).toHaveValue("Sales (copy)");
  const key = screen.getByLabelText(/^Key/);
  expect(key).toHaveValue("sales_copy");
  await act(async () => {
    await userEvent.clear(key);
    await userEvent.type(key, "sales");
  });
  expect(screen.getByText("Another agent already has this key.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Create agent" })).toBeDisabled();
});

test("a copy says which agent it came from, so it starts with the same lessons", async () => {
  signInAs("admin");
  const spy = respond((url) => common(url));
  renderWithApp(<Routes><Route path="/agents/new" element={<AgentNew />} /></Routes>, "/agents/new");
  await act(() => userEvent.click(screen.getByRole("radio", { name: "Copy an agent" })));
  await screen.findByRole("option", { name: "Sales" });
  await act(() => userEvent.selectOptions(screen.getByLabelText("Agent to copy"), "a1"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Create agent" })));
  await waitFor(() => expect(sent(spy, "POST", "/api/agents")[0]).toMatchObject({ copied_from: "a1", note: "Copied from Sales" }));
});

test("an agent's page shows its scorecard, history and users, and a practice run shows what it would do", async () => {
  signInAs("admin");
  let polls = 0;
  const spy = respond((url, init) => {
    if (url.pathname === "/api/agents/a1/stats") return STATS;
    if (url.pathname === "/api/agents/a1/usage") return [{ kind: "workflow", id: "w1", name: "New lead workflow", detail: "step qualify" }];
    if (url.pathname === "/api/agents/a1/versions")
      return [
        { version: 2, created_at: new Date().toISOString(), created_by: "Olivia", note: "", changes: ["Asks before acting → Acts on its own"], config: {} },
        { version: 1, created_at: new Date().toISOString(), created_by: null, note: "Set up with the workspace", changes: ["Created"], config: {} },
      ];
    if (url.pathname === "/api/agents/a1/versions/1/restore") return SALES;
    if (url.pathname === "/api/agents/a1/practice" && init?.method === "POST") return { run_id: "r1" };
    if (url.pathname === "/api/runs/r1") return { id: "r1", status: polls++ > 0 ? "completed" : "running", total_cost_usd: "0.0123", outcome_summary: "Booked a consultation." };
    if (url.pathname === "/api/runs/r1/spans")
      return [
        { id: "s1", kind: "tool_call", name: "crm.find_contact", status: "ok", output: { contact: {} } },
        { id: "s2", kind: "decision", name: "practice: would ask an operator to approve crm.apply_discount (a discount of 15% is over the 10% limit)", status: "ok", output: {} },
        { id: "s3", kind: "tool_call", name: "calendar.book", status: "ok", output: { practice: true, performed: false } },
      ];
    return common(url);
  });
  renderWithApp(<Routes><Route path="/agents/:agentId" element={<Agents />} /></Routes>, "/agents/a1");

  const score = await screen.findByRole("region", { name: "Last 30 days" });
  await waitFor(() => expect(within(score).getByText("75%")).toBeInTheDocument());
  expect(within(score).getByText("3 didn't")).toBeInTheDocument();
  expect(await screen.findByRole("link", { name: "New lead workflow" })).toHaveAttribute("href", "/workflows/w1");
  expect(await screen.findByText("Asks before acting → Acts on its own")).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "Restore version 1" })));
  await waitFor(() => expect(spy.mock.calls.some(([u, i]) => String(u).endsWith("/versions/1/restore") && i?.method === "POST")).toBe(true));

  const goal = screen.getByLabelText("Goal");
  await act(() => userEvent.type(goal, "Qualify Dana"));
  await act(() => userEvent.type(screen.getByLabelText(/What came in/), "{{not json"));
  expect(screen.getByText("That isn't a JSON object yet.")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Run a practice" })).toBeDisabled();
  await act(() => userEvent.clear(screen.getByLabelText(/What came in/)));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Run a practice" })));
  expect(sent(spy, "POST", "/api/agents/a1/practice")[0]).toEqual({ goal: "Qualify Dana", details: {} });
  expect(await screen.findByText("Booked a consultation.", {}, { timeout: 4000 })).toBeInTheDocument();
  expect(screen.getByText(/nothing above was sent, booked or changed/)).toBeInTheDocument();
  expect(await screen.findByText(/Would ask an operator to approve crm\.apply_discount/)).toBeInTheDocument();
  const booked = screen.getByText("calendar.book").closest("li")!;
  expect(within(booked).getByText("would do")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open the full trace" })).toHaveAttribute("href", "/runs/r1");
});
