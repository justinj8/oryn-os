import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes } from "react-router-dom";
import { setAuth } from "@/api/client";
import WorkflowBuilder from "@/pages/WorkflowBuilder";
import Workflows from "@/pages/Workflows";
import { renderWithApp } from "@/test/render";

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }));
  setAuth({ token: "tok", tenantId: "t1" });
}

const STEPS = [
  { id: "sales", type: "agent", role: "sales", goal: "Qualify the lead" },
  { id: "tell", type: "notify", channel: "email", template: "follow_up" },
];
const DEFINITION = { name: "New lead workflow", trigger: { event: "lead.created" }, steps: STEPS };
const WORKFLOW = {
  id: "w1",
  name: "New lead workflow",
  trigger_event: "lead.created",
  enabled: true,
  current_version: 1,
  runs_total: 3,
  updated_at: new Date().toISOString(),
  archived_at: null as string | null,
  definition: DEFINITION as Record<string, unknown>,
  source_text: "When a new lead arrives, have sales qualify it.",
  versions: [{ id: "v1", version: 1, created_at: new Date().toISOString(), source_text: "" }],
};
const DRAFT = {
  definition: DEFINITION,
  warnings: ["Didn't understand: 'Do a backflip' — it was not added."],
  errors: [],
  clauses: [],
  findings: [],
  explanation: ["When a new lead comes in, Sales is asked to qualify the lead.", "The customer is emailed: “Hi”"],
  left_out: [{ text: "Do a backflip", reason: "Didn't understand: 'Do a backflip' — it was not added." }],
};
const MESSAGES = [
  { template: "follow_up", subject: "Following up", body: "Hi {{first_name}}, just checking in.", for_team: false },
  { template: "team_update", subject: "Update", body: "{{update}}", for_team: true },
];

type Sent = { method: string; path: string; query: string; body: Record<string, unknown> | undefined };

function serve(over: Record<string, unknown> = {}) {
  const sent: Sent[] = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = new URL(String(input), "http://t");
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    sent.push({ method, path: url.pathname, query: url.search, body });
    const answers: Record<string, unknown> = {
      "GET /api/workflows/w1": WORKFLOW,
      "PATCH /api/workflows/w1": { ...WORKFLOW, ...body },
      "POST /api/workflows": { ...WORKFLOW, id: "w1" },
      "POST /api/workflows/w1/versions": { ...WORKFLOW, current_version: 2 },
      "POST /api/workflows/draft": DRAFT,
      "POST /api/workflows/check": { errors: [], findings: [], explanation: ["Checked sentence."] },
      "GET /api/workflows/messages": MESSAGES,
      "GET /api/workflows/examples": ["An example"],
      "GET /api/schedules/defaults": { timezone: "America/Chicago" },
      "POST /api/schedules/preview": { description: "Every Friday at 16:00", next_runs: [], errors: [] },
      ...over,
    };
    const answer = answers[`${method} ${url.pathname}`] ?? [];
    return typeof answer === "function" ? (answer as () => Promise<Response>)() : Promise.resolve(json(answer));
  });
  return sent;
}
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
/** An answer that comes when it's told to. */
function slowly(body: unknown) {
  let done: () => void = () => {};
  return { answer: () => new Promise<Response>((r) => (done = () => r(json(body)))), arrives: () => act(async () => done()) };
}

const open = (path: string) =>
  renderWithApp(
    <Routes>
      <Route path="/workflows" element={<Workflows />} />
      <Route path="/workflows/new" element={<WorkflowBuilder />} />
      <Route path="/workflows/:workflowId" element={<WorkflowBuilder />} />
    </Routes>,
    path,
  );
const click = (name: string | RegExp) => act(async () => userEvent.click(await screen.findByRole("button", { name })));
async function build(text: string) {
  fireEvent.change(await screen.findByLabelText("Workflow description"), { target: { value: text } });
  await click("Build workflow");
}

beforeEach(() => {
  localStorage.clear();
  signInAs("admin");
});

test("a draft is read back in sentences, and what was left out must be accepted to save", async () => {
  const sent = serve();
  open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it. Do a backflip.");
  const readBack = await screen.findByRole("region", { name: "What it will do" });
  expect(within(readBack).getByText("When a new lead comes in, Sales is asked to qualify the lead.")).toBeInTheDocument();
  const missing = screen.getByRole("region", { name: "Not in this draft" });
  expect(within(missing).getByText("“Do a backflip”")).toBeInTheDocument();
  // Said once, not again as a warning.
  expect(within(missing).getByText("The builder didn't understand this.")).toBeInTheDocument();
  expect(screen.queryByText(/it was not added/)).not.toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Save workflow" })).not.toBeInTheDocument();
  await click("Save without these");
  await waitFor(() => expect(sent.some((s) => s.method === "POST" && s.path === "/api/workflows")).toBe(true));
});

test("something added by hand no longer counts as left out", async () => {
  serve();
  open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it. Do a backflip.");
  expect(await screen.findByRole("button", { name: "Save without these" })).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: /I've added this/ })));
  expect(screen.queryByRole("region", { name: "Not in this draft" })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Save workflow" })).toBeInTheDocument();
});

test("a draft survives a reload and can be discarded", async () => {
  serve();
  const first = open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it. Do a backflip.");
  await screen.findByRole("region", { name: "What it will do" });
  first.unmount();

  const second = open("/workflows/new");
  expect(await screen.findByText(/Your unsaved draft/)).toBeInTheDocument();
  expect(screen.getByLabelText("Workflow description")).toHaveValue("When a new lead arrives, have sales qualify it. Do a backflip.");
  expect(screen.getByRole("button", { name: "Save without these" })).toBeInTheDocument();
  await click("Discard draft");
  expect(screen.getByLabelText("Workflow description")).toHaveValue("");
  second.unmount();
  open("/workflows/new");
  expect(await screen.findByLabelText("Workflow description")).toHaveValue("");
  expect(screen.queryByText(/Your unsaved draft/)).not.toBeInTheDocument();
});

test("a draft belongs to one workflow and one person, and is gone once saved", async () => {
  serve();
  const first = open("/workflows/w1");
  fireEvent.change(await screen.findByDisplayValue("New lead workflow"), { target: { value: "Lead intake" } });
  first.unmount();
  const other = open("/workflows/new");
  expect(await screen.findByLabelText("Workflow description")).toHaveValue("");
  expect(screen.queryByText(/Your unsaved draft/)).not.toBeInTheDocument();
  other.unmount();

  const again = open("/workflows/w1");
  expect(await screen.findByDisplayValue("Lead intake")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  await waitFor(() => expect(Object.keys(localStorage).filter((k) => k.startsWith("oryn.workflow-draft"))).toEqual([]));
  again.unmount();
});

test("a draft started from an older version says so", async () => {
  serve();
  const first = open("/workflows/w1");
  fireEvent.change(await screen.findByDisplayValue("New lead workflow"), { target: { value: "Lead intake" } });
  first.unmount();
  vi.restoreAllMocks();
  serve({ "GET /api/workflows/w1": { ...WORKFLOW, current_version: 4 } });
  open("/workflows/w1");
  expect(await screen.findByText(/started from version 1, and the workflow is now at version 4/)).toBeInTheDocument();
});

test("rebuilding from the text asks before replacing steps changed by hand", async () => {
  const sent = serve();
  open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it.");
  fireEvent.change(await screen.findByDisplayValue("New lead workflow"), { target: { value: "Mine" } });
  await click("Build workflow");
  expect(sent.filter((s) => s.path === "/api/workflows/draft")).toHaveLength(1);
  await click("Keep my changes");
  expect(screen.getByDisplayValue("Mine")).toBeInTheDocument();
  await click("Build workflow");
  await click("Replace them");
  await waitFor(() => expect(sent.filter((s) => s.path === "/api/workflows/draft")).toHaveLength(2));
  expect(await screen.findByDisplayValue("New lead workflow")).toBeInTheDocument();
});

const BUILT = "When a new lead arrives, have sales qualify it.";
const retype = (text: string) => fireEvent.change(screen.getByLabelText("Workflow description"), { target: { value: text } });

test("words typed after the draft was built are not saved as if it followed them", async () => {
  const sent = serve();
  const first = open("/workflows/new");
  await build(BUILT);
  await screen.findByRole("region", { name: "What it will do" });
  expect(screen.queryByText(/description has changed/)).not.toBeInTheDocument();
  retype(`${BUILT} Ask the owner first.`);
  expect(screen.getByText(/The description has changed since this draft was built/)).toBeInTheDocument();
  first.unmount();

  open("/workflows/new"); // and still known after a reload
  expect(await screen.findByText(/The description has changed since this draft was built/)).toBeInTheDocument();
  await click("Save without these");
  await waitFor(() => expect(sent.find((s) => s.method === "POST" && s.path === "/api/workflows")?.body?.source_text).toBe(BUILT));
});

test("the notice goes when the words are put back or built again", async () => {
  serve();
  open("/workflows/new");
  await build(BUILT);
  await screen.findByRole("region", { name: "What it will do" });
  retype("Something else");
  expect(screen.getByText(/description has changed/)).toBeInTheDocument();
  retype(BUILT);
  expect(screen.queryByText(/description has changed/)).not.toBeInTheDocument();
  retype("Something else");
  await click("Build workflow");
  await waitFor(() => expect(screen.queryByText(/description has changed/)).not.toBeInTheDocument());
});

test("changing steps by hand keeps the description the workflow has, and says typed words aren't used", async () => {
  const sent = serve();
  open("/workflows/w1");
  fireEvent.change(await screen.findByDisplayValue("New lead workflow"), { target: { value: "Lead intake" } });
  retype("Also text the owner.");
  expect(screen.getByText(/The description you typed hasn't been built/)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  expect(sent.find((s) => s.path === "/api/workflows/w1/versions")!.body!.source_text).toBe(WORKFLOW.source_text);
});

test("the name is saved with the workflow", async () => {
  const sent = serve();
  open("/workflows/w1");
  fireEvent.change(await screen.findByDisplayValue("New lead workflow"), { target: { value: "Lead intake" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  const saved = sent.find((s) => s.path === "/api/workflows/w1/versions");
  expect((saved!.body!.definition as { name: string }).name).toBe("Lead intake");
});

test("a message step offers the ready-made messages, your own words, and who gets it", async () => {
  const sent = serve();
  open("/workflows/w1");
  await click(/Edit step tell/);
  const editor = screen.getByRole("region", { name: "Edit step tell" });
  expect(await within(editor).findByText("Hi {{first_name}}, just checking in.")).toBeInTheDocument();
  await act(() => userEvent.selectOptions(within(editor).getByLabelText("Who gets it"), "role:owner"));
  await act(() => userEvent.selectOptions(within(editor).getByLabelText("Message"), "Your own words"));
  fireEvent.change(within(editor).getByLabelText(/What it says/), { target: { value: "A big one came in" } });
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  const saved = sent.find((s) => s.path === "/api/workflows/w1/versions")!.body!.definition as typeof DEFINITION;
  expect(saved.steps[1]).toEqual({ id: "tell", type: "notify", channel: "email", template: "own_words", message: "A big one came in", to: "role:owner" });
});

test("a workflow on a timetable shows its days and times, and they can be changed", async () => {
  const weekly = { ...DEFINITION, trigger: { event: "schedule.weekly", cadence: { kind: "weekly", weekdays: [1], times: ["09:00"] } } };
  const sent = serve({ "GET /api/workflows/w1": { ...WORKFLOW, trigger_event: "schedule.weekly", definition: weekly } });
  open("/workflows/w1");
  await click("Change days and times");
  await act(() => userEvent.click(screen.getByRole("button", { name: "Fri" })));
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  const saved = sent.find((s) => s.path === "/api/workflows/w1/versions")!.body!.definition as typeof weekly;
  expect(saved.trigger).toEqual({ event: "schedule.weekly", cadence: { kind: "weekly", weekdays: [1, 4], times: ["09:00"] } });
});

test("archiving asks first, then puts the workflow away; it can be brought back", async () => {
  const sent = serve({ "GET /api/workflows": [WORKFLOW] });
  const page = open("/workflows/w1");
  await click("Archive");
  expect(sent.some((s) => s.method === "PATCH")).toBe(false);
  await click("Archive it");
  await waitFor(() => expect(sent.find((s) => s.method === "PATCH")?.body).toEqual({ archived: true }));
  page.unmount();
  vi.restoreAllMocks();

  const away = { ...WORKFLOW, archived_at: new Date().toISOString(), enabled: false };
  const after = serve({ "GET /api/workflows": [away], "GET /api/workflows/w1": away });
  const list = open("/workflows");
  await click("Show archived");
  expect(after.some((s) => s.path === "/api/workflows" && s.query === "?archived=true")).toBe(true);
  await click("Bring back");
  await waitFor(() => expect(after.find((s) => s.method === "PATCH")?.body).toEqual({ archived: false }));
  list.unmount();

  open("/workflows/w1");
  expect(await screen.findByText(/This workflow is archived/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Edit step/ })).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Bring it back" })).toBeInTheDocument();
});

const rename = async (name: string) => {
  const field = await screen.findByLabelText("Name");
  act(() => void fireEvent.change(field, { target: { value: name } }));
};

test("what is typed while a save is on its way is kept, on top of the version it made", async () => {
  const save = slowly({ ...WORKFLOW, name: "Leads", current_version: 2 });
  let saved = false;
  const sent = serve({ "POST /api/workflows/w1/versions": save.answer, "GET /api/workflows/w1": async () => json(saved ? { ...WORKFLOW, name: "Leads", current_version: 2 } : WORKFLOW) });
  open("/workflows/w1");
  await rename("Leads");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  await rename("Leads from the website");
  saved = true;
  await save.arrives();
  expect(sent.find((s) => s.path.endsWith("/versions"))!.body!.definition).toMatchObject({ name: "Leads" });
  expect(await screen.findByText(/^Version 2,/)).toBeInTheDocument();
  expect(screen.getByLabelText("Name")).toHaveValue("Leads from the website");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
});

test("what is typed while a new workflow is being made goes on to its own page", async () => {
  const save = slowly(WORKFLOW);
  serve({ "POST /api/workflows": save.answer });
  open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it.");
  await click(/^Save/);
  await rename("Leads from the website");
  await save.arrives();
  expect(await screen.findByText(/^Version 1,/)).toBeInTheDocument();
  expect(screen.getByLabelText("Name")).toHaveValue("Leads from the website");
  expect(localStorage.getItem("oryn.workflow-draft.u.t1.new")).toBeNull();
});

test("leaving while a save is on its way isn't undone when it arrives", async () => {
  const save = slowly({ ...WORKFLOW, current_version: 2 });
  serve({ "POST /api/workflows/w1/versions": save.answer, "GET /api/workflows": [WORKFLOW] });
  open("/workflows/w1");
  await rename("Leads");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  await act(() => userEvent.click(screen.getByRole("link", { name: "All workflows" })));
  await save.arrives();
  expect(await screen.findByText("Saved version 2")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Workflows" })).toBeInTheDocument();
  expect(localStorage.getItem("oryn.workflow-draft.u.t1.w1")).toBeNull();
});

test("the steps can't be changed while they are being built again", async () => {
  const draft = slowly(DRAFT);
  serve({ "POST /api/workflows/draft": draft.answer });
  open("/workflows/w1");
  await screen.findByLabelText("Name");
  await build("When a new lead arrives, have sales qualify it.");
  expect(screen.getByLabelText("Name")).toBeDisabled();
  await draft.arrives();
  expect(await screen.findByLabelText("Name")).toBeEnabled();
});

test("words the builder can't read leave the draft as it was, ready to save", async () => {
  let n = 0;
  const lost = { ...DRAFT, definition: null, errors: ["Missing trigger."], explanation: [], left_out: [], clauses: [{ text: "Make it nicer", rule: null }], warnings: [] };
  const sent = serve({ "POST /api/workflows/draft": async () => json(n++ ? lost : { ...DRAFT, left_out: [], warnings: [] }) });
  open("/workflows/new");
  await build("When a new lead arrives, have sales qualify it.");
  await screen.findByRole("region", { name: "What it will do" });
  await build("Make it nicer");
  expect(await screen.findByText("Missing trigger.")).toBeInTheDocument();
  expect(screen.getByText("When a new lead comes in, Sales is asked to qualify the lead.")).toBeInTheDocument();
  await click("Save workflow");
  // Saved with the words it was made from, not the ones that made nothing.
  await waitFor(() => expect(sent.find((s) => s.method === "POST" && s.path === "/api/workflows")?.body).toMatchObject({ source_text: "When a new lead arrives, have sales qualify it." }));
});

test("a check that can't be made says so and can be tried again", async () => {
  let up = false;
  serve({ "POST /api/workflows/check": async () => (up ? json({ errors: [], findings: [], explanation: ["Checked sentence."] }) : json({ detail: "The server couldn't be reached." }, 502)) });
  open("/workflows/w1");
  await rename("Leads");
  expect(await screen.findByText("Your changes couldn't be checked, so they can't be saved yet")).toBeInTheDocument();
  expect(screen.queryByText("Checking your changes…")).not.toBeInTheDocument();
  up = true;
  await click("Try again");
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
});

test("a description that was typed but never built is still there after steps changed by hand are saved", async () => {
  const sent = serve();
  open("/workflows/w1");
  await rename("Leads");
  retype("Also text the owner.");
  expect(screen.getByText(/saving doesn't use it\. It stays in the box\./)).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("button", { name: "Save as new version" })).toBeEnabled());
  await click("Save as new version");
  await screen.findByText("Saved version 2");
  expect(sent.find((s) => s.path.endsWith("/versions"))!.body!.source_text).toBe(WORKFLOW.source_text);
  expect(screen.getByLabelText("Workflow description")).toHaveValue("Also text the owner.");
});

test("new words typed over a built draft are still there after the draft is saved", async () => {
  serve({ "POST /api/workflows/draft": { ...DRAFT, left_out: [], warnings: [] } });
  open("/workflows/new");
  await build(BUILT);
  await screen.findByRole("region", { name: "What it will do" });
  retype("Something else");
  await click("Save workflow");
  expect(await screen.findByText(/^Version 1,/)).toBeInTheDocument();
  expect(screen.getByLabelText("Workflow description")).toHaveValue("Something else");
});
