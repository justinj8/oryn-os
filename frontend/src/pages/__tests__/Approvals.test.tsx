import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { setAuth } from "@/api/client";
import Approvals from "@/pages/Approvals";
import { renderWithApp } from "@/test/render";

const approval = {
  id: "a1", run_id: "r1", run_title: "New lead workflow · Dana Reyes", step_id: "qualify", action_tool: "billing.issue_refund",
  action_args: { invoice_id: "i1", amount_usd: 750 }, description: "Refund $750.00",
  risk_reasons: ["an action like this always needs a person", "a refund over $500 needs an admin"],
  min_role: "admin", status: "pending", requested_at: new Date().toISOString(), expires_at: null, decided_by: null,
  decided_at: null, comment: null, escalation_level: 0,
};

function signInAs(role: string) {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem(
    "oryn.session",
    JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role }] }),
  );
  setAuth({ token: "tok", tenantId: "t1" });
}

function respond(handler: (url: string, init?: RequestInit) => [number, unknown]) {
  return vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const [status, body] = handler(String(input), init);
    return Promise.resolve(new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } }));
  });
}

test("an operator sees who can decide an admin-level approval, not dead buttons", async () => {
  signInAs("operator");
  respond(() => [200, [approval]]);
  renderWithApp(<Approvals />);
  expect(await screen.findByText(/Needs an admin or owner/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Approve" })).not.toBeInTheDocument();
  expect(screen.getByText("a refund over $500 needs an admin")).toBeInTheDocument();
});

test.each([
  ["already approved", "This one has already been decided."],
  ["already expired", "Time ran out before this was decided."],
])("deciding too late says what became of it: %s", async (detail, words) => {
  signInAs("admin");
  respond((_url, init) => (init?.method === "POST" ? [409, { detail }] : [200, [approval]]));
  renderWithApp(<Approvals />);
  const btn = await screen.findByRole("button", { name: "Approve" });
  await act(() => userEvent.click(btn));
  expect(await screen.findByText(words)).toBeInTheDocument();
});

test("a 409 about a withdrawn request says what happened to it", async () => {
  signInAs("admin");
  const why = "This was withdrawn, so there's nothing left to decide. The run ended.";
  respond((_url, init) => (init?.method === "POST" ? [409, { detail: why }] : [200, [approval]]));
  renderWithApp(<Approvals />);
  const btn = await screen.findByRole("button", { name: "Approve" });
  await act(() => userEvent.click(btn));
  expect(await screen.findByText(why)).toBeInTheDocument();
});

function posted(spy: ReturnType<typeof respond>) {
  const call = spy.mock.calls.find(([, init]) => init?.method === "POST");
  return call ? JSON.parse(String(call[1]!.body)) : null;
}

const decided = (body: unknown) => [200, { ...approval, status: "approved", ...(body as object) }] as [number, unknown];

test("a question takes an answer, and suggested answers fill it in", async () => {
  signInAs("operator");
  const question = { ...approval, kind: "question", action_tool: "control.ask_human", description: "Which day suits the installer?", options: ["Tue", "Wed"], min_role: "operator", editable_fields: [] };
  const spy = respond((_u, init) => (init?.method === "POST" ? decided({}) : [200, [question]]));
  renderWithApp(<Approvals />);
  const target = await screen.findByRole("button", { name: "Wed" });
  await act(() => userEvent.click(target));
  expect(screen.getByLabelText("Your answer")).toHaveValue("Wed");
  await act(() => userEvent.click(screen.getByRole("button", { name: "Send answer" })));
  expect(posted(spy)).toEqual({ approved: true, answer: "Wed" });
  expect(await screen.findByText("Answer sent — the agent is continuing.")).toBeInTheDocument();
});

test("sending an empty answer does nothing", async () => {
  signInAs("operator");
  const question = { ...approval, kind: "question", description: "Which day?", options: [], min_role: "operator", editable_fields: [] };
  const spy = respond(() => [200, [question]]);
  renderWithApp(<Approvals />);
  const target = await screen.findByRole("button", { name: "Send answer" });
  await act(() => userEvent.click(target));
  expect(posted(spy)).toBeNull();
  expect(screen.getByLabelText("Your answer")).toHaveFocus();
});

test("approve with edits sends only changed values, with identifiers locked", async () => {
  signInAs("operator");
  const discount = { ...approval, kind: "action", action_tool: "crm.apply_discount", action_args: { deal_id: "d1", discount_pct: 15 }, description: "Apply a 15% discount", editable_fields: ["discount_pct"], min_role: "operator" };
  const spy = respond((_u, init) => (init?.method === "POST" ? decided({}) : [200, [discount]]));
  renderWithApp(<Approvals />);
  const target = await screen.findByRole("button", { name: "Edit" });
  await act(() => userEvent.click(target));
  expect(screen.getByText(/Stays the same: Deal id/)).toBeInTheDocument();
  const pct = screen.getByLabelText("Discount pct");
  await act(async () => {
    await userEvent.clear(pct);
    await userEvent.type(pct, "10");
  });
  await act(() => userEvent.click(screen.getByRole("button", { name: "Approve with changes" })));
  expect(posted(spy)).toEqual({ approved: true, comment: null, edited_args: { deal_id: "d1", discount_pct: 10 } });
});

test("an amount left empty can't be approved, by button or by key", async () => {
  signInAs("admin");
  const refund = { ...approval, editable_fields: ["amount_usd"] };
  const spy = respond((_u, init) => (init?.method === "POST" ? decided({}) : [200, [refund]]));
  renderWithApp(<Approvals />);
  const edit = await screen.findByRole("button", { name: "Edit" });
  await act(() => userEvent.click(edit));
  const amount = screen.getByLabelText("Amount usd");
  await act(() => userEvent.clear(amount));
  expect(amount).toBeInvalid();
  expect(amount).toHaveAccessibleDescription("Enter a number.");
  expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  await act(async () => void fireEvent.keyDown(document.body, { key: "a" }));
  expect(posted(spy)).toBeNull();
  expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
  await act(() => userEvent.type(amount, "500"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Approve with changes" })));
  expect(posted(spy).edited_args).toEqual({ invoice_id: "i1", amount_usd: 500 });
});

test("more requests than the page loads are never counted as all of them", async () => {
  signInAs("admin");
  const spy = respond((url) => [200, url.includes("/approvals/") ? approval : Array.from({ length: 500 }, (_, i) => ({ ...approval, id: `a${i}` }))]);
  renderWithApp(<Approvals />);
  expect(await screen.findByRole("radio", { name: "Waiting 500+" })).toBeInTheDocument();
  expect(String(spy.mock.calls[0][0])).toContain("limit=500");
}, 15_000);

test("a failed step offers retry with a note, skip and stop", async () => {
  signInAs("operator");
  const failure = { ...approval, kind: "failure", action_tool: null, action_args: {}, description: "The sales agent on 'qualify' couldn't finish: no contact", options: ["retry", "skip", "stop"], min_role: "operator", editable_fields: [] };
  const spy = respond((_u, init) => (init?.method === "POST" ? decided({}) : [200, [failure]]));
  renderWithApp(<Approvals />);
  const panel = await screen.findByRole("region", { name: "Decision" });
  expect(within(panel).getByText("Step failed")).toBeInTheDocument();
  await act(() => userEvent.type(screen.getByLabelText("Note for the agent if it retries (optional)"), "Use the billing email"));
  await act(() => userEvent.click(screen.getByRole("button", { name: "Retry" })));
  expect(posted(spy)).toEqual({ approved: true, choice: "retry", comment: "Use the billing email" });
  expect(screen.getByRole("button", { name: "Skip step" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Stop run" })).toBeInTheDocument();
});

test("a budget request is allow more or stop", async () => {
  signInAs("operator");
  const budget = { ...approval, kind: "budget", action_tool: null, action_args: { reason: "tokens", tokens: 20431 }, description: "The sales agent reached its limit", min_role: "operator", editable_fields: [] };
  respond(() => [200, [budget]]);
  renderWithApp(<Approvals />);
  expect(await screen.findByRole("button", { name: "Allow more" })).toBeInTheDocument();
  expect(within(screen.getByRole("region", { name: "Decision" })).getByText("20,431 tokens")).toBeInTheDocument();
});

test("on a phone the list shows alone until a request is opened", async () => {
  signInAs("admin");
  respond(() => [200, [approval]]);
  renderWithApp(<Approvals />);
  const decision = await screen.findByRole("region", { name: "Decision", hidden: true });
  // Hidden below the large breakpoint, so the page never scrolls sideways; shown beside the list on desktop.
  expect(decision).toHaveClass("hidden", "lg:flex");
});
