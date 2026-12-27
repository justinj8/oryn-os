/**
 * Plays any workflow definition step by step, the way the real run does (backend/oryn/orchestration/run_workflow.py):
 * agents and their handoffs, conditions, approvals, waits, messages, and what happens when a step fails or a limit is hit.
 */
import type { S } from "@/api/client";
import { POLICY, describe, money, needsApproval, type Need, type Policy } from "./approvals";
import type { Cadence } from "./cadence";
import { evaluate, parse, valueAt } from "./conditions";
import { act, closeSpan, end, interrupt, openRun, program, span, start, type Ask, type Decision, type Program } from "./engine";
import { ROLE_WORDS, duration } from "./explain";
import { lessonsOf } from "./lessons";
import { DEMO_MODELS } from "./models";
import { CUSTOMER, OWN_WORDS, TEAM, isKnown, recipientRole, render, scopeOf, teamUpdate } from "./messages";
import { paused, untilResumed } from "./pausing";
import { nextMove, type Move, type State } from "./scripts";
import { localDate } from "./times";
import { TOOL, findContact, latency, message, outage, pretendTool } from "./tools";
import { TOOLS, db, emit, newestFirst, now, nowMs, uuid, type Agent, type Json, type Run, type Thread } from "./world";

export type FailurePolicy = { then: "stop" | "skip" | "goto" | "ask"; retries: number; goto?: string | null; ask_role?: S["Role"] };
export type FlowStep = {
  id: string;
  type: "agent" | "condition" | "approval" | "wait" | "notify" | "parallel";
  next?: string | null;
  role?: string;
  goal?: string;
  model?: string | null;
  on_failure?: FailurePolicy | null;
  if?: string;
  then?: string;
  else?: string;
  description?: string;
  min_role?: S["Role"];
  seconds?: number;
  channel?: "email" | "sms";
  template?: string;
  /** The person's own words, instead of a ready-made message. */
  message?: string;
  to?: string | null;
  branches?: FlowStep[];
};
export type Definition = {
  name: string;
  trigger: { event: string; filter?: Json; cadence?: Cadence };
  steps: FlowStep[];
  policies?: { approval?: Partial<Policy>; escalation?: { timeout_seconds?: number }; on_failure?: FailurePolicy | null; limits?: { max_cost_usd?: number | null; max_agent_steps?: number } };
};
export type Answer = "approve" | "decline";
export type FlowInput = {
  definition: Definition;
  practice?: boolean;
  /** What people say, in practice, to everything they'd have been asked. */
  if_asked?: Answer;
  /** Unsaved agent settings to try, by agent key (agent tests). */
  overrides?: Record<string, Partial<Agent>>;
  /** A tool that is down on the first attempt at a step, for a run that needs a person's help. */
  down?: string;
};

// ---- one agent working ------------------------------------------------------------------------------

export type Ctx = { runId: string; trigger: Json; policy: Policy; practice: boolean; if_asked?: Answer; overrides: Record<string, Partial<Agent>>; down?: string; blackboard: Json; threads: Record<string, Thread>; done: Record<string, Json>; conversation?: string; helped?: number };
export type Pending = { kind: "action" | "question"; tool: string; args: Json; need: Need; options: string[] };
export type Result =
  | { status: "finished"; summary: string; reply: string | null; outcome: string | null; value: number; cost: number }
  | { status: "handoff"; summary: string; role: string; goal: string; context: Json; cost: number }
  | { status: "pending"; summary: string; pending: Pending; cost: number }
  | { status: "escalated" | "failed"; summary: string; cost: number }
  | { status: "paused"; summary: string; agent_id: string; cost: number }
  | { status: "over_budget"; summary: string; detail: string; usage: Json; cost: number };

const ATTEMPTS = 4;
const THINK_MS = 380;
const TOOL_MS = 160;
const permitted = (a: Agent) => TOOLS.filter((t) => a.allowed_tools.some((p) => p === t.name || (p.endsWith(".*") && t.name.startsWith(p.slice(0, -1))))).map((t) => t.name);

const newThread = (): Thread => ({ calls: [], texts: [], turn: 0, tokens: 0, cost: 0, extensions: 0 });
export const thread = (c: Ctx, key: string) => (c.threads[key] ??= newThread());

/** Works on one step until the agent finishes, hands over, needs a person or can't go on. */
export function* agentStep(c: Ctx, key: string, role: string, goal: string, opts: { model?: string | null; inbound?: string | null; resume?: boolean } = {}): Program<Result> {
  const agent = yield* act(() => {
    const a = db.agents.all().find((x) => x.key === role && x.enabled);
    return a ? { ...a, ...c.overrides[role] } : null;
  }, 60);
  if (!agent) return { status: "failed", summary: `no enabled ${role} agent is configured`, cost: 0 };
  const t = thread(c, key);
  const why = yield* act(() => (c.practice ? null : paused(agent.id)));
  if (why && !t.calls.length && t.texts.length < 2) return { status: "paused", summary: why, agent_id: agent.id, cost: 0 }; // it starts when it's back
  for (let attempt = 1; ; attempt++) {
    const before = structuredClone(t);
    const out = yield* attemptStep(c, t, agent, key, goal, opts, attempt);
    if (!("transient" in out)) return out;
    if (attempt === ATTEMPTS) return { status: "failed", summary: out.transient, cost: 0 };
    Object.assign(t, before);
    yield* act(() => span(c.runId, { kind: "retry", name: `retry ${key} (attempt ${attempt + 1})`, status: "error", input: { attempt: attempt + 1 }, output: { attempt: attempt + 1 }, attempt: attempt + 1 }), 400 * 2 ** attempt);
  }
}

function* attemptStep(c: Ctx, t: Thread, agent: Agent, key: string, goal: string, opts: { model?: string | null; inbound?: string | null; resume?: boolean }, attempt: number): Program<Result | { transient: string }> {
  const model = opts.model || agent.model;
  const tools = permitted(agent);
  const first = !t.calls.length && t.texts.length < 2; // it recalls once; from then on that's in the conversation
  const inside = yield* act(() => span(c.runId, { kind: "agent", name: `${agent.name} · ${key}`, agent_id: agent.id, status: "running", input: { goal, resume: !!opts.resume, inbound: opts.inbound ?? null, knew: knew(agent, model, first ? c : null, !!c.overrides[agent.key]) }, ended_at: null, attempt }));
  const note = (kind: string, name: string, input: Json | null, output: Json | null) => act(() => span(c.runId, { kind, name: name.slice(0, 200), parent_span_id: inside, agent_id: agent.id, input, output }));
  const spent = { tokens: 0, cost: 0 };
  const close = function* <R extends Result>(out: R): Program<R> {
    const bad = out.status === "escalated" || out.status === "failed";
    yield* act(() => closeSpan(c.runId, inside, { status: out.status === "pending" ? "pending_action" : out.status, summary: out.summary }, bad ? "error" : "ok"));
    return { ...out, cost: spent.cost };
  };

  /** Someone paused this agent: nothing more is asked of it, and nothing more is done. */
  const stopped = () => act(() => (c.practice ? null : paused(agent.id)));
  const isPaused = (summary: string) => close({ status: "paused", summary, agent_id: agent.id, cost: 0 });

  while (true) {
    const before = yield* stopped();
    if (before) return yield* isPaused(before);
    const times = 1 + t.extensions;
    const [maxTokens, maxCost] = [agent.max_tokens_per_run * times, Number(agent.max_cost_usd_per_run) * times];
    if (t.tokens > maxTokens || t.cost > maxCost) {
      const reason = t.tokens > maxTokens ? "tokens" : "cost";
      const detail = reason === "tokens" ? `${t.tokens.toLocaleString("en-US")} of ${maxTokens.toLocaleString("en-US")} tokens` : `$${t.cost.toFixed(4)} of $${maxCost.toFixed(2)}`;
      const usage = { reason, tokens: t.tokens, cost_usd: t.cost.toFixed(6), max_tokens: maxTokens, max_cost_usd: maxCost.toFixed(2) };
      return yield* close({ status: "over_budget", summary: `Paused: per-step budget reached (${detail}).`, detail, usage, cost: 0 });
    }

    const next = nextMove(agent.role, { stepKey: key, goal, trigger: c.trigger, blackboard: c.blackboard, thread: t, tools, today: localDate(nowMs()) } satisfies State);
    const id = `replay_${t.calls.length * 2 + 1}`;
    const llm = think(model, t, goal, c, next, id);
    yield* act(() => span(c.runId, { ...llm, parent_span_id: inside, agent_id: agent.id, started_at: new Date(nowMs() - THINK_MS * 0.9).toISOString() }), THINK_MS);
    for (const s of [t, spent]) {
      s.tokens += llm.input_tokens + llm.output_tokens;
      s.cost += Number(llm.cost_usd);
    }
    const meanwhile = yield* stopped(); // paused while it was thinking: it decides afresh once it's back
    if (meanwhile) return yield* isPaused(meanwhile);
    const { name, args } = next;
    const call = { id, name, args, result: null as Json | null };
    t.calls.push(call);

    if (name === "control.finish")
      return yield* close({ status: "finished", summary: String(args.summary), reply: (args.reply as string) ?? null, outcome: (args.outcome as string) ?? null, value: Number(args.outcome_value_usd ?? 0), cost: 0 });
    if (name === "control.escalate_to_human") return yield* close({ status: "escalated", summary: `Escalated: ${args.reason}`, cost: 0 });
    if (name === "control.handoff") {
      call.result = { ok: true };
      return yield* close({ status: "handoff", summary: `Handed off to ${args.role}: ${args.goal}`, role: String(args.role), goal: String(args.goal), context: (args.context as Json) ?? {}, cost: 0 });
    }
    if (name === "control.update_blackboard") {
      Object.assign(c.blackboard, args.facts);
      call.result = { ok: true };
      continue;
    }
    if (name === "control.remember") {
      call.result = yield* act(() => remember(c, String(args.fact)));
      if (c.practice && call.result?.ok) yield* note("decision", "practice: would remember", args, { performed: false });
      continue;
    }
    if (name === "control.ask_human") {
      if (c.practice) {
        yield* note("decision", `practice: would ask a person: ${args.question}`, args, { options: [] });
        call.result = { answered: false, practice: true, note: "Practice run: no one answers questions here. Continue with your best judgment." };
        continue;
      }
      yield* note("decision", `asks a person: ${args.question}`, args, { options: [] });
      const need: Need = { min_role: "operator", reasons: ["the agent needs information only a person has"] };
      return yield* close({ status: "pending", summary: "Waiting for an answer", pending: { kind: "question", tool: name, args, need, options: [] }, cost: 0 });
    }
    if (!tools.includes(name)) return yield* close({ status: "escalated", summary: `Escalated: tool '${name}' is not available to this agent`, cost: 0 });

    const need = needsApproval(name, args, agent.autonomy, c.policy);
    const spec = TOOLS.find((x) => x.name === name)!;
    if (need && c.practice) {
      const who = { operator: "an operator", admin: "an admin", owner: "the owner" }[need.min_role as string] ?? need.min_role;
      const no = c.if_asked === "decline";
      yield* note("decision", `practice: would ask ${who} to approve ${name} (${need.reasons.join("; ")})`, args, { ...need, tool: name, decision: no ? "declined" : "approved" });
      if (no) {
        call.result = { practice: true, performed: false, approved: false, declined: true, comment: "declined (practice)" };
        continue;
      }
    } else if (need) {
      yield* note("decision", `approval required: ${name}`, { args }, need);
      return yield* close({ status: "pending", summary: `Waiting for approval: ${name}`, pending: { kind: "action", tool: name, args, need, options: [] }, cost: 0 });
    }
    if (c.practice && spec.side_effect) {
      call.result = yield* act(() => {
        const output = pretendTool(name, args);
        span(c.runId, { kind: "tool_call", name, parent_span_id: inside, agent_id: agent.id, input: args, output });
        return output;
      }, TOOL_MS);
      continue;
    }
    const [res, slow] = yield* callTool(c, name, args, key, attempt, { parent_span_id: inside, agent_id: agent.id });
    if (slow) {
      yield* act(() => closeSpan(c.runId, inside, { error: slow }, "error"));
      return { transient: slow };
    }
    call.result = res;
  }
}

/** Calls a tool once, however often the step is tried again. Returns its result, or the outage that stopped it. */
function* callTool(c: Ctx, name: string, args: Json, key: string, attempt: number, on: { parent_span_id: string | null; agent_id: string | null; label?: string }): Program<[Json, string | null]> {
  const kind = TOOLS.find((t) => t.name === name)?.connector ?? "";
  const { label = name, ...place } = on;
  const once = `${key} ${name} ${JSON.stringify(args)}`;
  const wait = yield* act(() => TOOL_MS + latency(kind));
  const got = yield* act((): Json => {
    const down = c.down === name && !key.includes("#") ? `sandbox: simulated outage in ${name} (attempt ${attempt})` : outage(kind, name, attempt);
    const output = down ? { error: down, class: "retryable" } : (c.done[once] ?? TOOL[name]?.(args) ?? { ok: true });
    span(c.runId, { kind: "tool_call", name: label, ...place, input: args, output, status: output.error ? "error" : "ok", started_at: new Date(nowMs() - TOOL_MS * 0.8).toISOString(), attempt });
    return output;
  }, wait);
  if (got.class === "retryable") return [got, String(got.error)];
  if (!got.error && TOOLS.find((t) => t.name === name)?.side_effect) c.done[once] = got;
  return [got, null];
}

/** The model call that chose this move: what it read, what it said, and roughly what it cost. */
function think(model: string, t: Thread, goal: string, c: Ctx, m: Move, id: string) {
  const size = (v: unknown) => JSON.stringify(v ?? "").length / 4;
  const input_tokens = Math.round(600 + size(goal) + size(c.trigger) + t.calls.reduce((n, x) => n + 22 + size(x.args) + Math.min(400, size(x.result)), 0));
  const output_tokens = Math.round(20 + size(m.args));
  const price = DEMO_MODELS.find((x) => x.id === model);
  const cost = (input_tokens * Number(price?.input_usd_per_mtok ?? 4) + output_tokens * Number(price?.output_usd_per_mtok ?? 20)) / 1e6;
  return {
    kind: "llm_call",
    name: model,
    input: { messages: 1 + t.texts.length + 2 * t.calls.length },
    output: { text: "", tool_calls: [{ id, name: m.name, arguments: m.args }], stop_reason: "tool_use" },
    input_tokens,
    output_tokens,
    cost_usd: cost.toFixed(6),
    simulated: true,
  };
}

/** Whose record this run's facts go on: the customer the event names. An agent's own notes can't point at someone else. */
const customer = ({ trigger: t }: Pick<Ctx, "trigger">) => [t.email, t.phone].filter(Boolean).map((x) => `contact:${String(x).toLowerCase()}`);
function remember(c: Ctx, content: string): Json {
  const [subject_key] = customer(c);
  if (!subject_key) return { error: "Not saved: there's no customer on this run to remember it about.", class: "non_retryable" };
  if (!c.practice && !db.memories.all().some((m) => m.subject_key === subject_key && m.content === content))
    db.memories.put({ id: uuid(), scope: "contact", subject_key, content, source_run_id: c.runId, created_at: now() });
  return { ok: true };
}

/** What an agent had to go on when it started a turn, for the trace. */
export function knew(agent: Agent, model: string, about: Pick<Ctx, "trigger"> | null, unsaved = false, at = now()) {
  const before = <T extends { created_at: string }>(rows: T[]) => rows.filter((r) => r.created_at <= at);
  const keys = about && [...customer(about), `agent:${agent.key}`];
  return {
    instructions: agent.system_prompt,
    lessons: before(lessonsOf(agent.key)).map((l) => l.content),
    memories: keys && before(newestFirst(db.memories.all())).filter((m) => keys.includes(m.subject_key)).slice(0, 5).map((m) => m.content),
    agent_version: before(db.agentVersions.get(agent.id)?.list ?? [])[0]?.version ?? null,
    unsaved_changes: unsaved,
    model,
  };
}

/** What the agent is told once a person has decided. */
export function settleCall(t: Thread, d: Decision, p: Pending, done: Json | null, applied: Json) {
  const call = t.calls[t.calls.length - 1];
  if (p.kind === "question") call.result = d.approved && d.response?.answer ? { answered: true, answer: d.response.answer } : { answered: false, note: `No one answered${d.comment ? ` (${d.comment})` : ""}. Continue with your best judgment.` };
  else if (!d.approved) call.result = { approved: false, declined: true, ...(d.comment && { comment: d.comment }) };
  else call.result = { approved: true, ...done, ...(applied !== p.args && { edited_by_human: true, requested_args: p.args, applied_args: applied }), ...(d.comment && { comment: d.comment }) };
}

/** Carries out an approved action, as edited. If it can't be done, the result says why and the agent deals with it. */
export function* carryOut(c: Ctx, p: Pending, d: Decision, key: string): Program<{ done: Json; applied: Json }> {
  const applied = (d.response?.edited_args as Json | undefined) ?? p.args;
  if (applied !== p.args) yield* act(() => span(c.runId, { kind: "decision", name: `approved with edits: ${describe(p.tool, applied)}`, input: { requested: p.args, applied }, output: { requested: p.args, applied } }));
  for (let attempt = 1; ; attempt++) {
    const [done, down] = yield* callTool(c, p.tool, applied, key, attempt, { parent_span_id: null, agent_id: null, label: `${p.tool} (approved)` });
    if (!down || attempt === ATTEMPTS + 2) return { done: done.error ? { error: done.error } : done, applied };
    yield* act(() => null, 400 * 2 ** attempt);
  }
}

const MINUTES: Record<string, number> = { meeting_booked: 20, deal_created: 15, ticket_resolved: 12, lead_nurtured: 8, report_delivered: 45, invoice_collected: 10 };
export function outcome(runId: string, type: string, value: number) {
  const run = db.runs.get(runId)!;
  run.detail.outcomes.push({ type, value_usd: value.toFixed(2), minutes_saved: MINUTES[type] ?? 0, occurred_at: now() });
  db.runs.put(run);
}

// ---- the whole workflow -----------------------------------------------------------------------------

type Ending = { status: S["RunStatus"]; summary: string; error: string | null };
/** Ends the run early, or fails a step (which its failure policy may still rescue). */
class Stop extends Error {
  constructor(
    public ending: Ending,
    public step = false,
  ) {
    super(ending.summary);
  }
}
const stop = (status: S["RunStatus"], summary: string, error: string | null = null) => new Stop({ status, summary, error });
const failed = (status: S["RunStatus"], summary: string, error: string | null = null) => new Stop({ status, summary, error }, true);

class Flow {
  summaries: string[] = [];
  handled = new Set<string>();
  steps = 0;
  cost = 0;
  allowed: number | null;
  c: Ctx;
  d: Definition;

  constructor(
    public runId: string,
    public input: FlowInput,
    trigger: Json,
  ) {
    this.d = input.definition;
    this.allowed = this.d.policies?.limits?.max_cost_usd ?? null;
    this.c = { runId, trigger, policy: { ...POLICY, ...this.d.policies?.approval }, practice: !!input.practice, if_asked: input.if_asked, overrides: input.overrides ?? {}, down: input.down, blackboard: {}, threads: {}, done: {} };
  }

  note = (kind: string, name: string, data: Json, status = "ok") => act(() => span(this.runId, { kind, name, input: data, output: data, status }), 80);
  /** The only way a workflow asks a person. In practice nobody is asked: the trace says who would have been, and the
   * answer is the one chosen before it started. Yes to a failed step means going on without it; yes never raises a limit. */
  *ask(a: Partial<Ask> & Pick<Ask, "step_id" | "kind" | "description" | "risk_reasons">): Program<Decision> {
    const ask: Ask = { action_tool: null, action_args: {}, options: [], min_role: "operator", ...a };
    if (!this.c.practice) return (yield { ask }) as Decision;
    const { step_id: step, kind, min_role, description, risk_reasons: reasons, options } = ask;
    const yes = this.c.if_asked !== "decline";
    const choice = yes ? "skip" : "stop";
    const decision = kind === "failure" ? choice : kind === "budget" ? "stop" : yes ? "approved" : "declined";
    yield* this.note("decision", `practice: would ask ${ROLE_WORDS[min_role]}: ${description}`.slice(0, 200), { practice: true, step, kind, min_role, description, reasons, options, decision });
    return { approved: yes && kind !== "budget", comment: null, response: { choice } };
  }

  /** Before each agent works: past the run's spending limit, a person must allow more. */
  *budget(key: string): Program {
    const step = this.d.policies?.limits?.max_cost_usd;
    while (step && this.allowed !== null && this.cost >= this.allowed) {
      const [spent, limit, raised] = [this.cost, this.allowed, this.cost + step];
      const r = yield* this.ask({
        step_id: key,
        kind: "budget",
        action_args: { spent_usd: Number(spent.toFixed(6)), limit_usd: Number(limit.toFixed(6)) },
        description: `This run has spent $${spent.toFixed(4)}, past its $${limit.toFixed(2)} limit. Let it spend $${step.toFixed(2)} more (up to $${raised.toFixed(2)})?`,
        risk_reasons: [`run-wide cost limit of $${limit.toFixed(2)} reached`],
      });
      if (!r.approved) throw stop("escalated", `Stopped: the run reached its $${limit.toFixed(2)} cost limit.`);
      this.allowed = raised;
    }
  }

  *agent(role: string, goal: string, key: string, model?: string | null, depth = 0): Program {
    const most = this.d.policies?.limits?.max_agent_steps ?? 25;
    if (++this.steps > most) throw stop("escalated", `Stopped: more than ${most} agent steps in one run (handoffs and retries count).`);
    let resume = false;
    while (true) {
      yield* this.budget(key);
      const out: Result = yield* agentStep(this.c, key, role, goal, { model, resume });
      this.cost += out.cost;
      const t = thread(this.c, key);
      if (out.status === "pending") {
        const p = out.pending;
        const d = yield* this.ask({
          step_id: key,
          kind: p.kind,
          action_tool: p.tool,
          action_args: p.args,
          options: p.options,
          description: p.kind === "question" ? String(p.args.question) : describe(p.tool, p.args),
          risk_reasons: p.need.reasons,
          min_role: p.need.min_role,
        });
        if (p.kind === "action" && d.approved) {
          const { done, applied } = yield* carryOut(this.c, p, d, key);
          settleCall(t, d, p, done, applied);
        } else settleCall(t, d, p, null, p.args);
        resume = true;
        continue;
      }
      if (out.status === "paused") {
        yield* untilResumed(this.runId, key, out.agent_id);
        resume = false; // the agent already has it
        continue;
      }
      if (out.status === "over_budget") {
        if (this.c.practice) throw stop("escalated", `Practice ended: the ${role} agent reached its limit (${out.detail}).`);
        const d = yield* this.ask({ step_id: key, kind: "budget", action_args: out.usage, description: `The ${role} agent reached its limit on '${key}' (${out.detail}). Let it keep going?`, risk_reasons: [out.summary] });
        if (!d.approved) throw stop("escalated", `Stopped: the ${role} agent reached its limit on '${key}'.`);
        t.extensions++;
        resume = false;
        continue;
      }
      if (out.status === "finished") {
        if (depth) this.handled.add(role);
        this.summaries.push(out.summary);
        const { outcome: type, value } = out;
        if (type && !this.c.practice) yield* act(() => outcome(this.runId, type, value));
        return;
      }
      if (out.status === "handoff") {
        this.summaries.push(out.summary);
        if (depth === 3) throw failed("escalated", `Escalated: handoff depth exceeded 3 (${role} → ${out.role})`);
        yield* this.note("handoff", `${role} → ${out.role}`, { goal: out.goal, context: out.context });
        Object.assign(this.c.blackboard, out.context);
        return yield* this.agent(out.role, out.goal, `${key}.h${depth + 1}`, null, depth + 1);
      }
      if (out.status === "failed") throw failed("failed", `Failed at step '${key.split(/[.#]/)[0]}': ${out.summary}`, out.summary);
      throw failed(out.status, out.summary);
    }
  }

  /** Tries a step under its failure policy. Returns the step to jump to, if the policy says so. */
  *guarded(id: string, label: string, policy: FailurePolicy, attempt: (key: string) => Program): Program<string | null> {
    for (let n = 1; ; n++) {
      let failure: Ending;
      try {
        yield* attempt(n === 1 ? id : `${id}#${n}`);
        return null;
      } catch (e) {
        if (!(e instanceof Stop) || !e.step) throw e;
        failure = e.ending;
      }
      const f = failure.summary;
      yield* this.note("decision", `${id} failed (attempt ${n}): ${f}`, { step: id, summary: f, policy: { ...policy }, attempt: n }, "error");
      if (n <= policy.retries) continue;
      if (policy.then === "stop") throw new Stop(failure);
      if (policy.then === "skip") {
        this.summaries.push(`Skipped '${id}' after it failed: ${f}`);
        return null;
      }
      if (policy.then === "goto") {
        this.summaries.push(`'${id}' failed (${f}); continued at '${policy.goto}'.`);
        return policy.goto ?? null;
      }
      const why = f.replace(/^Escalated: /, "");
      const d = yield* this.ask({
        step_id: id,
        kind: "failure",
        action_args: { attempt: n, summary: f },
        options: ["retry", "skip", "stop"],
        description: label,
        risk_reasons: [why.charAt(0).toUpperCase() + why.slice(1), ...(n > 1 ? [`This was attempt ${n}.`] : [])],
        min_role: policy.ask_role ?? "operator",
      });
      const choice = d.approved ? d.response?.choice : "stop";
      if (choice === "retry") continue;
      if (choice === "skip") {
        this.summaries.push(`Skipped '${id}' after it failed (${this.c.practice ? "as chosen for this rehearsal" : "decided by a person"}): ${f}`);
        return null;
      }
      const why_it_ended = this.c.practice ? " It stopped there, as chosen for this rehearsal." : d.timed_out ? " No one decided in time, so the run stopped." : " A person chose to stop.";
      throw new Stop({ ...failure, summary: f + why_it_ended });
    }
  }

  policy = (s: FlowStep, group?: FlowStep): FailurePolicy => s.on_failure ?? group?.on_failure ?? this.d.policies?.on_failure ?? { then: "stop", retries: 0 };
  work = (s: FlowStep, id = s.id, group?: FlowStep) => {
    const goal = (s.goal ?? "").trim().replace(/\.$/, "");
    const label = goal ? `The ${s.role} agent couldn't ${goal[0].toLowerCase()}${goal.slice(1)}` : `The ${s.role} agent couldn't finish '${s.id}'`;
    return this.guarded(id, label, this.policy(s, group), (key) => this.agent(s.role!, s.goal ?? "", key, s.model));
  };

  /** Who a message goes to, or why it can't be sent. */
  private recipients(s: FlowStep): { to: string[]; not?: string } {
    const [t, sms, role] = [this.c.trigger, s.channel === "sms", recipientRole(s.to)];
    const none = (why: string) => ({ to: [], not: `${sms ? "text" : "email"} not sent: ${why}` });
    if (!s.message && !isKnown(s.template ?? "")) return none(`'${s.template}' isn't a ready-made message`);
    if (role) {
      if (sms) return none("people in the workspace have no phone number on file");
      const people = db.members.all().filter((m) => !m.left && m.role === role).map((m) => m.email).sort();
      return people.length ? { to: people } : none(`no one in the workspace is ${{ viewer: "a viewer", operator: "a manager", admin: "an admin", owner: "an owner" }[role]}`);
    }
    if (s.to && s.to !== CUSTOMER) return { to: [render(s.to, scopeOf(t, this.c.blackboard)).body].filter(Boolean) };
    // An address an agent looked up only counts when it belongs to a contact the business already has.
    const noted = this.c.blackboard[sms ? "contact_phone" : "contact_email"];
    const field = sms ? "phone" : "email";
    // In practice the contact an agent would have added by now isn't there, but the message would have found it.
    const added = () => this.c.practice && db.runs.get(this.runId)!.spans.some((x) => x.name === "crm.upsert_contact" && x.input?.[field] === noted);
    const known = typeof noted === "string" && noted && (findContact(sms ? null : noted, sms ? noted : null) || added()) ? noted : null;
    return { to: [(sms ? t.phone : t.email) ?? known].filter(Boolean).map(String) };
  }

  *notify(s: FlowStep): Program {
    const channel = s.channel ?? "email";
    for (let attempt = 1; ; attempt++) {
      const down = yield* act((): string | null => {
        const { to, not } = this.recipients(s);
        if (!to.length) {
          span(this.runId, { kind: "notify", name: not ?? `notify skipped: no ${channel} address`, status: "error", input: { to: s.to ?? null, step: s.id }, output: { to: s.to ?? null, step: s.id } });
          return null;
        }
        const problem = this.c.practice ? null : outage(channel, `messaging.send_${channel}`, attempt);
        if (problem) return problem;
        const run = db.runs.get(this.runId)!;
        const scope = scopeOf(this.c.trigger, this.c.blackboard);
        if (s.template === TEAM) {
          const latest = new Map(run.spans.filter((x) => x.kind === "agent" && x.output?.summary).map((x) => [x.name, String(x.output!.summary)]));
          Object.assign(scope, { run_title: run.detail.title, update: teamUpdate(this.c.trigger, [...latest].map(([name, summary]) => [name.split(" · ")[0], summary])) });
        }
        const { subject, body } = render(s.template ?? OWN_WORDS, scope, s.message);
        if (this.c.practice) {
          const would = { practice: true, performed: false, step: s.id, channel, to, subject, body };
          span(this.runId, { kind: "notify", name: `practice: would ${channel === "sms" ? "text" : "email"} ${to.join(", ")}`.slice(0, 200), input: would, output: would });
          return null;
        }
        for (const to_addr of to) message({ channel, to_addr, subject: channel === "email" ? subject : null, body });
        const said = { subject, template: s.message ? null : s.template, body };
        span(this.runId, { kind: "notify", name: `${channel} → ${to.join(", ")}`.slice(0, 200), input: said, output: said });
        return null;
      }, 300);
      if (!down) return;
      if (attempt === 10) throw failed("failed", `Failed at step '${s.id}': ${down}`, down);
      yield* act(() => null, Math.min(50_000, 250 * 2 ** attempt));
    }
  }

  *run(): Program<Ending> {
    const { steps } = this.d;
    const after = (s: FlowStep) => s.next ?? steps[steps.indexOf(s) + 1]?.id ?? "end";
    let at = steps[0]?.id ?? "end";
    let ending: Ending = { status: "completed", summary: "", error: null };
    try {
      while (at !== "end") {
        const s = steps.find((x) => x.id === at)!;
        if (s.type === "agent" && this.handled.has(s.role!)) {
          this.handled.clear();
          yield* this.note("decision", `${s.id}: ${s.role} already handled via handoff — skipped`, {});
          at = after(s);
          continue;
        }
        if (s.type === "condition") {
          const known = { trigger: this.c.trigger, blackboard: this.c.blackboard };
          const result = evaluate(s.if!, known);
          at = (result ? s.then : s.else) ?? "end";
          const facts = () => Object.fromEntries(parse(s.if!).flat().map((c) => [c.path, valueAt(known, c.path)]));
          yield* this.note("decision", `${s.id}: ${s.if} → ${at}`, { result, ...(this.c.practice && { step: s.id, went: at, facts: facts() }) });
          continue;
        }
        this.handled.clear();
        let jump: string | null = null;
        if (s.type === "agent") jump = yield* this.work(s);
        else if (s.type === "parallel") for (const b of s.branches ?? []) yield* this.work(b, `${s.id}.${b.id}`, s);
        else if (s.type === "notify") jump = yield* this.guarded(s.id, `The ${s.channel === "sms" ? "text" : "email"} '${(s.template ?? "").replace(/_/g, " ")}' couldn't be sent`, this.policy(s), () => this.notify(s));
        else if (s.type === "wait" && this.c.practice) yield* this.note("wait", `practice: would wait ${duration(s.seconds!)}`, { practice: true, step: s.id, seconds: s.seconds });
        else if (s.type === "wait") {
          yield* this.note("wait", `wait ${s.seconds}s`, { seconds: s.seconds });
          const until = yield* act(() => nowMs() + Math.max(1, s.seconds ?? 0) * 1000);
          yield { until };
        } else if (s.type === "approval") {
          const description = s.description ?? "";
          const d = yield* this.ask({ step_id: s.id, kind: "gate", description, risk_reasons: ["workflow requires approval"], min_role: s.min_role ?? "operator" });
          if (!d.approved) {
            this.summaries.push(`Stopped: '${description}' was not approved${d.comment ? ` (${d.comment})` : ""}.`);
            break;
          }
        }
        at = jump ?? after(s);
      }
    } catch (e) {
      if (!(e instanceof Stop)) throw e;
      ending = e.ending;
      this.summaries.push(ending.summary);
    }
    return { ...ending, summary: this.summaries.join(" ") || "Completed." };
  }
}

// ---- starting and stopping ----------------------------------------------------------------------------

program("flow", function* (job) {
  const flow = new Flow(job.run_id, job.input as unknown as FlowInput, structuredClone(job.input.trigger as Json));
  const ending = yield* flow.run();
  yield* act(() => {
    const run = db.runs.get(job.run_id)!;
    run.detail.blackboard = flow.c.blackboard;
    if (ending.status === "failed" || ending.status === "cancelled") undo(run);
    end(run, ending.status, ending.status === "cancelled" ? `${ending.summary} ${alreadyDone(run)}`.trim() : ending.summary, ending.error);
  }, 120);
});

/** Stops a run where it stands, whatever it was in the middle of. */
export const stopFlow = (runId: string, why: string) => interrupt(runId, stop("cancelled", why));

/** A run that failed or was cancelled gives back the appointments it had booked. */
function undo(run: Run) {
  for (const s of run.spans.filter((x) => x.kind === "tool_call" && x.name.startsWith("calendar.book") && x.status === "ok")) {
    const booking = db.calendar.get(s.output?.id as string);
    if (booking?.status !== "confirmed") continue;
    db.calendar.put({ ...booking, status: "cancelled" });
    span(run.id, { kind: "decision", name: `compensated: cancelled booking ${booking.id}` });
  }
}

// What people are told about actions a stopped run leaves behind: one of them, several of them.
const LEFT_BEHIND: Record<string, [string, string]> = {
  "messaging.send_email": ["email was already sent", "emails were already sent"],
  "messaging.send_sms": ["text was already sent", "texts were already sent"],
  "calendar.book": ["meeting was already booked", "meetings were already booked"],
  "calendar.cancel": ["meeting was already cancelled", "meetings were already cancelled"],
  "billing.issue_refund": ["refund was already made", "refunds were already made"],
  "billing.create_invoice": ["invoice was already created", "invoices were already created"],
  "crm.create_deal": ["deal was already created", "deals were already created"],
  "crm.apply_discount": ["discount was already applied", "discounts were already applied"],
};
const NUMBERS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine"];

/** "One email was already sent." Everything a run did that wasn't undone; empty if nothing. */
export function alreadyDone(run: Run): string {
  if (run.detail.kind === "practice") return "";
  const undone = run.spans.map((s) => /^compensated: cancelled booking (.+)/.exec(s.name)?.[1]).filter(Boolean);
  const did = new Map<string, Set<string>>(); // a step that was tried again did the same thing once
  const add = (tool: string, what: string) => tool in LEFT_BEHIND && did.set(tool, (did.get(tool) ?? new Set()).add(what));
  for (const s of run.spans.filter((x) => x.status === "ok")) {
    if (s.kind === "tool_call" && !undone.includes(String(s.output?.id))) add(s.name.replace(" (approved)", ""), JSON.stringify(s.output));
    const sent = s.kind === "notify" && /^(email|sms) → (.+)/.exec(s.name);
    if (sent) for (const to of sent[2].split(", ")) add(`messaging.send_${sent[1]}`, `${s.id} ${to}`);
  }
  return [...did].map(([tool, { size }]) => `${NUMBERS[size] ?? size} ${LEFT_BEHIND[tool][size === 1 ? 0 : 1]}.`).sort().join(" ");
}

type Extra = Omit<FlowInput, "definition"> & { run?: Partial<Run>; kind?: string; workflow_id?: string | null };
export function startFlow(definition: Definition, title: string, trigger: Json, { run: more, kind = "workflow", workflow_id = null, ...input }: Extra = {}): Run {
  const run = openRun({ title: title.slice(0, 300), kind, workflow_id }, { trigger, ...more });
  start("flow", run.id, { definition: structuredClone(definition), trigger, ...input } as unknown as Json);
  emit("run.updated", run.id);
  return run;
}

/** Whether an event is one the workflow wants: every filter field must match, compared as text. */
export const wants = (d: Definition, payload: Json) => Object.entries(d.trigger.filter ?? {}).every(([k, v]) => String(payload[k] ?? "") === String(v));
export { money };
