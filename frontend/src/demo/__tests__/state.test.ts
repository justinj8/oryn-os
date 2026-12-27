import type { S } from "@/api/client";
import { resetDemo } from "@/demo/server";
import { decide, finished, fire, freshDemo, get, patch, post, request, run, signIn, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

const TICKET = { name: "Ann Lee", email: "ann.lee@example.com", subject: "Refund", body: "Please refund $450 on INV-1001" };

/** Loads the page again: the modules start from nothing and find what was kept. */
async function refresh() {
  vi.clearAllTimers();
  vi.resetModules();
  return import("./helpers");
}

test("the numbers, the audit log and the workflow count move with what you do", async () => {
  await signIn("operator");
  const totals = async () => ({
    overview: await get<S["OverviewMetrics"]>("/api/metrics/overview", { range: 7 }),
    series: await get<{ day: string; runs: number }[]>("/api/metrics/timeseries", { range: 7 }),
    tickets: (await get<S["WorkflowOut"][]>("/api/workflows")).find((w) => w.trigger_event === "ticket.created")!.runs_total,
  });
  const before = await totals();
  const id = await fire("ticket.created", TICKET);
  const a = await request(id);
  await signIn("admin");
  await decide(a, { approved: true });
  await finished(id);
  const after = await totals();
  expect(after.overview.runs_total).toBe(before.overview.runs_total + 1);
  expect(after.series.at(-1)!.runs).toBe(before.series.at(-1)!.runs + 1);
  expect(after.series.reduce((n, d) => n + d.runs, 0)).toBe(after.overview.runs_total);
  expect(after.tickets).toBe(before.tickets + 1);
  expect((await get<S["AuditPage"]>("/api/audit")).items[0]).toMatchObject({ who: "Adam Admin", what: "approved “Refund $450.00”", target_id: a.id });
  expect(after.overview).toMatchObject({ simulated_share: 1, savings_basis: expect.stringMatching(/^An estimate, not a measurement: .* at 12 minutes each.* valued at \$55\.$/) });
});

test("what you did is still there after a refresh, and a run carries on", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", TICKET);
  await wait(400); // still reading the ticket
  const again = await refresh();
  const a = await again.request(id);
  expect(a.description).toBe("Refund $450.00");
  const later = await refresh();
  await later.signIn("admin");
  await later.decide(a, { approved: true });
  expect((await later.finished(id)).outcome_summary).toBe("Refunded $450.00 on INV-1001.");
});

test("a run cancelled before a refresh stays cancelled after it", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", TICKET);
  await post(`/api/runs/${id}/cancel`);
  const again = await refresh();
  await again.wait(10_000);
  expect((await again.run(id)).status).toBe("cancelled");
});

test("a state kept by another version of the demo is left behind", async () => {
  await signIn("admin");
  const w = (await get<S["WorkflowOut"][]>("/api/workflows"))[0];
  await patch(`/api/workflows/${w.id}`, { enabled: false });
  const kept = JSON.parse(localStorage.getItem("oryn.demo")!);
  localStorage.setItem("oryn.demo", JSON.stringify({ ...kept, v: -1 }));
  const again = await refresh();
  expect((await again.get<S["WorkflowOut"][]>("/api/workflows")).find((x) => x.id === w.id)!.enabled).toBe(true);
});

test("Reset puts everything back", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", TICKET);
  await finished(id);
  resetDemo();
  await expect(run(id)).rejects.toThrow("run not found");
  expect(await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).toHaveLength(5);
});

test("search finds an agent, a run and a request by the customer's name", async () => {
  await signIn("viewer");
  const id = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "sales")!.id;
  expect(JSON.stringify(await get("/api/search", { q: "sales" }))).toContain(`/agents/${id}`);
  expect(JSON.stringify(await get("/api/search", { q: "nina" }))).toContain("Nina Alvarez");
});
