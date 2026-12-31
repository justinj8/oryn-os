# Architecture

Oryn OS has five moving parts: an **API** (FastAPI), a **worker** (Temporal workflows and activities,
LangGraph agents), **Temporal** (durable execution), **Postgres** (data, row-level security, pgvector
memory) and **Redis** (live events). The React dashboard talks to the API over REST and server-sent
events.

## Components

| Component | Responsibility | Where |
|---|---|---|
| API | Auth (JWT, API keys), tenant context, RBAC, event ingest, channel webhooks, approvals, metrics, SSE | `backend/oryn/api/` |
| Run workflow | Interprets a pinned workflow definition: agent steps, conditions, approval gates, waits, notifications, parallel steps; handoffs; per-step failure policies; run-wide limits; compensation | `backend/oryn/orchestration/run_workflow.py` |
| Conversation workflow | One long-lived workflow per customer conversation; each message is a Temporal Update that returns the reply | `backend/oryn/orchestration/conversation_workflow.py` |
| Schedule workflow | One per scheduled task: plans the next run in an activity, sleeps, starts the run as an abandoned child; stops when its generation is stale | `backend/oryn/orchestration/schedule_workflow.py`, `backend/oryn/services/schedules.py` |
| MCP action workflow | A side-effecting tool call from an external MCP client, held for approval | `backend/oryn/orchestration/mcp_action_workflow.py` |
| Activities | Every side effect: agent steps, approvals, idempotent action execution, notifications, outcomes, compensation | `backend/oryn/orchestration/activities.py` |
| Agent loop | LangGraph state machine (think → act) with approval interception, questions for a person, repeat detection, handoffs, memory, and budget and iteration caps that pause rather than end | `backend/oryn/agents/graph.py`, `backend/oryn/agents/runner.py` |
| LLM providers | A model catalog; Claude (Anthropic SDK), OpenAI / xAI / open-weight models (one OpenAI-compatible adapter) and the offline Replay provider behind one interface, routed per model | `backend/oryn/llm/` |
| Scheduling | A pure cadence engine (interval, daily, weekly, monthly, once, cron; time zones and DST) shared by the scheduler and the calendar | `backend/oryn/scheduling/cadence.py` |
| Tool registry | Typed tools with risk level, side-effect flag and money fields | `backend/oryn/tools/` |
| Policies | Approval policy, escalation ladder and approve-with-edits rules (pure functions) | `backend/oryn/policies/` |
| Connectors | CRM, Calendar, Billing, Messaging, Database, Docs interfaces; sandbox, Twilio, SMTP implementations | `backend/oryn/connectors/` |
| Workflow DSL | Validated JSON definition and a safe condition language | `backend/oryn/workflows/` |
| Builder | Natural language → workflow definition; check before saving, path preview over recent events, version diff | `backend/oryn/builder/` |
| Observability | Span recorder, Redis event bus, SSE endpoint | `backend/oryn/observability/`, `backend/oryn/api/routes/events.py` |

## Data model

Global tables: `tenants`, `users`. Everything else carries `tenant_id` and an RLS policy:
`memberships`, `api_keys`, `audit_log`, `connectors`, `agents`, `workflows`, `workflow_versions`
(immutable; runs pin a version), `events` (unique per idempotency key), `runs`, `spans` (the execution
trace), `approvals` (typed human requests: action, gate, question, failure, budget, customer), `agent_threads` (an agent step's conversation, so it can resume after approval),
`memories` (pgvector), `outcomes` (business impact), `conversations`, and the sandbox world
(`sb_contacts`, `sb_deals`, `sb_calendar_events`, `sb_messages`, `sb_invoices`, `sb_tickets`,
`sb_documents`, `sb_action_log` for idempotency).

## Key flows

### Event → run
`ingest_event` (`backend/oryn/services/ingest.py`) inserts the event with `ON CONFLICT DO NOTHING` on
`(tenant_id, idempotency_key)`. A duplicate delivery returns the runs the first delivery started. For
each enabled workflow whose trigger and filter match, it creates a `runs` row and, after the commit,
starts `OrynRunWorkflow` with id `{tenant}:{workflow}:{event}` and a reject-duplicate policy, so even a
race can only start one run.

### Agent step
`run_agent_step` opens one tenant-scoped transaction, builds the connector set, and runs the LangGraph
loop. The thread is loaded from `agent_threads`, so a step resumed after an approval continues the same
conversation. Transient tool errors fail the step, and Temporal retries it from a clean transaction;
permanent errors go back to the model as tool results. Spans are written on a separate connection pool
in their own short transactions, so the trace survives even when the step rolls back.

A step runs again after a failure, so whatever reaches a customer is keyed to be found: a text or email by
run, step, recipient and which one it is, and a booking by its slot, which an exclusion constraint lets only
one customer have. Each model call has a time limit; past it, the agent's backup model answers.

### What an agent knows
Its system prompt holds its instructions, its lessons and the business's name. Lessons are rows in `memories`
with `kind = "lesson"`, written by people (`/api/agents/{id}/lessons`), at most 30 an agent. What it
remembers about the run's customer goes in the step's first message, and each message says the day and time
where the business is, by the run's own clock, so the prompt stays the same between calls and can be cached.
The agent's span records all of it under `input.knew`, which the trace shows as "What it knew".

### Making and trying agents
Each agent has a `key` (what workflows, schedules and hand-offs name) and a `role`, which now means what
it's built on: its starting tools and which Replay script plays it offline. The five built-ins have
`key == role`. The runner looks agents up by key and tells each one its enabled teammates; a hand-off
to anyone else goes back to the model as a tool error. `POST /api/agents/draft` turns a description into
a reviewable draft (keyword rules over templates offline, a model when live). Every settings change
that changes something is a row in `agent_versions`. `POST /api/agents/{id}/practice` starts an
`OrynRunWorkflow` with one agent step and `practice=True`: reads run for real, side-effecting tools return
simulated results, would-be approvals and questions become decision spans, and the run (`kind =
"practice"`) is left out of metrics and the run list. See [ADR 0007](adr/0007-agent-keys-and-practice-runs.md).

### Who hears what an agent says
In a conversation the reply an agent finishes with goes to the customer. In a workflow nobody is there to read it, so an
agent working on a ticket writes to the customer with its messaging tools, and its instructions say so. The built-in
Support agent can send email for this. A note left with a decision goes to the agent, which may pass it on; the page says so.

### Agent tests
An agent's tests (`agent_tests`) are a goal, what came in, and expectations. `POST
/api/agents/{id}/tests/run` creates a suite and one practice run per test; `changes`, when given, travel
as `RunInput.agent_overrides` and are applied by the runner to a detached copy of the agent, so the
saved settings are never touched. Results are graded from each run's trace the first time they're read
after the run finishes (`oryn/agents/testing.py`). See [ADR 0008](adr/0008-agent-tests-graded-from-traces.md).

### Approval
When the loop proposes a side-effecting tool, `evaluate_approval` decides. If a human is needed, the step
ends with a `PendingAction`. The workflow calls `run_approval_loop`, which records the approval and waits
on a condition with a timeout. A human decision arrives as a signal, after the API has atomically flipped
the row from `pending`. Approved actions run in
`execute_action` with the step's idempotency key; the agent then resumes with the outcome.

When nobody decides, the request moves up the role ladder, and one rule holds
(`backend/oryn/policies/escalation.py`): **nothing is turned down before the last people asked have had at
least a day to see it**, counted from when it reached them (`policies.escalation.final_wait_seconds`, 86,400 by
default). After that a request with a safe answer takes it. One without, such as an agent's question or a customer
waiting, is never answered by a timer and has no `expires_at`. Runs already waiting when this rule arrived finish by
the one they started with.

### When an agent can't finish: the operator loop
Every moment that needs a person is a typed request in the same queue (see
[ADR 0005](adr/0005-ask-dont-die.md)), decided through `services/approvals.py`, which accepts only the
fields that fit the kind:

| Kind | Raised by | A person can | If nobody answers |
|---|---|---|---|
| `action` | a side-effecting tool over policy | approve (optionally **with edits**), reject | rejected |
| `gate` | an `approval` step | approve, reject | rejected; the run stops |
| `question` | `control.ask_human` | answer (suggested answers offered), dismiss | it stays open; only a person dismissing it lets the agent continue on its own judgment |
| `failure` | a step whose `on_failure` is `ask` | retry with a note, skip, stop | stopped |
| `budget` | a per-step cap, or `policies.limits.max_cost_usd` | allow more, stop | stopped |
| `customer` | a chat its agent can't handle, or whose agent is paused | reply, hand the chat back, close it as done | it stays open, and more people hear about it |

Edits keep the same record (identifiers are locked, nothing can be added), must pass the tool's schema,
and are re-checked against the approval policy for the editor's role. Retried steps run in a fresh thread
(`step#2`) whose first message lists how every earlier attempt ended, what each one already did, and the notes people
left when they asked for another try.

### Hearing about a request
`services/alerts.py` emails the people who can decide a request (`services/decision_rules.py`) when it's made and
when it moves up. The two activities that write those changes ask it to, so there are no extra workflow commands.
Who is told is worked out from what is waiting, and each email is noted in `sb_action_log` under
`alert:<request>:<rung>:<person>` before it goes, so a retried activity doesn't send it again. If the worker dies
between the note and the email, or the mail server fails, a loop in the worker tries again within a few minutes.
A mail server that is slow or down never holds up or fails the work.

- Each person chooses, per workspace (`memberships.alerts`, `/api/me/alerts`): `reaches_me`, the default, is one
  email when nobody in a role below theirs can decide it, or none of them has answered a waiting customer; `every` is
  each request they can decide, at each rung; `never`. The default keeps an owner with a team out of everyday
  approvals, and tells an owner on their own at once.
- After an email, what comes in for the next five minutes goes out as one, unless something is about to run out.
- The subject names the workspace and the kind of request, never the customer. In the text, nothing an
  agent or a customer wrote can be clicked, except an email address: links are taken out, and a bare `example.com`
  gets a space after its dot, because mail programs would make a link of it.
- Seeded history, practice runs and made-up traffic email nobody, and neither does anything without `SMTP_URL`.

### Building a workflow
The builder compiles a description (offline grammar, or Claude), then `POST /api/workflows/check` reports
blocking errors and findings that are valid but probably unintended: a step nothing leads to, an agent
that doesn't exist or is turned off, an approval nobody in the workspace can give, a second workflow on the same
trigger, a cost limit below what recent runs cost, an approval nothing follows, a message that can't arrive, a
condition no recent event could meet. Both return the workflow **read back in sentences** made from the definition
alone (`builder/explain.py`), so a misreading shows up as a sentence nobody asked for. Whatever a draft leaves out
of the request is listed in `left_out`, and the page then saves only with "Save without these". `POST /api/workflows/preview` walks the definition over
recent real events and the facts their runs recorded, without starting anything. Versions are immutable;
`/diff` compares any two and `/rollback` makes an old one current again as a new version. In the
builder, any step can also be edited on the diagram; the edits are plain changes to the definition
(`frontend/src/components/workflow/edit.ts` keeps links right on rename, insert and delete), checked with
`/check` as they're made and saved as a new version. Unsaved work stays in the browser until it's saved or
discarded. Archiving a workflow (`workflows.archived_at`) turns it off and takes it out of the list; its versions
and runs stay.

### Rehearsing a workflow
`POST /api/workflows/rehearse` (a definition as it stands) and `/api/workflows/{id}/rehearse` (its current
version) run the real `OrynRunWorkflow` on an example with `practice=True`: messages are written down, waits
skipped, and anyone who'd be asked "answers" with the choice made up front (`if_asked`). Every activity that
could reach somebody also checks the run's own kind, so a missing flag can't send anything.
`/rehearse/example` invents the example from the trigger, the conditions and the shape of recent events, and
offers past events to pick from. `GET /api/workflows/rehearsals/{run_id}` reads the trace back step by step while
it runs (`builder/rehearsal_result.py`): problems first, then what every step would have done, then what a
rehearsal can't tell. The run points at no workflow or event and appears in no list or number. See
[ADR 0009](adr/0009-rehearsals.md), which says for each activity why it's safe.

### Scheduled tasks and the calendar
A task is a `schedules` row: a target (a workflow with a trigger payload, or an agent with a goal), a
cadence and its options. Saving it starts `OrynScheduleWorkflow` (id `schedule:<tenant>:<task>`), which
loops: `plan_schedule` (activity) works out the next occurrence after skips, window, max runs and jitter;
the workflow sleeps until then; `prepare_scheduled_run` (activity) creates the run row (and event)
idempotently per occurrence, honouring overlap, catch-up and "ask a person first" (a gate step in front
of the run); the workflow starts the run as a child with `ABANDON`. Every edit bumps `generation` and
restarts the scheduler, so an old timer can't fire. A workflow that names its days and times gets a task of its
own, which follows new versions until a person changes its timetable. While a workflow is off its task keeps
time but starts nothing (`workflow_off`), so turning it back on picks up at the next occurrence. The worker re-starts missing schedulers on boot.
`GET /api/calendar` merges the same occurrences with past scheduled runs, bookings and blocks, runs
whose wait step is sleeping (`runs.wake_at`) and pending request deadlines.

### Conversation turn
The chat API or a Twilio webhook calls `send_message`, which starts the conversation workflow if needed
(`USE_EXISTING` conflict policy) and sends a Temporal **Update**. The update handler runs one agent turn
and returns the reply synchronously. A pending approval returns a holding reply immediately; the
follow-up is delivered over the channel when the decision comes in. A caller has hung up by then, so they are told that
someone will call, and the decision opens a request to call them with what to say. A reply that can't be delivered
becomes a request too: it says what the customer was going to be told and why it didn't reach them.

A chat starts its history over after 50 messages, but not while someone is deciding something for it. While a person
has the chat it waits for them, up to 500 messages.

### A person takes over a chat
Why it works this way: [ADR 0010](adr/0010-a-person-takes-the-chat.md).

When a chat needs a person, `flag_for_human` opens one `customer` request for it (`services/handovers.py`) and answers
`held`. Only then does the workflow hold the chat: the agent stays quiet, the customer hears once that a person will
reply, and what they write is stored and shown in the request. An idle chat doesn't end while someone owes a reply.
A person's reply (`services/replies.py`) is a Temporal Update with an id made by their browser, so sending it twice
delivers it once; it goes out on the customer's channel and is kept in the transcript under the person's name. Handing
the chat back tells the agent what was said meanwhile, and the person's note, as a `<team_update>`
(`agents/pairing.py`) rather than as the customer's words. Only the step that picks the chat up is asked to act on the
note; later ones are told that it was dealt with. If the chat ends first, the request closes with the reason. A message
that meets the chat closing opens a new one, and nobody can close it within five seconds of the customer writing.
A phone call can't be answered by typing, so its request offers the number to call back.

### Pausing an agent
An operator can stop one agent without turning it off (`agents.paused_at`, `services/pausing.py`). The agent finishes
the model call it is in and stops before its next action. Its step then returns `paused`, and the run waits, shown as
an open `wait` span and "Waiting for Sales to be resumed.", until resuming signals every waiting run. The recovery loop
repeats that signal each minute, in case one was lost. A chat is never left waiting: it goes to a person. Actions a
person has approved still run, practice still works, and a schedule keeps at most one run waiting.

## Failure handling

| Failure | Behavior |
|---|---|
| Duplicate webhook | Same event row, same runs; Twilio duplicates reuse the conversation's stored reply |
| Transient connector error, rate limit | Step fails and Temporal retries with backoff (rate limits wait longer); a retry span is recorded and the crashed attempt's spans are marked interrupted |
| Permanent connector error | Shown to the model as a tool result; repeated failures escalate to a human |
| Approved action fails permanently | The agent gets the error as the action's result, and explains it, tries another way or gives up; the step's `on_failure` policy decides what a failed step means |
| A run fails or is cancelled | Its bookings are cancelled; what else it did stays done. A cancelled run stops before its next step, agent call or retry of a failed step, and its summary says what it had already done |
| Worker crash | Temporal replays the workflow on another worker; side effects are idempotent, and an agent step that was already saved isn't run again; `scripts/chaos.sh` demonstrates it |
| Agent repeats itself | The 3rd identical call isn't executed and the agent is told to change course; the 5th ends the step as stuck, and the step's failure policy decides |
| Agent overspends | 8-iteration cap and per-agent token and dollar budget pause the step; a person allows more (same thread continues) or stops it. `policies.limits` caps the run's spend and agent steps; handoff depth is limited to 3 |
| A step fails or escalates | Its `on_failure` policy: automatic retries (fresh thread, told what was already done), then stop, skip, jump to a fallback step, or ask a person to retry (with a note), skip or stop |
| A parallel branch stops the run | The other branches are cancelled. Ending a run, however it ends, withdraws every request it still had open, and a step that is still going can't open another |
| A reply to a customer can't be delivered | A person is asked to contact them another way. An address refused for good is tried once |
| Nobody answers a request | Escalates operator → admin → owner with doubling timeouts. The last people asked get at least a day, then it takes the safe default: reject the action, or stop. A question or a waiting customer stays open until a person deals with it |
| The mail server is down | Requests are made and escalated as usual; the emails about them are tried again every few minutes while they wait. An address that is refused for good is tried once |

## Security

- Tenant isolation is enforced by Postgres RLS (`FORCE ROW LEVEL SECURITY`); the runtime role has no
  `BYPASSRLS`. The legitimate cross-tenant lookups (a user's memberships at login, API key and invite
  resolution) are narrow `SECURITY DEFINER` functions.
- Passwords use argon2; API keys and invite links are stored as SHA-256 hashes and shown once. Wrong passwords are
  counted in Redis per person and place; if Redis is down, sign-in still works and the log says the limit is off.
- A signed-in token stops working when its password changes. Membership is read on every request, so a removed
  person is out at once. The live stream takes a short-lived ticket, so no token appears in an address.
- Everything that starts a run needs an operator or an API key; the run and the audit log name which.
- Approvals are role-gated, and nobody can approve a run they started.
- Twilio webhooks verify request signatures when an auth token is configured, and refuse unsigned requests in production.
- The internal-database tool accepts a single `SELECT`, wrapped in a subquery (which rejects
  data-modifying CTEs), under the tenant's RLS context.
- Connector secrets are stored encrypted and never returned by the API.
