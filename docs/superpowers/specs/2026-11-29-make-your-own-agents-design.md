# Make your own agents

**Date:** 2026-11-29
**Asked for:** "add more features to the AI creation and workflow areas" — then "pick agents and dive in".
**For:** an operator running agents every day, and the admin who sets them up.

## Why

Today a workspace has exactly the five agents the seed gave it (sales, support, scheduler, reporting,
ops). You can tune them (model and backups, autonomy, tools, budget, instructions) but you can't make
a sixth. The role is hard-wired in the data model, the workflow language, the workflow drafter,
schedules and hand-offs. There's also no safe way to see what an agent will do before it touches a
customer, and no record of how its settings changed or how well it's doing.

## Goals

1. **Make an agent** three ways: describe it in plain words (drafted for you), start from a template,
   or copy an existing agent. You always review the draft before it exists.
2. **New agents work everywhere** the built-in five do: workflow steps ("have the collections agent
   …"), the workflow drafter and checker, scheduled tasks, and hand-offs between agents.
3. **Try it before it's live.** A practice run gives the agent a goal; it reads real data but nothing
   is sent, booked, charged or changed. The trace shows what it *would* have done and who it would
   have asked.
4. **History.** Every save is a version: what changed, who changed it, and one-click restore.
5. **Scorecard.** Per agent, last 30 days: runs, how many finished, how often it needed a person,
   what it cost. Practice runs never count.
6. **Where it's used.** Each agent lists the workflows and scheduled tasks that call it; an agent in
   use can't be deleted out from under them.

## Non-goals

- New tools or connectors (agents choose from the existing tool catalog).
- Per-agent knowledge bases or file uploads.
- Changing an agent's key or what it's built on after creation (both are referenced by workflows).

## Anti-goals

- A practice run that changes anything outside Oryn. Reads are fine; any tool with a side effect is
  simulated, approvals are recorded as "would ask", questions are not sent to anyone.
- Breaking existing workflows, schedules, conversations or in-flight Temporal runs. The five built-in
  roles stay valid agent keys, and wire field names (`role`, `agent_role`) don't change.

## Approaches considered

1. **Free-form roles** — drop the `AgentRole` enum and let `role` be any string. Simple, but the
   offline replay scripts, memories and prompts all key off the five kinds, so a custom agent would
   have no sensible offline behaviour.
2. **Key + built-on (chosen)** — every agent gets a unique `key` (`sales`, `collections`), which is
   what workflows, schedules and hand-offs name. `role` stays the enum and means *what it's built on*:
   it picks the offline behaviour and the starting tools. The built-in five have `key == role`, so
   every stored definition keeps working unchanged.
3. **Agents as workflow-only presets** — custom agents exist only inside one workflow. Rejected: they
   couldn't be scheduled, handed off to, tested or measured on their own.

## Design

### Data
- `agents.key` — `^[a-z][a-z0-9_]{1,31}$`, unique per workspace; backfilled from `role` (duplicates
  get `_2`, `_3`). `agents.description` — one line, shown to people and to teammates.
- `agent_versions` (tenant-scoped, RLS): `agent_id`, `version`, `config` (the editable fields),
  `created_by`, `note`, `created_at`.
- `runs.kind = "practice"` for practice runs.

### Pipeline
- `AgentStep.role`, `AgentStepInput.agent_role`, `Handoff.role`, `Schedule.agent_role` and the
  conversation channel map hold an **agent key** (type `AgentKey`). The runner looks agents up by key.
- Offline (replay) behaviour follows the agent's `role` (what it's built on), not its key.
- Agent memories are scoped `agent:<key>` (unchanged for the five built-ins).
- The system prompt lists the agent's enabled teammates (key, name, one line) so it can hand off to
  a custom agent; a hand-off to an unknown key is returned to the model as a tool error.

### Practice runs
- `POST /api/agents/{id}/practice {goal, details}` starts an `OrynRunWorkflow` with one agent step and
  `practice=True`. Side-effecting tools return a simulated result (`practice: true`, with placeholder
  ids) instead of running; approval requirements become "would ask the admin" decision spans; questions
  are answered "no one answers in practice"; a budget pause or failure ends the run instead of asking.
  Outcomes aren't recorded. Practice runs are excluded from metrics and the activity feed.

### Drafting
- `GET /api/agents/templates` — the five built-ins plus Collections, Receptionist, Win-back and
  Knowledge helper.
- `POST /api/agents/draft {text}` — a model drafts when one is live; offline, a keyword drafter picks
  a template, adds tools the text mentions, reads autonomy ("check with me first") and a per-run budget
  ("$1 per run"), and writes instructions from the text. Always returns a draft plus notes on what it
  assumed.

### API additions
`POST /api/agents` (key, description, role required), `DELETE /api/agents/{id}` (409 with the list
when in use), `GET /api/agents/{id}/usage`, `GET /api/agents/{id}/versions`,
`POST /api/agents/{id}/versions/{v}/restore`, `GET /api/agents/{id}/stats`.

### Screens
- **Agents** list with a "New agent" button (admin).
- **New agent**: Describe it / From a template / Copy an agent → the editor, prefilled, with name, key
  ("workflows call it …"), description and built-on, then Create.
- **Agent page**: scorecard row; Settings (existing editor plus name and description); Try it
  (practice runs with an inline trace and a link to the full run); History (versions, what changed,
  restore); Used by; memories.
- Schedules' agent picker lists every agent; the workflow graph labels steps with the agent's name.
- The hosted demo supports templates, drafting, creating, history and usage in memory; practice runs
  need the real system there.

## Calls made by the builder (not asked)
- Key and built-on are fixed after creation.
- Practice runs need the operator role (they cost model tokens but change nothing).
- Deleting is refused while a workflow's current version or a scheduled task uses the agent.
- A draft never enables autonomy beyond "ask before acting" unless the text asks for it.
