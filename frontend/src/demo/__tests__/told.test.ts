import type { S } from "@/api/client";
import { resetDemo } from "@/demo/server";
import { said } from "@/demo/times";
import { decide, del, finished, fire, freshDemo, get, patch, post, request, run, signIn, steps, wait } from "./helpers";

beforeEach(async () => {
  freshDemo();
  await signIn("operator");
});
afterEach(() => void vi.useRealTimers());

type Mail = { to_addr: string; subject: string | null; body: string };
const mailTo = async (to: string) => (await get<{ items: Mail[] }>("/api/sandbox/messages", { limit: 500 })).items.filter((m) => m.to_addr === to);
const ticket = (body: string, more: Record<string, unknown> = {}) => fire("ticket.created", { name: "Dana Reyes", email: "dana.reyes@example.test", subject: "My furnace", body, ...more });

test("a customer who writes a ticket is emailed the answer", async () => {
  const id = await ticket("What is your refund policy?");
  const r = await finished(id);
  expect(r.outcome_summary).toMatch(/^Answered from/);
  const [mail, ...more] = await mailTo("dana.reyes@example.test");
  expect(more).toEqual([]);
  expect(mail).toMatchObject({ subject: "Re: My furnace", body: expect.stringMatching(/^Hi Dana,\n\n.*refund.*\(from our refund policy\)$/is) });
  expect(await steps(id)).toContain("messaging.send_email");
});

test("a ticket without an address or a subject still works", async () => {
  await finished(await ticket("What is your refund policy?", { email: undefined, phone: "+15550001111" }));
  expect(await mailTo("dana.reyes@example.test")).toEqual([]);
  await finished(await ticket("What is your refund policy?", { subject: undefined, name: undefined }));
  expect((await mailTo("dana.reyes@example.test"))[0]).toMatchObject({ subject: "About your request", body: expect.stringMatching(/^Hi there,/) });
});

test.each([
  ["Too late", "Hi Dana,\n\nA manager reviewed your refund request and couldn't approve it: Too late"],
  [undefined, "Hi Dana,\n\nA manager reviewed your refund request and couldn't approve it."],
])("a customer is told no, with a reason only when a person gave one (%s)", async (comment, body) => {
  const id = await ticket("Please refund $300 on INV-1004");
  const a = await request(id);
  await signIn("admin");
  await decide(a, { approved: false, comment });
  await finished(id);
  expect((await mailTo("dana.reyes@example.test"))[0].body).toBe(body);
});

test("an answer a person turned down isn't sent, and the summary says the customer hasn't been told", async () => {
  await signIn("owner");
  const support = (await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "support")!;
  await patch(`/api/agents/${support.id}`, { autonomy: "suggest" });
  await signIn("operator");
  const id = await ticket("What is your refund policy?");
  const a = await request(id);
  expect(a.description).toMatch(/email/i);
  await signIn("admin");
  await decide(a, { approved: false });
  expect((await finished(id)).outcome_summary).toMatch(/The customer hasn't been told\.$/);
  expect(await mailTo("dana.reyes@example.test")).toEqual([]);
});

test("every agent whose template answers customers can email them", async () => {
  const has = (tools: string[]) => tools.includes("messaging.send_email");
  expect(has((await get<S["AgentOut"][]>("/api/agents")).find((a) => a.key === "support")!.allowed_tools)).toBe(true);
  expect(has((await get<{ name: string; allowed_tools: string[] }[]>("/api/agents/templates")).find((t) => t.name === "Support")!.allowed_tools)).toBe(true);
});

// ---- times and days ---------------------------------------------------------------------------------------

/** A visitor's chat. It's Wednesday January 13, 10:20 in the morning in New York. */
async function chat() {
  const { session_id } = await post<{ session_id: string }>("/api/chat/northwind/sessions");
  return async (text: string) => (await post<S["AgentReply"]>(`/api/chat/northwind/sessions/${session_id}/messages`, { text })).text;
}
const offered = (reply: string) => [...reply.matchAll(/\(\d\) (.*?)(?:;|\. Which)/g)].map((m) => m[1]);

test("a time is said as people there say it", () => {
  expect(said("2026-12-29T14:00:00Z")).toBe("Tue Dec 29, 9:00 AM");
  expect(said("2026-07-05T04:05:00Z")).toBe("Sun Jul 5, 12:05 AM");
  expect(said("2026-12-29T14:00:00Z", "America/Los_Angeles")).toBe("Tue Dec 29, 6:00 AM");
  expect(said("soon")).toBe("soon");
});

test("a customer who names a day is offered that day", async () => {
  for (const [ask, day] of [
    ["Can I book an appointment for Tuesday?", "Tue Jan 19"],
    ["Can I book a visit tomorrow?", "Thu Jan 14"],
    ["Book me in next Wednesday please", "Wed Jan 20"],
    ["Is there an appointment today?", "Wed Jan 13"],
  ]) {
    const times = offered(await (await chat())(ask));
    expect(times).toHaveLength(3);
    expect(times.every((t) => t.startsWith(`${day}, `) && / [AP]M$/.test(t))).toBe(true);
  }
});

test("a day with nothing open is said to have nothing open, and other days are offered", async () => {
  const reply = await (await chat())("Can I book an appointment on Saturday?");
  expect(reply).toMatch(/^There's nothing open on Saturday\. I have these openings: /);
  expect(offered(reply)).toHaveLength(3);
});

test("someone who asks for a person while booking gets one", async () => {
  for (const words of ["I want to talk to a person", "Can someone call me", "Human please"]) {
    const say = await chat();
    await say("I'd like to book an appointment");
    await say(words);
    await signIn("operator");
    const [a] = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).filter((x) => x.kind === "customer" && x.run_title === "Chat with a website visitor").slice(-1);
    expect(a?.description, words).toBeTruthy();
    freshDemo();
  }
});

test("everything the recording says about a time says it the same way", async () => {
  const pages = ["/api/runs", "/api/sandbox/messages", "/api/approvals", "/api/memories"];
  for (const p of pages) expect(JSON.stringify(await get(p, { limit: 500 })), p).not.toMatch(/\d\d:\d\d UTC/);
});

test("in summer the recording's times are an hour later on the clock, in the calendar and in the emails alike", async () => {
  vi.setSystemTime(new Date("2027-07-14T15:20:00Z"));
  resetDemo();
  await signIn("owner");
  const list = async <T,>(name: string) => (await get<{ items: T[] }>(`/api/sandbox/${name}`, { limit: 500 })).items;
  const booked = new Set((await list<{ starts_at: string }>("calendar")).map((b) => said(b.starts_at)));
  const told = (await list<Mail>("messages")).flatMap((m) => /booked for (.*?[AP]M)/.exec(m.body)?.[1] ?? []);
  expect(told.length).toBeGreaterThan(40);
  expect(told.filter((t) => !booked.has(t))).toEqual([]);
});

test("a scheduled run and its request say when in the task's own time zone", async () => {
  await signIn("owner");
  const s = await post<S["ScheduleOut"]>("/api/schedules", { name: "Tidy up", target: "agent_task", agent_role: "reporting", goal: "Send the weekly report", cadence: { kind: "daily", times: ["09:00"] }, timezone: "America/Los_Angeles", require_approval: true });
  await wait(2 * 3_600_000);
  const r = (await get<S["RunPage"]>("/api/runs")).items.find((x) => x.title.startsWith("Tidy up"))!;
  expect(r.title).toBe("Tidy up · Wed Jan 13, 9:00 AM");
  expect((await run(r.id)).approvals[0].description).toBe("Go ahead with the scheduled 'Tidy up' (Wed Jan 13, 9:00 AM)?");
  expect(s.name).toBe("Tidy up");
});

test("running a scheduled run again goes back through its schedule, so it asks again", async () => {
  await signIn("owner");
  const [w] = await get<S["WorkflowOut"][]>("/api/workflows");
  const s = await post<S["ScheduleOut"]>("/api/schedules", { name: "Tidy up", target: "workflow", workflow_id: w.id, payload: { name: "Dana Reyes" }, cadence: { kind: "daily", times: ["09:00"] }, timezone: "America/New_York", require_approval: true });
  const { run_id } = await post<S["RunNowOut"]>(`/api/schedules/${s.id}/run-now`);
  await signIn("admin");
  await decide(await request(run_id!), { approved: false });
  await finished(run_id!);
  const again = async () => (await post<S["IngestOut"]>(`/api/runs/${run_id}/rerun`)).run_ids[0];
  const second = await again();
  expect(await request(second)).toMatchObject({ kind: "gate", description: expect.stringMatching(/^Go ahead with the scheduled 'Tidy up'/) });
  await signIn("owner");
  await decide(await request(second), { approved: false });
  await finished(second);
  await del(`/api/schedules/${s.id}`);
  await expect(again()).rejects.toMatchObject({ status: 409, detail: "the schedule that started this run has been deleted" });
});
