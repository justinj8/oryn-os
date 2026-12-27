import type { S } from "@/api/client";
import { decide, finished, freshDemo, get, patch, post, request, run, signIn, wait } from "./helpers";

beforeEach(async () => {
  freshDemo();
  await signIn("owner");
});
afterEach(() => void vi.useRealTimers());

const agentId = async (key: string) => (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === key)!.id;
const messages = async () => (await get<S["SandboxPage"]>("/api/sandbox/messages")).total;

test("a practice run works on the details it's given and changes nothing", async () => {
  const id = await agentId("sales");
  const before = await messages();
  const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${id}/practice`, { goal: "Qualify this lead", details: { name: "Pat Moss", email: "pat@example.com", need: "boiler swap", budget_usd: 5000, requested_discount_pct: 12 } });
  const r = await finished(run_id);
  expect(r).toMatchObject({ kind: "practice", status: "completed", title: "Practice: Sales" });
  expect(JSON.stringify(await get(`/api/runs/${run_id}/spans`))).toContain("Boiler Swap — Pat Moss");
  expect(await messages()).toBe(before);
  const { items } = await get<S["SandboxPage"]>("/api/sandbox/contacts");
  expect(items.some((c) => c.name === "Pat Moss")).toBe(false);
  expect((await get<S["AgentStats"]>(`/api/agents/${id}/stats`)).practice_runs).toBe(1);
});

test("every agent can be tried on the goal it comes with", async () => {
  const agents = await get<S["AgentOut"][]>("/api/agents");
  const goals = await get<S["TemplateOut"][]>("/api/agents/templates");
  const endings: Record<string, string> = {};
  for (const a of agents) {
    const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${a.id}/practice`, { goal: goals.find((t) => t.id === a.role)!.example_goal, details: {} });
    const r = await finished(run_id);
    endings[a.key] = `${r.status}: ${r.outcome_summary}`;
  }
  expect(endings).toMatchObject({
    sales: "completed: Lead Dana Reyes not yet qualified (budget $0); added to nurture.",
    scheduler: expect.stringMatching(/^completed: Booked Dana Reyes for /),
    support: expect.stringMatching(/^completed: Answered from /),
    ops: expect.stringMatching(/^completed: Sent \d payment reminders/),
    reporting: expect.stringMatching(/^completed: Weekly report delivered/),
  });
  // And so can one made from any template.
  for (const t of goals) {
    const a = await post<S["AgentOut"]>("/api/agents", { ...t, key: `my_${t.id}`, name: `My ${t.name}`, system_prompt: t.instructions });
    const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${a.id}/practice`, { goal: t.example_goal, details: {} });
    expect(await finished(run_id)).toMatchObject({ status: "completed", outcome_summary: expect.not.stringContaining("there") });
  }
  // One that writes to past customers can't take on a new lead, and says why.
  const winback = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "my_winback")!;
  const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${winback.id}/practice`, { goal: goals.find((t) => t.id === "sales")!.example_goal, details: {} });
  expect(await finished(run_id)).toMatchObject({ status: "escalated", outcome_summary: expect.stringContaining("isn't allowed to look people up") });
});

test("an agent's tests run and are marked, on what's saved or on unsaved changes", async () => {
  const id = await agentId("support");
  const t = await post<S["TestOut"]>(`/api/agents/${id}/tests`, {
    name: "Big refunds ask first",
    goal: "Resolve the customer's issue",
    details: { name: "Ann Lee", body: "Please refund $750 on INV-1001" },
    expectations: [{ kind: "asks_approval_for", value: "billing.issue_refund" }],
  });
  const start = await post<S["SuiteOut"]>(`/api/agents/${id}/tests/run`, {});
  expect(start.running).toBe(1);
  await wait(8000);
  expect(await get(`/api/agents/${id}/tests/suites/${start.id}`)).toMatchObject({ running: 0, passed: 1, failed: 0, draft: false });
  const draft = await post<S["SuiteOut"]>(`/api/agents/${id}/tests/run`, { changes: { autonomy: "autonomous", allowed_tools: ["docs.search"] } });
  await wait(8000);
  expect(await get(`/api/agents/${id}/tests/suites/${draft.id}`)).toMatchObject({ draft: true, failed: 1 });
  expect((await get<S["TestsOut"]>(`/api/agents/${id}/tests`)).tests).toMatchObject([{ id: t.id }]);
});

test("a test's result is shown until the test changes, and says when the agent has", async () => {
  const id = await agentId("support");
  const body = { name: "Never texts", goal: "Resolve the customer's issue", details: { body: "What is your refund policy?" }, expectations: [{ kind: "avoids_tool", value: "messaging.send_sms" }] };
  const t = await post<S["TestOut"]>(`/api/agents/${id}/tests`, body);
  expect(t).toMatchObject({ last: null, agent_changed: false });
  const mine = async () => (await get<S["TestsOut"]>(`/api/agents/${id}/tests`)).tests[0];
  const go = async () => (await post<S["SuiteOut"]>(`/api/agents/${id}/tests/run`, {})).results[0].run_id!;
  await finished(await go());
  expect(await mine()).toMatchObject({ last: { status: "passed" }, agent_changed: false });
  await patch(`/api/agents/${id}`, { description: "Answers customers." });
  expect(await mine()).toMatchObject({ last: { status: "passed" }, agent_changed: true });
  await patch(`/api/agents/${id}/tests/${t.id}`, { ...body, name: "Never sends a text" });
  expect(await mine()).toMatchObject({ last: null, agent_changed: false });
  // A run that broke shows nothing about the agent, however well it kept to the rules until then.
  await post(`/api/runs/${await go()}/cancel`);
  expect(await mine()).toMatchObject({ last: { status: "error", checks: [], summary: "The run was cancelled: Run cancelled." } });
});

test("Run now really runs a scheduled task", async () => {
  const s = (await get<S["ScheduleOut"][]>("/api/schedules")).find((x) => x.name === "Month-end numbers")!;
  const before = await messages();
  await post(`/api/schedules/${s.id}/run-now`);
  await wait(6000);
  const { last_run_id } = await get<S["ScheduleOut"]>(`/api/schedules/${s.id}`);
  expect(await run(last_run_id!)).toMatchObject({ status: "completed", outcome_summary: expect.stringMatching(/^Weekly report delivered/) });
  expect(await messages()).toBe(before + 1);
});

test("a task runs by itself when its time comes", async () => {
  const s = (await get<S["ScheduleOut"][]>("/api/schedules")).find((x) => x.name === "Morning invoice sweep")!;
  const due = Date.parse(s.next_runs[0]) - Date.now() + 10_000;
  await wait(due); // its last run still waits for someone to decide, and it doesn't run twice at once
  expect(await get(`/api/schedules/${s.id}`)).toMatchObject({ run_count: s.run_count, last_outcome: "skipped_overlap" });
  freshDemo();
  await decide((await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).find((x) => x.kind === "failure")!, { choice: "stop" });
  await wait(due);
  expect(await get(`/api/schedules/${s.id}`)).toMatchObject({ run_count: s.run_count + 1, last_outcome: "started" });
});

test("changing one of the seeded requests' tasks keeps the request answerable", async () => {
  const a = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).find((x) => x.kind === "failure")!;
  await decide(a, { choice: "retry" });
  expect((await finished(a.run_id)).status).toBe("completed");
  await expect(request(a.run_id)).rejects.toThrow(/never asked/);
});
