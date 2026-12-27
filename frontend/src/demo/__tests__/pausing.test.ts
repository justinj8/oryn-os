/** Pausing an agent: its runs wait and carry on, nothing fails, and practice still works. */
import type { S } from "@/api/client";
import { onDemoEvent } from "@/demo/server";
import { omit } from "@/demo/world";
import { decide, del, finished, fire, freshDemo, get, patch, post, request, run, signIn, steps, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

type Agent = S["AgentOut"];
const agent = async (key: string) => (await get<Agent[]>("/api/agents")).find((a) => a.key === key)!;
const pause = async (key: string, reason = "") => post<Agent>(`/api/agents/${(await agent(key)).id}/pause`, { reason });
const resume = async (key: string) => post<Agent>(`/api/agents/${(await agent(key)).id}/resume`);
const lead = { name: "Theo Park", email: "theo.park@example.com", phone: "+12025550144", need: "duct cleaning", budget_usd: 2500, source: "web" };

test("pausing keeps who did it and why, and changes nothing else about the agent", async () => {
  await signIn("operator");
  const before = await agent("sales");
  expect(before).toMatchObject({ paused_at: null, paused_by: null, paused_reason: "", waiting_runs: 0 });
  expect(await pause("sales", "  Wrong prices  ")).toEqual({ ...before, paused_at: expect.any(String), paused_by: "Priya Operator", paused_reason: "Wrong prices" });
  await signIn("admin");
  expect(await pause("sales", "Something else")).toMatchObject({ paused_by: "Priya Operator", paused_reason: "Wrong prices" }); // the first one stands
  expect(await resume("sales")).toEqual(before);
  await resume("sales");
  const words = (await get<{ items: S["AuditOut"][] }>("/api/audit")).items.map((e) => e.action);
  expect(words.filter((a) => a === "agent.paused" || a === "agent.resumed")).toEqual(["agent.resumed", "agent.paused"]);
  expect(await get<unknown[]>(`/api/agents/${before.id}/versions`)).toHaveLength(1);
});

test("who may pause one agent, and who may pause them all", async () => {
  await signIn("viewer");
  const { id } = await agent("sales");
  await expect(post(`/api/agents/${id}/pause`)).rejects.toMatchObject({ status: 403 });
  await signIn("operator");
  await expect(post("/api/agents/pause", {})).rejects.toMatchObject({ status: 403 });
  await expect(post(`/api/agents/${id}/pause`, { reason: "x".repeat(301) })).rejects.toMatchObject({ status: 422 });
  await expect(post("/api/agents/nope/pause")).rejects.toMatchObject({ status: 404 });
  await signIn("admin");
  const all = await get<Agent[]>("/api/agents");
  await pause("ops", "On holiday");
  await patch(`/api/agents/${(await agent("reporting")).id}`, { enabled: false });
  const paused = await post<Agent[]>("/api/agents/pause", { reason: "Stop everything" });
  expect(paused.map((a) => a.name)).toEqual(all.map((a) => a.name).filter((n) => n !== "Reporting"));
  expect(paused.find((a) => a.key === "ops")).toMatchObject({ paused_reason: "On holiday" });
  expect((await post<Agent[]>("/api/agents/resume")).map((a) => a.name)).toEqual(paused.map((a) => a.name));
  expect((await get<Agent[]>("/api/agents")).every((a) => a.paused_at === null)).toBe(true);
});

test("a run that needs a paused agent waits, says so, and carries on when the agent is resumed", async () => {
  await signIn("operator");
  const heard: string[] = [];
  const off = onDemoEvent((e) => heard.push(e.type));
  await pause("sales", "Wrong prices");
  const id = await fire("lead.created", lead);
  await wait(5000);
  expect(await run(id)).toMatchObject({ status: "running", outcome_summary: "Waiting for Sales to be resumed.", ended_at: null });
  const [span] = (await get<S["SpanOut"][]>(`/api/runs/${id}/spans`)).filter((s) => s.kind === "wait");
  expect(span).toMatchObject({ name: "Waiting for Sales to be resumed", status: "running", ended_at: null, input: { step: "sales", reason: "Wrong prices" } });
  expect(await agent("sales")).toMatchObject({ waiting_runs: 1 });
  await wait(48 * 3_600_000);
  expect(await run(id)).toMatchObject({ status: "running" }); // however long that takes
  expect(await resume("sales")).toMatchObject({ waiting_runs: 0, paused_at: null });
  expect(await finished(id)).toMatchObject({ status: "completed", outcome_summary: expect.not.stringMatching(/Waiting/) });
  expect((await get<S["SpanOut"][]>(`/api/runs/${id}/spans`)).find((s) => s.kind === "wait")).toMatchObject({ status: "ok", output: { resumed: true }, ended_at: expect.any(String) });
  expect(heard).toContain("agent.updated");
  off();
});

test("an agent paused in the middle of its work stops before its next action, and picks it up again", async () => {
  await signIn("operator");
  const id = await fire("lead.created", lead);
  const a = await agent("sales");
  await wait(700);
  await post(`/api/agents/${a.id}/pause`, {});
  const seen = (await steps(id)).filter((s) => s.startsWith("crm."));
  await wait(20_000);
  expect((await steps(id)).filter((s) => s.startsWith("crm."))).toEqual(seen);
  expect(await run(id)).toMatchObject({ status: "running", outcome_summary: "Waiting for Sales to be resumed." });
  await resume("sales");
  await finished(id);
  const did = (await get<S["SpanOut"][]>(`/api/runs/${id}/spans`)).filter((s) => s.kind === "tool_call").map((s) => `${s.name} ${JSON.stringify(s.input)}`);
  expect(new Set(did).size).toBe(did.length); // nothing was done twice
});

test("an action a person approves is still carried out, and then the run waits", async () => {
  await signIn("operator");
  const id = await fire("lead.created", { ...lead, budget_usd: 9000, need: "heat pump install", requested_discount_pct: 15 });
  const a = await request(id);
  await pause("sales");
  await signIn("admin");
  await decide(a, { approved: true });
  await wait(5000);
  expect(await steps(id)).toEqual(expect.arrayContaining(["crm.apply_discount (approved)", "Waiting for Sales to be resumed"]));
  expect(await run(id)).toMatchObject({ status: "running", outcome_summary: "Waiting for Sales to be resumed." });
});

test("a waiting run is still waiting after a refresh, and can be cancelled", async () => {
  await signIn("operator");
  await pause("sales");
  const id = await fire("lead.created", lead);
  await wait(3000);
  window.dispatchEvent(new StorageEvent("storage", { key: "oryn.demo" })); // opens the demo again from what was saved
  expect(await agent("sales")).toMatchObject({ paused_at: expect.any(String), waiting_runs: 1 });
  await post(`/api/runs/${id}/cancel`);
  expect(await run(id)).toMatchObject({ status: "cancelled", outcome_summary: "Run cancelled while waiting for a paused agent." });
  expect((await get<S["SpanOut"][]>(`/api/runs/${id}/spans`)).find((s) => s.kind === "wait")).toMatchObject({ output: { resumed: false } });
  expect(await agent("sales")).toMatchObject({ waiting_runs: 0 });
});

test("a task with a run waiting for a paused agent doesn't start another", async () => {
  await signIn("admin");
  const s = await post<S["ScheduleOut"]>("/api/schedules", { name: "Every five minutes", cadence: { kind: "interval", every: 15, unit: "minutes" }, target: "agent_task", agent_role: "ops", goal: "Check for overdue invoices.", overlap: "allow" });
  await pause("ops");
  await wait(16 * 60_000);
  const first = await get<S["ScheduleOut"]>(`/api/schedules/${s.id}`);
  expect(first).toMatchObject({ last_outcome: "started", run_count: 1 });
  await wait(15 * 60_000);
  expect(await get(`/api/schedules/${s.id}`)).toMatchObject({ last_outcome: "agent_paused", run_count: 1, last_run_id: first.last_run_id });
  const { run_id } = await post<S["RunNowOut"]>(`/api/schedules/${s.id}/run-now`); // a person who asks for a run gets one
  await wait(3000);
  expect(await run(run_id!)).toMatchObject({ outcome_summary: "Waiting for Billing ops to be resumed." });
});

test("practice ignores a pause", async () => {
  await signIn("operator");
  const { id } = await pause("sales");
  const { run_id } = await post<S["PracticeOut"]>(`/api/agents/${id}/practice`, { goal: "Qualify Dana Reyes, who wants a heat pump installed, and propose a quote." });
  expect(await finished(run_id)).toMatchObject({ outcome_summary: expect.not.stringMatching(/paused|Waiting/) });
});

test("deleting a paused agent doesn't leave its run waiting for ever", async () => {
  await signIn("admin");
  const b = omit(await agent("sales"), "id", "updated_at", "waiting_runs");
  const made = await post<Agent>("/api/agents", { ...b, name: "Quotes", key: "quotes" });
  const s = await post<S["ScheduleOut"]>("/api/schedules", { name: "Quotes", cadence: { kind: "daily", times: ["23:00"] }, target: "agent_task", agent_role: "quotes", goal: "Qualify the lead." });
  await pause("quotes");
  const { run_id } = await post<S["RunNowOut"]>(`/api/schedules/${s.id}/run-now`);
  await wait(3000);
  await del(`/api/schedules/${s.id}`);
  await del(`/api/agents/${made.id}`);
  expect(await finished(run_id!)).toMatchObject({ status: "failed" });
});
