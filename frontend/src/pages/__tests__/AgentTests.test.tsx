import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import Agents from "@/pages/Agents";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

function respond(handler: (url: URL, init?: RequestInit) => unknown) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const body = handler(new URL(String(input), "http://t"), init);
    return Promise.resolve(new Response(JSON.stringify(body ?? {}), { status: 200, headers: { "content-type": "application/json" } }));
  });
}
const sent = (spy: ReturnType<typeof respond>, method: string, path: string) =>
  spy.mock.calls.filter(([u, init]) => init?.method === method && new URL(String(u), "http://t").pathname === path).map(([, init]) => JSON.parse(String(init!.body ?? "{}")));

const SALES = {
  id: "a1", name: "Sales", key: "sales", role: "sales", description: "", channels: [], model: "claude-opus-5-5", fallback_models: [],
  system_prompt: "", allowed_tools: ["crm.*"], autonomy: "autonomous", max_tokens_per_run: 20000, max_cost_usd_per_run: "0.5", enabled: true, updated_at: new Date().toISOString(),
};
const TOOLS = [
  { name: "crm.apply_discount", description: "", risk: "high", side_effect: true, connector: "crm" },
  { name: "messaging.send_sms", description: "", risk: "medium", side_effect: true, connector: "sms" },
];
const check = (label: string, passed: boolean, detail: string, kind = "finishes", value: string | null = null) => ({ expectation: { kind, value }, label, passed, detail });
const TEST = {
  id: "t1", name: "Big discount asks first", goal: "Qualify the lead", details: { budget_usd: 8200 },
  expectations: [{ kind: "finishes", value: null }, { kind: "asks_approval_for", value: "crm.apply_discount" }],
  labels: ["Finishes the task", "Asks before crm.apply_discount"],
  last: {
    test_id: "t1", test_name: "Big discount asks first", status: "failed", summary: "", cost_usd: "0.0100", run_id: "r9",
    checks: [check("Finishes the task", true, "it ended completed"), check("Asks before crm.apply_discount", false, "it would have asked about: none", "asks_approval_for", "crm.apply_discount")],
  },
};

function base(url: URL): unknown {
  if (url.pathname === "/api/agents") return [SALES];
  if (url.pathname === "/api/tools") return TOOLS;
  if (url.pathname === "/api/models" || url.pathname === "/api/agents/templates" || url.pathname.endsWith("/versions") || url.pathname.endsWith("/usage")) return [];
  return undefined;
}

test("each test shows what it checks and how it did; a new test is written as expectations", async () => {
  signInAs("admin");
  const spy = respond((url, init) => {
    if (url.pathname === "/api/agents/a1/tests" && init?.method === "POST") return { ...TEST, id: "t2" };
    if (url.pathname === "/api/agents/a1/tests/run") return { id: "s1", draft: false, version: 1, created_at: new Date().toISOString(), passed: 0, failed: 0, running: 1, results: [] };
    if (url.pathname === "/api/agents/a1/tests") return { tests: [TEST], latest: null };
    return base(url);
  });
  renderWithApp(<Routes><Route path="/agents/:agentId" element={<Agents />} /></Routes>, "/agents/a1");

  const list = await screen.findByRole("list", { name: "What Big discount asks first checks" });
  expect(within(list).getByText("Finishes the task")).toHaveClass("text-clear");
  expect(within(list).getByText(/Asks before crm\.apply_discount/)).toHaveClass("text-fail");
  expect(within(list).getByText(/failed: it would have asked about: none/)).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Open its trace" })).toHaveAttribute("href", "/runs/r9");

  await act(() => userEvent.click(screen.getByRole("button", { name: "Run all" })));
  await waitFor(() => expect(sent(spy, "POST", "/api/agents/a1/tests/run")).toEqual([{ test_ids: null }]));

  await act(() => userEvent.click(screen.getByRole("button", { name: /New test/ })));
  const form = screen.getByRole("form", { name: "New test" });
  await act(() => userEvent.type(within(form).getByLabelText("Name"), "No texts"));
  await act(() => userEvent.type(within(form).getByLabelText("Goal"), "Chase the invoice"));
  await act(() => userEvent.selectOptions(within(form).getByLabelText("Expectation 1"), "avoids_tool"));
  expect(within(form).getByRole("button", { name: "Add test" })).toBeDisabled(); // a tool is needed
  await act(() => userEvent.selectOptions(within(form).getByLabelText("Tool for expectation 1"), "messaging.send_sms"));
  await act(() => userEvent.click(within(form).getByRole("button", { name: "Add test" })));
  await waitFor(() => expect(sent(spy, "POST", "/api/agents/a1/tests")).toHaveLength(1));
  expect(sent(spy, "POST", "/api/agents/a1/tests")[0]).toEqual({ name: "No texts", goal: "Chase the invoice", details: {}, expectations: [{ kind: "avoids_tool", value: "messaging.send_sms" }] });
});

test("unsaved changes can be tested before saving", async () => {
  signInAs("admin");
  let polls = 0;
  const spy = respond((url) => {
    if (url.pathname === "/api/agents/a1/tests") return { tests: [TEST], latest: null };
    if (url.pathname === "/api/agents/a1/tests/run") return { id: "s2", draft: true, version: null, created_at: new Date().toISOString(), passed: 0, failed: 0, running: 1, results: [] };
    if (url.pathname === "/api/agents/a1/tests/suites/s2")
      return polls++ === 0
        ? { id: "s2", draft: true, version: null, created_at: new Date().toISOString(), passed: 0, failed: 0, running: 1, results: [] }
        : {
            id: "s2", draft: true, version: null, created_at: new Date().toISOString(), passed: 0, failed: 1, running: 0,
            results: [{ ...TEST.last, status: "failed" }],
          };
    return base(url);
  });
  renderWithApp(<Routes><Route path="/agents/:agentId" element={<Agents />} /></Routes>, "/agents/a1");
  await screen.findByRole("list", { name: "What Big discount asks first checks" });
  expect(screen.queryByRole("button", { name: "Test these changes" })).not.toBeInTheDocument(); // nothing changed yet
  await act(() => userEvent.click(screen.getByText("Ask before acting")));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Test these changes" })));
  await waitFor(() => expect(sent(spy, "POST", "/api/agents/a1/tests/run")).toHaveLength(1));
  expect(sent(spy, "POST", "/api/agents/a1/tests/run")[0].changes).toMatchObject({ autonomy: "act_with_approval", allowed_tools: ["crm.*"] });
  expect(await screen.findByText("1 of 1 failed with these changes", {}, { timeout: 4000 })).toBeInTheDocument();
  const summary = screen.getByText("1 of 1 failed with these changes").parentElement!;
  expect(within(summary).getByText(/Asks before crm\.apply_discount/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save changes" })).toBeEnabled(); // saving is still the person's call
});

test("a finished practice run can be saved as a test, with what happened as its expectations", async () => {
  signInAs("admin");
  const spy = respond((url, init) => {
    if (url.pathname === "/api/agents/a1/tests") return { tests: [], latest: null };
    if (url.pathname === "/api/agents/a1/practice" && init?.method === "POST") return { run_id: "r1" };
    if (url.pathname === "/api/runs/r1") return { id: "r1", status: "completed", total_cost_usd: "0.01", outcome_summary: "Booked." };
    if (url.pathname === "/api/runs/r1/spans") return [];
    if (url.pathname === "/api/agents/a1/tests/suggest")
      return { expectations: [{ kind: "finishes", value: null }, { kind: "asks_approval_for", value: "crm.apply_discount" }], labels: [] };
    return base(url);
  });
  renderWithApp(<Routes><Route path="/agents/:agentId" element={<Agents />} /></Routes>, "/agents/a1");
  await act(async () => userEvent.type(await screen.findByLabelText("Goal"), "Qualify Dana"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Run a practice" })));
  await act(async () => userEvent.click(await screen.findByRole("button", { name: /Save as a test/ })));
  expect(sent(spy, "POST", "/api/agents/a1/tests/suggest")).toEqual([{ run_id: "r1" }]);
  const form = await screen.findByRole("form", { name: "New test" });
  expect(within(form).getByLabelText("Goal")).toHaveValue("Qualify Dana");
  expect(within(form).getByLabelText("Expectation 2")).toHaveValue("asks_approval_for");
  expect(within(form).getByLabelText("Tool for expectation 2")).toHaveValue("crm.apply_discount");
});

test("a result from before the agent changed, and a run that broke, are shown as what they are", async () => {
  signInAs("admin");
  const passed = { ...TEST, last: { ...TEST.last, status: "passed", checks: [] }, agent_changed: true };
  const broke = { ...TEST, id: "t2", name: "Never texts", last: { ...TEST.last, status: "error", checks: [], summary: "The run failed: The model is down" } };
  respond((url) => (url.pathname === "/api/agents/a1/tests" ? { tests: [passed, broke], latest: null } : base(url)));
  renderWithApp(<Routes><Route path="/agents/:agentId" element={<Agents />} /></Routes>, "/agents/a1");
  expect(await screen.findByLabelText("passed before the agent changed")).toBeInTheDocument();
  expect(screen.getByText(/The agent has changed since/)).toBeInTheDocument();
  expect(screen.getByText(/The run failed: The model is down/)).toBeInTheDocument();
});
