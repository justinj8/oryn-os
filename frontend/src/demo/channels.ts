/**
 * Customers writing and calling in: the website chat, text messages, phone calls and email
 * (backend/oryn/orchestration/conversation_workflow.py). A conversation is one run that stays open between messages.
 * Each message is a turn; one that needs a person is answered at once with "I've asked", and again when they decide.
 */
import type { S } from "@/api/client";
import { POLICY, describe } from "./approvals";
import { act, end, openRun, program, setStatus, span, start, stopJobs, type Decision, type Program } from "./engine";
import { agentStep, alreadyDone, carryOut, outcome, settleCall, thread, type Ctx, type Pending } from "./flow";
import type { Req, Route } from "./router";
import { message } from "./tools";
import { DemoError, db, me, now, nowMs, uuid, type Chat, type Json, type Run } from "./world";

type Reply = S["AgentReply"];
type Channel = "chat" | "sms" | "voice" | "email";

const HOLD_ACTION = "Thanks — I've asked a manager to approve that, and I'll follow up here as soon as they do.";
const HOLD_QUESTION = "Good question — let me check that with the team. I'll follow up here as soon as I know.";
const HAND_OVER = "Let me connect you with someone from our team — they'll reply here shortly.";
const SORRY = "Sorry, something went wrong on our side. A team member will follow up.";
const CLOSED = "This conversation has been closed. Send another message if you still need help.";
const GREETING = "Hi, thanks for calling. How can I help you today?";
const TITLES: Record<Channel, string> = { chat: "Chat with", sms: "Texts with", voice: "Call from", email: "Email from" };
const IDLE_MS = 30 * 60_000;

/** Requests from the simulators that are waiting for this tab's answer, by message id. */
const answers = new Map<string, { run_id: string; resolve: (r: Reply) => void }>();

// ---- one conversation -------------------------------------------------------------------------------------

/** Who answers first, and what they know: nothing yet. A chat that has ended starts over like this. */
const fresh = (channel: string) => ({ role: channel === "voice" ? "scheduler" : "support", blackboard: {}, turns: 0, escalated: null, resolved_at: null });

function open(channel: Channel, external: string, contact: Json, by: string | null): Chat {
  const key = `${channel}:${external}`;
  const known = db.chats.all().find((c) => c.key === key);
  if (known) return known;
  const address = channel === "chat" ? null : String(contact.email ?? contact.phone ?? "");
  const run = openRun({ title: `${TITLES[channel]} ${address ?? "a website visitor"}`, kind: "conversation" }, { started_by: by });
  return db.chats.put({ id: uuid(), key, run_id: run.id, channel, address, contact, threads: {}, last_at: now(), ...fresh(channel) });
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
  const c: Ctx = { runId: run.id, trigger: { ...chat.contact, channel: chat.channel }, policy: POLICY, practice: false, overrides: {}, blackboard: chat.blackboard, threads: chat.threads, done: {}, conversation: chat.id };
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

function log(chatId: string, direction: "in" | "out", body: string, sent = false) {
  const { address, channel, id, contact } = db.chats.get(chatId)!;
  const mine = direction === "out" ? { to_addr: address } : { from_addr: address, to_addr: null };
  message({ channel, direction, body, conversation_id: id, ...mine, ...(sent && contact.email ? { subject: "Following up" } : {}) });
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

/** Makes it visible that a chat needs a person: its run says so until it ends. */
function handOver(c: Ctx, reason: string) {
  const chat = db.chats.get(c.conversation)!;
  const { detail } = db.runs.get(c.runId)!;
  detail.outcomes = detail.outcomes.filter((o) => o.type !== "ticket_resolved" || o.occurred_at !== chat.resolved_at);
  detail.outcome_summary = reason;
  db.chats.put({ ...chat, escalated: reason, resolved_at: null });
  setStatus(c.runId, "escalated");
  span(c.runId, { kind: "decision", name: `conversation needs a person: ${reason}`.slice(0, 200), status: "error", input: { reason }, output: { reason } });
}

// ---- a turn ---------------------------------------------------------------------------------------------------

type Said = { reply: Reply; role: string; key: string; pending?: Pending };

function* speak(c: Ctx, role: string, text: string | null): Program<Said> {
  const goal = `Help the customer over ${c.trigger.channel}. Keep replies short.`;
  for (let depth = 0; ; depth++) {
    const key = `conv-${role}`;
    const t = thread(c, key);
    if (text !== null) {
      t.texts.push(text);
      Object.assign(t, { turn: t.calls.length, tokens: 0, cost: 0 });
    }
    const out = yield* agentStep(c, key, role, goal, { inbound: text, resume: text === null });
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
    if (out.status === "pending") return { reply: { text: out.pending.kind === "question" ? HOLD_QUESTION : HOLD_ACTION, status: "pending_approval", approval_id: null }, role, key, pending: out.pending };
    yield* act(() => handOver(c, out.summary));
    return { reply: { text: out.status === "failed" ? SORRY : HAND_OVER, status: "escalated", approval_id: null }, role, key };
  }
}

program("turn", function* (job) {
  const { chat_id, text, message_id } = job.input as { chat_id: string; text: string; message_id: string };
  const { c, role } = yield* act(() => begin(chat_id));
  let said = yield* speak(c, role, text);
  yield* act(() => {
    keep(chat_id, c, said.role);
    db.chats.get(chat_id)!.turns++;
    log(chat_id, "in", text);
    log(chat_id, "out", said.reply.text, true);
    // Answered a moment later, once the request it speaks of exists.
    const reply = said.reply;
    queueMicrotask(() => answers.get(message_id)?.resolve({ ...reply, approval_id: db.jobs.get(job.id)?.approval_id ?? null }));
  });
  while (said.pending) {
    const { pending: p, key, role: asker } = said;
    const t = thread(c, key);
    const calls = t.calls.length;
    const description = p.kind === "question" ? String(p.args.question) : describe(p.tool, p.args);
    const d = (yield { ask: { step_id: key, kind: p.kind, action_tool: p.tool, action_args: p.args, options: p.options, description, risk_reasons: p.need.reasons, min_role: p.need.min_role } }) as Decision;
    if (p.kind === "action" && d.approved) {
      const { done, applied } = yield* carryOut(c, p, d, key);
      settleCall(t, d, p, done, applied);
    } else settleCall(t, d, p, null, p.args);
    said = yield* speak(c, asker, null); // whoever asked hears the answer
    yield* act(() => {
      // An agent that isn't talking to the customer any more can't change who is.
      keep(chat_id, c, db.chats.get(chat_id)!.role === asker ? said.role : null, { key, calls });
      log(chat_id, "out", said.reply.text, true);
    });
  }
});

const turns = (n = 0) => (n === 1 ? "1 turn" : `${n} turns`);

/** Closes a conversation half an hour after the last message, unless someone still has to decide something in it. */
program("idle", function* (job) {
  const chatId = String(job.input.chat_id);
  while (true) {
    const until: number = yield* act(() => {
      const [chat, run] = [db.chats.get(chatId)!, db.runs.get(job.run_id)!];
      const due = Date.parse(chat.last_at) + IDLE_MS;
      if (nowMs() < due) return due;
      if (db.jobs.all().some((j) => j.program === "turn" && j.run_id === run.id)) return nowMs() + IDLE_MS;
      run.detail.blackboard = chat.blackboard;
      if (chat.escalated) end(run, "escalated", chat.escalated);
      else end(run, "completed", `Conversation ended after ${turns(chat.turns)}.`);
      return 0;
    });
    if (!until) return;
    yield { until };
  }
});

/** Someone cancelled it: nothing more is done or said, and a message still being answered is told so. */
export function closeChat(run: Run) {
  const chat = db.chats.all().find((c) => c.run_id === run.id);
  stopJobs(run.id, "run cancelled");
  if (chat) run.detail.blackboard = chat.blackboard;
  end(run, "cancelled", `Conversation cancelled after ${turns(chat?.turns)}. ${alreadyDone(run)}`.trim());
  for (const a of answers.values()) if (a.run_id === run.id) a.resolve({ text: CLOSED, status: "ended", approval_id: null });
}

function send(channel: Channel, external: string, text: string, message_id: string, contact: Json, by: string | null): Promise<Reply> {
  const chat = db.chats.put({ ...open(channel, external, contact, by), last_at: now() });
  const reply = new Promise<Reply>((resolve) => answers.set(message_id, { run_id: chat.run_id, resolve })).finally(() => answers.delete(message_id));
  start("turn", chat.run_id, { chat_id: chat.id, text, message_id });
  if (!db.jobs.all().some((j) => j.program === "idle" && j.run_id === chat.run_id)) start("idle", chat.run_id, { chat_id: chat.id });
  return reply;
}

// ---- the four ways in ------------------------------------------------------------------------------------------

const said = (body: Json, key: string) => {
  const text = String(body[key] ?? "").trim();
  if (!text) throw new DemoError(422, "message text is empty");
  return text;
};
const chatOf = (id: string) => db.chats.all().find((c) => c.key === `chat:${id}`);

export const channelRoutes: Route[] = [
  ["POST", "/api/chat/:id/sessions", null, () => ({ session_id: uuid().replace(/-/g, "") })],
  ["POST", "/api/chat/:id/sessions/:part/messages", null, ({ part, body }) => send("chat", part, said(body, "text"), String(body.message_id || uuid()), {}, null)],
  [
    "GET",
    "/api/chat/:id/sessions/:part/messages",
    null,
    ({ part }): S["TranscriptItem"][] =>
      db.messages
        .all()
        .filter((m) => m.conversation_id === (chatOf(part)?.id ?? ""))
        .sort((a, b) => a.sent_at.localeCompare(b.sent_at))
        .map(({ direction, body, sent_at }) => ({ direction, body, sent_at, from_person: false })),
  ],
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
