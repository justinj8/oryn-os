export type RunStatus = "running" | "waiting_approval" | "completed" | "failed" | "cancelled" | "escalated";

export const STATUS: Record<RunStatus, { label: string; color: string; text: string }> = {
  running: { label: "Running", color: "bg-flight", text: "text-flight" },
  waiting_approval: { label: "Needs approval", color: "bg-hold", text: "text-hold" },
  completed: { label: "Completed", color: "bg-clear", text: "text-clear" },
  escalated: { label: "Escalated", color: "bg-divert", text: "text-divert" },
  failed: { label: "Failed", color: "bg-fail", text: "text-fail" },
  cancelled: { label: "Cancelled", color: "bg-idle", text: "text-idle" },
};

/** What a run in progress is waiting for, when it is a paused agent: "Waiting for Maya to be resumed." */
export function waitingWords(run: { status: string; outcome_summary?: string | null }): string | null {
  const live = run.status === "running" || run.status === "waiting_approval";
  return live && /^Waiting for .+ to be resumed\.$/.test(run.outcome_summary ?? "") ? run.outcome_summary! : null;
}

export function statusOf(s: string) {
  return STATUS[s as RunStatus] ?? STATUS.cancelled;
}
