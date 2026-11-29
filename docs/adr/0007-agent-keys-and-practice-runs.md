# ADR 0007: Agents have keys; practice runs simulate side effects

**Status:** accepted

## Context
A workspace had exactly the five agents the seed gave it (sales, support, scheduler, reporting, ops).
The `AgentRole` enum named the agent everywhere: workflow steps, hand-offs, schedules, the channel map,
memories and the offline Replay scripts. Operators wanted to make their own (a Collections agent, a
Receptionist), see what one would do before it touched a customer, and undo a bad settings change.

## Decision
- **Key and built-on are separate.** Every agent gets a `key` (unique in the workspace, fixed once made),
  and that is what workflows (`"role": "collections"`), schedules, hand-offs and memories
  (`agent:<key>`) name. `role` stays the enum and now means *what it's built on*: its starting tools and
  which Replay script plays it offline. The five built-ins have `key == role`, so every stored
  definition, in-flight Temporal input and wire field name (`role`, `agent_role`) is unchanged; the
  migration backfills keys from roles, numbering duplicates.
- **Agents know their teammates.** The system prompt lists the enabled agents (key, name, what it's
  for), so a model can hand off to one that didn't exist when the code was written. A hand-off to an
  unknown key goes back to the model as a tool error instead of failing the run.
- **Practice runs are real runs with one flag.** `RunInput.practice` flows into each agent step. The
  graph runs reads for real and answers every side-effecting tool with a simulated result (stand-in
  UUIDs, so the next call still validates); approvals it would need become "would ask …" decision
  spans; questions reach no one; memories aren't saved; a budget pause ends the run; outcomes aren't
  recorded. Practice runs are `kind = "practice"`, excluded from metrics and the activity feed, but
  traced like any other run.
- **History is a table, not the audit log.** `agent_versions` stores the editable settings on every
  save that changes something; "what changed" is computed between neighbours, and restore applies a
  version as a new one.

We considered free-form roles (drop the enum): simpler, but a custom agent would have no offline
behaviour, and nothing would say which Replay script or starting tools fit it. We also considered a
separate dry-run code path for practice; one flag through the real workflow keeps practice honest
about what the real run would do.

## Consequences
- Drafting an agent from a description works offline (keyword rules over templates) and with a model;
  either way a person reviews every field, and a draft never acts alone unless the description says so.
- The workflow builder resolves "the collections agent" to a key; an unknown agent is drafted with a
  warning naming the ones that exist, and the check flags missing or turned-off agents.
- An agent can't be deleted while a workflow's current version or a scheduled task calls it.
