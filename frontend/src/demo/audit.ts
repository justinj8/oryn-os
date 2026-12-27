/** The audit log: who did what, in words (backend/oryn/core/audit_words.py) and a page at a time. */
import type { S } from "@/api/client";
import type { Query, Route } from "./router";
import { DemoError, db, type Entry, type Json } from "./world";

type Words = (name: string, before: Json, after: Json) => string;

/** What to call something whose name is gone. */
const THINGS: Record<string, string> = { agent: "an agent", agent_test: "a test", api_key: "an API key", approval: "a request", connector: "a connection", member: "someone", schedule: "a schedule", workflow: "a workflow" };
const FIELDS: Record<string, string> = { system_prompt: "instructions", tool_globs: "tools", min_role: "minimum role", monthly_budget: "budget" };

const role = (facts: Json) => `${/^[aeiou]/.test(String(facts.role)) ? "an" : "a"} ${facts.role}`;
const said = (facts: Json) => (facts.comment ? `, saying “${facts.comment}”` : "");
function changed(name: string, after: Json): string {
  const fields = Object.keys(after).map((f) => FIELDS[f] ?? f.replace(/_/g, " "));
  if (!fields.length) return `changed ${name}`;
  const listed = fields.length === 1 ? fields[0] : `${fields.slice(0, -1).join(", ")} and ${fields[fields.length - 1]}`;
  return `changed ${name}'s ${listed}`;
}

const CHOSE: Record<string, string> = { retry: "chose to try again", skip: "chose to skip the step", stop: "chose to stop the run" };
/** What a person did with a request: only a yes or no to an action or a step is "approving" it. */
function decided(name: string, after: Json, yes: boolean): string {
  const { answer, choice, edited_args } = (after.response ?? {}) as { answer?: string; choice?: string; edited_args?: Json };
  const did = answer
    ? `answered “${name}”: “${answer}”`
    : choice && CHOSE[choice]
      ? `${CHOSE[choice]} after “${name}”`
      : after.kind === "budget"
        ? `${yes ? "allowed more" : CHOSE.stop} after “${name}”`
        : after.kind === "question"
          ? `left it to the agent: “${name}”`
          : yes
            ? `approved “${name}”${edited_args ? " with changes" : ""}`
            : `turned down “${name}”`;
  return did + said(after);
}

const WORDS: Record<string, Words> = {
  "agent.created": (n) => `created the agent ${n}`,
  "agent.updated": (n, _, a) => changed(n, a),
  "agent.deleted": (n) => `deleted the agent ${n}`,
  "agent.restored": (n, _, a) => `put ${n} back to version ${a.version}`,
  "agent.practiced": (n, _, a) => `asked ${n} to practice: “${a.goal}”`,
  "agent.taught": (n, _, a) => `taught ${n}: “${a.lesson}”`,
  "agent.lesson_changed": (n, _, a) => `reworded something ${n} was taught: “${a.lesson}”`,
  "agent.lesson_removed": (n, b) => `removed something ${n} was taught: “${b.lesson}”`,
  "agent.paused": (n, _, a) => `paused ${n}${a.reason ? `: “${a.reason}”` : ""}`,
  "agent.resumed": (n) => `resumed ${n}`,
  "agent_test.created": (n) => `added the test ${n}`,
  "agent_test.updated": (n) => `changed the test ${n}`,
  "agent_test.deleted": (n) => `deleted the test ${n}`,
  "agent_test.ran": (n, _, a) => `ran ${n}'s tests (${a.tests})`,
  "api_key.created": (n) => `created the API key ${n}`,
  "api_key.revoked": (n) => `revoked the API key ${n}`,
  "approval.approved": (n, _, a) => decided(n, a, true),
  "approval.rejected": (n, _, a) => decided(n, a, false),
  "calendar.blocked": (_, __, a) => `blocked out time: ${a.title}`,
  "calendar.unblocked": (_, b) => `freed up time: ${b.title}`,
  "connector.updated": (n) => `changed the settings of ${n}`,
  "customer.replied": (_, __, a) => `replied to a customer: “${a.text}”`,
  "customer.handed_back": (_, __, a) => `handed a customer back to the agent${said(a)}`,
  "customer.closed": (_, __, a) => `finished with a customer who was waiting${said(a)}`,
  "invite.created": (_, __, a) => `invited ${a.email} as ${role(a)}`,
  "invite.revoked": (_, b) => `withdrew the invite for ${b.email}`,
  "member.joined": (_, __, a) => `joined as ${role(a)}`,
  "member.removed": (n) => `removed ${n}`,
  "member.role_changed": (n, b, a) => `changed ${n} from ${b.role} to ${a.role}`,
  "memory.deleted": (_, b) => (b.content ? `deleted a memory: “${b.content}”` : "deleted a memory"),
  "password.changed": () => "changed their password",
  "run.cancel_requested": (n) => `cancelled the run ${n}`,
  "run.rerun": (n) => `ran ${n} again`,
  "schedule.created": (n) => `created the schedule ${n}`,
  "schedule.updated": (n, _, a) => changed(n, a),
  "schedule.deleted": (n) => `deleted the schedule ${n}`,
  "schedule.paused": (n) => `paused the schedule ${n}`,
  "schedule.resumed": (n) => `resumed the schedule ${n}`,
  "schedule.run_now": (n) => `ran ${n} straight away`,
  "schedule.skipped": (n) => `skipped one run of ${n}`,
  "schedule.unskipped": (n) => `put back a skipped run of ${n}`,
  "workflow.created": (n) => `created the workflow ${n}`,
  "workflow.versioned": (n, _, a) => `saved version ${a.version} of ${n}`,
  "workflow.rolled_back": (n, _, a) => `put ${n} back to version ${a.restored}`,
  "workflow.rehearsed": (n) => `rehearsed the workflow ${n}`,
  "workflow.archived": (n) => `archived the workflow ${n}`,
  "workflow.restored": (n) => `brought back the workflow ${n}`,
  "workflow.toggled": (n, _, a) => `turned ${a.enabled ? "on" : "off"} ${n}`,
};

const person = (id: string | null) => db.members.get(id)?.name;
/** What the thing an entry is about is called now, if it still exists. */
const NAMES: Record<string, (id: string | null) => string | undefined> = {
  agent: (id) => db.agents.get(id)?.name,
  agent_test: (id) => db.tests.get(id)?.name,
  api_key: (id) => db.keys.get(id)?.name,
  approval: (id) => db.approvals.get(id)?.description,
  connector: (id) => db.connectors.get(id)?.name,
  run: (id) => db.runs.get(id)?.detail.title,
  schedule: (id) => db.schedules.get(id)?.name,
  user: person,
  workflow: (id) => db.workflows.get(id)?.name,
};

function describe({ action, target_type, target_id, before, after }: Entry): string {
  const [b, a] = [before ?? {}, after ?? {}];
  const name = NAMES[target_type]?.(target_id) ?? ((b.name ?? a.name) as string | undefined);
  const words = WORDS[action];
  if (words) return words(name ?? THINGS[action.split(".")[0]] ?? "it", b, a);
  const plain = action.replace(/[._]/g, " ");
  return name ? `${plain}: ${name}` : plain;
}

const ABOUT: Record<S["AuditAbout"], string[]> = {
  people: ["member", "invite", "password"],
  approvals: ["approval", "customer"],
  agents: ["agent", "agent_test", "memory"],
  workflows: ["workflow", "schedule", "calendar"],
  runs: ["run"],
  connections: ["api_key", "mcp", "connector"],
};

function page({ about, who, cursor, limit }: Query): S["AuditPage"] {
  const kinds = about ? ABOUT[about as S["AuditAbout"]] : null;
  if (about && !kinds) throw new DemoError(422, `there's nothing in the log about '${about}'`);
  const place = (e: Entry) => `${e.created_at}_${e.id}`;
  const rows = db.audit
    .all()
    .filter((e) => (!kinds || kinds.includes(e.action.split(".")[0])) && (!who || e.actor_user_id === who) && (!cursor || place(e) < String(cursor)))
    .sort((a, b) => place(b).localeCompare(place(a)));
  const items = rows.slice(0, Number(limit ?? 50));
  return {
    items: items.map((e) => ({ ...e, who: e.actor_user_id ? (person(e.actor_user_id) ?? "Someone") : "Another system", what: describe(e), actor_api_key_id: null })),
    next_cursor: rows.length > items.length ? place(items[items.length - 1]) : null,
  };
}

export const auditRoutes: Route[] = [["GET", "/api/audit", "admin", (r) => page(r.query)]];
