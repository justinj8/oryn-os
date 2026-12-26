/** Workflows: reading, changing and checking them. */
import type { S } from "@/api/client";
import type { FlowStep } from "./flow";
import type { Req, Route } from "./router";
import { DemoError, audit, db, omit, type Json, type Workflow } from "./world";

const runsOf = (id: string) => db.runs.all().filter((r) => r.detail.workflow_id === id).length;
const summary = (w: Workflow): S["WorkflowOut"] => ({ id: w.id, name: w.name, trigger_event: w.trigger_event, enabled: w.enabled, current_version: w.current_version, updated_at: w.updated_at, runs_total: runsOf(w.id) });
const detail = (w: Workflow): S["WorkflowDetail"] => ({ ...omit(w, "definitions"), runs_total: runsOf(w.id) });

function find(id: string): Workflow {
  const w = db.workflows.get(id);
  if (!w) throw new DemoError(404, "workflow not found");
  return w;
}

function toggle({ id, body }: Req) {
  const w = find(id);
  audit("workflow.toggled", "workflow", id, { enabled: w.enabled }, { enabled: !!body.enabled });
  return detail(db.workflows.put({ ...w, enabled: !!body.enabled }));
}

type Draft = { trigger?: { event?: string }; steps?: FlowStep[] };
function check({ body }: Req): S["CheckResult"] {
  const d = body.definition as (Json & Draft) | undefined;
  if (!d?.trigger?.event || !Array.isArray(d.steps)) return { errors: ["trigger: Field required"], findings: [] };
  const agents = db.agents.all().filter((x) => x.enabled).map((x) => x.key);
  const findings: S["Finding"][] = [];
  for (const step of d.steps.flatMap((x) => (x.type === "parallel" ? (x.branches ?? []) : x.type === "agent" ? [x] : [])))
    if (step.role && !agents.includes(step.role)) findings.push({ level: "warning", step_id: step.id, message: `There's no enabled ${step.role} agent, so step '${step.id}' will fail.` });
  for (const w of db.workflows.all())
    if (w.trigger_event === d.trigger.event && w.enabled && w.id !== body.workflow_id) findings.push({ level: "info", step_id: null, message: `'${w.name}' also starts on ${d.trigger.event}; both will run for every event.` });
  return { errors: [], findings };
}

export const workflowRoutes: Route[] = [
  ["GET", "/api/workflows", null, () => db.workflows.all().sort((a, b) => a.name.localeCompare(b.name)).map(summary)],
  ["POST", "/api/workflows/check", null, check],
  ["GET", "/api/workflows/:id", null, (r) => detail(find(r.id))],
  ["PATCH", "/api/workflows/:id", "admin", toggle],
];
