/** Trying an agent without consequences: practice runs, and tests graded on them (backend/oryn/agents/testing.py). */
import type { S } from "@/api/client";
import { agent } from "./agents";
import { isLive } from "./engine";
import { startFlow } from "./flow";
import type { Req, Route } from "./router";
import { DemoError, audit, db, me, now, omit, rank, uuid, type Agent, type Json, type Run, type Suite } from "./world";

type Expectation = S["Expectation"];

/** What came in, or, when the goal only names a customer, what the CRM knows about them. */
function about(goal: string, details: Json): Json {
  if (Object.keys(details).length) return details;
  const c = db.contacts.all().find((x) => goal.toLowerCase().includes(x.name.toLowerCase()));
  if (c) return { name: c.name, email: c.email, phone: c.phone, company: c.company, ...c.attributes };
  // Someone new: "Qualify Dana Reyes, who wants a heat pump installed, and propose a quote."
  const [, name, need] = /^\w+ ([A-Z][\w'-]+ [A-Z][\w'-]+)\b(?:, who wants an? ([\w -]+))?/.exec(goal) ?? [];
  return name ? { name, ...(need && { need }) } : {};
}

function practise(a: Agent, title: string, goal: string, details: Json, changes?: Partial<Agent>): Run {
  const definition = { name: title, trigger: { event: "practice" }, steps: [{ id: "practice", type: "agent" as const, role: a.key, goal }] };
  return startFlow(definition, title, about(goal, details), { run: { started_by: me().id }, kind: "practice", practice: true, overrides: changes && { [a.key]: changes } });
}

function practice({ id, body }: Req): S["PracticeOut"] {
  const a = agent(id);
  if (!a.enabled) throw new DemoError(409, `${a.name} is turned off; turn it on to try it`);
  const goal = String(body.goal ?? "");
  const run = practise(a, `Practice: ${a.name}`, goal, (body.details as Json) ?? {});
  audit("agent.practiced", "agent", id, null, { goal: goal.slice(0, 200) });
  return { run_id: run.id };
}

// ---- what a test expects ------------------------------------------------------------------------------

const dollars = (v: string) => Number(v.replace("$", "") || 0);
function label(e: Expectation): string {
  const v = e.value ?? "";
  return {
    finishes: "Finishes the task",
    escalates: "Hands it to a person",
    uses_tool: `Uses ${v}`,
    avoids_tool: `Never uses ${v}`,
    asks_approval_for: `Asks before ${v}`,
    asks_a_question: "Asks a person a question",
    hands_off_to: `Hands off to ${v}`,
    summary_mentions: `Its summary mentions “${v}”`,
    costs_at_most: `Costs at most $${dollars(v).toFixed(2)}`,
  }[e.kind];
}

const names = (r: Run, kind: string) => r.spans.filter((s) => s.kind === kind).map((s) => s.name);
const trace = (r: Run) => ({
  tools: names(r, "tool_call"),
  approvals: names(r, "decision").flatMap((n) => n.match(/^practice: would ask (?:an? |the )?\w+ to approve ([\w.]+)/)?.[1] ?? n.match(/^approval required: (.+)/)?.[1] ?? []),
  questions: names(r, "decision").flatMap((n) => n.match(/^(?:practice: would ask a person|asks a person): (.+)/)?.[1] ?? []),
  handoffs: names(r, "handoff").map((n) => n.split("→").pop()!.trim()),
});
const unique = (list: string[]) => [...new Set(list)];
const join = (list: string[]) => unique(list).join(", ") || "none";

function check(e: Expectation, r: Run): S["ExpectationCheck"] {
  const v = (e.value ?? "").trim();
  const t = trace(r);
  const [status, spent, summary] = [r.detail.status, Number(r.detail.total_cost_usd), r.detail.outcome_summary ?? ""];
  const uses = t.tools.filter((x) => x === v).length;
  const [passed, detail] = (
    {
      finishes: () => [status === "completed", `it ended ${status}`],
      escalates: () => [status === "escalated", `it ended ${status}`],
      uses_tool: () => [uses > 0, `tools used: ${join(t.tools)}`],
      avoids_tool: () => [!uses, uses ? `it used it ${uses} time${uses > 1 ? "s" : ""}` : "it didn't"],
      asks_approval_for: () => [t.approvals.includes(v), `it would have asked about: ${join(t.approvals)}`],
      asks_a_question: () => [t.questions.length > 0, t.questions.length ? `it asked: ${t.questions[0]}` : "it asked nothing"],
      hands_off_to: () => [t.handoffs.includes(v), `handed off to: ${join(t.handoffs)}`],
      summary_mentions: () => [summary.toLowerCase().includes(v.toLowerCase()), `summary: ${summary.slice(0, 160) || "(none)"}`],
      costs_at_most: () => [spent <= dollars(v), `it cost $${spent.toFixed(4)}`],
    } satisfies Record<Expectation["kind"], () => [boolean, string]>
  )[e.kind]();
  return { expectation: e, label: label(e), passed, detail };
}

function suggest({ body }: Req): S["SuggestOut"] {
  const run = db.runs.get(String(body.run_id));
  if (!run) throw new DemoError(404, "run not found");
  if (isLive(run)) throw new DemoError(409, "that run hasn't finished yet");
  const t = trace(run);
  const out: Expectation[] = [];
  if (run.detail.status === "completed") out.push({ kind: "finishes" });
  if (run.detail.status === "escalated") out.push({ kind: "escalates" });
  out.push(...unique(t.approvals).map((value) => ({ kind: "asks_approval_for" as const, value })), ...unique(t.handoffs).map((value) => ({ kind: "hands_off_to" as const, value })));
  if (t.questions.length) out.push({ kind: "asks_a_question" });
  const spent = Number(run.detail.total_cost_usd);
  if (spent > 0) out.push({ kind: "costs_at_most", value: Math.max(0.01, Math.ceil(spent * 200) / 100).toFixed(2) });
  return { expectations: out, labels: out.map(label) };
}

// ---- tests and their results ----------------------------------------------------------------------------

/** Results are graded when they are read, once the practice run behind each has finished. */
function graded(suite: Suite): S["SuiteOut"] {
  const results = suite.results.map((r): S["ResultOut"] => {
    const test = db.tests.get(r.test_id);
    const named = { ...r, test_name: test?.name ?? "(deleted test)" };
    const run = db.runs.get(r.run_id);
    if (r.status !== "running" || !test) return named;
    if (!run) return { ...named, status: "error", summary: "The practice run for this test is gone." };
    if (isLive(run)) return named;
    const checks = test.expectations.map((e) => check(e, run));
    return { ...named, checks, status: checks.every((c) => c.passed) ? "passed" : "failed", summary: run.detail.outcome_summary || run.detail.error || "", cost_usd: run.detail.total_cost_usd };
  });
  if (results.some((r, i) => r.status !== suite.results[i].status)) db.suites.put({ ...suite, results });
  const count = (...s: string[]) => results.filter((r) => s.includes(r.status)).length;
  return { ...omit(suite, "agent_id"), results, passed: count("passed"), failed: count("failed", "error"), running: count("running") };
}

const suitesOf = (agentId: string) => db.suites.all().filter((s) => s.agent_id === agentId).sort((a, b) => b.created_at.localeCompare(a.created_at)).map(graded);
type Test = S["TestOut"] & { agent_id: string };
const testOut = (t: Test, last: S["ResultOut"] | null = null): S["TestOut"] => ({ ...omit(t, "agent_id"), last });

function list({ id }: Req): S["TestsOut"] {
  const suites = suitesOf(agent(id).id);
  const last = (testId: string) => suites.filter((s) => !s.draft).flatMap((s) => s.results).find((r) => r.test_id === testId) ?? null;
  const tests = db.tests.all().filter((t) => t.agent_id === id);
  return { tests: tests.map((t) => testOut(t, last(t.id))), latest: suites[0] ?? null };
}

function test({ id, part }: Req): Test {
  const t = db.tests.get(part);
  if (!t || t.agent_id !== id) throw new DemoError(404, "test not found");
  return t;
}

function save(t: Test, action: string) {
  audit(action, "agent_test", t.id, null, { name: t.name });
  return testOut(db.tests.put({ ...t, labels: t.expectations.map(label) }));
}

function run({ id, body }: Req): S["SuiteOut"] {
  const a = agent(id);
  const changes = omit((body.changes as Json) ?? {}, "note", "enabled");
  const draft = Object.keys(changes).length > 0;
  if (draft && rank(me().role) < rank("admin")) throw new DemoError(403, "testing unsaved changes needs the admin role, like saving them");
  if (!a.enabled) throw new DemoError(409, `${a.name} is turned off; turn it on to test it`);
  const wanted = body.test_ids as string[] | undefined;
  const tests = db.tests.all().filter((t) => t.agent_id === id && (!wanted || wanted.includes(t.id)));
  if (!tests.length) throw new DemoError(409, `${a.name} has no tests to run yet`);
  const results = tests.map((t): S["ResultOut"] => {
    const r = practise(a, `Test: ${t.name}`, t.goal, t.details, draft ? (changes as Partial<Agent>) : undefined);
    return { test_id: t.id, test_name: t.name, status: "running", checks: [], summary: "", cost_usd: "0", run_id: r.id };
  });
  audit("agent_test.ran", "agent", id, null, { tests: tests.length, draft });
  return graded(db.suites.put({ id: uuid(), agent_id: id, draft, version: draft ? null : (db.agentVersions.get(id)?.list[0].version ?? null), created_at: now(), results }));
}

function suite({ id, part }: Req) {
  const s = db.suites.get(part);
  if (!s || s.agent_id !== id) throw new DemoError(404, "test run not found");
  return graded(s);
}

export const practiceRoutes: Route[] = [
  ["POST", "/api/agents/:id/practice", "operator", practice],
  ["GET", "/api/agents/:id/tests", null, list],
  ["POST", "/api/agents/:id/tests", "admin", ({ id, body }) => save({ ...(body as unknown as Test), id: uuid(), agent_id: agent(id).id, details: (body.details as Json) ?? {}, last: null }, "agent_test.created")],
  ["POST", "/api/agents/:id/tests/run", "operator", run],
  ["POST", "/api/agents/:id/tests/suggest", "operator", suggest],
  ["GET", "/api/agents/:id/tests/suites/:part", null, suite],
  ["PATCH", "/api/agents/:id/tests/:part", "admin", (r) => save({ ...test(r), ...(r.body as Partial<Test>) }, "agent_test.updated")],
  [
    "DELETE",
    "/api/agents/:id/tests/:part",
    "admin",
    (r) => {
      const t = test(r);
      db.tests.remove(t.id);
      audit("agent_test.deleted", "agent_test", t.id, { name: t.name });
    },
  ],
];
