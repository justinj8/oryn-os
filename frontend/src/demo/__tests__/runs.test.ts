import type { S } from "@/api/client";
import { end } from "@/demo/engine";
import { db } from "@/demo/world";
import { decide, finished, fire, freshDemo, get, patch, post, request, run, signIn, steps, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

const REFUND = { name: "Ann Lee", email: "ann.lee@example.com", subject: "Refund", body: "Please refund $750 on INV-1001" };
const LEAD = { name: "Robin Vega", email: "robin.vega@example.com", phone: "+12025550190", company: "Vega Homes", need: "heat pump install", budget_usd: 8200, requested_discount_pct: 15, source: "web" };
const invoice = async (number: string) => (await get<{ items: { number: string; refunded_usd: string }[] }>("/api/sandbox/invoices")).items.find((i) => i.number === number)!;

test("an approved refund ends refunded, and the invoice says so", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  expect(a).toMatchObject({ kind: "action", action_tool: "billing.issue_refund", min_role: "admin", editable_fields: ["amount_usd"], description: "Refund $750.00" });
  await signIn("admin");
  await decide(a, { approved: true });
  const r = await finished(id);
  expect(r).toMatchObject({ status: "completed", outcome_summary: "Refunded $750.00 on INV-1001." });
  expect((await invoice("INV-1001")).refunded_usd).toBe("750.00");
});

test("a declined refund ends declined, and no money moves", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  await signIn("admin");
  await decide(a, { approved: false, comment: "Outside the 30 days" });
  expect((await finished(id)).outcome_summary).toBe("Refund of $750.00 declined by a manager.");
  expect(await steps(id)).not.toContain("billing.issue_refund (approved)");
  expect((await invoice("INV-1001")).refunded_usd).toBe("0.00");
});

test("an approved discount is applied; a rejected one is not", async () => {
  for (const approved of [true, false]) {
    await signIn("operator");
    const id = await fire("lead.created", { ...LEAD, email: `robin.${approved}@example.com` });
    const a = await request(id);
    await signIn("owner");
    await decide(a, { approved });
    const r = await finished(id);
    expect(r.status).toBe("completed");
    expect((await steps(id)).includes("crm.apply_discount (approved)")).toBe(approved);
    const deal = (await get<{ items: { discount_pct: string; title: string }[] }>("/api/sandbox/deals")).items[0];
    expect(deal).toMatchObject({ title: "Heat Pump Install — Vega Homes", discount_pct: approved ? "15.00" : "0.00" });
  }
});

test("an edited amount is what gets refunded, and the trace shows both", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  await signIn("admin");
  await expect(decide(a, { approved: true, edited_args: { ...a.action_args, invoice_id: "someone else's" } })).rejects.toThrow("these arguments cannot be edited: invoice_id");
  const d = await decide(a, { approved: true, edited_args: { ...a.action_args, amount_usd: 500 } });
  expect(d.response).toEqual({ edited_args: { ...a.action_args, amount_usd: 500 } });
  expect((await finished(id)).outcome_summary).toBe("Refunded $500.00 on INV-1001.");
  expect(await steps(id)).toContain("approved with edits: Refund $500.00");
  expect((await invoice("INV-1001")).refunded_usd).toBe("500.00");
});

test("the run is about the person who was typed in", async () => {
  await signIn("operator");
  const id = await fire("lead.created", { ...LEAD, requested_discount_pct: undefined, budget_usd: 6100 });
  const r = await finished(id);
  expect(r.title).toBe("New lead workflow for Robin Vega");
  expect(r.outcome_summary).toMatch(/^Handed off to scheduler: .* Booked Robin Vega for \w{3} \w{3} \d{1,2}, \d{1,2}:\d\d [AP]M\./);
  const spans = JSON.stringify(await get(`/api/runs/${id}/spans`));
  expect(spans).toContain("robin.vega@example.com");
  expect(spans).not.toMatch(/Dana|Maya/);
  const mail = (await get<{ items: { to_addr: string; body: string }[] }>("/api/sandbox/messages")).items[0];
  expect(mail).toMatchObject({ to_addr: "robin.vega@example.com", body: expect.stringContaining("Hi Robin, you're booked for") });
  const contact = (await get<{ items: { name: string; company: string }[] }>("/api/sandbox/contacts")).items[0];
  expect(contact).toMatchObject({ name: "Robin Vega", company: "Vega Homes" });
});

test("a cancelled run stays cancelled", async () => {
  await signIn("operator");
  const id = await fire("lead.created", { ...LEAD, requested_discount_pct: undefined });
  await wait(600);
  await post(`/api/runs/${id}/cancel`);
  const before = (await steps(id)).length;
  await wait(20_000);
  expect(await run(id)).toMatchObject({ status: "cancelled", outcome_summary: "Run cancelled." });
  expect(await steps(id)).toHaveLength(before);
  await expect(post(`/api/runs/${id}/cancel`)).rejects.toThrow("run is already cancelled");
});

test("cancelling a waiting run closes its request", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  await post(`/api/runs/${id}/cancel`);
  const open = await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" });
  expect(open.some((x) => x.id === a.id)).toBe(false);
  expect(await run(id)).toMatchObject({ status: "cancelled", outcome_summary: "Run cancelled while waiting for approval." });
  await signIn("admin");
  await expect(decide(a, { approved: true })).rejects.toMatchObject({ status: 409, message: "This was withdrawn, so there's nothing left to decide. Run cancelled." });
});

test("a run that ends withdraws whatever it was still asking", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  end(db.runs.get(id)!, "failed", "It broke.");
  await signIn("admin");
  expect(await get(`/api/approvals/${a.id}`)).toMatchObject({ status: "cancelled", comment: "the run ended" });
  await expect(decide(a, { approved: true })).rejects.toMatchObject({ status: 409, message: "This was withdrawn, so there's nothing left to decide. The run ended." });
});

test("a decision that comes second is told what was already decided", async () => {
  await signIn("operator");
  const a = await request(await fire("ticket.created", REFUND));
  await signIn("admin");
  await decide(a, { approved: false });
  await signIn("owner");
  await expect(decide(a, { approved: true })).rejects.toMatchObject({ status: 409, message: "already rejected" });
  await signIn("viewer");
  await expect(decide(a, { approved: true })).rejects.toMatchObject({ status: 403 });
});

test("a cancelled run says what it had already done", async () => {
  await signIn("operator");
  const id = await fire("lead.created", LEAD);
  await request(id);
  await post(`/api/runs/${id}/cancel`);
  expect((await run(id)).outcome_summary).toBe("Run cancelled while waiting for approval. One deal was already created.");
});

test("an approved refund that can't be made goes back to the agent, which hands it to a person", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", REFUND);
  const a = await request(id);
  await signIn("owner");
  await decide(a, { approved: true, edited_args: { ...a.action_args, amount_usd: 90_000 } });
  expect(await finished(id)).toMatchObject({ status: "escalated", outcome_summary: expect.stringMatching(/^Escalated: Refund failed: refund of \$90,000\.00 exceeds refundable balance \$/) });
  expect((await invoice("INV-1001")).refunded_usd).toBe("0.00");
});

/** Runs these steps, and nothing else, for one event. */
async function only(steps: Record<string, unknown>[], payload: Record<string, unknown>) {
  await signIn("admin");
  for (const w of await get<S["WorkflowOut"][]>("/api/workflows")) if (w.trigger_event === "lead.created") await patch(`/api/workflows/${w.id}`, { enabled: false });
  await post("/api/workflows", { definition: { name: "Only this", trigger: { event: "lead.created" }, steps } });
  return fire("lead.created", payload);
}
type Mail = { channel: string; to_addr: string; subject: string | null; body: string };
const mailbox = async () => (await get<{ items: Mail[] }>("/api/sandbox/messages")).items;

test("a workflow writes to the team and to the customer, in the words it was given", async () => {
  const id = await only(
    [
      { id: "qualify", type: "agent", role: "sales", goal: "Qualify the lead" },
      { id: "thanks", type: "notify", channel: "sms", message: "Thanks {{first_name}}. We'll call you." },
      { id: "tell", type: "notify", channel: "email", template: "team_update", to: "role:admin" },
      { id: "text", type: "notify", channel: "sms", message: "New lead", to: "role:owner" },
    ],
    { ...LEAD, budget_usd: 700, requested_discount_pct: undefined },
  );
  expect((await finished(id)).status).toBe("completed");
  const mail = await mailbox();
  const admins = (await get<S["MemberOut"][]>("/api/members")).filter((m) => m.role === "admin").map((m) => m.email).sort();
  expect(admins).toContain("admin@northwind.test");
  expect(mail.slice(0, admins.length).map((m) => m.to_addr).sort()).toEqual(admins);
  const [update, text] = [mail[0], mail[admins.length]];
  expect(text).toMatchObject({ channel: "sms", to_addr: LEAD.phone, body: "Thanks Robin. We'll call you." });
  expect(update.subject).toBe("Only this for Robin Vega");
  expect(update.body).toMatch(/^Only this for Robin Vega\n\nWhat came in:\n- Name: Robin Vega\n[^]*- Budget: \$700\n[^]*\n\nSo far:\n- Sales: Lead Robin Vega not yet qualified \(budget \$700\); added to nurture\.$/);
  expect((await steps(id)).slice(-3)).toEqual([`sms → ${LEAD.phone}`, `email → ${admins.join(", ")}`, "text not sent: people in the workspace have no phone number on file"]);
});

test("a message for the customer has nowhere to go when nobody knows their address", async () => {
  const id = await only([{ id: "thanks", type: "notify", channel: "email", template: "thank_you" }], { name: "Robin Vega" });
  expect((await finished(id)).status).toBe("completed");
  expect(await steps(id)).toEqual(["notify skipped: no email address"]);
});

test("a message gets through once the email outage is over", async () => {
  await signIn("admin");
  const email = (await get<S["ConnectorOut"][]>("/api/connectors")).find((c) => c.kind === "email")!;
  await patch(`/api/connectors/${email.id}`, { settings: { ...email.settings, fail_attempts: 2 } });
  const id = await only([{ id: "thanks", type: "notify", channel: "email", template: "thank_you" }], LEAD);
  expect((await finished(id)).status).toBe("completed");
  expect((await mailbox())[0]).toMatchObject({ to_addr: LEAD.email, subject: "Thank you!" });
});

test("a run cancelled in the middle of a wait says so, after what was done before it", async () => {
  const id = await only(
    [
      { id: "qualify", type: "agent", role: "sales", goal: "Qualify the lead" },
      { id: "pause", type: "wait", seconds: 86_400 },
    ],
    { ...LEAD, budget_usd: 700, requested_discount_pct: undefined },
  );
  await wait(20_000);
  await post(`/api/runs/${id}/cancel`);
  expect((await run(id)).outcome_summary).toBe("Lead Robin Vega not yet qualified (budget $700); added to nurture. Run cancelled while waiting.");
});

test("nobody signs off a run they started themselves", async () => {
  await signIn("admin");
  const a = await request(await fire("ticket.created", REFUND));
  await expect(decide(a, { approved: true })).rejects.toThrow(/you started this run, so someone else must approve it/);
  await signIn("operator");
  await expect(decide(a, { approved: true })).rejects.toThrow("this approval requires role admin or higher");
});

test("an invoice we can't find becomes a question, and the answer is used", async () => {
  await signIn("operator");
  const id = await fire("ticket.created", { name: "Marcus Johnson", email: "marcus.j@example.com", subject: "Refund", body: "Please refund $180 on INV-1097" });
  const a = await request(id);
  expect(a).toMatchObject({ kind: "question", description: expect.stringContaining("INV-1097") });
  await expect(decide(a, { approved: true })).rejects.toThrow("an answer is required");
  await decide(a, { approved: true, answer: "It's INV-1004" });
  const refund = await request(id);
  expect(refund).toMatchObject({ kind: "action", description: "Refund $180.00" });
  await signIn("owner");
  await decide(refund, { approved: true });
  expect((await finished(id)).outcome_summary).toBe("Refunded $180.00 on INV-1004.");
});

const waiting = async () => (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).sort((a, b) => a.kind.localeCompare(b.kind));

test("a first-time visitor finds one request of each kind", async () => {
  await signIn("owner");
  expect((await waiting()).map((a) => a.kind)).toEqual(["action", "budget", "customer", "failure", "question"]);
});

test("a failed step can be tried again, skipped or stopped", async () => {
  for (const [choice, status, summary] of [
    ["retry", "completed", /^Sent \d payment reminders covering/],
    ["skip", "completed", /^Skipped 'task' after it failed \(decided by a person\)/],
    ["stop", "failed", /A person chose to stop\.$/],
  ] as const) {
    freshDemo();
    await signIn("owner");
    const a = (await waiting()).find((x) => x.kind === "failure")!;
    expect(a.options).toEqual(["retry", "skip", "stop"]);
    await decide(a, { choice });
    const r = await finished(a.run_id);
    expect(r).toMatchObject({ status, outcome_summary: expect.stringMatching(summary) });
  }
});

test("a run past its spending limit goes on or stops, as decided", async () => {
  for (const approved of [true, false]) {
    freshDemo();
    await signIn("owner");
    const a = (await waiting()).find((x) => x.kind === "budget")!;
    expect(a.description).toMatch(/^This run has spent \$0\.0\d+, past its \$0\.02 limit/);
    await decide(a, { approved });
    const r = await finished(a.run_id);
    if (r.status === "waiting_approval") continue; // it may ask again for more
    expect(r.status).toBe(approved ? "completed" : "escalated");
  }
});

test("running it again is about the same person", async () => {
  await signIn("operator");
  const id = await fire("lead.created", { ...LEAD, budget_usd: 700 });
  expect((await finished(id)).outcome_summary).toMatch(/Lead Robin Vega not yet qualified/);
  const again = (await post<S["IngestOut"]>(`/api/runs/${id}/rerun`)).run_ids[0];
  expect((await finished(again)).title).toBe("New lead workflow for Robin Vega");
});

test("a write the demo can't do fails and says so", async () => {
  await signIn("owner");
  await expect(post("/api/something/new", {})).rejects.toThrow("The hosted demo can't do this, so nothing was changed.");
});
