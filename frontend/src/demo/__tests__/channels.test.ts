import type { S } from "@/api/client";
import { decide, freshDemo, get, post, run, signIn, steps, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

type Reply = S["AgentReply"];
const hook = "/api/webhooks/northwind";
const latest = async (title: string) => (await get<{ items: S["RunOut"][] }>("/api/runs")).items.find((r) => r.title === title)!;
const sent = async (to: string) => (await get<{ items: { to_addr: string; body: string; subject: string | null }[] }>("/api/sandbox/messages")).items.filter((m) => m.to_addr === to);

/** A visitor's chat: what they say, and everything that was said. */
async function chat() {
  const { session_id } = await post<{ session_id: string }>("/api/chat/northwind/sessions");
  const path = `/api/chat/northwind/sessions/${session_id}/messages`;
  return { say: (text: string) => post<Reply>(path, { text }), heard: async () => (await get<S["TranscriptItem"][]>(path)).map((m) => m.body) };
}

test("a policy question is answered from the documents, in a run of its own", async () => {
  await signIn("operator");
  const { say } = await chat();
  const r = await say("What is your refund policy?");
  expect(r).toMatchObject({ status: "ok", text: expect.stringMatching(/refund.*\(from our refund policy\)$/i) });
  const made = await latest("Chat with a website visitor");
  expect(made).toMatchObject({ kind: "conversation", status: "running" });
  expect(await steps(made.id)).toEqual(expect.arrayContaining(["docs.search"]));
});

test("a booking offers open times in the future, and picking one books it", async () => {
  const { say } = await chat();
  const offer = await say("I'd like to book an appointment");
  expect(offer.text).toMatch(/^I have these openings: \(1\) \w{3} Jan 1\d, .*; \(2\) .*; \(3\) .*\. Which works best\?$/);
  const slot = /\(2\) (.*?);/.exec(offer.text)![1];
  expect((await say("The second one works")).text).toBe(`Done! You're booked for ${slot}. See you then.`);
  await signIn("viewer");
  const booked = (await get<{ items: { title: string; starts_at: string }[] }>("/api/sandbox/calendar")).items.find((e) => e.title === "Appointment: website visitor")!;
  expect(Date.parse(booked.starts_at)).toBeGreaterThan(Date.now());
});

test("a refund asked for in the chat waits for a manager, and the answer comes back to the chat", async () => {
  for (const [approved, answer] of [
    [true, "Your refund of $300.00 for INV-1004 has been processed."],
    [false, "A manager reviewed your refund request and couldn't approve it: Too late"],
  ] as const) {
    freshDemo();
    const { say, heard } = await chat();
    const r = await say("Please refund $300 on INV-1004");
    expect(r).toMatchObject({ status: "pending_approval", text: "Thanks — I've asked a manager to approve that, and I'll follow up here as soon as they do." });
    await signIn("admin");
    const a = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).find((x) => x.id === r.approval_id)!;
    expect(a.description).toBe("Refund $300.00");
    expect((await say("What are your business hours?")).text).toMatch(/from our business hours/); // meanwhile the chat goes on
    await decide(a, { approved, comment: "Too late" });
    await wait(4000);
    expect((await heard()).at(-1)).toBe(answer);
    expect(await run(a.run_id)).toMatchObject({ status: "running" });
  }
});

test("asking for a person hands the chat over, and the run says so", async () => {
  const { say } = await chat();
  expect(await say("Can I talk to a real person?")).toMatchObject({ status: "escalated", text: "Let me connect you with someone from our team — they'll reply here shortly." });
  await signIn("viewer");
  expect(await latest("Chat with a website visitor")).toMatchObject({ status: "escalated", outcome_summary: "Escalated: The customer asked for a person." });
});

test("text messages: the reply, and the decision as a second text", async () => {
  const From = "+15551234567";
  const r = await post<Reply>(`${hook}/twilio/sms`, { From, Body: "Refund $300 on INV-1004 please", MessageSid: "SM1" });
  expect(r.status).toBe("pending_approval");
  await signIn("admin");
  const a = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).find((x) => x.id === r.approval_id)!;
  await decide(a, { approved: true });
  await wait(4000);
  expect((await sent(From))[0].body).toBe("Your refund of $300.00 for INV-1004 has been processed.");
  expect((await run(a.run_id)).title).toBe(`Texts with ${From}`);
});

test("a phone call greets, then books", async () => {
  const call = { CallSid: "CA1", From: "+15551234567" };
  expect((await post<Reply>(`${hook}/twilio/voice`, call)).text).toBe("Hi, thanks for calling. How can I help you today?");
  expect((await post<Reply>(`${hook}/twilio/voice`, { ...call, SpeechResult: "I need someone to come out in the morning" })).text).toMatch(/^I have these openings/);
  await signIn("viewer");
  expect(await latest("Call from +15551234567")).toMatchObject({ kind: "conversation" });
});

test("a caller who needs a decision is called back with it", async () => {
  await signIn("operator");
  const call = (SpeechResult: string) => post<Reply>(`${hook}/twilio/voice`, { CallSid: "CA7", From: "+15551234567", SpeechResult });
  const r = await call("Please refund $300 on INV-1004");
  expect(r).toMatchObject({ status: "pending_approval", text: "Thanks. I've asked a manager to approve that, and someone from our team will call you back on this number." });
  const { id } = await latest("Call from +15551234567");
  await signIn("admin");
  const all = () => get<S["ApprovalOut"][]>("/api/approvals");
  await decide((await all()).find((a) => a.id === r.approval_id)!, { approved: true });
  await wait(4000);
  const [back] = (await all()).filter((a) => a.run_id === id && a.kind === "customer");
  const why = "They were promised a call about what the team decided. Tell them: “Your refund of $300.00 for INV-1004 has been processed.”";
  expect(back).toMatchObject({ status: "pending", description: "Call +15551234567 back", options: ["done"], risk_reasons: [why] });
  expect(await run(id)).toMatchObject({ status: "escalated", outcome_summary: why });
  // The caller hung up long ago, so nothing is written down as said to them.
  const chat = await get<S["WaitingChat"]>(`/api/approvals/${back.id}/conversation`);
  expect(chat.messages.at(-1)).toMatchObject({ said_by: "agent", text: r.text });
});

test("an email is answered by email, and needs an address", async () => {
  await signIn("operator");
  const mail = { from: "Ann.Lee@example.com", to: "help@northwind.test", subject: "Question", text: "What is your refund policy?", message_id: "<1@sim>" };
  const r = await post<Reply>(`${hook}/email/inbound`, mail);
  expect((await sent("ann.lee@example.com"))[0]).toMatchObject({ body: r.text });
  await expect(post(`${hook}/email/inbound`, { ...mail, from: "ann" })).rejects.toThrow("that isn't an email address");
});

test("a chat ends half an hour after the last message, and picks up again", async () => {
  const { say } = await chat();
  await say("Hello");
  await wait(31 * 60_000);
  await signIn("viewer");
  const over = await latest("Chat with a website visitor");
  expect(over).toMatchObject({ status: "completed", outcome_summary: "Conversation ended after 1 turn." });
  await say("What are your business hours?");
  expect(await run(over.id)).toMatchObject({ status: "running", ended_at: null });
});

test("a chat resolves one ticket however many questions it answers, and none once a person has to step in", async () => {
  const { say } = await chat();
  await say("What are your business hours?");
  await say("What is your refund policy?");
  await signIn("viewer");
  const { id } = await latest("Chat with a website visitor");
  expect((await run(id)).outcomes.map((o) => o.type)).toEqual(["ticket_resolved"]);
  await say("Can I talk to a real person?");
  await say("What are your business hours?");
  await wait(31 * 60_000);
  expect(await run(id)).toMatchObject({ status: "escalated", outcomes: [], outcome_summary: "Escalated: The customer asked for a person.", ended_at: null }); // it never ends while they wait
});

test("cancelling a chat withdraws what it was asking, and the customer hears nothing more", async () => {
  const { say, heard } = await chat();
  const r = await say("Please refund $300 on INV-1004");
  await signIn("admin");
  const a = (await get<S["ApprovalOut"][]>("/api/approvals", { status: "pending" })).find((x) => x.id === r.approval_id)!;
  await post(`/api/runs/${a.run_id}/cancel`);
  expect(await run(a.run_id)).toMatchObject({ status: "cancelled", outcome_summary: "Conversation cancelled after 1 turn." });
  await expect(decide(a, { approved: true })).rejects.toThrow("This was withdrawn, so there's nothing left to decide. Run cancelled.");
  const before = await heard();
  await wait(60_000);
  expect(await heard()).toEqual(before);
  expect((await say("Hello?")).status).toBe("ok"); // writing again opens it afresh
  expect(await run(a.run_id)).toMatchObject({ status: "running", outcome_summary: null });
});

test("a message that is being answered when the chat is cancelled still gets a reply", async () => {
  const { say } = await chat();
  await say("Hello");
  await signIn("operator");
  const { id } = await latest("Chat with a website visitor");
  const [reply] = await Promise.all([say("What are your business hours?"), wait(100).then(() => post(`/api/runs/${id}/cancel`))]);
  expect(reply).toMatchObject({ status: "ended", text: "This conversation has been closed. Send another message if you still need help." });
});

test("a chat waiting for a person can still be cancelled", async () => {
  const { say } = await chat();
  await say("Can I talk to a real person?");
  await signIn("operator");
  const { id } = await latest("Chat with a website visitor");
  await post(`/api/runs/${id}/cancel`);
  expect(await run(id)).toMatchObject({ status: "cancelled", outcome_summary: "Conversation cancelled after 1 turn." });
});
