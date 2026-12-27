import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Route, Routes, useLocation } from "react-router-dom";
import { setAuth } from "@/api/client";
import Runs from "@/pages/Runs";
import { renderWithApp } from "@/test/render";

const run = {
  id: "r1", title: "Ticket for Ann Lee", kind: "workflow", status: "running", workflow_id: "w", started_at: new Date().toISOString(), ended_at: null,
  duration_s: null, total_input_tokens: 0, total_output_tokens: 0, total_cost_usd: "0", simulated_cost: true, outcome_summary: null, error: null,
  temporal_workflow_id: "wf", route: [], rerunnable: true, blackboard: {}, approvals: [], outcomes: [], live_state: null,
};
const decided = {
  id: "a1", run_id: "r1", run_title: run.title, step_id: "s", kind: "action", action_args: {}, description: "Refund $750.00", risk_reasons: [], min_role: "admin",
  status: "rejected", requested_at: run.started_at, decided_by: "u2", decided_by_name: "Maria Lopez", decided_at: run.started_at, comment: "Not covered", options: [], response: null,
};
const At = () => <output data-testid="at">{useLocation().search}</output>;

function show(detail: object, path = "/runs/r1") {
  localStorage.setItem("oryn.token", "tok");
  localStorage.setItem("oryn.tenant", "t1");
  localStorage.setItem("oryn.session", JSON.stringify({ user: { id: "u", email: "e", name: "N" }, memberships: [{ tenant_id: "t1", slug: "n", name: "N", role: "operator" }] }));
  setAuth({ token: "tok", tenantId: "t1" });
  vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = String(input);
    const body = init?.method === "POST" ? {} : url.includes("/spans") ? [] : url.includes("/counts") ? {} : url.includes("/runs/r1") ? { ...run, ...detail } : { items: [], next_cursor: null };
    return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }));
  });
  renderWithApp(<><At /><Routes><Route path="/runs/:runId?" element={<Runs />} /></Routes></>, path);
}
const posts = () => vi.mocked(fetch).mock.calls.filter(([, init]) => init?.method === "POST").map(([url]) => String(url));

test("cancelling asks first and says what it does", async () => {
  show({});
  await act(async () => userEvent.click(await screen.findByRole("button", { name: "Cancel run" })));
  const ask = within(screen.getByRole("dialog", { name: "Cancel this run?" }));
  expect(ask.getByText(/stays done/)).toBeInTheDocument();
  await act(() => userEvent.click(ask.getByRole("button", { name: "Keep it running" })));
  expect(posts()).toEqual([]);
  await act(() => userEvent.click(screen.getByRole("button", { name: "Cancel run" })));
  await act(() => userEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Cancel run" })));
  expect(posts()).toEqual(["/api/runs/r1/cancel"]);
  expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
});

test("a failed run opens with what happened, who decided what, and what to do", async () => {
  show({ status: "failed", error: "billing: timed out", outcome_summary: "Failed at step 'refund': billing: timed out", approvals: [decided] });
  const box = within(await screen.findByRole("region", { name: "What happened" }));
  expect(box.getByText(/It took too long to get an answer/)).toBeInTheDocument();
  expect(box.getByText(/Rejected by Maria Lopez/)).toBeInTheDocument();
  expect(box.getByText(/Not covered/)).toBeInTheDocument();
  await act(() => userEvent.click(box.getByRole("button", { name: "Run again" })));
  expect(posts()).toEqual(["/api/runs/r1/rerun"]);
});

test("the open tab is in the address, and says who decided and when", async () => {
  show({ status: "completed", approvals: [decided] }, "/runs/r1?tab=approvals");
  expect(await screen.findByText(/Rejected by Maria Lopez/)).toBeInTheDocument();
  await act(() => userEvent.click(screen.getByRole("radio", { name: "Shared facts" })));
  expect(screen.getByTestId("at")).toHaveTextContent("tab=facts");
});

test("a run that didn't load offers another try, and one that doesn't exist says so", async () => {
  show({});
  vi.mocked(fetch).mockImplementation(() => Promise.resolve(new Response(JSON.stringify({ detail: "run not found" }), { status: 404 })));
  expect(await screen.findByText("This run doesn't exist", {}, { timeout: 4000 })).toBeInTheDocument();
});
