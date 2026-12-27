/** A person takes over a customer's chat: the request, what is said meanwhile, and how it goes on. */
import type { S } from "@/api/client";
import { freshDemo, get, post, run, signIn, steps, wait } from "./helpers";

beforeEach(freshDemo);
afterEach(() => void vi.useRealTimers());

type Reply = S["AgentReply"];
type Request = S["ApprovalOut"];
type Chat = S["WaitingChat"];
const HOUR = 3_600_000;
const CONNECTING = "Let me connect you with someone from our team — they'll reply here shortly.";
const WILL_REPLY = "Thanks, I've passed that on. A person from our team will reply here.";
const BACK = "Thanks for waiting. I'm back with you now. What else can I help with?";

/** A visitor's chat on the website. */
async function visitor() {
  const { session_id } = await post<{ session_id: string }>("/api/chat/northwind/sessions");
  const path = `/api/chat/northwind/sessions/${session_id}/messages`;
  return {
    say: (text: string) => post<Reply>(path, { text }),
    heard: async () => (await get<S["TranscriptItem"][]>(path)).map((m) => `${m.direction === "in" ? "in" : m.from_person ? "person" : "agent"}: ${m.body}`),
  };
}
/** The latest request about a customer who is waiting. */
const waiting = async () => (await get<Request[]>("/api/approvals")).find((a) => a.kind === "customer")!;
const again = (a: Request) => get<Request>(`/api/approvals/${a.id}`);
const answer = (a: Request, text: string, message_id: string = crypto.randomUUID()) => post(`/api/approvals/${a.id}/reply`, { text, message_id });
const settle = (a: Request, choice: string, comment?: string) => post<Request>(`/api/approvals/${a.id}/decision`, { approved: true, choice, comment });
const conversation = (a: Request, q?: Record<string, string | number>) => get<Chat>(`/api/approvals/${a.id}/conversation`, q);

test("asking for a person opens a request, and the agent goes quiet", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("What is your refund policy?");
  expect(await say("I want a person")).toMatchObject({ status: "escalated", text: CONNECTING });
  const a = await waiting();
  expect(a).toMatchObject({ status: "pending", description: "A customer is waiting for a reply", options: ["hand_back", "done"], min_role: "operator", risk_reasons: ["The customer asked for a person."], expires_at: null, escalates_to: null, escalation_level: 0, agent_name: "Support", can_decide: true, customer_message: "I want a person" });
  expect(await run(a.run_id)).toMatchObject({ status: "escalated", ended_at: null });
  expect(await steps(a.run_id)).not.toContain("approval requested: A customer is waiting for a reply");
  expect(await say("hello?")).toMatchObject({ status: "with_person", text: WILL_REPLY });
  expect(await say("I'm in a hurry")).toMatchObject({ status: "with_person", text: "" }); // told once, not after every message
  expect((await heard()).slice(-4)).toEqual([`agent: ${CONNECTING}`, "in: hello?", `agent: ${WILL_REPLY}`, "in: I'm in a hurry"]);
  expect((await get<Request[]>("/api/approvals")).filter((x) => x.run_id === a.run_id)).toHaveLength(1);
});

test("the request shows what was said, what the agent did, and who is owed a reply", async () => {
  await signIn("viewer");
  const { say } = await visitor();
  await say("What is your refund policy?");
  await say("I want a person");
  const a = await waiting();
  const chat = await conversation(a);
  expect(chat).toMatchObject({ channel: "chat", address: null, can_reply: true, owes_reply: true, more: false });
  expect(chat.agent_did).toEqual([{ what: "Searched your documents for “What is your refund policy?”", ok: true, at: expect.any(String) }]);
  expect(chat.messages.map((m) => m.said_by)).toEqual(["customer", "agent", "customer", "agent"]);
  const page = await conversation(a, { limit: 2 });
  expect(page).toMatchObject({ more: true, messages: chat.messages.slice(2) });
  expect(await conversation(a, { limit: 2, before: page.messages[0].id })).toMatchObject({ more: false, messages: chat.messages.slice(0, 2) });
  const other = (await get<Request[]>("/api/approvals")).find((x) => x.kind !== "customer")!;
  await expect(conversation(other)).rejects.toMatchObject({ status: 404, message: "There's no customer on this request." });
  await expect(answer(a, "Hi")).rejects.toMatchObject({ status: 403 });
});

test("a person's reply shows up in the chat, once, under their name", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await expect(answer(a, "   ")).rejects.toMatchObject({ status: 422 });
  await answer(a, " Hi, Priya here. ", "m1");
  await answer(a, "Hi, Priya here.", "m1");
  expect((await heard()).slice(-1)).toEqual(["person: Hi, Priya here."]);
  expect(await heard()).toHaveLength(3);
  const chat = await conversation(a);
  expect(chat).toMatchObject({ owes_reply: false, can_reply: true });
  expect(chat.messages.at(-1)).toMatchObject({ said_by: "person", name: "Priya Operator", text: "Hi, Priya here." });
  expect(await again(a)).toMatchObject({ status: "pending" }); // they still have the chat
  expect(await say("thanks Priya")).toMatchObject({ status: "with_person", text: "" });
  expect(await conversation(a)).toMatchObject({ owes_reply: true });
  await signIn("admin");
  expect((await get<{ items: S["AuditOut"][] }>("/api/audit")).items[0]).toMatchObject({ action: "customer.replied" });
});

test("handed back, the agent answers what nobody has answered yet", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await answer(a, "Your visit is free.");
  await say("What are your business hours?");
  expect(await settle(a, "hand_back", "They are on the Gold plan")).toMatchObject({ status: "approved", response: { choice: "hand_back" }, decided_by_name: "Priya Operator" });
  await wait(4000);
  expect((await heard()).at(-1)).toMatch(/^agent: .*from our business hours/);
  expect(await run(a.run_id)).toMatchObject({ status: "running", outcome_summary: null });
  expect(await say("What is your refund policy?")).toMatchObject({ status: "ok" });
  expect((await run(a.run_id)).outcomes).toEqual([]); // a person had to step in
  await wait(31 * 60_000);
  expect(await run(a.run_id)).toMatchObject({ status: "completed", outcome_summary: "Conversation ended after 3 turns, with help from a person." });
});

test("handed back with nothing to answer, the agent waits for the customer", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await answer(a, "All sorted.");
  await settle(a, "hand_back");
  await wait(4000);
  expect((await heard()).at(-1)).toBe("person: All sorted.");
  expect(await say("Hello")).toMatchObject({ status: "ok" });
});

test("handed back at once, the agent doesn't ask for a person all over again", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  await settle(await waiting(), "hand_back", "Ask what they need");
  await wait(4000);
  expect((await heard()).at(-1)).toBe(`agent: ${BACK}`);
  expect(await say("I want a person")).toMatchObject({ status: "escalated" }); // asked again, a person is asked again
  expect(await waiting()).toMatchObject({ status: "pending" });
});

test("a note alone makes the agent speak", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await answer(a, "I'll let the agent book it.");
  await settle(a, "hand_back", "Offer them a time");
  await wait(4000);
  expect((await heard()).at(-1)).toBe(`agent: ${BACK}`);
});

test("closed as done, the chat ends and the next message starts afresh", async () => {
  await signIn("operator");
  const { say } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await expect(settle(a, "approve")).rejects.toMatchObject({ status: 422, message: "Hand the chat back to the agent, or close it as done. To answer the customer, reply." });
  await settle(a, "done", "Fixed it by phone");
  expect(await run(a.run_id)).toMatchObject({ status: "escalated", outcome_summary: "Priya Operator took over and finished it. Fixed it by phone", ended_at: expect.any(String) });
  await signIn("admin");
  await expect(answer(a, "Hi")).rejects.toMatchObject({ status: 409, message: "Priya Operator has just closed this chat, so your reply wasn't sent." });
  expect(await conversation(a)).toMatchObject({ can_reply: false, owes_reply: false });
  expect(await say("What are your business hours?")).toMatchObject({ status: "ok" });
  expect(await run(a.run_id)).toMatchObject({ status: "running", ended_at: null });
  const [closed] = (await get<{ items: S["AuditOut"][] }>("/api/audit")).items.filter((e) => e.target_id === a.id);
  expect(closed).toMatchObject({ action: "customer.closed" });
});

test("a chat waits for its reply however long, and more people hear about it", async () => {
  await signIn("operator");
  const { say } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await wait(HOUR + 60_000);
  expect(await again(a)).toMatchObject({ escalation_level: 1, min_role: "operator" });
  await wait(72 * HOUR);
  expect(await again(a)).toMatchObject({ status: "pending", escalation_level: 2, min_role: "operator" });
  await answer(a, "Sorry about the wait");
  await wait(2 * HOUR);
  expect(await again(a)).toMatchObject({ status: "pending" });
  await wait(24 * HOUR);
  expect(await again(a)).toMatchObject({ status: "cancelled", comment: "The customer didn't write back." });
  expect(await run(a.run_id)).toMatchObject({ status: "escalated", outcome_summary: "The customer asked for a person. The customer didn't write back.", ended_at: expect.any(String) });
});

test("cancelling the chat closes the request", async () => {
  await signIn("operator");
  const { say } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await post(`/api/runs/${a.run_id}/cancel`);
  expect(await again(a)).toMatchObject({ status: "cancelled", comment: "The chat was cancelled." });
  expect(await run(a.run_id)).toMatchObject({ status: "cancelled", outcome_summary: "Conversation cancelled after 1 turn." });
  await expect(answer(a, "Hi")).rejects.toMatchObject({ status: 409, message: "The chat was cancelled. Your reply wasn't sent." });
});

test("a chat can't be closed on a message nobody can have read yet", async () => {
  await signIn("operator");
  const { say } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await say("Wait, one more thing");
  const TOO_SOON = "The customer has just written again, so the chat is still open. Read it before you close the chat.";
  await expect(settle(a, "done")).rejects.toMatchObject({ status: 409, message: TOO_SOON });
  expect(await again(a)).toMatchObject({ status: "pending" });
  await answer(a, "Of course"); // answering it shows it was read
  await settle(a, "done");
  expect(await again(a)).toMatchObject({ status: "approved" });

  const other = await visitor();
  await other.say("I want a person");
  const b = await waiting();
  await other.say("Hello?");
  await wait(5000);
  await settle(b, "done");
  expect(await again(b)).toMatchObject({ status: "approved" });
});

test("a caller is told someone will call back, and can't be answered in writing", async () => {
  await signIn("operator");
  const call = (SpeechResult: string) => post<Reply>("/api/webhooks/northwind/twilio/voice", { CallSid: "CA1", From: "+15551234567", SpeechResult });
  expect(await call("I want a person")).toMatchObject({ status: "escalated", text: "I've asked someone from our team to call you back on this number." });
  const a = await waiting();
  expect(a).toMatchObject({ description: "Call +15551234567 back", options: ["done"] });
  expect((await call("Hello?")).text).toBe("Thanks, I've passed that on. Someone from our team will call you back.");
  expect((await call("Hello?")).text).toBe("Thanks, I've passed that on. Someone from our team will call you back.");
  expect(await conversation(a)).toMatchObject({ channel: "voice", address: "+15551234567", can_reply: false });
  await expect(answer(a, "Hi")).rejects.toMatchObject({ status: 422, message: "A phone call can't be answered in writing. Call them on +15551234567." });
});

test("a reply goes out on the channel the customer used", async () => {
  await signIn("operator");
  const From = "+15551234567";
  await post("/api/webhooks/northwind/twilio/sms", { From, Body: "I want a person", MessageSid: "SM1" });
  await answer(await waiting(), "Priya here");
  const [sent] = (await get<{ items: { to_addr: string; body: string; channel: string }[] }>("/api/sandbox/messages")).items;
  expect(sent).toMatchObject({ channel: "sms", to_addr: From, body: "Priya here" });
});

test("a decision made meanwhile is still told, and a new reason lands on the same request", async () => {
  const { say, heard } = await visitor();
  await say("Please refund $300 on INV-1004");
  await signIn("admin");
  const refund = (await get<Request[]>("/api/approvals")).find((x) => x.kind === "action" && x.description === "Refund $300.00")!;
  await say("I want a person");
  const a = await waiting();
  await settle(a, "done");
  expect(await run(a.run_id)).toMatchObject({ status: "escalated", ended_at: null }); // the refund is still being decided
  await post(`/api/approvals/${refund.id}/decision`, { approved: true });
  await wait(4000);
  expect((await heard()).at(-1)).toBe("agent: Your refund of $300.00 for INV-1004 has been processed.");
  await wait(31 * 60_000);
  expect(await run(a.run_id)).toMatchObject({ status: "escalated", outcome_summary: "Adam Admin took over and finished it.", ended_at: expect.any(String) });
});

test("a customer of a paused agent gets a person, and can't be handed back until it's resumed", async () => {
  await signIn("operator");
  const support = (await get<S["AgentOut"][]>("/api/agents")).find((x) => x.key === "support")!;
  await post(`/api/agents/${support.id}/pause`, { reason: "Wrong prices" });
  const { say, heard } = await visitor();
  expect(await say("What are your business hours?")).toMatchObject({ status: "escalated", text: CONNECTING });
  const a = await waiting();
  expect(a).toMatchObject({ risk_reasons: ["Support is paused: Wrong prices"], agent_name: "Support" });
  await expect(settle(a, "hand_back")).rejects.toMatchObject({ status: 409, message: "Support is paused: Wrong prices. Resume it first, or answer the customer yourself." });
  await post(`/api/agents/${support.id}/resume`);
  await settle(a, "hand_back");
  await wait(4000);
  expect((await heard()).at(-1)).toMatch(/from our business hours/);
});

test("the customer hears a decision even if the agent that asked is paused", async () => {
  const { say, heard } = await visitor();
  await say("Please refund $300 on INV-1004");
  await signIn("admin");
  const refund = (await get<Request[]>("/api/approvals")).find((x) => x.kind === "action" && x.description === "Refund $300.00")!;
  await post("/api/agents/pause", {});
  await post(`/api/approvals/${refund.id}/decision`, { approved: true });
  await wait(4000);
  expect((await heard()).at(-1)).toBe("agent: Your request was approved and it's done. Someone from our team will follow up if there's more to do.");
  expect(await waiting()).toMatchObject({ status: "pending", risk_reasons: ["Support is paused."] });
  expect(await steps(refund.run_id)).toContain("billing.issue_refund (approved)");
});

test("everything is still there after a refresh", async () => {
  await signIn("operator");
  const { say, heard } = await visitor();
  await say("I want a person");
  const a = await waiting();
  await answer(a, "Hi, Priya here.");
  window.dispatchEvent(new StorageEvent("storage", { key: "oryn.demo" }));
  expect(await say("thanks")).toMatchObject({ status: "with_person", text: "" });
  expect(await conversation(a)).toMatchObject({ owes_reply: true });
  await settle(a, "hand_back");
  await wait(4000);
  expect((await heard()).at(-1)).toMatch(/^agent: You're welcome/);
});

test("a first-time visitor finds a customer waiting", async () => {
  await signIn("operator");
  const a = await waiting();
  expect(a).toMatchObject({ status: "pending", can_decide: true, customer: { name: expect.any(String) } });
  const chat = await conversation(a);
  expect(chat).toMatchObject({ channel: "sms", can_reply: true, owes_reply: true });
  expect(chat.agent_did.length).toBeGreaterThan(0);
  await answer(a, "Hi, this is Priya. I'll come and look at it tomorrow at 9:00.");
  await settle(a, "done");
  expect(await run(a.run_id)).toMatchObject({ outcome_summary: "Priya Operator took over and finished it." });
});
