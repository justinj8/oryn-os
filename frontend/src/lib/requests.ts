import type { S } from "@/api/client";
import { usd } from "@/lib/format";

export type Request = S["ApprovalOut"];
export type RequestKind = "action" | "gate" | "question" | "failure" | "budget";

/** Requests recorded before kinds existed (and the hosted demo's recording) are plain approvals. */
export function kindOf(a: Pick<Request, "kind" | "action_tool">): RequestKind {
  const k = (a.kind as RequestKind | undefined) ?? (a.action_tool ? "action" : "gate");
  return (["action", "gate", "question", "failure", "budget"] as const).includes(k) ? k : "action";
}

export const KIND_LABEL: Record<RequestKind, string> = {
  action: "Approval",
  gate: "Workflow approval",
  question: "Question",
  failure: "Step failed",
  budget: "Budget",
};

export const WHY_HEADING: Record<RequestKind, string> = {
  action: "Why a person has to decide",
  gate: "Why a person has to decide",
  question: "Why the agent is asking",
  failure: "What went wrong",
  budget: "Why it paused",
};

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

export function changedFields(original: Record<string, unknown>, edited: Record<string, unknown>): string[] {
  return Object.keys(edited).filter((k) => edited[k] !== original[k]);
}
