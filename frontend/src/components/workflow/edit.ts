/**
 * Editing a workflow definition one step at a time, the way the diagram shows it.
 *
 * Steps run in order unless a step says where to go next (`next`, a condition's `then`/`else`, or a
 * failure policy's `goto`). Every edit here keeps those links pointing at steps that exist: renaming
 * a step renames every link to it, deleting one sends its links to whatever came after it, and
 * inserting one keeps the flow running through it. The server's check still has the last word.
 */
import type { Definition } from "./WorkflowGraph";

export type Step = Definition["steps"][number];
export type StepType = "agent" | "condition" | "approval" | "wait" | "notify" | "parallel";
export const END = "end";
export const STEP_ID = /^[a-z0-9_-]{1,40}$/;

const clone = (d: Definition): Definition => JSON.parse(JSON.stringify(d));

/** Where a step goes when it finishes normally (conditions go to then/else instead). */
export function nextOf(d: Definition, id: string): string {
  const i = d.steps.findIndex((s) => s.id === id);
  if (i < 0) return END;
  return d.steps[i].next ?? d.steps[i + 1]?.id ?? END;
}

export function uniqueId(d: Definition, base: string): string {
  const taken = new Set(d.steps.flatMap((s) => [s.id, ...((s.branches as Step[] | undefined) ?? []).map((b) => b.id)]));
  const root = (base.toLowerCase().replace(/[^a-z0-9_-]+/g, "_").replace(/^_+|_+$/g, "") || "step").slice(0, 36);
  let id = root;
  for (let n = 2; taken.has(id); n++) id = `${root}_${n}`;
  return id;
}

/** The agents a workflow calls, side by side steps included. */
export const agentsIn = (d: Definition): string[] =>
  d.steps.flatMap((s) => [s, ...((s.branches as Step[] | undefined) ?? [])]).flatMap((s) => (s.type === "agent" ? [String(s.role)] : []));

export function updateStep(d: Definition, id: string, patch: Partial<Step>): Definition {
  const out = clone(d);
  out.steps = out.steps.map((s) => (s.id === id ? ({ ...s, ...patch } as Step) : s));
  return out;
}

/** Point every link that goes to `from` at `to` instead. */
function relink(steps: Step[], from: string, to: string): void {
  for (const s of steps) {
    if (s.next === from) s.next = to;
    if (s.type === "condition") {
      if (s.then === from) s.then = to;
      if (s.else === from) s.else = to;
    }
    if (s.on_failure?.goto === from) s.on_failure.goto = to;
  }
}

export function renameStep(d: Definition, from: string, to: string): Definition {
  if (from === to) return d;
  if (!STEP_ID.test(to)) throw new Error("Use lowercase letters, digits, - and _ (up to 40).");
  if (d.steps.some((s) => s.id === to)) throw new Error(`There's already a step called ${to}.`);
  const out = clone(d);
  for (const s of out.steps) if (s.id === from) s.id = to;
  relink(out.steps, from, to);
  return out;
}

/** Remove a step; whatever led to it now leads to what came after it. */
export function deleteStep(d: Definition, id: string): Definition {
  const i = d.steps.findIndex((s) => s.id === id);
  if (i < 0) return d;
  if (d.steps.length === 1) throw new Error("A workflow needs at least one step.");
  const gone = d.steps[i];
  const after = gone.type === "condition" ? (gone.then ?? END) : nextOf(d, id);
  const out = clone(d);
  // A step that flowed into this one by order alone must now say where to go, unless the step after
  // it is the same one it would reach anyway.
  const before = out.steps[i - 1];
  if (before && before.type !== "condition" && !before.next) {
    const following = out.steps[i + 1]?.id ?? END;
    if (following !== after) before.next = after;
  }
  out.steps.splice(i, 1);
  relink(out.steps, id, after);
  for (const s of out.steps) if (s.next === s.id) s.next = null;
  return out;
}

export function newStep(d: Definition, type: StepType, agents: string[], next: string): Step {
  const agent = agents[0] ?? "sales";
  switch (type) {
    case "agent":
      return { id: uniqueId(d, agent), type, role: agent, goal: "Describe what it should do" };
    case "condition":
      return { id: uniqueId(d, "check"), type, if: "blackboard.qualified == true", then: next, else: END };
    case "approval":
      return { id: uniqueId(d, "approval"), type, description: "Approve before continuing", min_role: "operator" };
    case "wait":
      return { id: uniqueId(d, "wait"), type, seconds: 3600 };
    case "notify":
      return { id: uniqueId(d, "notify"), type, channel: "email", template: "follow_up" };
    case "parallel":
      return {
        id: uniqueId(d, "parallel"),
        type,
        branches: agents.slice(0, 2).map((a, n) => ({ id: uniqueId(d, `${a}_${n + 1}`), type: "agent", role: a, goal: "Describe what it should do" })),
      };
  }
}

/** Insert a new step right after `id`, keeping the flow going through it. */
export function insertAfter(d: Definition, id: string, type: StepType, agents: string[]): { definition: Definition; id: string } {
  const i = d.steps.findIndex((s) => s.id === id);
  if (i < 0 || d.steps[i].type === "condition") throw new Error("Add steps after a condition on its yes or no path.");
  const out = clone(d);
  const prev = out.steps[i];
  const next = nextOf(d, id);
  const step = newStep(out, type, agents, next);
  if (prev.next) {
    // It said where to go: the new step goes there now, and it goes to the new step.
    if (type !== "condition") step.next = prev.next;
    prev.next = step.id;
  }
  out.steps.splice(i + 1, 0, step);
  return { definition: out, id: step.id };
}

/** Add a step at the start, before everything else. */
export function insertFirst(d: Definition, type: StepType, agents: string[]): { definition: Definition; id: string } {
  const out = clone(d);
  const first = out.steps[0]?.id ?? END;
  const step = newStep(out, type, agents, first);
  out.steps.unshift(step);
  return { definition: out, id: step.id };
}
