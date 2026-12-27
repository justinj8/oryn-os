/** Rehearsing a whole workflow on an example: every step is walked, and nothing outside its own trace changes. */
import type { S } from "@/api/client";
import { freshDemo, get, patch, post, signIn, wait } from "./helpers";

type Out = S["RehearsalOut"];
beforeEach(async () => {
  freshDemo();
  await signIn("admin");
});
afterEach(() => void vi.useRealTimers());

const LEAD = { name: "Dana Reyes", email: "dana.reyes@example.com", phone: "+15550101", company: "Reyes Co", need: "heat pump install", budget_usd: 8200, requested_discount_pct: 15, source: "web" };
const STEPS = [
  { id: "qualify", type: "agent", role: "sales", goal: "Qualify the lead" },
  { id: "big", type: "condition", if: "trigger.budget_usd > 5000", then: "ok", else: "end" },
  { id: "ok", type: "approval", description: "Send the quote", min_role: "admin" },
  { id: "rest", type: "wait", seconds: 259200 },
  { id: "thanks", type: "notify", channel: "email", template: "thank_you" },
];
const LEADS = { name: "Quotes", trigger: { event: "lead.created" }, steps: STEPS };

const read = (id: string) => get<Out>(`/api/workflows/rehearsals/${id}`);
async function ended(id: string): Promise<Out> {
  for (let i = 0; i < 120; i++) {
    const r = await read(id);
    if (r.ended_at) return r;
    await wait(500);
  }
  throw new Error("the rehearsal didn't finish");
}
async function rehearse(definition: unknown, example: unknown = LEAD, more: Record<string, unknown> = {}): Promise<Out> {
  return ended((await post<S["RehearsalStarted"]>("/api/workflows/rehearse", { definition, example, ...more })).run_id);
}
const lines = (r: Out, id: string) => r.steps.find((s) => s.id === id)!.lines.map((l) => l.text);
const statuses = (r: Out) => r.steps.map((s) => s.status);

test("a draft is walked step by step, on the example's own details", async () => {
  const r = await rehearse(LEADS);
  expect(r).toMatchObject({ status: "completed", ending: "It ran to the end.", problems: [], name: "Quotes", workflow_id: null, example: LEAD, if_asked: "approve", simulated_cost: true });
  expect(statuses(r)).toEqual(["done", "done", "done", "done", "done"]);
  const did = lines(r, "qualify");
  expect(did[0]).toBe("Looked for the customer in your contacts: not there yet.");
  expect(did).toContain("Would first ask a manager whether to take 15% off the deal, because an action like this always needs a person and a discount of 15% is over the 10% limit. In this rehearsal they say yes.");
  expect(did).toContain("Would take 15% off the deal.");
  expect(did.some((x) => /^Would book “.+” for \w{3} \w{3} \d+, \d+:\d\d [AP]M\.$/.test(x))).toBe(true);
  expect(did.some((x) => x.startsWith("Took over from Sales: "))).toBe(true);
  expect(did.filter((x) => x.startsWith("Would remember about the customer: “"))).toHaveLength(1);
  expect(did[did.length - 1]).toMatch(/^Would report back: “.+”\.$/);
  expect(lines(r, "big")).toEqual(["Yes: the budget is $8,200.", "So it went on to “Ask an admin: Send the quote”."]);
  expect(lines(r, "ok")).toEqual(["Would ask an admin or above: “Send the quote”. Here that's Adam Admin, Demo Manager or Olivia Owner.", "In this rehearsal they say yes, so it goes on."]);
  expect(lines(r, "rest")).toEqual(["Would wait 3 days. Skipped here."]);
  expect(r.steps[4]).toMatchObject({ title: "Email the customer", lines: [{ text: `Would email ${LEAD.email}.`, would: true, message: { channel: "email", to: [LEAD.email], subject: "Thank you!", body: "Hi Dana, thank you for choosing us." } }] });
  expect(r.cannot_tell.join(" ")).toContain("follow a script");
  expect(Number(r.cost_usd)).toBeGreaterThan(0);
});

test("saying no to everything ends it where the answer matters", async () => {
  const r = await rehearse({ ...LEADS, steps: STEPS.slice(1) }, LEAD, { if_asked: "decline" });
  expect(r.ending).toBe("It ended at “Ask an admin: Send the quote”, because the answer was no.");
  expect(statuses(r)).toEqual(["done", "done", "not_reached", "not_reached"]);
  const agent = await rehearse({ ...LEADS, steps: STEPS.slice(0, 1) }, LEAD, { if_asked: "decline" });
  expect(lines(agent, "qualify").some((x) => x.endsWith("In this rehearsal they say no."))).toBe(true);
  expect(lines(agent, "qualify")).not.toContain("Would take 15% off the deal.");
});

test("a check goes the way the example says, and says when it couldn't tell", async () => {
  const small = await rehearse({ ...LEADS, steps: STEPS.slice(1) }, { ...LEAD, budget_usd: 400 });
  expect(lines(small, "big")).toEqual(["No: the budget is $400.", "So the run ended there."]);
  expect(statuses(small)).toEqual(["done", "not_reached", "not_reached", "not_reached"]);
  const unsaid = await rehearse({ ...LEADS, steps: STEPS.slice(1) }, { name: "Al" });
  expect(unsaid.problems).toEqual([{ step_id: "big", text: "The example has no budget, so this check couldn't really tell." }]);
  expect(statuses(unsaid)[0]).toBe("problem");
});

test("a step that can't be done says so, and what its own rule for that would do", async () => {
  const lost = { id: "chase", type: "agent", role: "nobody", goal: "Chase the invoice" };
  const stopped = await rehearse({ ...LEADS, steps: [lost, STEPS[4]] });
  expect(stopped).toMatchObject({ status: "failed", ending: "It stopped before the end.", problems: [{ step_id: "chase", text: "Couldn't finish: no enabled nobody agent is configured." }] });
  expect(statuses(stopped)).toEqual(["problem", "not_reached"]);
  const skipped = await rehearse({ ...LEADS, steps: [{ ...lost, on_failure: { then: "skip", retries: 1 } }, STEPS[4]] });
  expect(lines(skipped, "chase")).toEqual(["Couldn't finish: no enabled nobody agent is configured.", "Tried again, as the step says.", "Couldn't finish: no enabled nobody agent is configured.", "Skipped the step and went on, as it says to when it fails."]);
  expect(statuses(skipped)).toEqual(["problem", "done"]);
  const asked = { ...LEADS, steps: [{ ...lost, on_failure: { then: "ask", ask_role: "owner" } }, STEPS[4]] };
  expect(lines(await rehearse(asked), "chase").slice(1)).toEqual(["Would ask an owner what to do: try again, skip it or stop. Here that's Olivia Owner.", "In this rehearsal they say to skip it, so it goes on."]);
  const no = await rehearse(asked, LEAD, { if_asked: "decline" });
  expect(lines(no, "chase")[2]).toBe("In this rehearsal they say to stop, so the run ends here.");
  expect(statuses(no)).toEqual(["problem", "not_reached"]);
  const nobody = await rehearse({ ...LEADS, steps: [STEPS[4]] }, { name: "Al" });
  expect(nobody.problems).toEqual([{ step_id: "thanks", text: "Nobody would get this: there's no email address for the customer." }]);
});

test("agents working at the same time are told one after the other, and a spending limit stops it", async () => {
  const both = { id: "both", type: "parallel", branches: [STEPS[0], { id: "report", type: "agent", role: "reporting", goal: "Send the KPI report" }] };
  const r = await rehearse({ ...LEADS, steps: [both] });
  expect(r.steps[0]).toMatchObject({ title: "At the same time: Sales and Reporting", status: "done" });
  expect([...new Set(r.steps[0].lines.map((l) => l.who))]).toEqual(["Sales", "Scheduler", "Reporting"]);
  const poor = await rehearse({ ...LEADS, steps: [STEPS[0], { ...STEPS[0], id: "again" }], policies: { limits: { max_cost_usd: 0.000001 } } }, { ...LEAD, budget_usd: 700 });
  expect(poor).toMatchObject({ ending: "It stopped before the end.", limit_usd: 0.000001 });
  expect(lines(poor, "again")).toEqual(["Reached the workflow's own cost limit. In a real run a manager would be asked whether to spend more; a rehearsal stops here."]);
});

test("it can be followed while it runs, stopped, and read after a refresh", async () => {
  const { run_id } = await post<S["RehearsalStarted"]>("/api/workflows/rehearse", { definition: LEADS, example: LEAD });
  await wait(600);
  const now = await read(run_id);
  expect(now).toMatchObject({ ending: "", ended_at: null });
  expect(statuses(now)).toEqual(["running", "waiting", "waiting", "waiting", "waiting"]);
  window.dispatchEvent(new StorageEvent("storage", { key: "oryn.demo" }));
  expect((await ended(run_id)).ending).toBe("It ran to the end.");
  const other = await post<S["RehearsalStarted"]>("/api/workflows/rehearse", { definition: LEADS, example: LEAD });
  await wait(600);
  await post(`/api/runs/${other.run_id}/cancel`);
  expect(await ended(other.run_id)).toMatchObject({ status: "cancelled", ending: "Somebody stopped it before the end." });
});

test("a saved workflow is rehearsed as it is, and nothing on any page counts it", async () => {
  const w = (await get<S["WorkflowOut"][]>("/api/workflows")).find((x) => x.trigger_event === "lead.created")!;
  const sales = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "sales")!;
  const everywhere = async () => {
    const overview = await get<Record<string, unknown>>("/api/metrics/overview");
    delete overview.generated_at;
    const at = { start: "2027-01-13T00:00:00Z", end: "2027-01-13T23:59:59Z" };
    return {
      overview,
      runs: await get("/api/runs"),
      counts: await get("/api/runs/counts"),
      scorecard: await get(`/api/agents/${sales.id}/stats`),
      calendar: (await get<S["CalendarOut"]>("/api/calendar", at)).days,
      workflow: await get(`/api/workflows/${w.id}`),
      requests: await get("/api/approvals"),
      memories: await get("/api/memories"),
      found: await get("/api/search", { q: "Rehearsal" }),
      records: await Promise.all(["contacts", "deals", "calendar", "messages", "invoices", "tickets"].map((x) => get(`/api/sandbox/${x}`))),
    };
  };
  const before = await everywhere();
  const { run_id } = await post<S["RehearsalStarted"]>(`/api/workflows/${w.id}/rehearse`, { example: LEAD });
  expect(await ended(run_id)).toMatchObject({ workflow_id: w.id, name: w.name, status: "completed" });
  expect(await everywhere()).toEqual(before);
  expect(await get(`/api/runs/${run_id}`)).toMatchObject({ kind: "practice", rerunnable: false, workflow_id: null, title: `Rehearsal: ${w.name} for Dana Reyes` });
  expect((await get<S["AuditPage"]>("/api/audit")).items[0].what).toBe(`rehearsed the workflow ${w.name}`);
});

test("a paused agent and an event it wouldn't start on come first", async () => {
  const sales = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "sales")!;
  await post(`/api/agents/${sales.id}/pause`, { reason: "Checking prices" });
  const r = await rehearse({ ...LEADS, trigger: { event: "lead.created", filter: { source: "referral" } } });
  expect(r.problems.map((p) => p.text)).toEqual(["This example wouldn't have started the workflow: it only starts when source is referral.", "Sales is paused, so a real run would wait for Sales to be resumed."]);
  expect(r.ending).toBe("It ran to the end.");
});

test("only admins rehearse, only what could run, and only a rehearsal reads as one", async () => {
  await expect(post("/api/workflows/rehearse", { definition: { ...LEADS, steps: [{ ...STEPS[3], next: "nowhere" }] }, example: {} })).rejects.toThrow("nowhere");
  await expect(post("/api/workflows/rehearse", { definition: LEADS, example: { body: "x".repeat(60_000) } })).rejects.toThrow("too long");
  await expect(read((await get<S["RunPage"]>("/api/runs")).items[0].id)).rejects.toThrow("rehearsal not found");
  const w = (await get<S["WorkflowOut"][]>("/api/workflows"))[0];
  await patch(`/api/workflows/${w.id}`, { archived: true });
  await expect(post(`/api/workflows/${w.id}/rehearse`, { example: {} })).rejects.toThrow(`${w.name} is archived. Bring it back to rehearse it.`);
  await signIn("operator");
  await expect(post("/api/workflows/rehearse", { definition: LEADS, example: {} })).rejects.toThrow();
  await expect(post("/api/workflows/rehearse/example", { definition: LEADS })).rejects.toThrow();
});

const example = (definition: unknown) => post<S["ExampleOut"]>("/api/workflows/rehearse/example", { definition });

test("the example is invented, and fits what the workflow looks at", async () => {
  const lead = await example(LEADS);
  expect(lead.example).toEqual({ name: "Dana Reyes", email: "dana.reyes@example.com", phone: "+15550101", company: "Reyes Co", need: "heat pump install", budget_usd: 8200, source: "web" });
  expect(lead.fields.find((f) => f.path === "budget_usd")).toEqual({ path: "budget_usd", label: "Budget ($)", kind: "number", hint: "The workflow checks whether the budget is over $5,000." });
  const steps = [
    { id: "big", type: "condition", if: "trigger.budget_usd > 10000 and trigger.region == 'north'", then: "x", else: "end" },
    { ...STEPS[4], id: "x", to: "{{trigger.manager_email}}", message: "Ref {{trigger.ref}}" },
    { id: "y", type: "condition", if: "trigger.customer.vip == true", then: "end", else: "end" },
  ];
  const odd = await example({ ...LEADS, trigger: { event: "lead.created", filter: { source: "referral" } }, steps });
  expect(odd.example).toMatchObject({ budget_usd: 12000, region: "north", source: "referral", manager_email: "dana.reyes@example.com", ref: "Example ref", customer: { vip: true } });
  expect(odd.fields.find((f) => f.path === "source")!.hint).toBe("It only starts when this is referral.");
  expect(odd.fields.find((f) => f.path === "customer.vip")).toMatchObject({ kind: "yes_no", label: "Customer vip" });
  expect(odd.past_events.every((e) => e.payload.source === "referral")).toBe(true);
  expect(await example({ ...LEADS, trigger: { event: "schedule.weekly" }, steps: [STEPS[4]] })).toEqual({ example: {}, fields: [], past_events: [] });
});

test("past events can be picked instead, newest first, each once", async () => {
  const { past_events: past, example: made } = await example(LEADS);
  expect(past.length).toBeGreaterThan(3);
  expect(past.length).toBeLessThanOrEqual(10);
  expect(past.map((e) => e.received_at)).toEqual(past.map((e) => e.received_at).sort().reverse());
  expect(new Set(past.map((e) => JSON.stringify(e.payload))).size).toBe(past.length);
  expect(past[0].label).toBe(past[0].payload.name);
  expect(JSON.stringify(made)).not.toContain(past[0].label);
});
