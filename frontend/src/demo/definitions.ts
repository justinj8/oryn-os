/** Reading a workflow definition: filling it in, what is wrong with it, where its steps lead, and what changed in it. */
import type { S } from "@/api/client";
import { POLICY } from "./approvals";
import { evaluate, parse } from "./conditions";
import type { Definition, FailurePolicy, FlowStep } from "./flow";
import { DEMO_MODELS } from "./models";
import type { Json } from "./world";

const END = "end";
const STOP: FailurePolicy = { then: "stop", retries: 0, goto: null, ask_role: "operator" };

// ---- filling in ---------------------------------------------------------------------------------------------

type Field = [key: string, kind: "text" | "number" | "optional" | "steps"];
const NEEDS: Record<string, Field[]> = {
  agent: [["role", "text"], ["goal", "text"]],
  condition: [["if", "text"], ["then", "text"], ["else", "text"]],
  approval: [["description", "text"]],
  wait: [["seconds", "number"]],
  notify: [["channel", "text"], ["template", "text"], ["to", "optional"]],
  parallel: [["branches", "steps"]],
};
const obj = (v: unknown): v is Json => !!v && typeof v === "object" && !Array.isArray(v);
const failurePolicy = (v: unknown) => (obj(v) ? ({ ...STOP, ...v } as FailurePolicy) : null);

function readStep(raw: unknown, at: string, errors: string[]): FlowStep | null {
  const fields = obj(raw) && NEEDS[String(raw.type)];
  if (!obj(raw) || !fields) {
    errors.push(`${at}.type: Unknown kind of step`);
    return null;
  }
  if (!/^[a-z0-9_-]{1,40}$/.test(String(raw.id ?? ""))) errors.push(`${at}.id: Use lowercase letters, numbers, - and _ (up to 40)`);
  const step: Json = { id: raw.id, next: raw.next || null, type: raw.type };
  for (const [key, kind] of fields) {
    const v = raw[key];
    if (kind === "steps") step[key] = (Array.isArray(v) ? v : []).map((b, i) => readStep(b, `${at}.${key}.${i}`, errors));
    else if (kind === "optional") step[key] = v || null;
    else if (kind === "text" ? typeof v !== "string" : typeof v !== "number") errors.push(`${at}.${key}: Field required`);
    else step[key] = v;
  }
  if (raw.type === "parallel" && (step.branches as unknown[]).length < 2) errors.push(`${at}.branches: Add at least 2 branches`);
  if (raw.type === "approval") step.min_role = raw.min_role ?? "operator";
  if (raw.type === "wait" && !(Number(raw.seconds) >= 1 && Number(raw.seconds) <= 2_592_000)) errors.push(`${at}.seconds: Wait between 1 second and 30 days`);
  const policy = failurePolicy(raw.on_failure);
  if (policy) step.on_failure = policy;
  if (raw.type === "agent" && raw.model) step.model = raw.model;
  return step as FlowStep;
}

/** The definition with every default written out, as the API keeps it, or why it can't be read. */
export function read(raw: unknown): { definition: Definition; errors: string[] } {
  const d = (obj(raw) ? raw : {}) as Json;
  const errors: string[] = [];
  const trigger = obj(d.trigger) ? d.trigger : {};
  if (typeof d.name !== "string" || !d.name.trim()) errors.push("name: Field required");
  if (typeof trigger.event !== "string" || !trigger.event) errors.push("trigger: Field required");
  if (!Array.isArray(d.steps)) errors.push("steps: Field required");
  const steps = (Array.isArray(d.steps) ? d.steps : []).map((s, i) => readStep(s, `steps.${i}`, errors));
  const p = obj(d.policies) ? d.policies : {};
  const onFailure = failurePolicy(p.on_failure);
  const limits = { max_cost_usd: null, max_agent_steps: 25, ...(obj(p.limits) ? p.limits : {}) };
  const definition = {
    name: String(d.name ?? ""),
    trigger: { event: String(trigger.event ?? ""), filter: obj(trigger.filter) ? trigger.filter : {} },
    steps: steps as FlowStep[],
    policies: {
      approval: { ...POLICY, ...(obj(p.approval) ? p.approval : {}) },
      escalation: { timeout_seconds: 3600, ladder: ["operator", "admin", "owner"], ...(obj(p.escalation) ? p.escalation : {}) },
      ...(onFailure && !same(onFailure, STOP) ? { on_failure: onFailure } : {}),
      ...(limits.max_cost_usd !== null || limits.max_agent_steps !== 25 ? { limits } : {}),
    },
  };
  return { definition, errors: errors.length ? errors : problems(definition) };
}

// ---- what is wrong with it -----------------------------------------------------------------------------------

export function nextOf(d: Definition, id: string): string {
  const i = d.steps.findIndex((s) => s.id === id);
  return d.steps[i].next || (d.steps[i + 1]?.id ?? END);
}
export const agentSteps = (d: Definition) => d.steps.flatMap((s) => (s.type === "parallel" ? (s.branches ?? []) : s.type === "agent" ? [s] : []));
export const failureOf = (d: Definition, s: FlowStep, parent?: FlowStep) => s.on_failure ?? parent?.on_failure ?? d.policies?.on_failure ?? STOP;

function targets(d: Definition, s: FlowStep): string[] {
  if (s.type === "condition") return [s.then!, s.else!];
  const jump = ["agent", "notify", "parallel"].includes(s.type) ? failureOf(d, s) : STOP;
  return [nextOf(d, s.id), ...(jump.then === "goto" && jump.goto ? [jump.goto] : [])];
}

/** Steps some path from the start can reach. */
export function reachable(d: Definition): Set<string> {
  const seen = new Set<string>();
  const todo = [d.steps[0].id];
  for (let id = todo.pop(); id; id = todo.pop()) {
    if (id === END || seen.has(id)) continue;
    seen.add(id);
    todo.push(...targets(d, d.steps.find((s) => s.id === id)!));
  }
  return seen;
}

function problems(d: Definition): string[] {
  if (!d.steps.length) return ["workflow has no steps"];
  const ids = d.steps.map((s) => s.id);
  const twice = ids.filter((id, i) => ids.indexOf(id) !== i);
  if (twice.length) return twice.map((id) => `duplicate step id '${id}'`);
  const errors: string[] = [];
  for (const a of agentSteps(d)) if (a.model && !DEMO_MODELS.some((m) => m.id === a.model)) errors.push(`step '${a.id}' uses unknown model '${a.model}'`);
  if (d.policies?.on_failure?.then === "goto") errors.push("the workflow-wide on_failure can't jump to a step; set goto on the steps that need it");
  for (const s of d.steps) {
    for (const b of s.branches ?? []) if (failureOf(d, b, s).then === "goto") errors.push(`step '${s.id}': parallel branch '${b.id}' can't jump on failure; use skip, ask or stop`);
    if (s.type === "condition") {
      try {
        parse(s.if!);
      } catch (e) {
        errors.push(`step '${s.id}' has an invalid condition: ${(e as Error).message}`);
      }
    }
    for (const t of targets(d, s)) if (t !== END && !ids.includes(t)) errors.push(`step '${s.id}' points to unknown step '${t}'`);
  }
  if (errors.length) return errors;
  const cycle = findCycle(d);
  return cycle ? [`workflow contains a cycle: ${cycle}`] : [];
}

function findCycle(d: Definition): string | null {
  const done = new Set<string>();
  const visit = (id: string, path: string[]): string | null => {
    if (id === END || done.has(id)) return null;
    if (path.includes(id)) return [...path, id].join(" → ");
    for (const t of targets(d, d.steps.find((s) => s.id === id)!)) {
      const found = visit(t, [...path, id]);
      if (found) return found;
    }
    done.add(id);
    return null;
  };
  for (const s of d.steps) {
    const found = visit(s.id, []);
    if (found) return found;
  }
  return null;
}

// ---- which way it would go -----------------------------------------------------------------------------------

/** The steps a run would visit if every one succeeds, what that assumed, and whether it had the agents' facts. */
export function walk(d: Definition, trigger: Json, blackboard: Json): { steps: string[]; notes: string[]; guessed: boolean } {
  const steps: string[] = [];
  const notes: string[] = [];
  let guessed = false;
  for (let id = d.steps[0].id; id !== END && steps.length <= d.steps.length; ) {
    const s = d.steps.find((x) => x.id === id)!;
    steps.push(id);
    if (s.type === "condition") {
      guessed ||= s.if!.includes("blackboard.") && !Object.keys(blackboard).length;
      id = evaluate(s.if!, { trigger, blackboard }) ? s.then! : s.else!;
      continue;
    }
    if (s.type === "approval") notes.push(`Assumes '${s.description}' is approved.`);
    id = nextOf(d, id);
  }
  return { steps, notes, guessed };
}

// ---- what changed --------------------------------------------------------------------------------------------

type Change = S["Change"];
export const same = (a: unknown, b: unknown): boolean => {
  if (!a || !b || typeof a !== "object" || typeof b !== "object") return (a ?? null) === (b ?? null);
  const keys = new Set([...Object.keys(a), ...Object.keys(b)]);
  return [...keys].every((k) => same((a as Json)[k], (b as Json)[k]));
};

function flatten(value: unknown, prefix: string): Record<string, unknown> {
  if (!obj(value) || !Object.keys(value).length || prefix.split(".").length > 2) return { [prefix]: value };
  return Object.assign({}, ...Object.entries(value).map(([k, v]) => flatten(v, `${prefix}.${k}`)));
}

function show(v: unknown): string {
  if (Array.isArray(v)) return v.map(show).join(", ");
  if (obj(v)) return Object.entries(v).filter(([, x]) => x && !(typeof x === "object" && !Object.keys(x).length)).map(([k, x]) => `${k}: ${show(x)}`).join(", ");
  return v === null || v === undefined ? "none" : String(v);
}

function compare(before: Record<string, unknown>, after: Record<string, unknown>, label: string): Change[] {
  const paths = [...new Set([...Object.keys(before), ...Object.keys(after)])].filter((p) => !same(before[p], after[p]));
  return paths.map((path) => ({ kind: "changed", path, before: before[path] ?? null, after: after[path] ?? null, summary: `${label}${path.slice(path.indexOf(".") + 1)}: ${show(before[path])} → ${show(after[path])}` }));
}

export function diff(before: unknown, after: unknown): Change[] {
  const [old, fresh] = [read(before).definition, read(after).definition];
  const changes = [...compare({ name: old.name }, { name: fresh.name }, ""), ...compare(flatten(old.trigger, "trigger"), flatten(fresh.trigger, "trigger"), "")];
  const [was, is] = [old.steps, fresh.steps].map((l) => new Map(l.map((s) => [s.id, s])));
  const kept = [old.steps, fresh.steps].map((l) => l.map((s) => s.id).filter((id) => was.has(id) && is.has(id)));
  for (const [id, s] of was) if (!is.has(id)) changes.push({ kind: "removed", path: `steps.${id}`, before: s, after: null, summary: `Removed step '${id}' (${s.type})` });
  for (const [id, s] of is) {
    const b = was.get(id);
    if (!b) {
      changes.push({ kind: "added", path: `steps.${id}`, before: null, after: s, summary: `Added step '${id}' (${s.type})` });
      continue;
    }
    const [x, y] = [b, s] as unknown as Json[];
    for (const key of new Set([...Object.keys(x), ...Object.keys(y)]))
      if (!same(x[key], y[key])) changes.push({ kind: "changed", path: `steps.${id}.${key}`, before: x[key] ?? null, after: y[key] ?? null, summary: `Step '${id}': ${key} ${show(x[key])} → ${show(y[key])}` });
    const [from, to] = kept.map((ids) => ids.indexOf(id) + 1);
    if (from !== to) changes.push({ kind: "moved", path: `steps.${id}`, before: from, after: to, summary: `Step '${id}' moved from position ${from} to ${to}` });
  }
  return [...changes, ...compare(flatten(old.policies, "policies"), flatten(fresh.policies, "policies"), "Policy ")];
}
