import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setAuth } from "@/api/client";
import { HealthCheck, PathPreview, VersionHistory } from "@/components/workflow/BuilderTools";
import { renderWithApp } from "@/test/render";

const definition = {
  name: "New lead workflow",
  trigger: { event: "lead.created" },
  steps: [{ id: "sales", type: "agent", role: "sales", goal: "Qualify" }],
};

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

function respond(handler: (url: string, init?: RequestInit) => unknown) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) =>
    Promise.resolve(new Response(JSON.stringify(handler(String(input), init)), { status: 200, headers: { "content-type": "application/json" } })),
  );
}

test("the health check lists what's worth a look", async () => {
  signInAs("viewer");
  respond(() => ({ errors: [], findings: [{ level: "warning", step_id: "sales", message: "There's no enabled sales agent, so step 'sales' will fail." }] }));
  renderWithApp(<HealthCheck workflowId="w1" definition={definition} />);
  expect(await screen.findByText(/no enabled sales agent/)).toBeInTheDocument();
  expect(screen.getByLabelText("Warning")).toBeInTheDocument();
});

test("the path preview shows each path with its share of recent events", async () => {
  signInAs("viewer");
  respond(() => ({
    sampled: 10,
    skipped_by_filter: 2,
    paths: [
      { steps: ["sales", "scheduler"], count: 6, examples: [], notes: [] },
      { steps: ["sales", "notify_email"], count: 2, examples: [], notes: ["'gate' was decided without the agents' facts (no run for this event yet)."] },
    ],
  }));
  renderWithApp(<PathPreview definition={definition} />);
  expect(await screen.findByText("(75%)")).toBeInTheDocument();
  expect(screen.getByText("(25%)")).toBeInTheDocument();
  expect(screen.getByText(/2 of them don't pass the trigger filter/)).toBeInTheDocument();
  expect(screen.getByText(/no run for this event yet/)).toBeInTheDocument();
});

test("history diffs an older version and restores it as a new one", async () => {
  signInAs("admin");
  const workflow = {
    id: "w1", name: "x", trigger_event: "lead.created", enabled: true, current_version: 2, runs_total: 0, updated_at: new Date().toISOString(),
    definition: definition, source_text: null,
    versions: [
      { id: "v2", version: 2, created_at: new Date().toISOString(), source_text: null },
      { id: "v1", version: 1, created_at: new Date().toISOString(), source_text: "first draft" },
    ],
  };
  const spy = respond((_url, init) =>
    init?.method === "POST"
      ? { ...workflow, current_version: 3 }
      : { from_version: 1, to_version: 2, changes: [{ kind: "changed", path: "steps.sales.goal", summary: "Step 'sales': goal Qualify the lead → Qualify", before: null, after: null }] },
  );
  renderWithApp(<VersionHistory workflow={workflow} />);
  expect(await screen.findByText("Step 'sales': goal Qualify the lead → Qualify")).toBeInTheDocument();
  expect(String(spy.mock.calls[0][0])).toContain("from_version=1");
  await act(() => userEvent.click(screen.getByRole("button", { name: "Restore v1" })));
  const post = spy.mock.calls.find(([, init]) => init?.method === "POST")!;
  expect(String(post[0])).toContain("/api/workflows/w1/rollback");
  expect(JSON.parse(String(post[1]!.body))).toEqual({ version: 1 });
  expect(await screen.findByText("Restored version 1 as version 3")).toBeInTheDocument();
});
