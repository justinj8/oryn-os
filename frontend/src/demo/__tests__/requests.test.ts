/** What a person sees of a request, and how runs, requests and schedules are found. */
import type { S } from "@/api/client";
import { decide, finished, fire, freshDemo, get, patch, post, request, signIn, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

type Request = S["ApprovalOut"];
const LEAD = { name: "Robin Vega", email: "robin.vega@example.com", phone: "+12025550190", company: "Vega Homes", need: "heat pump install", notes: "Could you do 15% off?", budget_usd: 8200, requested_discount_pct: 15 };
const one = (id: string) => get<Request>(`/api/approvals/${id}`);

test("a request says who the customer is, what they wrote, what it touches and who is asking", async () => {
  await signIn("operator");
  const a = await request(await fire("lead.created", LEAD));
  const sales = (await get<S["AgentOut"][]>("/api/agents")).find((x) => x.key === "sales")!;
  const asked = {
    customer: { name: "Robin Vega", company: "Vega Homes", email: "robin.vega@example.com", phone: "+12025550190" },
    customer_message: "Could you do 15% off?",
    about: "Deal “Heat Pump Install — Vega Homes”, $8,200.00",
    agent_id: sales.id,
    agent_name: "Sales",
    agent_note: null,
    decided_by_name: null,
    escalates_to: "admin",
    risk_reasons: ["an action like this always needs a person", "a discount of 15% is over the 10% limit"],
  };
  expect(a).toMatchObject({ ...asked, can_decide: false, blocked_reason: expect.stringContaining("you started this run, so someone else must approve it") });
  // The same request, wherever it's read and whoever may decide it.
  await signIn("owner");
  expect(await one(a.id)).toMatchObject({ ...asked, can_decide: true, blocked_reason: null });
  expect((await get<Request[]>("/api/approvals", { status: "pending" })).find((x) => x.id === a.id)).toEqual(await one(a.id));
  expect(await decide(a, { approved: true })).toMatchObject({ status: "approved", can_decide: false, blocked_reason: null, decided_by_name: "Olivia Owner", escalates_to: null });
  await expect(one("nope")).rejects.toMatchObject({ status: 404 });
});

test("a viewer sees a request but can't decide it", async () => {
  await signIn("operator");
  const a = await request(await fire("lead.created", LEAD));
  await signIn("viewer");
  expect(await one(a.id)).toMatchObject({ can_decide: false, blocked_reason: "this approval requires role operator or higher" });
});

test("a visitor asking about someone's invoice isn't shown as that customer", async () => {
  await signIn("operator");
  const { session_id } = await post<{ session_id: string }>("/api/chat/northwind/sessions");
  const text = "I want a refund of $300 on INV-1004";
  const { approval_id } = await post<S["AgentReply"]>(`/api/chat/northwind/sessions/${session_id}/messages`, { text });
  const a = await one(approval_id!);
  expect(a).toMatchObject({ customer: null, customer_message: text, agent_name: "Support" });
  expect(a.about).toMatch(/^Invoice INV-1004 for \S+ \S+, \$[\d,.]+ \w+$/);
});

test("every request that came with the demo says who it was for, and none still speaks in codes", async () => {
  await signIn("owner");
  const all = await get<Request[]>("/api/approvals");
  expect(all.length).toBeGreaterThan(30);
  for (const a of all.filter((x) => x.kind === "action")) {
    expect(a.customer?.name ?? a.customer_message).toBeTruthy();
    expect(a.agent_name).toBeTruthy();
  }
  for (const a of all) expect(a.risk_reasons.join("; ")).not.toMatch(/exceeds|autonomy|high-risk/);
});

test("runs are found by the customer's name, company, email or phone, and the counts agree", async () => {
  await signIn("operator");
  const id = await fire("lead.created", LEAD);
  await wait(3000);
  for (const q of ["robin vega", "Vega Homes", "robin.vega@", "(202) 555-0190"]) {
    const { items } = await get<S["RunPage"]>("/api/runs", { q });
    expect(items.map((r) => r.id)).toContain(id);
    expect((await get<Record<string, number>>("/api/runs/counts", { q })).all).toBe(items.length);
  }
  // A text only carries a number; the name on file finds it.
  await post("/api/webhooks/northwind/twilio/sms", { From: LEAD.phone, Body: "What is your refund policy?", MessageSid: "m1" });
  expect((await get<S["RunPage"]>("/api/runs", { q: "robin vega" })).items.map((r) => r.title)).toContain(`Texts with ${LEAD.phone}`);
  const hits = await get<S["SearchHit"][]>("/api/search", { q: "robin vega" });
  expect(hits.some((h) => h.kind === "run" && h.id === id)).toBe(true);
});

test("runs come a page at a time without skipping any, and a page that can't be found says so", async () => {
  await signIn("viewer");
  const seen: string[] = [];
  let before: string | null | undefined;
  do {
    const page: S["RunPage"] = await get("/api/runs", { limit: 40, ...(before && { before }) });
    seen.push(...page.items.map((r) => r.id));
    before = page.next_cursor;
    if (before) expect(before).toBe(`${page.items[39].started_at}~${page.items[39].id}`);
  } while (before);
  expect(new Set(seen).size).toBe(seen.length);
  expect(seen.length).toBe((await get<Record<string, number>>("/api/runs/counts")).all);
  await expect(get("/api/runs", { before: "yesterday" })).rejects.toMatchObject({ status: 422, detail: "that page can't be found; start again from the first page" });
});

test("a decision in the activity list says who made it and what they said", async () => {
  await signIn("operator");
  const a = await request(await fire("lead.created", LEAD));
  const asked = (await get<S["ActivityItem"][]>("/api/activity")).find((i) => i.id === `approval_requested:${a.id}`)!;
  expect(asked.href).toBe(`/approvals/${a.id}`);
  await signIn("owner");
  await decide(a, { approved: false, comment: "Too much" });
  const said = (await get<S["ActivityItem"][]>("/api/activity")).find((i) => i.id === `approval_decided:${a.id}`)!;
  expect(said).toMatchObject({ title: "Rejected: Apply a 15% discount", detail: "Olivia Owner: Too much", href: `/runs/${a.run_id}` });
});

test("operators can pause and resume a scheduled task", async () => {
  await signIn("operator");
  const task = (await get<S["ScheduleOut"][]>("/api/schedules")).find((s) => s.name === "Morning invoice sweep")!;
  expect(task.workflow_state).toBeNull();
  expect(await post(`/api/schedules/${task.id}/pause`)).toMatchObject({ enabled: false, next_runs: [] });
  expect((await get<S["SearchHit"][]>("/api/search", { q: "invoice sweep" })).map((h) => [h.kind, h.subtitle])).toContainEqual(["schedule", "Paused"]);
  const back = await post<S["ScheduleOut"]>(`/api/schedules/${task.id}/resume`);
  expect(back).toMatchObject({ enabled: true, next_runs: task.next_runs });
  expect((await get<S["SearchHit"][]>("/api/search", { q: "invoice sweep" })).find((h) => h.kind === "schedule")).toEqual({ kind: "schedule", id: task.id, title: task.name, subtitle: "Weekdays at 08:30", href: `/schedules/${task.id}` });
  await signIn("owner");
  expect((await get<S["AuditPage"]>("/api/audit")).items.slice(0, 2).map((e) => e.what)).toEqual(["resumed the schedule Morning invoice sweep", "paused the schedule Morning invoice sweep"]);
});

test("a task whose workflow is off runs nothing and says why; an archived one is put away with it", async () => {
  await signIn("admin");
  const tasks = () => get<S["ScheduleOut"][]>("/api/schedules");
  const planned = async () => (await get<S["CalendarOut"]>("/api/calendar", { start: "2027-01-13T00:00:00Z", end: "2027-02-13T00:00:00Z", layers: "scheduled" })).items.filter((i) => i.schedule_id === weekly.id);
  const weekly = (await tasks()).find((s) => s.target === "workflow")!;
  expect(weekly.workflow_state).toBe("on");
  expect((await planned()).length).toBeGreaterThan(0);

  await patch(`/api/workflows/${weekly.workflow_id}`, { enabled: false });
  expect((await tasks()).find((s) => s.id === weekly.id)).toMatchObject({ workflow_state: "off", next_runs: [] });
  expect(await planned()).toEqual([]);
  await expect(post(`/api/schedules/${weekly.id}/run-now`)).rejects.toMatchObject({ status: 409, detail: "couldn't start it: its workflow is off; turn the workflow on first" });
  expect((await get<S["SearchHit"][]>("/api/search", { q: weekly.name })).find((h) => h.kind === "schedule")!.subtitle).toBe("Its workflow is off");
  expect((await get<S["SearchHit"][]>("/api/search", { q: weekly.name })).find((h) => h.kind === "workflow")!.subtitle).toBe("Turned off");

  await patch(`/api/workflows/${weekly.workflow_id}`, { archived: true });
  expect((await tasks()).some((s) => s.id === weekly.id)).toBe(false);
  expect(await get<S["SearchHit"][]>("/api/search", { q: weekly.name }).then((h) => h.filter((x) => x.kind !== "run"))).toEqual([]);
  await expect(post(`/api/schedules/${weekly.id}/run-now`)).rejects.toThrow("its workflow is archived; bring the workflow back first");
});

test("running a workflow again says that it was listening", async () => {
  await signIn("operator");
  const id = await fire("lead.created", { ...LEAD, budget_usd: 900, requested_discount_pct: 0 });
  await finished(id);
  expect(await post(`/api/runs/${id}/rerun`)).toMatchObject({ created: true, run_ids: [expect.any(String)], listening: 1 });
});
