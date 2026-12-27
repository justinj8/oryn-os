/** Scheduled tasks, what the calendar says of them, and the runs they start. */
import type { S } from "@/api/client";
import { decide, del, finished, fire, freshDemo, get, patch, post, request, run, signIn, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

type Schedule = S["ScheduleOut"];
const NINE = { kind: "daily", times: ["09:00"] };
const make = (more: Record<string, unknown> = {}) => post<Schedule>("/api/schedules", { name: "Check invoices", cadence: NINE, target: "agent_task", agent_role: "ops", goal: "Check for overdue invoices.", ...more });
const calendar = async (id: string) => {
  const day = 86_400_000;
  const [start, end] = [Date.now(), Date.now() + 3 * day].map((t) => new Date(t).toISOString());
  return (await get<S["CalendarOut"]>("/api/calendar", { start, end, layers: "scheduled" })).items.filter((i) => i.schedule_id === id);
};

test("the calendar says when an agent that a task or its workflow needs is paused", async () => {
  await signIn("admin");
  const task = await make();
  const lead = (await get<S["WorkflowOut"][]>("/api/workflows")).find((w) => w.name === "New lead workflow")!;
  const flow = await make({ name: "Weekly leads", target: "workflow", workflow_id: lead.id, agent_role: null, goal: null });
  const plain = (await calendar(task.id))[0].subtitle;
  expect(plain).toBe(task.description);
  await post(`/api/agents/${(await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "ops")!.id}/pause`, {});
  expect((await calendar(task.id))[0].subtitle).toBe(`${plain} · Billing ops is paused`);
  await post("/api/agents/pause", {});
  expect((await calendar(flow.id))[0].subtitle).toMatch(/ · Sales and Scheduler are paused$/);
});

test("changing a task keeps its skipped times, unless when it runs really changed", async () => {
  await signIn("admin");
  const s = await make();
  const [next] = s.next_runs;
  await post(`/api/schedules/${s.id}/skip`, { occurrence: next, skip: true });
  const kept = await patch<Schedule>(`/api/schedules/${s.id}`, { name: "Check the invoices", cadence: s.cadence, timezone: s.timezone });
  expect(kept).toMatchObject({ name: "Check the invoices", skip_occurrences: [next] });
  expect(await patch<Schedule>(`/api/schedules/${s.id}`, { cadence: NINE })).toMatchObject({ skip_occurrences: [next] });
  expect(await patch<Schedule>(`/api/schedules/${s.id}`, { cadence: { kind: "daily", times: ["10:00"] } })).toMatchObject({ skip_occurrences: [] });
});

test("a run can't be done again once the schedule that started it is gone", async () => {
  await signIn("admin");
  const weekly = (await get<S["WorkflowOut"][]>("/api/workflows")).find((w) => w.name === "Weekly schedule workflow")!;
  const s = await make({ target: "workflow", workflow_id: weekly.id, agent_role: null, goal: null });
  const { run_id } = await post<S["RunNowOut"]>(`/api/schedules/${s.id}/run-now`);
  await finished(run_id!);
  const listed = async () => (await get<S["RunPage"]>("/api/runs")).items.find((r) => r.id === run_id)!.rerunnable;
  expect([(await run(run_id!)).rerunnable, await listed()]).toEqual([true, true]);
  await del(`/api/schedules/${s.id}`);
  expect([(await run(run_id!)).rerunnable, await listed()]).toEqual([false, false]);
  await expect(post(`/api/runs/${run_id}/rerun`)).rejects.toMatchObject({ status: 409, message: "the schedule that started this run has been deleted" });
});

test("whoever has waited longest for a decision comes first, and the decided ones newest first", async () => {
  await signIn("operator");
  await request(await fire("ticket.created", { name: "Lee Park", email: "lee@example.com", subject: "Refund", body: "Please refund $300 on INV-1004" }));
  await wait(60_000);
  const newest = await request(await fire("ticket.created", { name: "Ana Cruz", email: "ana@example.com", subject: "Refund", body: "Please refund $320 on INV-1006" }));
  const times = (list: S["ApprovalOut"][]) => list.map((a) => a.requested_at);
  const waiting = await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending", limit: 500 });
  expect(waiting.length).toBeGreaterThan(3);
  expect(waiting.at(-1)!.id).toBe(newest.id);
  expect(times(waiting)).toEqual(times(waiting).sort());
  expect(await get("/api/approvals", { status: "pending", limit: 2 })).toEqual(waiting.slice(0, 2));
  await signIn("admin");
  await decide(newest, { approved: false });
  const all = await get<S["ApprovalOut"][]>("/api/approvals", { status: "rejected" });
  expect(times(all)).toEqual(times(all).sort().reverse());
});
