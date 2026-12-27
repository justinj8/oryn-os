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
  name: "New leads",
  trigger: { event: "lead.created" },
  steps: [
    { id: "sales", type: "agent", role: "sales", goal: "Qualify the lead" },
    { id: "tell", type: "notify", channel: "email", template: "follow_up" },
  ],
};
const WORKFLOW = {
  id: "w1",
  name: "New leads",
  trigger_event: "lead.created",
  enabled: true,
  current_version: 1,
  runs_total: 3,
  updated_at: new Date().toISOString(),
  archived_at: null as string | null,
  definition: DEFINITION,
  source_text: "When a new lead arrives, have sales qualify it.",
  versions: [{ id: "v1", version: 1, created_at: new Date().toISOString(), source_text: "" }],
};
const EXAMPLE = {
  example: { name: "Dana Reyes", budget_usd: 8200 },
  fields: [
    { path: "name", label: "Name", kind: "text", hint: null },
    { path: "budget_usd", label: "Budget ($)", kind: "number", hint: "The workflow checks whether the budget is over $5,000." },
    { path: "vip", label: "Vip", kind: "yes_no", hint: null },
  ],
  past_events: [{ id: "e1", label: "Marta Quist", received_at: new Date().toISOString(), payload: { name: "Marta Quist", budget_usd: 300, region: "north" } }],
};
const RESULT = {
  run_id: "r1",
  workflow_id: "w1",
  name: "New leads",
  status: "completed",
  ending: "It ran to the end.",
  problems: [{ step_id: "tell", text: "Nobody would get this: there's no email address for the customer." }],
  steps: [
    {
      id: "sales",
      type: "agent",
      title: "Maya: Qualify the lead",
      status: "done",
      lines: [
        { text: "Looked for the customer in your contacts: not there yet.", who: "Maya", would: false, problem: false, message: null },
        { text: "Would email d@x.co.", who: "Sam", would: true, problem: false, message: { channel: "email", to: ["d@x.co"], subject: "Your visit", body: "Hi Dana,\nsee you soon" } },
      ],
    },
    {
      id: "tell",
      type: "notify",
      title: "Email the customer",
      status: "problem",
      lines: [{ text: "Nobody would get this: there's no email address for the customer.", who: null, would: false, problem: true, message: null }],
    },
  ],
  cannot_tell: ["What a real customer would do: answer, say no, or never read it."],
  example: EXAMPLE.example,
  if_asked: "approve",
  started_at: new Date().toISOString(),
  ended_at: new Date().toISOString() as string | null,
  cost_usd: "0.0576",
  simulated_cost: true,
  limit_usd: 2,
};

type Sent = { method: string; path: string; body: Record<string, unknown> | undefined };

function serve(over: Record<string, unknown> = {}) {
  const sent: Sent[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = new URL(String(input), "http://t");
    const method = init?.method ?? "GET";
    sent.push({ method, path: url.pathname, body: init?.body ? JSON.parse(String(init.body)) : undefined });
    const answers: Record<string, unknown> = {
      "GET /api/workflows/w1": WORKFLOW,
      "POST /api/workflows/draft": { definition: DEFINITION, warnings: [], errors: [], clauses: [], findings: [], explanation: [], left_out: [] },
      "POST /api/workflows/check": { errors: [], findings: [], explanation: [] },
      "GET /api/workflows/examples": [],
      "GET /api/workflows/messages": [],
      "POST /api/workflows/rehearse/example": EXAMPLE,
      "POST /api/workflows/rehearse": { run_id: "r1" },
      "POST /api/workflows/w1/rehearse": { run_id: "r1" },
      "GET /api/workflows/rehearsals/r1": RESULT,
      "POST /api/runs/r1/cancel": { status: "cancel_requested" },
      ...over,
    };
    return Promise.resolve(new Response(JSON.stringify(answers[`${method} ${url.pathname}`] ?? []), { status: 200, headers: { "content-type": "application/json" } }));
  });
  return sent;
}

const open = (path: string) =>
  renderWithApp(
    <Routes>
      <Route path="/workflows/new" element={<WorkflowBuilder />} />
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    path,
  );
const click = (name: string | RegExp) => act(async () => userEvent.click(await screen.findByRole("button", { name })));
const panel = () => screen.findByRole("region", { name: "Rehearse this workflow" });
const started = (sent: Sent[]) => sent.filter((s) => s.method === "POST" && s.path.endsWith("/rehearse"));

beforeEach(() => {
  localStorage.clear();
  signInAs("admin");
});

test("a saved workflow is rehearsed on the example and answer the person chose, and read back problems first", async () => {
  const sent = serve();
  open("/workflows/w1");
  await click("Rehearse");
  const box = await panel();
  expect(await within(box).findByLabelText(/Name/)).toHaveValue("Dana Reyes");
  expect(within(box).getByText("The workflow checks whether the budget is over $5,000.")).toBeInTheDocument();
  fireEvent.change(within(box).getByLabelText(/Budget/), { target: { value: "12000" } });
  fireEvent.change(within(box).getByLabelText("Vip"), { target: { value: "yes" } });
  await act(() => userEvent.click(within(box).getByRole("radio", { name: "Decline everything" })));
  await click("Start the rehearsal");
  await waitFor(() => expect(started(sent)).toHaveLength(1));
  expect(started(sent)[0]).toMatchObject({
    path: "/api/workflows/w1/rehearse",
    body: { example: { name: "Dana Reyes", budget_usd: 12000, vip: true }, if_asked: "decline" },
  });

  expect(await within(box).findByText("It ran to the end.")).toBeInTheDocument();
  const said = box.textContent!;
  expect(said.indexOf("1 thing to look at")).toBeGreaterThan(-1);
  expect(said.indexOf("1 thing to look at")).toBeLessThan(said.indexOf("Maya: Qualify the lead"));
  expect(within(box).getByText(/see you soon/)).toBeInTheDocument();
  expect(within(box).getByText("What a real customer would do: answer, say no, or never read it.")).toBeInTheDocument();
  expect(within(box).getByRole("link", { name: "Open the full trace" })).toHaveAttribute("href", "/runs/r1");
  expect(said).toContain("$0.058");
  expect(within(box).getByRole("button", { name: "Rehearse again" })).toBeInTheDocument();
});

test("a draft is rehearsed as it stands, before it's saved", async () => {
  const sent = serve();
  open("/workflows/new");
  expect(screen.queryByRole("button", { name: "Rehearse" })).not.toBeInTheDocument(); // nothing to rehearse yet
  fireEvent.change(await screen.findByLabelText("Workflow description"), { target: { value: "When a lead arrives…" } });
  await click("Build workflow");
  await click("Rehearse");
  await click("Start the rehearsal");
  await waitFor(() => expect(started(sent)).toHaveLength(1));
  expect(started(sent)[0]).toMatchObject({ path: "/api/workflows/rehearse", body: { definition: DEFINITION, workflow_id: null, example: EXAMPLE.example, if_asked: "approve" } });
  expect(sent.some((s) => s.method === "POST" && s.path === "/api/workflows")).toBe(false);
});

test("a past event fills the form, with what the form didn't know about, and can be put back", async () => {
  const sent = serve();
  open("/workflows/w1");
  await click("Rehearse");
  const box = await panel();
  const pick = await within(box).findByLabelText("Start from");
  fireEvent.change(pick, { target: { value: "e1" } });
  expect(within(box).getByLabelText(/Name/)).toHaveValue("Marta Quist");
  expect(within(box).getByLabelText("Region")).toHaveValue("north");
  expect(within(box).getByText(/These are real details/)).toBeInTheDocument();
  fireEvent.change(pick, { target: { value: "" } });
  expect(within(box).getByLabelText(/Name/)).toHaveValue("Dana Reyes");
  await click("Edit as JSON");
  const raw = within(box).getByLabelText("The example as JSON");
  fireEvent.change(raw, { target: { value: "{oops" } });
  expect(within(box).getByText(/isn't a JSON object yet/)).toBeInTheDocument();
  expect(within(box).getByRole("button", { name: "Start the rehearsal" })).toBeDisabled();
  fireEvent.change(raw, { target: { value: '{"name": "Al"}' } });
  await click("Start the rehearsal");
  await waitFor(() => expect(started(sent)[0]?.body).toMatchObject({ example: { name: "Al" } }));
});

test("while it runs it shows each step and can be stopped", async () => {
  const waiting = RESULT.steps.map((s, i) => ({ ...s, status: i ? "waiting" : "running", lines: i ? [] : s.lines }));
  const sent = serve({ "GET /api/workflows/rehearsals/r1": { ...RESULT, status: "running", ending: "", problems: [], ended_at: null, steps: waiting } });
  open("/workflows/w1");
  await click("Rehearse");
  await click("Start the rehearsal");
  const box = await panel();
  expect(await within(box).findByText("Rehearsing…")).toBeInTheDocument();
  expect(within(box).getByText("Still to come")).toBeInTheDocument();
  await click("Stop");
  await waitFor(() => expect(sent.some((s) => s.path === "/api/runs/r1/cancel")).toBe(true));
});

test("only admins are offered it, and not for an archived workflow", async () => {
  signInAs("operator");
  serve();
  const first = open("/workflows/w1");
  await screen.findByText("Current version");
  expect(screen.queryByRole("button", { name: "Rehearse" })).not.toBeInTheDocument();
  first.unmount();
  signInAs("admin");
  serve({ "GET /api/workflows/w1": { ...WORKFLOW, archived_at: new Date().toISOString() } });
  open("/workflows/w1");
  await screen.findByText(/This workflow is archived/);
  expect(screen.queryByRole("button", { name: "Rehearse" })).not.toBeInTheDocument();
});

test("it scrolls into view and closes, in browsers where scrolling answers with a promise", async () => {
  Element.prototype.scrollIntoView = vi.fn(() => Promise.resolve()) as unknown as () => void;
  serve();
  const { unmount } = open("/workflows/w1");
  await click("Rehearse");
  await panel();
  expect(Element.prototype.scrollIntoView).toHaveBeenCalled();
  await click("Close the rehearsal");
  expect(screen.queryByRole("region", { name: "Rehearse this workflow" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Rehearse" })).toBeInTheDocument();
  unmount();
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView;
});
