import type { S } from "@/api/client";
import { EXAMPLES, draft } from "@/demo/grammar";
import { fire, freshDemo, get, patch, post, request, signIn, wait } from "./helpers";

beforeEach(async () => {
  freshDemo();
  await signIn("admin");
});
afterEach(() => void vi.useRealTimers());

type Detail = S["WorkflowDetail"];
const AGENTS = ["sales", "support", "scheduler", "ops", "reporting"].map((key) => ({ key, name: `${key[0].toUpperCase()}${key.slice(1)} agent` }));
const compile = (text: string) => {
  const d = draft(text, AGENTS, null);
  return { ...d, steps: (d.definition?.steps ?? []) as unknown as Record<string, unknown>[], policies: d.definition?.policies as unknown as Record<string, unknown> };
};
const LEADS = EXAMPLES[0];

test("every example compiles to what the real builder makes of it", () => {
  const got = EXAMPLES.map((e) => compile(e));
  for (const d of got) expect([d.errors, d.warnings]).toEqual([[], []]);
  expect(got.map((d) => d.steps.map((s) => s.id))).toEqual([
    ["sales", "check_qualified", "scheduler", "notify_email"],
    ["support"],
    ["ops", "wait", "notify_sms"],
    ["reporting"],
    ["scheduler", "wait", "notify_email"],
    ["check_budget", "approval", "sales"],
    ["sales"],
  ]);
  expect(got[0].steps).toEqual([
    { id: "sales", next: null, type: "agent", role: "sales", goal: "Qualify the lead and propose a quote" },
    { id: "check_qualified", next: null, type: "condition", if: "blackboard.qualified == true", then: "scheduler", else: "notify_email" },
    { id: "scheduler", next: "end", type: "agent", role: "scheduler", goal: "Book a 30-minute consultation within 5 business days" },
    { id: "notify_email", next: "end", type: "notify", channel: "email", template: "nurture", to: null },
  ]);
  expect(got[1].steps[0].on_failure).toEqual({ then: "ask", retries: 0, goto: null, ask_role: "operator" });
  expect(got[1].policies.approval).toMatchObject({ refund_usd_over: 250, discount_pct_over: 10 });
  expect(got[2].steps.slice(1)).toMatchObject([{ seconds: 259200 }, { channel: "sms", template: "payment_reminder" }]);
  expect(got[5].steps.slice(0, 2)).toMatchObject([{ if: "trigger.budget_usd > 10000", then: "approval", else: "sales" }, { description: "Owner approval", min_role: "owner", next: "sales" }]);
  expect(got[6].steps[0].on_failure).toMatchObject({ then: "ask", retries: 1 });
  expect(got[6].policies.limits).toEqual({ max_cost_usd: 1, max_agent_steps: 25 });
});

test("what a draft didn't understand is said", () => {
  const d = compile("When a new ticket comes in, have the support agent help them. Sing them a song. If the moon is full, have the ops agent howl.");
  expect(d.steps.map((s) => s.id)).toEqual(["support"]);
  expect(d.left_out.map((x) => x.text)).toEqual(["Sing them a song", "If the moon is full, have the ops agent howl"]);
  expect(d.warnings[0]).toBe("Didn't understand: 'Sing them a song' — it was not added.");
  expect(d.warnings[1]).toMatch(/^Didn't understand the condition 'the moon is full' — try 'if the lead is qualified'/);
  expect(d.clauses.map((c) => c.rule)).toEqual(["trigger", "agent", null, null]);
  expect(compile("Do something").errors[0]).toMatch(/^Missing trigger/);
  expect(compile("When a new lead arrives, have the florist agent say hello.").warnings[0]).toMatch(/^There's no florist agent yet/);
});

test("a workflow is drafted, saved, and then runs", async () => {
  const text = "When a new ticket comes in, get an owner's approval. Then have the support agent answer them.";
  const d = await post<S["DraftOut"]>("/api/workflows/draft", { text });
  expect(d.findings).toMatchObject([{ level: "info", message: expect.stringContaining("also starts on ticket.created") }]);
  const made = await post<Detail>("/api/workflows", { definition: { ...d.definition, name: "Owner's tickets" }, source_text: text });
  expect(made).toMatchObject({ name: "Owner's tickets", enabled: true, current_version: 1, source_text: text, runs_total: 0 });
  expect((await get<S["WorkflowOut"][]>("/api/workflows")).some((w) => w.id === made.id)).toBe(true);
  for (const w of await get<S["WorkflowOut"][]>("/api/workflows")) if (w.trigger_event === "ticket.created" && w.id !== made.id) await patch(`/api/workflows/${w.id}`, { enabled: false });
  const id = await fire("ticket.created", { name: "Lee Park", email: "lee@example.com", body: "What are your business hours?" });
  expect(await request(id)).toMatchObject({ kind: "gate", description: "Owner approval", min_role: "owner" });
  expect((await get<Detail>(`/api/workflows/${made.id}`)).runs_total).toBe(1);
});

test("new versions, what changed, and going back", async () => {
  const lead = (await get<S["WorkflowOut"][]>("/api/workflows")).find((w) => w.name === "New lead workflow")!;
  const before = await get<Detail>(`/api/workflows/${lead.id}`);
  const v = before.current_version!;
  await expect(post(`/api/workflows/${lead.id}/versions`, { definition: before.definition })).rejects.toThrow("no changes: this is already the current version");
  const next = structuredClone(before.definition) as { steps: Record<string, unknown>[]; policies: { approval: Record<string, number> } };
  next.policies.approval.discount_pct_over = 20;
  next.steps[0].goal = "Qualify the lead";
  const saved = await post<Detail>(`/api/workflows/${lead.id}/versions`, { definition: next });
  expect(saved.versions.map((x) => x.version).slice(0, 2)).toEqual([v + 1, v]);
  const d = await get<S["DiffOut"]>(`/api/workflows/${lead.id}/diff`, { from_version: v, to_version: v + 1 });
  expect(d.changes.map((c) => c.summary)).toEqual(["Step 'sales': goal Qualify the lead and propose a quote → Qualify the lead", "Policy approval.discount_pct_over: 10 → 20"]);

  // The new threshold is the one the next run goes by.
  const payload = { name: "Kim Ode", email: "kim@example.com", need: "heat pump install", budget_usd: 9000, requested_discount_pct: 15 };
  const why = async () => (await request(await fire("lead.created", payload))).risk_reasons.join("; ");
  expect(await why()).not.toContain("limit");

  const back = await post<Detail>(`/api/workflows/${lead.id}/rollback`, { version: v });
  expect(back).toMatchObject({ current_version: v + 2, source_text: `Rolled back to version ${v}.`, definition: before.definition });
  expect(await why()).toContain("a discount of 15% is over the 10% limit");
  expect((await get<S["AuditPage"]>("/api/audit")).items.map((a) => a.action).slice(0, 2)).toEqual(["workflow.rolled_back", "workflow.versioned"]);
});

test("a workflow that can't work isn't saved, and says why", async () => {
  const steps = [{ id: "a", type: "agent", role: "sales", goal: "Hi", next: "b" }, { id: "b", type: "wait", seconds: 60, next: "a" }];
  const base = { name: "Loop", trigger: { event: "lead.created" } };
  await expect(post("/api/workflows", { definition: { ...base, steps } })).rejects.toThrow("workflow contains a cycle: a → b → a");
  await expect(post("/api/workflows", { definition: { ...base, steps: [] } })).rejects.toThrow("workflow has no steps");
  await expect(post("/api/workflows", { definition: { ...base, steps: [{ ...steps[0], next: "z" }] } })).rejects.toThrow("step 'a' points to unknown step 'z'");
  const c = await post<S["CheckResult"]>("/api/workflows/check", { definition: { ...base, steps: [{ ...steps[0], role: "florist", next: "end" }, steps[1]].map((s) => ({ ...s, next: "end" })) } });
  expect(c.findings.map((f) => f.message)).toEqual(expect.arrayContaining(["Nothing leads to step 'b', so it never runs.", "There's no agent called 'florist', so step 'a' will fail."]));
});

test("a preview shows which way recent events would go", async () => {
  await fire("lead.created", { name: "Al", email: "al@example.com", budget_usd: 12000 });
  await fire("lead.created", { name: "Bo", email: "bo@example.com", budget_usd: 900 });
  const { definition } = await post<S["DraftOut"]>("/api/workflows/draft", { text: EXAMPLES[5] });
  const p = await post<S["PreviewResult"]>("/api/workflows/preview", { definition, limit: 2 });
  expect(p).toMatchObject({ sampled: 2, message: null });
  expect(p.paths.map((x) => x.steps)).toEqual(expect.arrayContaining([["check_budget", "sales"], ["check_budget", "approval", "sales"]]));
  const calls = await post<S["PreviewResult"]>("/api/workflows/preview", { definition: { ...definition, trigger: { event: "call.received" } } });
  expect(calls.message).toBe("No call.received events yet. Fire one from Simulators to preview this workflow.");
});

test("a draft says who gets each message, in the person's own words, and reads it all back", async () => {
  const text = "When a new lead arrives, have the sales agent qualify the lead. Text them saying we got it, {{first_name}}. Email me a summary.";
  const d = await post<S["DraftOut"]>("/api/workflows/draft", { text });
  const definition = d.definition as unknown as { steps: Record<string, unknown>[] };
  expect(definition.steps.slice(1)).toMatchObject([{ channel: "sms", template: "own_words", message: "We got it, {{first_name}}.", to: null }, { template: "team_update", to: "admin@northwind.test" }]);
  expect(d.explanation.slice(0, 3)).toEqual(["When a new lead comes in, Sales is asked to qualify the lead.", "The customer is texted: “We got it, [first name].”", "Admin@northwind.test is emailed a summary of what came in and what the agents did."]);
  const ready = await get<S["ReadyMessage"][]>("/api/workflows/messages");
  expect(ready.filter((m) => m.for_team).map((m) => m.template)).toEqual(["team_update"]);
});

test("checks point at what would go wrong before it's saved", async () => {
  const check = async (steps: Record<string, unknown>[], trigger: Record<string, unknown> = { event: "ticket.created" }) => {
    const c = await post<S["CheckResult"]>("/api/workflows/check", { definition: { name: "X", trigger, steps } });
    return [...c.errors, ...c.findings.filter((f) => f.level === "warning").map((f) => f.message)];
  };
  const email = { id: "tell", type: "notify", channel: "email" };
  expect(await check([email])).toEqual(["step 'tell' has no message. Pick a ready-made one, or write your own."]);
  expect(await check([{ ...email, template: "thankyou" }])).toEqual(["step 'tell' sends 'thankyou', which isn't a ready-made message. Pick one, or write your own."]);
  expect(await check([{ ...email, message: "Hi", to: "dana" }])).toEqual(["step 'tell' goes to 'dana', which isn't an email address. Pick the customer or a role, or type an email address."]);
  expect(await check([{ ...email, template: "team_update" }])).toEqual(["This sends the customer your team's summary, with what the agents did. Pick another message."]);
  expect(await check([{ ...email, channel: "sms", message: "Hi", to: "role:owner" }])).toEqual(["People in the workspace have no phone number on file, so this text can't be sent. Email them instead."]);
  expect(await check([{ ...email, message: "Hi" }], { event: "schedule.monthly" })).toEqual(["It doesn't say which days and times it runs, so it won't start by itself.", "A scheduled run has no customer, so this email has no one to go to. Say who it goes to."]);
  expect(await check([{ id: "ok", type: "approval", description: "Go on" }])).toEqual(["Nothing happens after the yes: this approval is the last step on its path. Add what should happen next."]);
  expect(await check([{ id: "is_vip", type: "condition", if: "blackboard.vip == true", then: "tell", else: "end" }, { ...email, message: "Hi" }])).toEqual(["No agent has done anything by this point, so this check has nothing to go on. Move it after one."]);
  expect(await check([{ ...email, message: "Hi" }], { event: "lead.created", cadence: { kind: "daily", times: ["08:00"] } })).toEqual(["this starts on lead.created, so it can't also run at set times"]);
});

test("an archived workflow is put away, starts nothing, and comes back turned off", async () => {
  const [w] = (await get<S["WorkflowOut"][]>("/api/workflows")).filter((x) => x.trigger_event === "ticket.created");
  expect(await patch<Detail>(`/api/workflows/${w.id}`, { archived: true })).toMatchObject({ enabled: false, archived_at: expect.any(String) });
  expect((await get<S["WorkflowOut"][]>("/api/workflows")).some((x) => x.id === w.id)).toBe(false);
  expect((await get<S["WorkflowOut"][]>("/api/workflows", { archived: "true" })).map((x) => x.id)).toEqual([w.id]);
  expect(await fire("ticket.created", { name: "Lee", body: "Hi" })).toBeUndefined();
  const { definition } = await get<Detail>(`/api/workflows/${w.id}`);
  await expect(patch(`/api/workflows/${w.id}`, { enabled: true })).rejects.toThrow("This workflow is archived. Bring it back first.");
  await expect(post(`/api/workflows/${w.id}/versions`, { definition: { ...definition, name: "Y" } })).rejects.toThrow("This workflow is archived");
  expect(await patch<Detail>(`/api/workflows/${w.id}`, { archived: false })).toMatchObject({ enabled: false, archived_at: null });
  expect((await get<S["AuditPage"]>("/api/audit")).items.slice(0, 2).map((a) => a.what)).toEqual([`brought back the workflow ${w.name}`, `archived the workflow ${w.name}`]);
});

test("a scheduled workflow's task follows its days and times, unless a person changed them", async () => {
  const tasks = async (id: string) => (await get<S["ScheduleOut"][]>("/api/schedules")).filter((x) => x.workflow_id === id);
  const drafted = async (text: string) => (await post<S["DraftOut"]>("/api/workflows/draft", { text })).definition!;
  const made = await post<Detail>("/api/workflows", { definition: await drafted("Every Tuesday at 4pm, email the owner a summary.") });
  expect(await tasks(made.id)).toMatchObject([{ name: "Weekly schedule workflow", enabled: true, description: "Every Tuesday at 16:00", timezone: "America/New_York", next_runs: ["2027-01-19T21:00:00.000Z", "2027-01-26T21:00:00.000Z", "2027-02-02T21:00:00.000Z"] }]);

  const again = (text: string, name: string) => drafted(text).then((d) => post(`/api/workflows/${made.id}/versions`, { definition: { ...d, name } }));
  await again("Every weekday at 9am, email the owner a summary.", "Daily note");
  expect(await tasks(made.id)).toMatchObject([{ name: "Daily note", description: "Weekdays at 09:00" }]);
  const d = await get<S["DiffOut"]>(`/api/workflows/${made.id}/diff`);
  expect(d.changes.map((c) => c.summary)).toEqual(expect.arrayContaining(["Starts on: schedule.weekly → schedule.daily", "Runs: Every Tuesday at 16:00 → Weekdays at 09:00"]));

  const [task] = await tasks(made.id);
  await patch(`/api/schedules/${task.id}`, { cadence: { kind: "daily", times: ["07:00"] } });
  await again("Every day at 10am, email the owner a summary.", "Daily note");
  expect(await tasks(made.id)).toMatchObject([{ description: "Every day at 07:00" }]);
});

test("a task whose workflow is off says so instead of running", async () => {
  const [s] = (await get<S["ScheduleOut"][]>("/api/schedules")).filter((x) => x.workflow_id);
  const again = () => get<S["ScheduleOut"]>(`/api/schedules/${s.id}`);
  await patch(`/api/workflows/${s.workflow_id}`, { enabled: false });
  await expect(post(`/api/schedules/${s.id}/run-now`)).rejects.toThrow("couldn't start it: its workflow is off; turn the workflow on first");
  await patch(`/api/schedules/${s.id}`, { cadence: { kind: "once", at: "2027-01-13T15:30:00Z" } });
  await wait(12 * 60_000);
  expect(await again()).toMatchObject({ last_outcome: "workflow_off", last_run_id: s.last_run_id });
  await patch(`/api/workflows/${s.workflow_id}`, { enabled: true });
  expect(await again()).toMatchObject({ last_outcome: null });
});

test("'Every Monday' gets a task that runs it", async () => {
  const { definition } = await post<S["DraftOut"]>("/api/workflows/draft", { text: "Every Monday, have the reporting agent send the weekly KPI report to the owner." });
  const made = await post<Detail>("/api/workflows", { definition: { ...definition, name: "Monday numbers" } });
  const s = (await get<S["ScheduleOut"][]>("/api/schedules")).find((x) => x.workflow_id === made.id);
  expect(s).toMatchObject({ name: "Monday numbers", enabled: true, target: "workflow" });
});

test("a manager can't save a workflow", async () => {
  const { definition } = await post<S["DraftOut"]>("/api/workflows/draft", { text: LEADS });
  await signIn("operator");
  await expect(post("/api/workflows", { definition })).rejects.toThrow(/admin/);
});
