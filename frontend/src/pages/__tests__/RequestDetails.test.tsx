import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { setAuth } from "@/api/client";
import Approvals from "@/pages/Approvals";
import { renderWithApp } from "@/test/render";
import { dueWords, type Request } from "@/lib/requests";

const refund = {
  id: "a1", run_id: "r1", run_title: "Ticket for Ann Lee", step_id: "s", kind: "action", action_tool: "billing.issue_refund",
  action_args: { invoice_id: "i1", amount_usd: 655, reason: "Late technician" }, description: "Refund $655.00", risk_reasons: ["over the limit"],
  min_role: "operator", status: "pending", requested_at: new Date().toISOString(), expires_at: null, decided_by: null, decided_at: null,
  comment: null, escalation_level: 0, options: [], editable_fields: [], response: null, can_decide: true, blocked_reason: null,
  customer: { name: "Ann Lee", company: "Lee Dental", email: "ann@example.com", phone: "+15550199" },
  customer_message: "Refund\nPlease <b>refund</b> $655", about: "Invoice INV-1042, $655.00 open", agent_name: "Support",
  agent_note: "Inside the 30 day window.", decided_by_name: null, escalates_to: "admin",
};
const other = { ...refund, id: "a2", description: "Discount for Sam", customer: null, customer_message: null, about: null, agent_note: null };

function App() {
  const loc = useLocation();
  return (
    <>
      <output data-testid="at">{loc.pathname}</output>
      <Routes>
        <Route path="/approvals/:approvalId?" element={<Approvals />} />
        <Route path="/runs/:runId" element={<p>The run</p>} />
      </Routes>
    </>
  );
}

type Reply = [number, unknown];
/** The list, one request by id, and decisions, each answered by its own function. */
function server(list: () => Reply, one: (id: string) => Reply = () => [404, { detail: "approval not found" }], decide: () => Reply = () => [200, { ...refund, status: "approved" }]) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const id = String(input).match(/approvals\/([^/?]+)/)?.[1];
    const [status, body] = init?.method === "POST" ? decide() : id ? one(id) : list();
    return Promise.resolve(new Response(typeof body === "string" ? body : JSON.stringify(body), { status }));
  });
}

beforeEach(() => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem(
    "oryn.session",
    JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }),
  );
  setAuth({ token: "tok", tenantId: "t1" });
});
const pane = () => screen.findByRole("region", { name: "Decision" });

test("shows who it is for, what they wrote, what it touches and the agent's reason", async () => {
  server(() => [200, [refund]]);
  renderWithApp(<App />, "/approvals/a1");
  const p = within(await pane());
  expect(p.getByText("Invoice INV-1042, $655.00 open")).toBeInTheDocument();
  expect(p.getByText("Ann Lee")).toBeInTheDocument();
  expect(p.getByText(/Lee Dental · ann@example.com · \+15550199/)).toBeInTheDocument();
  expect(p.getByText(/Please <b>refund<\/b> \$655/)).toBeInTheDocument(); // a customer's text is text, never markup
  expect(p.getByText(/Inside the 30 day window/)).toBeInTheDocument();
  expect(p.getByText("Late technician")).toBeInTheDocument();
  expect(p.queryByText("i1")).not.toBeInTheDocument(); // an id tells nobody anything; the invoice is named above
});

test("says in words what happens if nobody decides", async () => {
  const at = new Date();
  at.setHours(23, 58, 0, 0);
  vi.useFakeTimers({ now: new Date().setHours(12, 0, 0, 0), toFake: ["Date"] });
  server(() => [200, [{ ...refund, expires_at: at.toISOString() }, { ...other, expires_at: at.toISOString(), escalates_to: null }]]);
  renderWithApp(<App />, "/approvals/a1");
  expect(await within(await pane()).findByText("If nobody decides by 11:58 PM, it goes to an admin.")).toBeInTheDocument();
  await act(async () => void fireEvent.click(screen.getByRole("button", { name: /Discount for Sam/ })));
  expect(await within(await pane()).findByText("If nobody decides by 11:58 PM, it counts as a no.")).toBeInTheDocument();
  vi.useRealTimers();
});

test("a step that failed stops the run, and a question waits for an answer", async () => {
  const now = new Date("2026-12-27T12:00:00");
  const due = { ...refund, status: "pending", escalates_to: null, expires_at: new Date("2026-12-27T23:58:00").toISOString() } as Request;
  expect(dueWords({ ...due, kind: "failure" }, now)).toBe("If nobody decides by 11:58 PM, the run stops.");
  expect(dueWords({ ...due, kind: "question", expires_at: null }, now)).toBe("It waits until someone answers.");
  expect(dueWords({ ...due, kind: "question", expires_at: null, status: "approved" }, now)).toBeNull();
});

test("a request you can't decide gives the reason instead of dead buttons, and isn't counted as yours", async () => {
  const mine = { ...refund, can_decide: false, blocked_reason: "you started this run, so someone else must approve it" };
  server(() => [200, [mine, other]]);
  renderWithApp(<App />, "/approvals/a1");
  const p = within(await pane());
  expect(p.getByText(/^You started this run, so someone else must approve it\./)).toBeInTheDocument();
  expect(p.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(screen.getByRole("radio", { name: "Waiting 1" })).toBeInTheDocument();
  expect(screen.getByText("Waiting on someone else")).toBeInTheDocument();
  await act(async () => void fireEvent.keyDown(document.body, { key: "a" }));
  expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
});

test("a request someone already decided says who, and leads to the next one", async () => {
  const decided = { ...refund, status: "approved", can_decide: false, decided_by: "u2", decided_by_name: "Maria Lopez", decided_at: new Date().toISOString(), comment: "Fine by me" };
  server(() => [200, [other]], () => [200, decided]);
  renderWithApp(<App />, "/approvals/a1");
  const p = within(await pane());
  expect(await p.findByText(/Already approved by Maria Lopez/)).toBeInTheDocument();
  expect(p.getByText(/Fine by me/)).toBeInTheDocument();
  expect(p.getByRole("heading", { name: "Refund $655.00" })).toBeInTheDocument();
  await act(async () => void fireEvent.keyDown(document.body, { key: "r" }));
  expect(vi.mocked(fetch).mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  await act(() => userEvent.click(p.getByRole("button", { name: /Next request/ })));
  expect(screen.getByTestId("at")).toHaveTextContent("/approvals/a2");
});

test("a link to a request that doesn't exist says so", async () => {
  server(() => [200, [other]]);
  renderWithApp(<App />, "/approvals/nope");
  expect(await screen.findByText("This request doesn't exist")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("button", { name: /Next request/ })));
  expect(await within(await pane()).findByRole("heading", { name: "Discount for Sam" })).toBeInTheDocument();
});

test("a failed load says what failed and offers a retry, never that you're caught up", async () => {
  let up = false;
  server(() => (up ? [200, []] : [502, "<html>Bad gateway</html>"]));
  renderWithApp(<App />, "/approvals");
  expect(await screen.findByText(/The requests didn't load/)).toBeInTheDocument();
  expect(screen.getByText(/The server couldn't be reached/)).toBeInTheDocument();
  expect(screen.queryByText("You're all caught up")).not.toBeInTheDocument();
  expect(screen.queryByText("Nothing waiting on you")).not.toBeInTheDocument();
  up = true;
  await act(() => userEvent.click(screen.getByRole("button", { name: "Try again" })));
  expect(await screen.findByText("You're all caught up")).toBeInTheDocument();
});

test("after a decision there is a way to watch the run finish", async () => {
  const list = [refund];
  server(() => [200, list], undefined, () => {
    list.length = 0;
    return [200, { ...refund, status: "approved" }];
  });
  renderWithApp(<App />, "/approvals/a1");
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Approve" })));
  const watch = await screen.findByRole("button", { name: "Watch it finish" });
  await waitFor(() => expect(screen.getByText("Nothing waiting on you")).toBeInTheDocument());
  await act(() => userEvent.click(watch));
  expect(screen.getByTestId("at")).toHaveTextContent("/runs/r1");
});

test("a correction can be taught to the agent while deciding, starting from the note", async () => {
  const spy = server(() => [200, [{ ...refund, agent_id: "g1" }]], undefined, () => [201, { id: "l1" }]);
  renderWithApp(<App />, "/approvals/a1");
  const p = within(await pane());
  await act(() => userEvent.type(p.getByLabelText("Note for the record (optional)"), "Ask for a photo first."));
  await act(() => userEvent.click(p.getByRole("button", { name: "Teach Support for next time" })));
  expect(p.getByLabelText("What should it remember for next time?")).toHaveValue("Ask for a photo first.");
  await act(() => userEvent.click(p.getByRole("button", { name: "Remember this" })));
  await waitFor(() => expect(p.queryByLabelText("What should it remember for next time?")).not.toBeInTheDocument());
  const posts = spy.mock.calls.filter(([, i]) => i?.method === "POST");
  // Only the lesson was sent: teaching is not deciding.
  expect(posts.map(([u]) => String(u))).toEqual(["/api/agents/g1/lessons"]);
  expect(JSON.parse(String(posts[0][1]!.body))).toEqual({ content: "Ask for a photo first.", source_run_id: "r1" });
  expect(p.getByRole("button", { name: /^Approve/ })).toBeEnabled();
});

test("teaching is offered on a decided request too, and never when no agent asked", async () => {
  server(
    () => [200, []],
    (id) => [200, id === "a1" ? { ...refund, agent_id: "g1", status: "denied", can_decide: false, comment: "Too soon", decided_by: "u" } : { ...other, agent_id: null }],
  );
  const { unmount } = renderWithApp(<App />, "/approvals/a1");
  const p = within(await pane());
  await act(async () => userEvent.click(await p.findByRole("button", { name: "Teach Support for next time" })));
  expect(p.getByLabelText("What should it remember for next time?")).toHaveValue("Too soon");
  unmount();
  renderWithApp(<App />, "/approvals/a2");
  await within(await pane()).findByRole("button", { name: /^Approve/ });
  expect(screen.queryByRole("button", { name: /^Teach/ })).not.toBeInTheDocument();
});
