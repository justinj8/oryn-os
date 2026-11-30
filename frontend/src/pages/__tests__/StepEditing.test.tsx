import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import WorkflowBuilder from "@/pages/WorkflowBuilder";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

const DEFINITION = {
  name: "New lead workflow",
  trigger: { event: "lead.created" },
  steps: [
    { id: "sales", type: "agent", role: "sales", goal: "Qualify the lead" },
    { id: "scheduler", type: "agent", role: "scheduler", goal: "Book a visit" },
  ],
};
const WORKFLOW = { id: "w1", name: "New lead workflow", trigger_event: "lead.created", enabled: true, current_version: 1, runs_total: 0, updated_at: new Date().toISOString(), definition: DEFINITION, source_text: "", versions: [{ version: 1 }] };
const agent = (key: string, name: string) => ({ id: key, key, name, role: key, enabled: true });

test("a step is edited on the diagram, checked as it changes, and saved as a new version", async () => {
  signInAs("admin");
  const checked: unknown[] = [];
  const spy = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = new URL(String(input), "http://t");
    const json = (body: unknown) => Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));
    if (url.pathname === "/api/workflows/w1/versions") return json({ ...WORKFLOW, current_version: 2 });
    if (url.pathname === "/api/workflows/w1") return json(WORKFLOW);
    if (url.pathname === "/api/workflows/check") {
      const d = JSON.parse(String(init!.body)).definition;
      checked.push(d);
      const errors = d.steps.some((s: { goal?: string }) => s.goal === "") ? ["step 'sales' needs a goal"] : [];
      return json({ errors, findings: [] });
    }
    if (url.pathname === "/api/agents") return json([agent("sales", "Sales"), agent("scheduler", "Scheduler"), agent("collections", "Collections")]);
    return json([]);
  });
  renderWithApp(
    <Routes>
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    "/workflows/w1",
  );
  const node = await screen.findByRole("button", { name: /Edit step sales/ });
  await act(() => userEvent.click(node));
  const editor = screen.getByRole("region", { name: "Edit step sales" });

  // Change who does it and what it should do.
  await act(() => userEvent.selectOptions(within(editor).getByLabelText("Agent"), "collections"));
  const goal = within(editor).getByLabelText("Goal");
  fireEvent.change(goal, { target: { value: "" } });
  expect(await screen.findByText("step 'sales' needs a goal")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save as new version" })).toBeDisabled();
  fireEvent.change(goal, { target: { value: "Chase the invoice" } });
  expect(await screen.findByText("Your changes aren't saved yet")).toBeInTheDocument();

  // Add an approval after it; the diagram shows it and it opens for editing.
  await act(() => userEvent.selectOptions(within(editor).getByLabelText("Type of step to add"), "approval"));
  await act(() => userEvent.click(within(editor).getByRole("button", { name: /Add after this step/ })));
  expect(screen.getByRole("region", { name: "Edit step approval" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /Edit step approval/ })).toHaveAttribute("aria-pressed", "true");

  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await act(() => userEvent.click(screen.getByRole("button", { name: "Save as new version" })));
  const saved = spy.mock.calls.find(([u, i]) => String(u).includes("/api/workflows/w1/versions") && i?.method === "POST");
  expect(saved).toBeDefined();
  expect(JSON.parse(String(saved![1]!.body)).definition.steps).toEqual([
    { id: "sales", type: "agent", role: "collections", goal: "Chase the invoice" },
    { id: "approval", type: "approval", description: "Approve before continuing", min_role: "operator" },
    { id: "scheduler", type: "agent", role: "scheduler", goal: "Book a visit" },
  ]);
  expect(checked.length).toBeGreaterThan(0);
});

test("deleting a step and discarding changes", async () => {
  signInAs("admin");
  vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
    const url = new URL(String(input), "http://t");
    const body = url.pathname === "/api/workflows/w1" ? WORKFLOW : url.pathname === "/api/workflows/check" ? { errors: [], findings: [] } : [];
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));
  });
  renderWithApp(
    <Routes>
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    "/workflows/w1",
  );
  await act(async () => userEvent.click(await screen.findByRole("button", { name: /Edit step scheduler/ })));
  await act(() => userEvent.click(screen.getByRole("button", { name: /Delete step/ })));
  expect(screen.queryByRole("button", { name: /Edit step scheduler/ })).not.toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: "Discard changes" })));
  expect(screen.getByRole("button", { name: /Edit step scheduler/ })).toBeInTheDocument();
});

test("people who can't change workflows see the diagram without the editor", async () => {
  signInAs("operator");
  vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
    const url = new URL(String(input), "http://t");
    const body = url.pathname === "/api/workflows/w1" ? WORKFLOW : url.pathname === "/api/workflows/check" ? { errors: [], findings: [] } : [];
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200, headers: { "content-type": "application/json" } }));
  });
  renderWithApp(
    <Routes>
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    "/workflows/w1",
  );
  expect(await screen.findByRole("img", { name: /Workflow graph/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Edit step/ })).not.toBeInTheDocument();
});
