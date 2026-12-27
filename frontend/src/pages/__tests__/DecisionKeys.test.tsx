import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { setAuth } from "@/api/client";
import { useShortcuts } from "@/hooks/useShortcuts";
import Approvals from "@/pages/Approvals";
import { renderWithApp } from "@/test/render";

const base = {
  run_id: "r1", run_title: "New lead · Dana Reyes", step_id: "s", kind: "action", action_tool: "billing.issue_refund",
  action_args: { amount_usd: 750 }, risk_reasons: ["over the limit"], min_role: "operator", status: "pending",
  requested_at: new Date().toISOString(), expires_at: null, decided_by: null, decided_at: null, comment: null,
  escalation_level: 0, options: [], editable_fields: [], response: null,
};
const refund = { ...base, id: "a1", description: "Refund Dana" };
const discount = { ...base, id: "a2", description: "Discount for Sam" };
const question = { ...base, id: "a3", kind: "question", action_tool: null, action_args: {}, description: "Which day suits?" };

/** The app's router around the page, with the app-wide shortcuts running beside it. */
function App({ go = {} }: { go?: Record<string, () => void> }) {
  useShortcuts({ onPalette: () => {}, onHelp: () => {}, go });
  const loc = useLocation();
  return (
    <>
      <output data-testid="at">{loc.pathname + loc.search}</output>
      <Routes>
        <Route path="/approvals/:approvalId?" element={<Approvals />} />
      </Routes>
    </>
  );
}

let rows: { id: string; status: string }[];
let decisions: string[];

beforeEach(() => {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem(
    "oryn.session",
    JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "admin" }] }),
  );
  setAuth({ token: "tok", tenantId: "t1" });
  decisions = [];
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    const id = url.match(/approvals\/([^/?]+)/)?.[1];
    let body: unknown = url.includes("status=pending") ? rows.filter((r) => r.status === "pending") : rows;
    if (id && init?.method === "POST") {
      const { approved } = JSON.parse(String(init.body));
      decisions.push(`${id}:${approved ? "yes" : "no"}`);
      rows = rows.map((r) => (r.id === id ? { ...r, status: approved ? "approved" : "rejected" } : r));
    }
    if (id) body = rows.find((r) => r.id === id);
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
});

const press = (key: string, init: object = {}) => act(async () => void fireEvent.keyDown(document.body, { key, ...init }));
const decision = () => screen.findByRole("region", { name: "Decision" });

test("G then R goes to Runs and decides nothing", async () => {
  rows = [refund, discount];
  const toRuns = vi.fn();
  renderWithApp(<App go={{ r: toRuns }} />, "/approvals/a1");
  await within(await decision()).findByText("Refund Dana");
  await press("g");
  await press("r");
  expect(toRuns).toHaveBeenCalledOnce();
  expect(decisions).toEqual([]);
});

test("the letter after G never decides, even when it goes nowhere", async () => {
  rows = [refund];
  renderWithApp(<App />, "/approvals/a1");
  await within(await decision()).findByText("Refund Dana");
  await press("g");
  await press("a");
  expect(decisions).toEqual([]);
  await press("a");
  await waitFor(() => expect(decisions).toEqual(["a1:yes"]));
});

test("keys do nothing while the decision is hidden, and work once it is open", async () => {
  const css = document.head.appendChild(document.createElement("style"));
  css.textContent = ".hidden { display: none }"; // a narrow window: the list shows alone
  rows = [refund];
  renderWithApp(<App />, "/approvals");
  await screen.findByText("Refund Dana", { selector: "button *" });
  await press("a");
  expect(decisions).toEqual([]);
  css.remove();
  await press("a");
  await waitFor(() => expect(decisions).toEqual(["a1:yes"]));
});

test("pressing twice, or holding the key, decides one request", async () => {
  rows = [refund, discount];
  renderWithApp(<App />, "/approvals/a1");
  await within(await decision()).findByText("Refund Dana");
  await press("a", { repeat: true });
  expect(decisions).toEqual([]);
  await press("a");
  await within(await decision()).findByText("Discount for Sam");
  expect(within(await decision()).getByRole("button", { name: "Approve" })).toBeDisabled(); // nor a double-click
  await press("a");
  expect(decisions).toEqual(["a1:yes"]);
  await waitFor(() => expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled(), { timeout: 2000 });
  await press("a");
  await waitFor(() => expect(decisions).toEqual(["a1:yes", "a2:yes"]));
});

test("a request arriving does not replace the one on screen", async () => {
  rows = [refund];
  const { client } = renderWithApp(<App />, "/approvals");
  await within(await decision()).findByText("Refund Dana");
  rows = [discount, refund];
  await act(() => client.invalidateQueries({ queryKey: ["approvals"] }));
  await screen.findByText("Discount for Sam");
  expect(within(await decision()).getByText("Refund Dana")).toBeInTheDocument();
});

test("a half-typed answer is still there after looking at another request", async () => {
  rows = [question, refund];
  renderWithApp(<App />, "/approvals/a3");
  await act(async () => userEvent.type(await screen.findByLabelText("Your answer"), "Tuesday, but"));
  await act(() => userEvent.click(screen.getByRole("button", { name: /Refund Dana/ })));
  await within(await decision()).findByText("Refund Dana");
  await act(() => userEvent.click(screen.getByRole("button", { name: /Which day suits/ })));
  expect(await screen.findByLabelText("Your answer")).toHaveValue("Tuesday, but");
});

test("the list works from the keyboard and History survives a reload", async () => {
  rows = [refund, { ...discount, status: "approved" }];
  renderWithApp(<App />, "/approvals");
  await act(() => userEvent.click(screen.getByRole("radio", { name: "History" })));
  const row = await screen.findByRole("button", { name: /Discount for Sam/ });
  row.focus();
  await act(() => userEvent.keyboard("{Enter}"));
  expect(screen.getByRole("button", { name: /Discount for Sam/ })).toHaveAttribute("aria-current", "true");
  const at = screen.getByTestId("at").textContent!;
  expect(at).toBe("/approvals/a2?view=history");
});

test("opening a History link shows History", async () => {
  rows = [refund, { ...discount, status: "approved" }];
  renderWithApp(<App />, "/approvals/a2?view=history");
  expect(await screen.findByRole("button", { name: /Discount for Sam/ })).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: "History" })).toBeChecked();
});
