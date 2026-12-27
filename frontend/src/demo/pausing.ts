/**
 * Stopping one agent without breaking its work (backend/oryn/services/pausing.py): its steps wait, nothing fails. A
 * waiting step is an open "wait" line in the run's trace that names the agent; everything that is said comes from those.
 */
import { act, closeSpan, isLive, span, wakeRuns, type Program } from "./engine";
import { audit, db, emit, me, now, type Agent, type Run } from "./world";

/** Why nothing more may be done by this agent, or null. */
export function paused(agentId: string): string | null {
  const a = db.agents.get(agentId);
  if (!a?.paused_at) return null;
  return a.paused_reason ? `${a.name} is paused: ${a.paused_reason}` : `${a.name} is paused.`;
}

const waits = (run: Run) => (isLive(run) ? run.spans.filter((s) => s.kind === "wait" && s.status === "running" && s.agent_id) : []);
export const isWaiting = (run: Run) => waits(run).length > 0;

/** An agent as the screens see it, with how many runs it is holding up. */
export const seen = (a: Agent): Agent => ({ ...a, waiting_runs: db.runs.all().filter((r) => waits(r).some((s) => s.agent_id === a.id)).length });

/** What the run says about itself meanwhile: "Waiting for Maya to be resumed." */
function say(runId: string) {
  const run = db.runs.get(runId)!;
  const names = [...new Set(waits(run).map((s) => db.agents.get(s.agent_id)?.name ?? "an agent"))].sort();
  run.detail.outcome_summary = names.length ? `Waiting for ${names.join(" and ")} to be resumed.` : null;
  db.runs.put(run);
  emit("run.updated", runId);
}

/** A paused agent's step waits, however long that takes. */
export function* untilResumed(runId: string, step: string, agentId: string): Program {
  const wait = yield* act(() => {
    const a = db.agents.get(agentId)!;
    const id = span(runId, { kind: "wait", name: `Waiting for ${a.name} to be resumed`, agent_id: agentId, status: "running", input: { step, reason: a.paused_reason }, ended_at: null });
    say(runId);
    return id;
  });
  const over = (resumed: boolean) =>
    act(() => {
      closeSpan(runId, wait, { resumed });
      say(runId);
    });
  try {
    yield { resumed: agentId };
  } catch (e) {
    yield* over(false); // the run was cancelled
    throw e;
  }
  yield* over(true);
}

/** Whoever pauses it first is who paused it, and why. */
export function pause(a: Agent, reason: string) {
  if (a.paused_at) return;
  db.agents.put({ ...a, paused_at: now(), paused_by: me().name, paused_reason: reason });
  audit("agent.paused", "agent", a.id, null, { reason });
  emit("agent.updated");
}

export function resume(a: Agent) {
  if (!a.paused_at) return;
  db.agents.put({ ...a, paused_at: null, paused_by: null, paused_reason: "" });
  audit("agent.resumed", "agent", a.id);
  emit("agent.updated");
  wakeRuns();
}
