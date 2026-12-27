# Oryn OS

**An operating system for your AI workforce.** Oryn OS is a multi-tenant platform where a business
connects its CRM, email, phone, calendar, billing, documents and internal database, then deploys
specialized AI agents that run real operational workflows end to end: qualifying leads, booking
appointments, answering support tickets, chasing invoices, writing reports. A durable orchestrator
coordinates the agents, keeps every run's state, retries what fails, and stops to ask a human before
anything risky happens.

It runs **fully offline with one command and no API keys**. Real providers (Claude, Twilio, SMTP)
switch on with environment variables.

**Try it live: [oryn-os-silk.vercel.app](https://oryn-os-silk.vercel.app)**. The website and the full
dashboard run in your browser, with no sign-up. Click *Open the app*, then *Sign in* (any password
works). The hosted copy starts from a recording of the real system: two months of runs, and requests waiting
for your decision. From there it follows what you do: send a lead, approve or decline, answer a customer, pause
an agent, build and rehearse a workflow. It needs no backend, so nothing you do there touches real data.

![The Oryn OS website, with the real dashboard embedded and running](docs/screenshots/website.jpg)

## A tour

<table>
<tr>
<td width="50%"><img src="docs/screenshots/overview.jpg" alt="Overview: a summary sentence over a mountain scene, metric tabs with trend lines driving one chart, and what needs you"><br><b>Overview.</b> One sentence on how the period went, metric tabs (each with its own trend line) that drive a single chart, then what needs you, what's running, what's coming up on the calendar and recent activity.</td>
<td width="50%"><img src="docs/screenshots/overview-dark.jpg" alt="Overview in dark mode"><br><b>Scenery and glass.</b> The app floats on frosted glass over an illustrated scene (a ridgeline, dunes or a coast) whose light follows the clock from dawn to dusk, or your own picture, fitted to any screen. Dark mode is the same scene at night.</td>
</tr>
<tr>
<td><img src="docs/screenshots/runs.jpg" alt="Runs: list pane with filters and a run inspector showing its trace"><br><b>Runs.</b> A list pane with search and status filters next to an inspector: the route between agents, duration, cost, tokens and outcome, and the full span trace. <kbd>J</kbd>/<kbd>K</kbd> move through runs.</td>
<td><img src="docs/screenshots/approvals.jpg" alt="Approvals: the request list and a decision panel explaining why a person must decide"><br><b>Approvals.</b> Everything that needs a person, in one queue: risky actions (approve as asked or with edits), questions from agents, failed steps (retry with a note, skip or stop) and spent budgets. Each says why. <kbd>A</kbd> and <kbd>R</kbd> decide, and the next request opens.</td>
</tr>
<tr>
<td><img src="docs/screenshots/command-menu.jpg" alt="Command menu searching runs for a customer"><br><b>Command menu.</b> <kbd>⌘</kbd><kbd>K</kbd> searches the workspace and does things: go anywhere, fire a simulated event, start a workflow, switch business or theme.</td>
<td><img src="docs/screenshots/context-menu.jpg" alt="Right-click menu on a run"><br><b>Context menus.</b> Right-click a run to open it, run it again, copy its link or jump to it in Temporal.</td>
</tr>
<tr>
<td><img src="docs/screenshots/builder.jpg" alt="Workflow builder turning a plain-English description into a graph"><br><b>Workflow builder.</b> Describe a workflow in a sentence or two. Oryn drafts the graph, conditions and approval policy for you to save.</td>
<td><img src="docs/screenshots/agents.jpg" alt="An agent page: its 30-day scorecard, the practice-run panel, its tests and its settings"><br><b>Agents.</b> Make your own from a description, a template or a copy. For each one: a 30-day scorecard, a practice run that changes nothing, how much it may do alone, its budgets and tools, and every past version.</td>
</tr>
<tr>
<td><img src="docs/screenshots/simulators.jpg" alt="Simulators: fire events, chat as a website visitor, text or email the business"><br><b>Simulators.</b> Play the outside world: fire events, chat as a website visitor, text or email the business, or switch on live traffic.</td>
<td><img src="docs/screenshots/connectors.jpg" alt="Connectors and the sandbox data the agents act on"><br><b>Connectors.</b> CRM, calendar, billing, email, SMS, voice and the internal database. Each one runs offline as a sandbox until real credentials are set.</td>
</tr>
<tr>
<td><img src="docs/screenshots/approvals-dark.jpg" alt="Approvals in dark mode"></td>
<td><img src="docs/screenshots/settings.jpg" alt="Settings: appearance, people, roles and API keys"><br><b>Settings.</b> Appearance (the scene or your own uploaded picture, its light, theme and solid panes for easier reading), people and roles, API keys for the public agent API and the MCP server, and the audit log.</td>
</tr>
<tr>
<td><img src="docs/screenshots/runs-dark.jpg" alt="Runs and the run inspector in dark mode"></td>
<td><img src="docs/screenshots/website-dark.jpg" alt="The website in dark mode"></td>
</tr>
<tr>
<td><img src="docs/screenshots/website-how.jpg" alt="Website: how a lead becomes a booked meeting"></td>
<td><img src="docs/screenshots/website-safety.jpg" alt="Website: safety and durability"></td>
</tr>
</table>

## Quickstart

Requirements: Docker (with Compose v2). Nothing else.

```bash
make up
```

Then open **http://localhost:5173**. The website embeds the running dashboard; *Open the app* takes
you to sign in (`owner@northwind.test` / `oryn-demo`).

`make up` builds the images, migrates the database, starts Postgres, Redis, Temporal, the API, the
worker and the web app, and starts generating **two weeks of history by actually running the
workflows** (about 300 runs; the Overview fills up within a couple of minutes, on a separate queue so
the demo stays responsive meanwhile). The stack uses about 1 GB of RAM.

| Sign in as | Can |
|---|---|
| `owner@northwind.test` | everything, including people and API keys |
| `admin@northwind.test` | edit agents, workflows, connectors; approve refunds up to the admin limit |
| `operator@northwind.test` | fire events, approve everyday actions |
| `viewer@northwind.test` | look around |
| `owner@brightsmile.test` | a second, fully isolated tenant (a dental practice) |

Password for every demo account: `oryn-demo` (local demo only).

**Eight minutes to see what it does:** [docs/demo.md](docs/demo.md). The short version:

1. *Simulators → "New lead asking for a 15% discount"*. Watch it appear on the Overview board.
2. Sign in as the admin in another window, approve the discount under *Approvals*.
3. Open the run: the trace shows Sales qualifying, pausing for approval, handing off to Scheduler, and the booking.
4. `./scripts/chaos.sh` kills the worker in the middle of a booking and shows the run finishing anyway, with exactly one booking.

## What's inside

| Capability | How it's built |
|---|---|
| **Multi-agent collaboration** | Agents hand work to each other (`control.handoff`), share facts on a run blackboard, and remember customers across runs (pgvector memory). |
| **Durable orchestration** | Every run is a [Temporal](https://temporal.io) workflow interpreting a versioned workflow definition. Crashes, deploys and days-long approval waits don't lose work. |
| **Make your own agents** | Describe an agent in plain words and get a draft to review (what it's built on, its tools, how much it may do alone, a budget and your rules), or start from a template (Collections, Receptionist, Win-back, Knowledge helper and the five built-in kinds) or a copy. Each agent has a key that workflows, schedules and hand-offs use ("have the collections agent …"), and agents know their teammates. **Try it** runs a practice: the agent reads real data, but anything it would send, book, charge or change is simulated, and the trace shows who it would have asked. Every save is a version with what changed and a restore; a 30-day scorecard and a "used by" list show how it's doing and what depends on it. **Tests** keep it that way: save a practice run as a test (or write one: a goal and what should happen, like "asks before a discount" or "never texts"), run them after any change, or run them on changes *before* saving them, and see exactly which check failed. See [ADR 0007](docs/adr/0007-agent-keys-and-practice-runs.md) and [ADR 0008](docs/adr/0008-agent-tests-graded-from-traces.md). |
| **Agent reasoning loop** | Each agent step is a [LangGraph](https://langchain-ai.github.io/langgraph/) state machine (think → act → think) running inside a single Temporal activity. |
| **Human approval controls** | A pure policy function decides which actions need a person and how senior; approvals wait durably, escalate up a role ladder, email whoever can decide, and auto-reject only after the last people asked had a day. A reviewer can approve **with edits** (e.g. 10% instead of 15%), re-checked against the policy for their role. |
| **A person can step in** | A chat its agent can't handle becomes a request with the whole conversation in it. Someone replies from there on the customer's own channel, then hands the chat back with a note or closes it; until then the agent stays quiet, and no timer ever answers for them. **Pause** one agent, or all of them, without breaking their work: runs wait where they are and carry on when you resume, and customers go to a person meanwhile. **Cancel** stops a run before its next step. See [ADR 0010](docs/adr/0010-a-person-takes-the-chat.md). |
| **Agents learn from you** | "Teach Sales for next time" on any decision writes a rule to that agent's page, where you can edit or remove it. The agent follows it from then on. |
| **Hear about it** | Requests waiting on you show in the tab title and arrive by email, several at once as one. Each person chooses every request, only the ones that reach them, or none. |
| **Agents ask instead of dying** | When an agent can't finish, it asks a person and carries on: `control.ask_human` questions, per-step **failure policies** (`on_failure`: retry, then ask a person to retry with a note, skip or stop, or jump to a fallback step), budget caps that pause for "allow more", **repeat detection** for agents stuck calling the same tool, and run-wide spend and step limits. Every kind is the same durable, escalating, audited request. See [ADR 0005](docs/adr/0005-ask-dont-die.md). |
| **Retries and recovery** | One error classifier decides retry vs. give up; side effects are idempotent; failed runs compensate (cancel bookings). |
| **Voice, SMS, email, chat, API agents** | Twilio SMS and voice webhooks (TwiML), inbound email, a website chat API and a public `/v1` agent API, all backed by one conversation workflow using Temporal Updates. |
| **Scheduled tasks and a calendar** | Run a workflow, or give an agent a goal ("check overdue invoices and text reminders"), on any cadence: every N minutes, weekdays at 8:30, the last day of the month, once, or cron, in the task's own time zone with daylight saving handled. Every behaviour is an option: start/end window, max runs, skip if the last run is still going, catch up after downtime, random delay, ask a person first, model override, failure policy, skip one run. The **calendar** shows upcoming and past scheduled runs, bookings, runs waiting on a timer and request deadlines; block time there and agents won't book into it. See [ADR 0006](docs/adr/0006-one-durable-scheduler-per-task.md). |
| **Models from any provider** | Claude, OpenAI (GPT-6, GPT-5.4), xAI (Grok 4.x) and open-weight models (gpt-oss, Qwen, DeepSeek, Gemma) through any OpenAI-compatible server (Ollama, vLLM, OpenRouter). Each agent has a model and ordered fallbacks; a workflow step or scheduled task can override it ("… using grok-4.7"). The catalog carries prices, so cost reports stay right. |
| **Natural-language workflow builder** | "When a new lead arrives, have the sales agent qualify it… If it fails, try again once, then ask a manager. Spend at most $1 per run." compiles to a validated workflow graph (deterministic grammar offline, Claude when configured). Before saving, the draft is **read back in plain sentences**, anything it left out is listed, and a **check** flags what's valid but probably wrong (an agent that doesn't exist or is turned off, an approval nobody can give, a duplicate trigger); a **path preview** runs the draft's conditions over recent real events; saved versions have a **diff** and **restore**. Any step can be **edited on the diagram**: click it to change its agent, goal, model, condition, approver, wait, message or failure rule, add a step after it or delete it; links between steps are kept right and every change is checked as you make it. **Rehearse** it, saved or not, on an invented customer or a past event: the real workflow runs without reaching anyone, and shows what each step would have done, message by message. See [ADR 0009](docs/adr/0009-rehearsals.md). |
| **Integrations** | CRM, calendar, billing, messaging, internal database and knowledge base behind typed interfaces: stateful sandbox implementations, plus real Twilio and SMTP. |
| **MCP** | An MCP server exposes a workspace's tools to any MCP client, with an API key per request and the same approval controls. |
| **Tenant isolation** | Postgres row-level security on every tenant table; the runtime database role cannot bypass it, cannot change its own tenant setting, and the agents' SQL tool runs under a narrower read-only role. |
| **RBAC and audit** | viewer, operator, admin and owner roles; role-gated approvals; invite links; an audit log in plain sentences of who did what, person or API key. |
| **Central dashboard** | Live route board (each run drawn as the agents it passed through), execution traces with a time axis, tokens, cost and retries, requests waiting on you, completion rates, cost, and business impact (meetings, pipeline, hours saved, return on model cost). |
| **Operator tools** | Every overview metric is compared with the previous period of the same length (relative change for amounts, percentage points for rates, and lower-is-better for latency). Any finished run can be **re-run** from the event that started it, on its workflow's current version, idempotently per `Idempotency-Key` and audited. An **activity feed** collects failures, escalations, approval requests and decisions, and outcomes, with unread state. A **system status** check reports Postgres, Redis, Temporal and whether workers are polling, with latencies. |
| **Keyboard-first UI** | A command menu (`⌘K`) that searches runs, pending approvals, agents and workflows server-side and runs actions (fire a test event, switch workspace, change theme); `G` then a letter to jump between pages; `J`/`K` through lists; `A`/`R` to approve or reject; `?` lists every shortcut. Light and dark themes. The dashboard uses the system typeface (SF Pro on Apple devices, with SF Rounded figures) and frosted-glass panes and toolbars floating over a scene drawn in SVG from seeded noise (no image downloads), with a **Solid panes** setting, and the system's reduced-transparency preference honored, for anyone who finds glass hard to read. |

## Architecture

```mermaid
flowchart LR
  subgraph Outside["Outside world"]
    T[Twilio SMS/voice] & E[Email] & W[Website chat] & X[Internal systems]
  end
  subgraph App["Oryn OS"]
    API[FastAPI<br/>auth, RBAC, ingest, SSE]
    TMP[(Temporal)]
    WRK[Worker<br/>workflows + activities]
    LG[LangGraph agent loop]
    LLM{{Claude / Replay}}
    TOOLS[Tool registry<br/>+ approval policy]
    CON[Connectors<br/>sandbox / Twilio / SMTP]
    PG[(Postgres + pgvector<br/>row-level security)]
    RD[(Redis<br/>live events)]
    UI[React dashboard]
    MCP[MCP server]
  end
  T & E & W & X --> API
  API -- start / signal / update --> TMP
  TMP <--> WRK
  WRK --> LG --> LLM
  LG --> TOOLS --> CON
  WRK --> PG
  API --> PG
  WRK -- spans --> RD -- SSE --> API --> UI
  MCP --> TOOLS
```

Read more in [docs/architecture.md](docs/architecture.md) and the decision records in [docs/adr](docs/adr).

### How a lead becomes a booked meeting

1. `POST /api/webhooks/{tenant}/events/lead.created` (or the simulator). The ingest stores the event idempotently and starts an `OrynRunWorkflow` per matching workflow.
2. The workflow runs the **Sales** agent step: an activity that opens one tenant-scoped transaction and runs the LangGraph loop. Sales looks up the contact, creates a deal, and proposes a 15% discount.
3. The discount is a high-risk tool over the 10% policy, so the loop **stops** and returns a pending action instead of applying it.
4. The workflow records an approval and waits durably. An admin approves, and the workflow executes the discount in a separate idempotent activity, then resumes Sales with the result.
5. Sales hands off to **Scheduler**, which finds a slot, books it, emails a confirmation and reports a `meeting_booked` outcome worth the deal value.
6. Every model call, tool call, decision and retry is a span, streamed live to the dashboard.

## Turn on real providers

Copy `.env.example` to `.env` and set what you need, then `make up` again.

| Variable | Effect |
|---|---|
| `LLM_PROVIDER=auto` plus any of `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `XAI_API_KEY`, `OPEN_MODELS_BASE_URL` (+ `OPEN_MODELS_API_KEY`) | Each agent's model goes to its provider (`claude-opus-5-5` by default; `LLM_PROVIDER=anthropic` still works). A model whose provider has no key runs on the offline model, labelled simulated, unless `LLM_UNCONFIGURED=fail`. `OPEN_MODEL_ALIASES` maps catalog ids to your server's names, e.g. `{"open/gpt-oss-20b": "gpt-oss:20b"}`. |
| `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_FROM_NUMBER`, `PUBLIC_BASE_URL` | Real SMS; inbound SMS/voice webhooks verify Twilio signatures (with `ENV=prod`, unsigned requests are refused). Point your number at `/api/webhooks/<tenant>/twilio/{sms,voice}`. |
| `SMTP_URL`, `SMTP_FROM`, `PUBLIC_BASE_URL` | Real outbound email, to customers and to your own people when a request is waiting for them. `PUBLIC_BASE_URL` is where you open Oryn OS, for the links. Send yourself a test in *Settings*. |
| `SANDBOX_FAILURE_RATE`, `SANDBOX_LATENCY_MS` | Make the sandbox systems flaky to watch retries (also adjustable per connector in the UI). |

Real senders still write to the sandbox outbox under the same idempotency key, so the dashboard shows
every message and a retry can never text a customer twice.

## The API

Make a key in *Settings → API keys* and send it as `Authorization: Bearer oryn_…`. A key belongs to one
workspace and can do what an operator can, except decide requests: only people approve. Every call below needs a
key, and the runs and the audit log name the key that made them.

| Call | What it does |
|---|---|
| `POST /v1/agents/{agent_id}/invoke` `{"input": "…", "session_id"?, "message_id"?}` | One message to that agent. Returns its `text`, `status` (`ok`, `pending_approval`, `escalated`), `session_id` and `run_id`. Send the `session_id` back to carry on the same conversation. |
| `GET /v1/sessions/{session_id}/messages?after=&limit=` | What was said, oldest first. Replies that come later, such as after a person approves something, appear here. `after` is the id of the last message you have. |
| `GET /v1/runs/{run_id}` | A run's status and summary. |
| `POST /api/webhooks/{workspace}/events/{type}` `{…}` | An event from another system, with its details as the body and an `Idempotency-Key` header, so sending it twice counts once. `listening` in the answer is how many workflows wait for that type: `0` means nothing will happen. |
| `POST /api/webhooks/{workspace}/email/inbound` `{"from", "to", "text", "message_id"}` | An incoming email, answered by an agent. |

```bash
curl -X POST http://localhost:8800/v1/agents/$AGENT_ID/invoke \
  -H "Authorization: Bearer $ORYN_API_KEY" -H "Content-Type: application/json" \
  -d '{"input": "What is your refund policy?", "message_id": "q-1"}'
```

If the agent takes too long, or can't be reached, the answer is a `503` with a `Retry-After` header, the
`message_id` and the `session_id`. Send the same message again with both: the agent isn't asked twice.

**MCP.** `ORYN_API_KEY=oryn_… python -m oryn.mcp_server` serves one MCP client over stdio. With `--http` it listens
on `127.0.0.1:8765/mcp` and every request carries its own key. Reading runs at once; anything that sends, books,
charges or changes waits for a person in *Approvals*.

## Security, and before you go live

- **People** join by a link that works once, for seven days, for the address it was made for. Nobody can invite or
  promote above their own role. Removing someone, or changing a password, signs out the sessions it should at once.
- **Sign-in** slows down after 10 wrong passwords in five minutes from the same place, and never says whether an
  account exists.
- **The audit log** (*Settings*, admins and owners) says who did what in plain sentences, whether a person, an API key or Oryn.
- **Requests** over 1 MB are refused, and an unexpected error gives a reference to look up in the logs, never details.
- **`ENV=prod`** won't start with the default `JWT_SECRET` or `FERNET_KEY`, and says how to make your own. It also
  refuses Twilio requests unless `TWILIO_AUTH_TOKEN` is set, so the phone simulator is for local use.

The compose file is for one machine. Before you put it on the internet: serve the web app over HTTPS, change the
Postgres password, and keep the ports of Postgres, Redis and Temporal closed to the outside (compose opens them for
local development). The API and MCP ports only answer on this computer (`ORYN_API_BIND` changes that for the API). If
another proxy stands in front, tell nginx to trust it (`set_real_ip_from`), or everyone shares one sign-in limit;
`FORWARDED_ALLOW_IPS` is the proxies the API believes.

## Engineering

- **Tests:** 1,423 backend tests (pytest against real Postgres and Redis; Temporal workflows on the SDK's time-skipping test server), 955 frontend tests (Vitest), and a Playwright end-to-end test of the golden path against the running stack.
- **Static checks:** ruff, mypy (clean), TypeScript strict, ESLint. CI runs all of it plus image builds ([.github/workflows/ci.yml](.github/workflows/ci.yml)).
- **Chaos:** [scripts/chaos.sh](scripts/chaos.sh) kills the worker mid-step against the Docker stack and asserts the run completes with exactly one booking.
- **Bugs found by running it for real**, each fixed with a regression test first (write-ups in [docs/interview-guide.md](docs/interview-guide.md#bugs-found-by-running-the-system)):
  a connection-pool starvation under concurrent agent steps, a double booking when a handoff and an explicit workflow step targeted the same agent, a Temporal update racing its workflow's start, orphaned "running" spans after a crash, and the history backfill crowding out live demo traffic.
- **Final review:** a fresh review of the whole branch found, among others, a read-only SQL tool that could switch tenants and long chats hitting their caps; each fix has a regression test ([write-ups](docs/interview-guide.md#bugs-found-by-the-final-code-review)).

## Repository layout

```
backend/            Python 3.13, uv. Package `oryn`.
  oryn/api/         FastAPI app and routes (auth, runs, approvals, workflows, channels, metrics, SSE)
  oryn/orchestration/  Temporal workflows (run, conversation, MCP action), activities, approval loop
  oryn/agents/      LangGraph agent loop, prompts, step input/output models
  oryn/llm/         Claude provider, offline Replay provider, pricing
  oryn/tools/       Typed tool registry and catalog (risk metadata)
  oryn/policies/    Approval policy and escalation ladder
  oryn/connectors/  Interfaces, sandbox implementations, Twilio, SMTP, error classification
  oryn/workflows/   Workflow DSL and safe condition language
  oryn/builder/     Natural-language → workflow compiler
  oryn/memory/      pgvector memory store
  oryn/seed/        Demo tenants and history backfill
  migrations/       Alembic, including row-level security policies
  tests/
frontend/           React 19 + TypeScript + Vite + TanStack Query + Tailwind 4 + Recharts
deploy/             docker-compose.yml, Postgres init, Temporal config
scripts/            chaos.sh, wait-for-stack.sh
docs/               architecture, ADRs, demo script, interview guide, screenshots
```

## Local development

```bash
make infra          # Postgres, Redis, Temporal (+ UI on :8233)
make migrate
make api            # http://localhost:8800
make worker
make seed           # demo data + 14-day backfill (needs the worker running)
cd frontend && pnpm install && pnpm dev   # http://localhost:5173
make test
make lint
```

### The hosted demo

[oryn-os-silk.vercel.app](https://oryn-os-silk.vercel.app) is the same frontend built with
`VITE_DEMO=1`. In that build `frontend/src/demo` answers the API client instead of the network: a small copy of
the system that runs in the browser, keeps what you do there, and forgets it with *Settings → Reset demo*. It starts
from a recording of a real stack (`snapshot.json`), tidied so that test customers and test times read like a
business's, with its dates shifted to the present. Its agents follow scripts, like the offline Replay model.

Its workflow builder and agent drafting are TypeScript copies of the Python ones, held to the same answers on over
500 recorded descriptions. After changing either in Python, record them again and make the copy agree:

```bash
cd backend && uv run python ../frontend/scripts/record-drafts.py
cd frontend && pnpm vitest run src/demo
```

To refresh the recording and build it:

```bash
cd frontend
pnpm record:demo                  # reads from a running API on :8800
node scripts/clean-demo.mjs       # tidies the recording
pnpm build:demo                   # static site in dist/, deployed by Vercel (see frontend/vercel.json)
```

## Limitations

This is a portfolio project, not a hosted product: there is no signup (people join by invite link, which you pass on yourself), SSO or billing; CRM, calendar
and billing integrations are sandbox implementations behind real interfaces (adding HubSpot, Google
Calendar or Stripe is one class each); and the offline Replay model follows scripted behavior per kind
of agent rather than reasoning (an agent you make follows the script of what it's built on). Everything else (orchestration, approvals, isolation, channels, metrics)
is the real code path in both modes.
