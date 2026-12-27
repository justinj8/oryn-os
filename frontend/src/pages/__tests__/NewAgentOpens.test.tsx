import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import AgentNew from "@/pages/AgentNew";
import Agents from "@/pages/Agents";
import { renderWithApp } from "@/test/render";

const agent = (id: string, name: string, key: string) => ({
  id,
  name,
  key,
  role: "ops",
  description: "",
  channels: [],
  model: "claude-opus-5-5",
  fallback_models: [],
  system_prompt: "",
  allowed_tools: [],
  autonomy: "autonomous",
  max_tokens_per_run: 20000,
  max_cost_usd_per_run: "0.5",
  enabled: true,
  updated_at: "2026-12-26T00:00:00Z",
});

test("a new agent opens once it is made, even though the list of agents was loaded before it", async () => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "admin" }] }));
  setAuth({ token: "tok", tenantId: "t1" });
  const agents = [agent("a1", "Billing ops", "ops")];
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    const { pathname } = new URL(String(input), "http://t");
    let body: unknown = [];
    if (pathname === "/api/agents" && init?.method === "POST") agents.push((body = agent("a9", "Dunning", "dunning")) as (typeof agents)[number]);
    else if (pathname === "/api/agents") {
      body = [...agents];
      await new Promise((done) => setTimeout(done, 20)); // the reloaded list arrives after the page has opened
    } else if (pathname.endsWith("/templates")) body = [{ id: "collections", name: "Collections", role: "ops", description: "", allowed_tools: [], autonomy: "autonomous", instructions: "", example_goal: "" }];
    else if (pathname.endsWith("/versions")) body = [{ version: 1, created_at: "2026-12-26T00:00:00Z", created_by: null, note: "", changes: ["Created"], config: {} }];
    else if (pathname.endsWith("/stats")) body = { days: 30, runs: 0, finished: 0, failed: 0, asked_a_person: 0, declined: 0, cost_usd: "0", avg_cost_usd: null, last_run_at: null, memories: 0, practice_runs: 0 };
    return new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } });
  });
  renderWithApp(
    <Routes>
      <Route path="/agents" element={<Agents />} />
      <Route path="/agents/new" element={<AgentNew />} />
      <Route path="/agents/:agentId" element={<Agents />} />
    </Routes>,
    "/agents/new",
  );
  await act(async () => userEvent.click(await screen.findByRole("radio", { name: "From a template" })));
  await act(async () => userEvent.click(await screen.findByRole("button", { name: /Collections/ })));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Create agent" })));
  expect(await screen.findByRole("link", { name: /Dunning/, current: "page" })).toBeInTheDocument();
  expect(await screen.findByText("1 version")).toBeInTheDocument();
});
