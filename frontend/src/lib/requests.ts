import type { S } from "@/api/client";
import { humanize, moment, sentence, usd } from "@/lib/format";

export type Request = S["ApprovalOut"];
export type RequestKind = "action" | "gate" | "question" | "failure" | "budget" | "customer";
type Can = (role: "operator" | "admin" | "owner") => boolean;

/** Requests recorded before kinds existed (and the hosted demo's recording) are plain approvals. */
export function kindOf(a: Pick<Request, "kind" | "action_tool">): RequestKind {
  const k = (a.kind as RequestKind | undefined) ?? (a.action_tool ? "action" : "gate");
  return (["action", "gate", "question", "failure", "budget", "customer"] as const).includes(k) ? k : "action";
}

export const KIND_LABEL: Record<RequestKind, string> = {
  action: "Approval",
  gate: "Workflow approval",
  question: "Question",
  failure: "Step failed",
  budget: "Budget",
  customer: "Customer waiting",
};

export const WHY_HEADING: Record<RequestKind, string> = {
  action: "Why a person has to decide",
  gate: "Why a person has to decide",
  question: "Why the agent is asking",
  failure: "What went wrong",
  budget: "Why it paused",
  customer: "Why a person is needed",
};

const ROLE_PHRASE: Record<string, string> = { operator: "an operator, admin or owner", admin: "an admin or owner", owner: "an owner" };

/** Whether this decision is theirs to make. The server says; without its answer (an older recording) the role does. */
export function canDecide(a: Request, can: Can): boolean {
  return a.status === "pending" && ((a as Partial<Request>).can_decide ?? can(a.min_role as "operator"));
}

/** Why it isn't, as a sentence. */
export function whyBlocked(a: Request, can: Can): string {
  if (!can(a.min_role as "operator") || !a.blocked_reason) return `Needs ${ROLE_PHRASE[a.min_role] ?? a.min_role} to decide.`;
  return sentence(a.blocked_reason);
}

/** What happens if nobody decides, while there is still time to. */
export function dueWords(a: Request, now = new Date()): string | null {
  const next = (a as Partial<Request>).escalates_to;
  if (a.status !== "pending" || next === undefined) return null;
  if (!a.expires_at) return "It waits until someone answers.";
  if (new Date(a.expires_at) <= now) return null;
  const otherwise = next ? `it goes to an ${next}` : ["failure", "budget"].includes(kindOf(a)) ? "the run stops" : "it counts as a no";
  return `If nobody decides by ${moment(a.expires_at, now)}, ${otherwise}.`;
}

/** Who closed a request and how: "Approved by Maria Lopez", or what happened when no person did. */
export function decidedWords(a: Request): string {
  if (a.status === "cancelled") return kindOf(a) === "customer" ? `Closed. ${a.comment ?? "The chat ended."}` : "Closed: the run no longer needed it";
  if (!a.decided_by) return a.status === "approved" ? "Approved" : "Nobody decided in time, so it counted as a no";
  const r = (a.response ?? {}) as Record<string, unknown>;
  const yes = a.status === "approved";
  const choice = { retry: "Retried", skip: "Skipped", stop: "Stopped" }[String(r.choice)];
  const verb: Record<RequestKind, string> = {
    action: yes ? (r.edited_args ? "Approved with changes" : "Approved") : "Rejected",
    gate: yes ? "Approved" : "Rejected",
    question: yes ? "Answered" : "Dismissed",
    failure: choice ?? (yes ? "Retried" : "Stopped"),
    budget: yes ? "More allowed" : "Stopped",
    customer: r.choice === "hand_back" ? `Handed back to ${a.agent_name ?? "the agent"}` : "Closed as done",
  };
  return `${verb[kindOf(a)]}${a.decided_by_name ? ` by ${a.decided_by_name}` : ""}`;
}

/** Why a decision came too late, from the server's "already …". What was decided, and by whom, is in the request itself. */
export function tooLate(detail: string): string | null {
  const status = /^already (\w+)$/.exec(detail)?.[1];
  if (!status) return null;
  if (status === "expired") return "Time ran out before this was decided.";
  if (status === "cancelled") return "The run no longer needs this, so it's closed.";
  return "This one has already been decided.";
}

/** What the action was given, for a person to read: no ids (``about`` names the record) and not the headline number again. */
export function shownArgs(a: Request): [string, string][] {
  if (kindOf(a) !== "action") return [];
  const headlined = headline(a) ? ["amount_usd", "discount_pct"].find((k) => (a.action_args as Record<string, unknown>)?.[k] !== undefined) : undefined;
  return Object.entries((a.action_args ?? {}) as Record<string, unknown>)
    .filter(([k, v]) => !k.endsWith("_id") && k !== headlined && v !== null && v !== undefined && v !== "")
    .map(([k, v]) => [humanize(k), typeof v === "string" ? v : typeof v === "boolean" ? (v ? "Yes" : "No") : typeof v === "number" ? String(v) : JSON.stringify(v)]);
}

/** The one number a person is really being asked about, when there is one. */
export function headline(a: Request): string | null {
  const args = (a.action_args ?? {}) as Record<string, unknown>;
  const kind = kindOf(a);
  if (kind === "budget") {
    if (args.reason === "tokens" && args.tokens !== undefined) return `${Number(args.tokens).toLocaleString()} tokens`;
    if (args.reason === "iterations") return `${args.iterations} steps`;
    if (args.spent_usd !== undefined) return usd(Number(args.spent_usd), 4);
    if (args.cost_usd !== undefined) return usd(Number(args.cost_usd), 4);
    return null;
  }
  if (kind !== "action") return null;
  if (args.amount_usd !== undefined) return usd(Number(args.amount_usd), 2);
  if (args.discount_pct !== undefined) return `${args.discount_pct}% off`;
  return null;
}

/** What the decision did, in past tense, for the history view. */
export function outcome(a: Request): string | null {
  const r = (a.response ?? {}) as Record<string, unknown>;
  if (typeof r.answer === "string") return `Answered: “${r.answer}”`;
  if (typeof r.choice === "string") return { retry: "Retried", skip: "Skipped the step", stop: "Stopped the run" }[r.choice] ?? null;
  if (r.edited_args && typeof r.edited_args === "object") {
    const before = (a.action_args ?? {}) as Record<string, unknown>;
    const changed = Object.entries(r.edited_args as Record<string, unknown>).filter(([k, v]) => before[k] !== v);
    return `Approved with changes: ${changed.map(([k, v]) => `${k.replace(/_/g, " ")} ${String(before[k])} → ${String(v)}`).join(", ")}`;
  }
  return null;
}

/** Edited values typed into inputs, coerced back to the type the agent proposed. */
export function coerceEdits(original: Record<string, unknown>, drafts: Record<string, string>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...original };
  for (const [k, text] of Object.entries(drafts)) {
    const was = original[k];
    if (typeof was === "number") {
      const n = Number(text);
      out[k] = text.trim() === "" || Number.isNaN(n) ? was : n;
    } else if (typeof was === "boolean") out[k] = text === "true";
    else out[k] = text;
  }
  return out;
}

/** Numbers left empty: approving them would quietly approve what the agent proposed. */
export function unfinishedFields(original: Record<string, unknown>, drafts: Record<string, string>): string[] {
  return Object.keys(drafts).filter((k) => typeof original[k] === "number" && (!drafts[k].trim() || Number.isNaN(Number(drafts[k]))));
}

export function changedFields(original: Record<string, unknown>, edited: Record<string, unknown>): string[] {
  return Object.keys(edited).filter((k) => edited[k] !== original[k]);
}
