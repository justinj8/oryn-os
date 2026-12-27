/**
 * Requests waiting for a person, by the same rules as the real API: which actions need one (policies/approval.py), what
 * may be edited (policies/edits.py), who may decide (services/decision_rules.py) and what happens when nobody does
 * (policies/escalation.py).
 */
import type { S } from "@/api/client";
import { decided, isLive, people, span, type Decision } from "./engine";
import { paused } from "./pausing";
import { DemoError, TOOLS, audit, db, emit, me, now, nowMs, quietly, rank, uuid, type Approval, type Job, type Json, type Role } from "./world";

export type Policy = { discount_pct_over: number; refund_usd_over: number; admin_refund_usd_over: number; owner_amount_usd_over: number; discount_role?: Role | null; refund_role?: Role | null };
export const POLICY: Policy = { discount_pct_over: 10, refund_usd_over: 200, admin_refund_usd_over: 500, owner_amount_usd_over: 5000 };
export type Need = { min_role: Role; reasons: string[] };

const usd = (n: number) => n.toLocaleString("en-US", Number.isInteger(n) ? {} : { minimumFractionDigits: 2, maximumFractionDigits: 2 });
export const money = (n: number) => n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** Whether an action needs a person first, how senior, and every reason why. */
export function needsApproval(tool: string, args: Json, autonomy: S["Autonomy"], policy: Policy): Need | null {
  const spec = TOOLS.find((t) => t.name === tool);
  if (!spec?.side_effect) return null;
  const reasons: string[] = [];
  let role: Role = "operator";
  const because = (r: Role, why: string) => {
    reasons.push(why);
    if (rank(r) > rank(role)) role = r;
  };
  if (autonomy === "suggest") because("operator", "this agent asks before everything it does");
  else if (autonomy === "act_with_approval" && spec.risk !== "low") because("operator", "this agent asks before changes like this one");
  if (spec.risk === "high") because("operator", "an action like this always needs a person");
  /** A workflow can ask for someone more senior than the rules do, never less. */
  const stricter = (least: Role, set?: Role | null) => (set && rank(set) > rank(least) ? set : least);
  const pct = tool === "crm.apply_discount" ? Number(args.discount_pct) : NaN;
  if (pct > policy.discount_pct_over) because(stricter("operator", policy.discount_role), `a discount of ${pct}% is over the ${policy.discount_pct_over}% limit`);
  const amount = Number(args.amount_usd);
  if (tool === "billing.issue_refund") {
    const least = stricter("admin", policy.refund_role);
    if (amount > policy.admin_refund_usd_over) because(least, `a refund over $${usd(policy.admin_refund_usd_over)} needs ${least === "owner" ? "an owner" : "an admin"}`);
    else if (amount > policy.refund_usd_over) because(stricter("operator", policy.refund_role), `a refund of $${usd(amount)} is over the $${usd(policy.refund_usd_over)} limit`);
    if (amount > policy.owner_amount_usd_over) because("owner", `anything over $${usd(policy.owner_amount_usd_over)} needs an owner`);
  }
  return reasons.length ? { min_role: role, reasons } : null;
}

export function describe(tool: string, args: Json): string {
  if (tool === "crm.apply_discount") return `Apply a ${args.discount_pct}% discount`;
  if (tool === "billing.issue_refund") return `Refund $${money(Number(args.amount_usd ?? 0))}`;
  return `${tool} (${Object.entries(args).slice(0, 3).map(([k, v]) => `${k}=${v}`).join(", ")})`;
}

// Arguments that say which record or who: changing one would make it a different action.
const IDENTIFIER = /(^|_)id$|^idempotency_key$|(^|_)(to|cc|bcc|email|phone|address|recipients?|url|webhook)$/;
export const editableFields = (args: Json) => Object.entries(args).filter(([k, v]) => !IDENTIFIER.test(k) && (v === null || typeof v !== "object")).map(([k]) => k);

// ---- asking ---------------------------------------------------------------------------------------

const LADDER: Role[] = ["operator", "admin", "owner"];
/** Who a request goes to when nobody decides it in time; nobody means it counts as a no. */
export const nextUp = (a: Approval) => LADDER.find((r) => rank(r) > rank(a.min_role)) ?? null;
const LAPSES = ["action", "gate", "failure", "budget"]; // "no" is a safe answer to these; the rest wait for a person
const escalation = (job: Job) => ({ timeout_seconds: 3600, final_wait_seconds: 86_400, ...(job.input.definition as { policies?: { escalation?: Partial<Escalation> } } | undefined)?.policies?.escalation });
type Escalation = { timeout_seconds: number; final_wait_seconds: number };

/** When the people at a role have had their time: at least a day for the last ones, or never when only a person can answer. */
function expiry(job: Job, a: Pick<Approval, "kind" | "min_role">, level: number, from: number): string | null {
  if (a.kind === "customer") return null; // it stays anyone's to answer
  const { timeout_seconds, final_wait_seconds } = escalation(job);
  const seconds = timeout_seconds * 2 ** Math.max(0, level - 1);
  const last = !LADDER.some((r) => rank(r) > rank(a.min_role));
  if (last && !LAPSES.includes(a.kind)) return null;
  return new Date(from + (last ? Math.max(seconds, final_wait_seconds) : seconds) * 1000).toISOString();
}

people.request = (job, ask) => {
  const id = uuid();
  const a: Approval = {
    ...ask,
    id,
    run_id: job.run_id,
    run_title: db.runs.get(job.run_id)?.detail.title ?? null,
    editable_fields: ask.kind === "action" ? editableFields(ask.action_args) : [],
    response: null,
    status: "pending",
    requested_at: now(),
    expires_at: expiry(job, ask, 0, nowMs()),
    decided_by: null,
    decided_at: null,
    comment: null,
    escalation_level: 0,
  };
  db.approvals.put(a);
  const about = { reasons: a.risk_reasons, min_role: a.min_role, approval_id: id };
  if (a.kind !== "customer") span(job.run_id, { kind: "approval", name: `approval requested: ${a.description}`, input: about, output: about }); // the trace says so already
  waiting(job.run_id);
  emit("approval.requested", job.run_id);
  return id;
};

people.dueAt = (id) => Date.parse(db.approvals.get(id)?.expires_at ?? "") || null;

people.overdue = (job, id) => {
  const a = db.approvals.get(id);
  if (!a || a.status !== "pending") return null;
  let answer: Decision | null = null;
  const pass = () => {
    const next = nextUp(a);
    if (next) {
      const reason = `no decision from ${a.min_role} within the time limit; escalated to ${next}`;
      const level = a.escalation_level + 1;
      Object.assign(a, { min_role: next, escalation_level: level, expires_at: expiry(job, { ...a, min_role: next }, level, Date.parse(a.expires_at!)) });
      db.approvals.put(a);
      span(job.run_id, { kind: "decision", name: `approval escalated to ${next}`, input: { reason }, output: { reason } });
    } else {
      const comment = `no decision after ${a.escalation_level} escalations`;
      close(a, "rejected", { comment });
      answer = { approved: false, comment, response: null, timed_out: true };
    }
  };
  // A request that came with the demo isn't the visitor's change, so its passing on isn't saved.
  if (db.approvals.isChanged(id)) pass();
  else quietly(pass);
  emit("approval.decided", a.run_id);
  return answer;
};

people.withdraw = (id, why) => {
  const a = db.approvals.get(id);
  if (a?.status === "pending") close(a, "cancelled", { comment: why });
};

function close(a: Approval, status: string, more: Partial<Approval>) {
  Object.assign(a, { status, decided_at: now(), ...more });
  db.approvals.put(a);
  waiting(a.run_id);
  emit("approval.decided", a.run_id);
}

/** A run is waiting for as long as any of its requests is. */
function waiting(runId: string) {
  const run = db.runs.get(runId);
  if (!run || !isLive(run)) return; // a chat handed to a person stays that way
  const open = db.approvals.all().some((a) => a.run_id === runId && a.status === "pending");
  run.detail.status = open ? "waiting_approval" : "running";
  db.runs.put(run);
  emit("run.updated", runId);
}

// ---- deciding -------------------------------------------------------------------------------------

const policyOf = (runId: string): Policy => {
  const input = db.jobs.all().find((j) => j.run_id === runId)?.input as { definition?: { policies?: { approval?: Partial<Policy> } } } | undefined;
  return { ...POLICY, ...input?.definition?.policies?.approval };
};

/** The edited arguments, or null when nothing really changed. */
function edits(a: Approval, edited: Json): Json | null {
  const added = Object.keys(edited).filter((k) => !(k in a.action_args));
  if (added.length) throw new DemoError(422, `cannot add arguments the agent did not propose: ${added.join(", ")}`);
  const changed = Object.keys(edited).filter((k) => edited[k] !== a.action_args[k]);
  const locked = changed.filter((k) => !a.editable_fields.includes(k));
  if (locked.length) throw new DemoError(422, `these arguments cannot be edited: ${locked.join(", ")}`);
  for (const k of changed) if (typeof a.action_args[k] === "number" && !(Number(edited[k]) > 0)) throw new DemoError(422, `${k} must be a number above zero`);
  if (Number(edited.discount_pct) > 50) throw new DemoError(422, "discount_pct must be 50 or less");
  return changed.length ? { ...a.action_args, ...edited } : null;
}

/** A message this new can't have been read by the person closing the chat. */
const UNREAD_FOR = 5000;

function verdict(a: Approval, b: Json): { approved: boolean; response: Json | null } {
  if (a.kind === "question") {
    const answer = String(b.answer ?? "").trim();
    if (b.approved && !answer) throw new DemoError(422, "an answer is required (or dismiss the question)");
    return { approved: !!b.approved, response: b.approved ? { answer } : null };
  }
  if (a.kind === "failure") {
    if (!a.options.includes(String(b.choice))) throw new DemoError(422, `choose one of: ${a.options.join(", ")}`);
    return { approved: b.choice !== "stop", response: { choice: b.choice } };
  }
  if (a.kind === "customer") {
    if (!a.options.includes(String(b.choice))) throw new DemoError(422, "Hand the chat back to the agent, or close it as done. To answer the customer, reply.");
    const unread = db.chats.all().find((c) => c.held?.request_id === a.id)?.held?.unread_since;
    if (b.choice === "done" && unread && nowMs() - Date.parse(unread) < UNREAD_FOR) throw new DemoError(409, "The customer has just written again, so the chat is still open. Read it before you close the chat.");
    const why = b.choice === "hand_back" && a.asked_by ? paused(a.asked_by) : null;
    if (why) throw new DemoError(409, `${why.replace(/\.$/, "")}. Resume it first, or answer the customer yourself.`);
    return { approved: true, response: { choice: b.choice } };
  }
  if (a.kind === "action" && b.edited_args) {
    if (!b.approved) throw new DemoError(422, "edits only apply when approving; reject without edited_args");
    const args = edits(a, b.edited_args as Json);
    if (!args) return { approved: true, response: null };
    const again = needsApproval(a.action_tool!, args, "autonomous", policyOf(a.run_id));
    if (again && rank(me().role) < rank(again.min_role)) throw new DemoError(403, `with your edit this action needs ${again.min_role} approval (${again.reasons.join("; ")})`);
    return { approved: true, response: { edited_args: args } };
  }
  return { approved: !!b.approved, response: null };
}

const AUDITED: Record<string, string> = { hand_back: "customer.handed_back", done: "customer.closed" };
const SIGN_OFFS = ["action", "gate", "budget"];

/** Why whoever is signed in can't decide this, or null when they can (services/decision_rules.py). */
export function blocked(a: Approval): string | null {
  const who = me();
  if (rank(who.role) < rank(a.min_role)) return `this approval requires role ${a.min_role} or higher`;
  const mine = SIGN_OFFS.includes(a.kind) && db.runs.get(a.run_id)?.started_by === who.id;
  const others = db.members.all().some((m) => !m.left && m.id !== who.id && rank(m.role) >= rank(a.min_role));
  return mine && others ? "you started this run, so someone else must approve it. In this demo, sign out and sign in as another account to decide it" : null;
}

export function request(id: string): Approval {
  const a = db.approvals.get(id);
  if (!a) throw new DemoError(404, "approval not found");
  return a;
}

function tooLate({ status, comment }: Approval) {
  if (status !== "cancelled") return `already ${status}`;
  return `This was withdrawn, so there's nothing left to decide.${comment ? ` ${comment[0].toUpperCase()}${comment.slice(1).replace(/\.+$/, "")}.` : ""}`;
}

export function decide(id: string, b: Json): Approval {
  const [a, who] = [request(id), me()];
  const why = blocked(a);
  if (why) throw new DemoError(403, why);
  if (a.status !== "pending") throw new DemoError(409, tooLate(a));
  const { approved, response } = verdict(a, b);
  const comment = (b.comment as string | undefined)?.trim() || null;
  close(a, approved ? "approved" : "rejected", { decided_by: who.id, comment, response });
  audit((a.kind === "customer" && AUDITED[String(response?.choice)]) || (approved ? "approval.approved" : "approval.rejected"), "approval", id, { status: "pending" }, { status: a.status, kind: a.kind, comment, response });
  decided(id, { approved, comment, response });
  return a;
}
