/**
 * Customers writing and calling in: the website chat, text messages, phone calls and email
 * (backend/oryn/orchestration/conversation_workflow.py). A conversation is one run that stays open between messages.
 * Each message is a turn; one that needs a person is answered at once with "I've asked", and again when they decide.
 * A chat the agent can't go on with is held by a person until they hand it back, or are done with it.
 */
import type { S } from "@/api/client";
import { POLICY, blocked, describe, request } from "./approvals";
import { act, end, openRun, people, program, restart, setStatus, span, start, stopJobs, type Ask, type Decision, type Program } from "./engine";
import { agentStep, alreadyDone, carryOut, money, outcome, settleCall, thread, type Ctx, type Pending } from "./flow";
import type { Req, Route } from "./router";
import { message } from "./tools";
import { DemoError, audit, db, emit, me, now, nowMs, quietly, uuid, type Approval, type Chat, type Held, type Json, type Message, type Run, type Span } from "./world";

type Reply = S["AgentReply"];
type Channel = "chat" | "sms" | "voice" | "email";

const HOLD_ACTION = "Thanks — I've asked a manager to approve that, and I'll follow up here as soon as they do.";
const HOLD_QUESTION = "Good question — let me check that with the team. I'll follow up here as soon as I know.";
// A caller hangs up long before anyone decides, so nothing can follow "here".
const CALL_ONCE_APPROVED = "Thanks. I've asked a manager to approve that, and someone from our team will call you back on this number.";
const CALL_ONCE_KNOWN = "Good question. I'll check that with the team, and someone will call you back on this number.";
const HAND_OVER = "Let me connect you with someone from our team — they'll reply here shortly.";
const WILL_CALL = "I've asked someone from our team to call you back on this number.";
const PASSED_ON = "Thanks, I've passed that on. A person from our team will reply here.";
const PASSED_ON_CALL = "Thanks, I've passed that on. Someone from our team will call you back.";
const SORRY = "Sorry, something went wrong on our side. A team member will follow up.";
const CLOSED = "This conversation has been closed. Send another message if you still need help.";
const GREETING = "Hi, thanks for calling. How can I help you today?";
const TITLES: Record<Channel, string> = { chat: "Chat with", sms: "Texts with", voice: "Call from", email: "Email from" };
const HOUR = 3_600_000;
const IDLE_MS = HOUR / 2;
const IDLE_WITH_A_PERSON_MS = 24 * HOUR;
/** Nobody has answered the customer: more people hear about it after this long, and then once more. */
const TELL_MORE_AFTER = [HOUR, 2 * HOUR];

/** Requests from the simulators that are waiting for this tab's answer, by message id. */
const answers = new Map<string, { run_id: string; resolve: (r: Reply) => void }>();

// ---- one conversation -------------------------------------------------------------------------------------

/** Who answers first, and what they know: nothing yet. A chat that has ended starts over like this. */
const fresh = (channel: string) => ({ role: channel === "voice" ? "scheduler" : "support", blackboard: {}, turns: 0, escalated: null, held: null, handed_back: false, resolved_at: null });

function open(channel: Channel, external: string, contact: Json, by: string | null): Chat {
  const key = `${channel}:${external}`;
  const known = db.chats.all().find((c) => c.key === key);
  if (known) return known;
  const address = channel === "chat" ? null : String(contact.email ?? contact.phone ?? "");
  const run = openRun({ title: `${TITLES[channel]} ${address ?? "a website visitor"}`, kind: "conversation" }, { started_by: by });
  return db.chats.put({ id: uuid(), key, run_id: run.id, channel, address, contact, threads: {}, helped: 0, last_at: now(), ...fresh(channel) });
}

/** What the agent knows at the start of a turn. Runs that had ended open again. */
function begin(chatId: string): { c: Ctx; role: string } {
  const chat = db.chats.get(chatId)!;
  const run = db.runs.get(chat.run_id)!;
  if (run.detail.ended_at) {
    db.chats.put(Object.assign(chat, fresh(chat.channel)));
    Object.assign(run.detail, { ended_at: null, duration_s: null, outcome_summary: null, error: null });
    setStatus(run.id, "running");
  }
  const c: Ctx = { runId: run.id, trigger: { ...chat.contact, channel: chat.channel }, policy: POLICY, practice: false, overrides: {}, blackboard: chat.blackboard, threads: chat.threads, done: {}, conversation: chat.id, helped: chat.helped };
  return structuredClone({ c, role: chat.role });
}

/** Keeps what the agent learned. After a wait the customer may have said more: then only the answer is added. */
function keep(chatId: string, c: Ctx, role: string | null, asked?: { key: string; calls: number }) {
  const chat = db.chats.get(chatId)!;
  const threads = { ...chat.threads, ...c.threads };
  const newer = asked && chat.threads[asked.key];
  if (newer && newer.calls.length > asked.calls) {
    newer.calls[asked.calls - 1].result = c.threads[asked.key].calls[asked.calls - 1].result;
    threads[asked.key] = newer;
  }
  db.chats.put({ ...chat, role: role ?? chat.role, blackboard: { ...chat.blackboard, ...c.blackboard }, threads, last_at: now() });
}

function log(chatId: string, direction: "in" | "out", body: string, sent = false, person?: Message["person"]) {
  const { address, channel, id, contact } = db.chats.get(chatId)!;
  const mine = direction === "out" ? { to_addr: address } : { from_addr: address, to_addr: null };
  message({ channel, direction, body, conversation_id: id, ...(person && { person }), ...mine, ...(sent && contact.email ? { subject: "Following up" } : {}) });
}

/** A chat resolves one ticket however many questions it answers, and none once a person has had to step in. */
function record(c: Ctx, type: string, value: number) {
  const chat = db.chats.get(c.conversation)!;
  if (type === "ticket_resolved") {
    if (chat.escalated || chat.resolved_at) return;
    db.chats.put({ ...chat, resolved_at: now() });
  }
  outcome(c.runId, type, value);
}

// ---- a person has it ------------------------------------------------------------------------------------------

const tellMoreAt = (level: number) => (level < TELL_MORE_AFTER.length ? new Date(nowMs() + TELL_MORE_AFTER[level]).toISOString() : null);
const headline = ({ channel, address }: Chat) => (channel !== "voice" ? "A customer is waiting for a reply" : address ? `Call ${address} back` : "A caller asked for a person");

/** The agent can't go on: a person has the chat now, and the team gets one request to answer it. */
function handOver(c: Ctx, reason: string, role: string | null, said: string | null) {
  const chat = db.chats.get(c.conversation)!;
  const { detail } = db.runs.get(c.runId)!;
  detail.outcomes = detail.outcomes.filter((o) => o.type !== "ticket_resolved" || o.occurred_at !== chat.resolved_at);
  detail.outcome_summary = reason;
  setStatus(c.runId, "escalated");
  span(c.runId, { kind: "decision", name: `conversation needs a person: ${reason}`.slice(0, 200), status: "error", input: { reason }, output: { reason } });
  const why = [reason.replace(/^Escalated: /, "")];
  let { held } = chat;
  if (held) {
    db.approvals.put({ ...db.approvals.get(held.request_id)!, risk_reasons: why });
    emit("approval.requested", c.runId);
  } else {
    const options = chat.channel === "voice" ? ["done"] : ["hand_back", "done"];
    const ask: Ask = { step_id: "conversation", kind: "customer", action_tool: null, action_args: {}, options, description: headline(chat), risk_reasons: why, min_role: "operator", asked_by: db.agents.all().find((a) => a.key === role)?.id ?? null };
    const { approval_id } = start("held", c.runId, { chat_id: chat.id, ask });
    held = { request_id: approval_id!, unanswered: said ? [said] : [], owes_reply: true, told: false, level: 0, tell_more_at: null };
  }
  db.chats.put({ ...chat, escalated: reason, resolved_at: null, handed_back: false, held: { ...held, owes_reply: true, tell_more_at: held.tell_more_at ?? tellMoreAt(held.level) } });
  watch(chat.id);
}

/** A message for the person who has the chat: kept for them, and answered by them. */
function passOn(chatId: string, text: string): Reply {
  log(chatId, "in", text);
  const chat = db.chats.get(chatId)!;
  const held = chat.held!;
  const reply = chat.channel === "voice" ? PASSED_ON_CALL : held.told ? "" : PASSED_ON; // silence on the phone sounds like a dropped call
  if (reply) log(chatId, "out", reply, true);
  db.chats.put({
    ...chat,
    turns: chat.turns + 1,
    last_at: now(),
    held: { ...held, unanswered: [...held.unanswered, text], owes_reply: true, told: true, tell_more_at: held.owes_reply ? held.tell_more_at : tellMoreAt(held.level), unread_since: now() },
  });
  watch(chatId);
  return { text: reply, status: "with_person", approval_id: null };
}

/** Anything still going on in a chat, other than waiting for the person who has it. */
const isBusy = (chat: Chat, except?: string) => db.jobs.all().some((j) => j.run_id === chat.run_id && j.program !== "idle" && j.id !== except && j.approval_id !== chat.held?.request_id);

/** They handed the chat back, or are done with it. Returns what the agent has to answer now, if anything. */
function release(chatId: string, d: Decision, job: string): { text: string | null } | null {
  const { held, ...before } = db.chats.get(chatId)!;
  const back = d.response?.choice === "hand_back";
  const by = db.members.get(db.approvals.get(held!.request_id)?.decided_by)?.name ?? "Someone";
  const chat = db.chats.put({ ...before, held: null, handed_back: back, helped: before.helped + 1, last_at: now(), ...(!back && { escalated: `${by} took over and finished it.${d.comment ? ` ${d.comment}` : ""}` }) });
  const run = db.runs.get(chat.run_id)!;
  if (back) {
    run.detail.outcome_summary = null;
    setStatus(run.id, "running");
  } else if (!isBusy(chat, job)) {
    over(chat); // something else a person is deciding for this customer would still be carried out and told to them
    return null;
  }
  watch(chatId);
  return back && (held!.unanswered.length || d.comment) ? { text: held!.unanswered.join("\n\n") || null } : null;
}

program("held", function* (job) {
  const { chat_id, ask } = job.input as { chat_id: string; ask: Ask };
  const d = (yield { ask }) as Decision;
  const next = yield* act(() => release(chat_id, d, job.id));
  if (!next) return; // nothing to say until the customer writes
  const { c, role } = yield* act(() => begin(chat_id));
  const said = yield* speak(c, role, next.text, { note: !next.text });
  yield* act(() => {
    keep(chat_id, c, said.role);
    log(chat_id, "out", said.reply.text, true);
  });
  yield* passBack(chat_id, c, said);
});

/** A person writes to the customer whose chat they have, on the channel the customer used. */
function answer(a: Approval, text: string, reply_id: string) {
  const chat = chatOf(a);
  const why = blocked(a);
  if (why) throw new DemoError(403, why);
  if (chat.channel === "voice") throw new DemoError(422, `A phone call can't be answered in writing. Call them${chat.address ? ` on ${chat.address}` : ""}.`);
  if (messagesOf(chat).some((m) => m.person?.reply_id === reply_id)) return; // sent already
  if (a.status !== "pending") {
    const who = db.members.get(a.decided_by)?.name;
    if (a.response?.choice === "hand_back") throw new DemoError(409, `${who} has just handed this chat back to the agent, so your reply wasn't sent.`);
    throw new DemoError(409, who ? `${who} has just closed this chat, so your reply wasn't sent.` : `${a.comment ?? "This chat has ended."} Your reply wasn't sent.`);
  }
  log(chat.id, "out", text, true, { name: me().name, reply_id });
  db.chats.put({ ...chat, last_at: now(), held: { ...chat.held!, unanswered: [], owes_reply: false, told: true, tell_more_at: null, unread_since: null } });
  watch(chat.id);
  audit("customer.replied", "approval", a.id, null, { text });
}

const messagesOf = (chat: Chat) => db.messages.all().filter((m) => m.conversation_id === chat.id).sort((x, y) => x.sent_at.localeCompare(y.sent_at));

function chatOf(a: Approval): Chat {
  const chat = a.kind === "customer" && db.chats.all().find((c) => c.run_id === a.run_id);
  if (!chat) throw new DemoError(404, "There's no customer on this request.");
  return chat;
}

const usd = (a: Json) => (Number.isFinite(Number(a.amount_usd ?? NaN)) ? `$${money(Number(a.amount_usd))}` : "an amount");
const DID: Record<string, (args: Json) => string> = {
  "docs.search": (a) => `Searched your documents for “${String(a.query ?? "").slice(0, 120)}”`,
  "db.query": () => "Looked something up in your records",
  "crm.find_contact": () => "Looked up the customer",
  "crm.get_contact": () => "Looked up the customer",
  "crm.list_deals": () => "Looked at their deals",
  "crm.upsert_contact": () => "Saved the customer's details",
  "crm.add_note": () => "Added a note about the customer",
  "crm.create_deal": () => "Created a deal",
  "crm.apply_discount": (a) => `Applied a discount of ${a.discount_pct}%`,
  "billing.list_overdue": () => "Looked at overdue invoices",
  "billing.create_invoice": (a) => `Created an invoice for ${usd(a)}`,
  "billing.issue_refund": (a) => `Refunded ${usd(a)}`,
  "calendar.find_slots": () => "Looked for open times",
  "calendar.book": () => "Booked an appointment",
  "calendar.cancel": () => "Cancelled an appointment",
  "messaging.send_email": () => "Sent an email",
  "messaging.send_sms": () => "Sent a text",
};
function did({ name, input, status, started_at }: Span) {
  const tool = name.split(" ")[0];
  return { what: DID[tool]?.(input ?? {}) ?? `Used ${tool}`, ok: status === "ok", at: started_at };
}

/** What a person sees when a customer is waiting: what was said, by whom, and what the agent had been doing. */
function waitingChat(a: Approval, before: string | undefined, limit: number): S["WaitingChat"] {
  const chat = chatOf(a);
  const all = messagesOf(chat);
  const earlier = before ? all.slice(0, Math.max(0, all.findIndex((m) => m.id === before))) : all;
  const pending = a.status === "pending";
  const answered = all.filter((m) => m.person && m.sent_at >= a.requested_at).pop();
  const wrote = all.filter((m) => m.direction === "in").pop();
  return {
    conversation_id: chat.id,
    channel: chat.channel,
    address: chat.address,
    can_reply: pending && chat.channel !== "voice",
    owes_reply: pending && (!answered || all.indexOf(wrote!) > all.indexOf(answered)),
    agent_did: db.runs.get(a.run_id)!.spans.filter((s) => s.kind === "tool_call" && s.started_at <= a.requested_at).slice(-8).map(did),
    messages: earlier.slice(-limit).map((m) => ({ id: m.id, said_by: m.direction === "in" ? "customer" : m.person ? "person" : "agent", name: m.person?.name ?? null, text: m.body, sent_at: m.sent_at })),
    more: earlier.length > limit,
  };
}

// ---- a turn ---------------------------------------------------------------------------------------------------

type Said = { reply: Reply; role: string; key: string; pending?: Pending };

/** The agent answers `text`, or passes on what it was just told. `note`: there's only a colleague's note to go on.
 * `plainly`: what the customer hears about a decision if the agent that asked for it is paused. */
function* speak(c: Ctx, role: string, text: string | null, { note, plainly }: { note?: boolean; plainly?: string } = {}): Program<Said> {
  const goal = `Help the customer over ${c.trigger.channel}. Keep replies short.`;
  for (let depth = 0; ; depth++) {
    const key = `conv-${role}`;
    const t = thread(c, key);
    if (text !== null) t.texts.push(text);
    if (text !== null || note) {
      const news = note ? "only" : (c.helped ?? 0) > (t.helped ?? 0) ? "before" : undefined;
      Object.assign(t, { turn: t.calls.length, tokens: 0, cost: 0, news, helped: c.helped });
    }
    const out = yield* agentStep(c, key, role, goal, { inbound: text, resume: text === null && !note });
    if (out.status === "handoff" && depth < 2) {
      Object.assign(c.blackboard, out.context);
      role = out.role;
      continue;
    }
    if (out.status === "finished") {
      const { outcome: type, value } = out;
      if (type) yield* act(() => record(c, type, value));
      return { reply: { text: out.reply ?? out.summary, status: "ok", approval_id: null }, role, key };
    }
    const call = c.trigger.channel === "voice";
    if (out.status === "pending") {
      const text = out.pending.kind === "question" ? (call ? CALL_ONCE_KNOWN : HOLD_QUESTION) : call ? CALL_ONCE_APPROVED : HOLD_ACTION;
      return { reply: { text, status: "pending_approval", approval_id: null }, role, key, pending: out.pending };
    }
    yield* act(() => handOver(c, out.summary, role, text));
    const words = (out.status === "paused" && plainly) || (call ? WILL_CALL : out.status === "failed" ? SORRY : HAND_OVER);
    return { reply: { text: words, status: "escalated", approval_id: null }, role, key };
  }
}

/** Answered a moment later, once the request it speaks of exists. */
const tell = (messageId: string, reply: Reply, job: string) => queueMicrotask(() => answers.get(messageId)?.resolve({ ...reply, approval_id: db.jobs.get(job)?.approval_id ?? null }));

program("turn", function* (job) {
  const { chat_id, text, message_id } = job.input as { chat_id: string; text: string; message_id: string };
  const passed = yield* act(() => {
    if (!db.chats.get(chat_id)!.held) return false;
    tell(message_id, passOn(chat_id, text), job.id);
    return true;
  });
  if (passed) return;
  const { c, role } = yield* act(() => begin(chat_id));
  const said = yield* speak(c, role, text);
  yield* act(() => {
    keep(chat_id, c, said.role);
    db.chats.get(chat_id)!.turns++;
    log(chat_id, "in", text);
    log(chat_id, "out", said.reply.text, true);
    tell(message_id, said.reply, job.id);
  });
  yield* passBack(chat_id, c, said);
});

/** What the customer hears about a decision when the agent that asked for it can't say it. */
function plain(p: Pending, d: Decision, done: Json | null): string {
  if (p.kind === "question") return HAND_OVER;
  if (!d.approved) return "Our team looked at your request and couldn't approve it. Someone will follow up with you here.";
  return done?.error ? SORRY : "Your request was approved and it's done. Someone from our team will follow up if there's more to do.";
}

/** The team decided, and the caller was promised a call about it. A reply that says no more than that someone will be in
 * touch, or that the team is being asked something else, is nothing to call about yet. */
function callBack(c: Ctx, { text, status }: Reply) {
  if (status === "pending_approval" || [WILL_CALL, HAND_OVER, SORRY].includes(text)) return;
  const why = `They were promised a call about what the team decided. Tell them: “${text}”`;
  const before = status === "escalated" && db.chats.get(c.conversation)!.escalated;
  handOver(c, before ? `${before.replace(/\.+$/, "")}. ${why}` : why, null, null);
}

/** Waits for what the agent asked a person, carries it out, and tells the customer. */
function* passBack(chat_id: string, c: Ctx, said: Said): Program {
  while (said.pending) {
    const { pending: p, key, role: asker } = said;
    const t = thread(c, key);
    const calls = t.calls.length;
    const description = p.kind === "question" ? String(p.args.question) : describe(p.tool, p.args);
    const d = (yield { ask: { step_id: key, kind: p.kind, action_tool: p.tool, action_args: p.args, options: p.options, description, risk_reasons: p.need.reasons, min_role: p.need.min_role } }) as Decision;
    let result: Json | null = null;
    if (p.kind === "action" && d.approved) {
      const { done, applied } = yield* carryOut(c, p, d, key);
      settleCall(t, d, p, done, applied);
      result = done;
    } else settleCall(t, d, p, null, p.args);
    said = yield* speak(c, asker, null, { plainly: plain(p, d, result) }); // whoever asked hears the answer
    const { role, reply } = said;
    yield* act(() => {
      // An agent that isn't talking to the customer any more can't change who is.
      keep(chat_id, c, db.chats.get(chat_id)!.role === asker ? role : null, { key, calls });
      if (c.trigger.channel === "voice") callBack(c, reply);
      else log(chat_id, "out", reply.text, true);
    });
  }
}

const turns = (n = 0) => (n === 1 ? "1 turn" : `${n} turns`);

/** The chat ends, and the next message starts it afresh. */
function over(chat: Chat, because = "") {
  const run = db.runs.get(chat.run_id)!;
  const reasons = db.approvals.get(chat.held?.request_id)?.risk_reasons ?? [];
  stopJobs(run.id, because);
  run.detail.blackboard = chat.blackboard;
  if (chat.escalated && !chat.handed_back) end(run, "escalated", chat.held ? [...reasons.map((r) => `${r.replace(/\.$/, "")}.`), because].join(" ") : chat.escalated);
  else end(run, "completed", `Conversation ended after ${turns(chat.turns)}${chat.escalated ? ", with help from a person" : ""}.`);
  db.chats.put({ ...chat, held: null });
}

/** Nobody has answered. More people hear about it; the request stays anyone's to answer, and stays open. */
function tellMore(chat: Chat, held: Held) {
  const level = held.level + 1;
  db.approvals.put({ ...db.approvals.get(held.request_id)!, escalation_level: level });
  db.chats.put({ ...chat, held: { ...held, level, tell_more_at: tellMoreAt(level) } });
  emit("approval.decided", chat.run_id);
}

/** Does what is due in a chat by now. Returns when to look again, or 0 when only something new can change it. */
function look(chatId: string): number {
  const chat = db.chats.get(chatId)!;
  const { held } = chat;
  if (held?.owes_reply) {
    if (!held.tell_more_at) return 0;
    if (nowMs() < Date.parse(held.tell_more_at)) return Date.parse(held.tell_more_at);
    // A chat that came with the demo isn't the visitor's change, so this isn't saved.
    if (db.chats.isChanged(chatId)) tellMore(chat, held);
    else quietly(() => tellMore(chat, held));
    return Date.parse(db.chats.get(chatId)!.held!.tell_more_at ?? "") || 0;
  }
  const due = Date.parse(chat.last_at) + (held ? IDLE_WITH_A_PERSON_MS : IDLE_MS);
  if (nowMs() < due) return due;
  if (isBusy(chat)) return nowMs() + IDLE_MS;
  over(chat, "The customer didn't write back.");
  return 0;
}

/** Keeps an eye on a chat: it ends some time after the last message, unless someone is still waiting for a person. */
const watch = (chatId: string) => restart("idle", db.chats.get(chatId)!.run_id, { chat_id: chatId });
program("idle", function* (job) {
  while (true) {
    const until: number = yield* act(() => look(String(job.input.chat_id)));
    if (!until) return;
    yield { until };
  }
});

/** Someone cancelled it: nothing more is done or said, and a message still being answered is told so. */
export function closeChat(run: Run) {
  const chat = db.chats.all().find((c) => c.run_id === run.id);
  if (chat?.held) people.withdraw(chat.held.request_id, "The chat was cancelled.");
  stopJobs(run.id, "run cancelled");
  if (chat) {
    run.detail.blackboard = chat.blackboard;
    db.chats.put({ ...chat, held: null });
  }
  end(run, "cancelled", `Conversation cancelled after ${turns(chat?.turns)}. ${alreadyDone(run)}`.trim());
  for (const a of answers.values()) if (a.run_id === run.id) a.resolve({ text: CLOSED, status: "ended", approval_id: null });
}

export function send(channel: Channel, external: string, text: string, message_id: string, contact: Json, by: string | null): Promise<Reply> {
  const chat = db.chats.put({ ...open(channel, external, contact, by), last_at: now() });
  const reply = new Promise<Reply>((resolve) => answers.set(message_id, { run_id: chat.run_id, resolve })).finally(() => answers.delete(message_id));
  start("turn", chat.run_id, { chat_id: chat.id, text, message_id });
  watch(chat.id);
  return reply;
}

// ---- the four ways in ------------------------------------------------------------------------------------------

const said = (body: Json, key: string) => {
  const text = String(body[key] ?? "").trim();
  if (!text) throw new DemoError(422, "message text is empty");
  return text;
};
const saidInReply = (body: Json) => {
  const text = String(body.text ?? "").trim();
  if (!text || text.length > 4000) throw new DemoError(422, text ? "A reply can be at most 4,000 characters long." : "Write your reply first.");
  return text;
};

export const channelRoutes: Route[] = [
  ["POST", "/api/chat/:id/sessions", null, () => ({ session_id: uuid().replace(/-/g, "") })],
  ["POST", "/api/chat/:id/sessions/:part/messages", null, ({ part, body }) => send("chat", part, said(body, "text"), String(body.message_id || uuid()), {}, null)],
  [
    "GET",
    "/api/chat/:id/sessions/:part/messages",
    null,
    ({ part }): S["TranscriptItem"][] => {
      const chat = db.chats.all().find((c) => c.key === `chat:${part}`);
      return chat ? messagesOf(chat).map(({ direction, body, sent_at, person }) => ({ direction, body, sent_at, from_person: !!person })) : [];
    },
  ],
  ["GET", "/api/approvals/:id/conversation", null, ({ id, query }) => waitingChat(request(id), query.before ? String(query.before) : undefined, Number(query.limit ?? 50))],
  ["POST", "/api/approvals/:id/reply", "operator", ({ id, body }) => answer(request(id), saidInReply(body), String(body.message_id || uuid()))],
  // Twilio is answered with the words themselves; the real handlers wrap them in its XML.
  ["POST", "/api/webhooks/:id/twilio/sms", null, ({ body }: Req) => send("sms", String(body.From), said(body, "Body"), String(body.MessageSid || uuid()), { phone: body.From }, null)],
  [
    "POST",
    "/api/webhooks/:id/twilio/voice",
    null,
    ({ body }: Req) => (body.SpeechResult ? send("voice", String(body.CallSid), said(body, "SpeechResult"), uuid(), { phone: body.From }, null) : ({ text: GREETING, status: "ok", approval_id: null } satisfies Reply)),
  ],
  [
    "POST",
    "/api/webhooks/:id/email/inbound",
    "viewer",
    ({ body }: Req) => {
      const from = String(body.from ?? "").trim().toLowerCase();
      if (!from.includes("@")) throw new DemoError(422, "that isn't an email address");
      return send("email", from, [body.subject, said(body, "text")].filter(Boolean).join("\n\n"), String(body.message_id || uuid()), { email: from }, me().id);
    },
  ],
];
