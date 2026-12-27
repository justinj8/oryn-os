/**
 * What a first-time visitor finds waiting, on top of the recording: scheduled tasks with their latest runs, and one
 * request of each kind for a person to decide. The runs are played through at the time they are said to have started,
 * so they behave like any other run, and look the same on every visit until someone changes them.
 */
import { seedAgents } from "./agents";
import { occurrences, windowOf, type Cadence } from "./cadence";
import { knew, type Definition } from "./flow";
import { send } from "./channels";
import { fire } from "./runs";
import { schedule, startScheduled } from "./scheduling";
import { audit, db, now, nowMs, onSeed, pretend, uuid, type Role, type Schedule } from "./world";

const MINUTE = 60_000;
const DAY = 1440 * MINUTE;
const someone = (role: Role) => db.members.all().find((m) => m.role === role)!.id;
/** The operator account sent these, so an owner or admin can decide them. */
const operator = () => someone("operator");

/** Victor Tran of Tran Auto Repair, who is in the CRM. */
const VICTOR = "+12025550135";

const PARTNER_LEADS: Definition = {
  name: "Partner lead workflow",
  trigger: { event: "lead.created", filter: { source: "partner" } },
  steps: [{ id: "qualify", type: "agent", role: "sales", goal: "Qualify the lead. If qualified, create a deal and hand off to scheduling." }],
  policies: { limits: { max_cost_usd: 0.02 } },
};

function schedules() {
  const weekly = db.workflows.all().find((w) => w.trigger_event === "schedule.weekly");
  const add = (name: string, cadence: Cadence, extra: Partial<Schedule>) => {
    const s = db.schedules.put(schedule(name, cadence, { made_by: extra.workflow_id ? null : someone("admin"), ...extra }));
    audit("schedule.created", "schedule", s.id, null, { name }, someone("admin"));
  };
  const ask = { then: "ask", retries: 0, goto: null, ask_role: "operator" };
  add("Morning invoice sweep", { kind: "daily", times: ["08:30"], weekdays: [0, 1, 2, 3, 4] }, { agent_role: "ops", goal: "Check for overdue invoices and text each customer a friendly payment reminder.", on_failure: ask });
  add("Month-end numbers", { kind: "monthly", times: ["17:00"], days_of_month: [-1] }, { agent_role: "reporting", goal: "Email the owner a summary of this month's bookings, refunds and revenue.", model: "gpt-6.1-sol", on_failure: ask });
  if (weekly) add(weekly.name, { kind: "weekly", times: ["09:00"], weekdays: [0] }, { target: "workflow", workflow_id: weekly.id });
}

function partnerWorkflow() {
  const id = uuid();
  const definition = PARTNER_LEADS as unknown as Record<string, unknown>;
  db.workflows.put({ id, name: PARTNER_LEADS.name, trigger_event: PARTNER_LEADS.trigger.event, enabled: true, current_version: 1, updated_at: now(), definition, source_text: null, versions: [{ id: uuid(), version: 1, created_at: now(), source_text: null }], definitions: { 1: definition } });
  audit("workflow.created", "workflow", id, null, { name: PARTNER_LEADS.name }, someone("owner"));
}

/** What people have taught the agents so far. Each is something the agent can be seen doing. */
const LESSONS: [agent: string, by: Role, content: string][] = [
  ["sales", "owner", "Don't book a visit for a budget under $3,000. Add them to the list to follow up later."],
  ["scheduler", "operator", "Offer three times, not one, so people can choose."],
  ["support", "admin", "When you refund someone, tell them the amount and the invoice number."],
  ["ops", "admin", "Keep payment reminders friendly, and always name the invoice."],
];
function lessons() {
  for (const [agent_key, by, content] of LESSONS) {
    db.lessons.put({ id: uuid(), agent_key, content, created_by: someone(by), created_at: now(), source_run_id: null });
    audit("agent.taught", "agent", db.agents.all().find((a) => a.key === agent_key)!.id, null, { lesson: content }, someone(by));
  }
}

/** The recorded runs were made before traces said what an agent knew, so that is worked out here. */
function recordedKnowledge() {
  for (const { spans, trigger } of db.runs.all())
    for (const s of spans.filter((x) => x.kind === "agent" && !x.input?.knew)) {
      const agent = db.agents.get(s.agent_id);
      const model = spans.find((x) => x.parent_span_id === s.id && x.kind === "llm_call")?.name;
      if (agent) s.input = { ...s.input, knew: knew(agent, model ?? agent.model, s.input?.resume ? null : { trigger: trigger ?? {} }, false, s.started_at) };
    }
}

/** The scheduled tasks' own latest runs, at the times they were due. */
function pastRuns(t: number, seed: number) {
  for (const { id } of db.schedules.all().filter((s) => (s.cadence as Cadence).kind !== "monthly")) {
    const due = occurrences(db.schedules.get(id)!.cadence as Cadence, windowOf(db.schedules.get(id)!), t - 8 * DAY, t - 60 * MINUTE);
    due.forEach((at, i) => pretend(Date.parse(at) + 2000, seed + i, () => startScheduled(db.schedules.get(id)!, at, null)));
    seed += 20;
  }
}

onSeed(() => {
  const t = nowMs();
  const before = (minutes: number, seed: number, fn: () => void) => pretend(t - minutes * MINUTE, seed, fn);
  before(68 * 1440, 1, () => {
    seedAgents();
    for (const m of db.members.all()) audit("member.joined", "user", m.id, null, { role: m.role }, m.id);
    schedules();
    partnerWorkflow();
  });
  before(66 * 1440, 6, lessons);
  recordedKnowledge();
  pastRuns(t, 100);

  // A discount over the policy, a question only a person can answer, a text that wouldn't send, a spending limit.
  before(12, 2, () => fire("lead.created", { name: "Maya Chen", email: "maya.chen@example.com", phone: "+12025550148", company: "Chen Residence", need: "heat pump install", budget_usd: 9600, requested_discount_pct: 15, source: "web" }, operator()));
  before(26, 3, () => fire("ticket.created", { name: "Nina Alvarez", email: "nina.alvarez@example.com", subject: "Refund", body: "I was charged twice for my tune-up. Please refund $95 on INV-1043" }, operator()));
  before(40, 4, () => startScheduled(db.schedules.all().find((s) => s.name === "Morning invoice sweep")!, null, operator(), { down: "messaging.send_sms" }));
  // A customer the agent couldn't help any further: they wrote twice, and wait for a person.
  const texts = (minutes: number, seed: number, words: string) => before(minutes, seed, () => void send("sms", VICTOR, words, uuid(), { phone: VICTOR }, null));
  texts(21, 7, "My furnace has started rattling. Is that a problem?");
  texts(17, 8, "The panels are all tight and it still rattles. Can I speak to someone today, please?");
  before(8, 5, () => fire("lead.created", { name: "Hannah Brooks", email: "hannah.brooks@example.com", phone: "+12025550173", company: "Brooks Hardware", need: "rooftop unit replacement", budget_usd: 14500, source: "partner", preferred_time: "morning" }, operator()));
});
