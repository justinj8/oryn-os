# Operator loop: agents ask instead of dying, and safer workflow building

Date: 2026-11-28 · Status: approved approach ("Ask, don't die" + cheap prevention + builder tools)

## Intent

The person who should find Oryn OS remarkable is **an operator running agents every day**. Their day
is the moments an agent can't finish on its own. Today almost every dead end ends the run: a failed
step, a blown budget, an agent repeating itself, a declined action it can't route around, missing
information, or an agent escalating. The only fix is to re-run from scratch.

The goal: **an agent that is stuck asks a person and then carries on.** Every such moment lands in one
place (the Approvals queue), with the choices that make sense for it, and the run continues from where
it stopped. Building workflows also gets tools that catch mistakes before a run hits them.

## Goals

1. **One queue for every human request.** Approvals become typed requests:
   - `action`: approve a risky tool call, **optionally with edits** (e.g. 10% instead of 15%).
   - `gate`: a workflow approval step (as today).
   - `question`: an agent asks a person something and waits for the answer (`control.ask_human`).
   - `failure`: a step failed or escalated. Choose **retry** (optionally with a note to the agent),
     **skip** or **stop**.
   - `budget`: an agent hit its token, cost or iteration cap, or the run hit its run-wide cap.
     Choose **allow more** or **stop**.
2. **Per-step failure handling** in the workflow DSL: `on_failure: {then: stop|ask|skip|goto, retries, goto}`,
   with a workflow-wide default in `policies.on_failure`.
3. **Prevention:** run-wide limits (`policies.limits.max_cost_usd`, `max_agent_steps`), detection of
   repeated identical tool calls, and re-use of an answer the agent already got.
4. **Builder tools:**
   - a **check** before saving (missing agents, nobody able to approve, unreachable steps, duplicate
     triggers, inconsistent thresholds);
   - a **path preview** that runs the draft's conditions against recent real events and their runs;
   - **version diff and rollback**;
   - new builder phrases for failure handling and run budgets.

## Non-goals

- Resuming runs that already failed before this change (re-run still covers them).
- Per-step wall-clock timeouts (approval waits can legitimately take days).
- A drag-and-drop editor.

## Anti-goals

- A human request that can silently get lost: every request must time out to a safe default
  (reject, no answer, stop) through the existing escalation ladder.
- An edit that bypasses policy: an edited action is re-checked against policy for the *editor's*
  role, and cannot change which record it acts on.
- Breaking existing workflows: every new field defaults to today's behaviour.
- A hosted demo that breaks: the demo's fake API must answer the new endpoints.

## Approaches considered

1. **One generalized request (picked).** Extend `approvals` with `kind`, `options` and `response`, and
   reuse the durable wait, escalation ladder, role checks, no-self-approval rule and audit log.
2. Separate features with separate tables and screens. Rejected: three places to watch, and the
   escalation and timeout logic would be duplicated.
3. Prevention only. Rejected: nothing changes for the operator when something does go wrong.

## Design

### Data

Migration `0005_human_requests`: `approvals.kind` (default `action`), `approvals.options` (JSON list),
`approvals.response` (JSON). Existing rows: `kind = gate` where `action_tool IS NULL`.

`ApprovalDecisionSignal` and `POST /api/approvals/{id}/decision` gain `edited_args`, `answer` and
`choice`. Validation happens per kind in `services/approvals.decide`:

| kind | approve means | extra fields | timeout default |
|---|---|---|---|
| action | run the tool | `edited_args` (approve only) | rejected |
| gate | continue | none | rejected (run stops) |
| question | answered | `answer` required (1–2000 chars) | agent continues without an answer |
| failure | the chosen option | `choice` in `options`, optional `comment` used as a note | stop |
| budget | allow more | none | stop |

**Edits:** only keys already in the original args. Identifiers (`id`, `*_id`) can't change. The result
must pass the tool's schema, and re-evaluating the approval policy with the edited args must need a
role no higher than the editor's. The agent sees `edited_by_human`, the original and the applied args.

### Agent loop

- `control.ask_human(question, options?)` stops the step with a `PendingAction(kind="question")`.
  At most 3 per step; the 4th gets an error telling the agent to decide or escalate. An identical
  question already answered in this thread gets the earlier answer back without asking again.
- **Repeat detection:** the 3rd identical call (same tool, same args) in a step isn't executed. The
  agent gets an error suggesting another path or `ask_human`. A 5th identical call ends the step as
  `escalated` ("stuck repeating …"), which then follows `on_failure`.
- **Budgets:** hitting the per-step caps returns a new status, `over_budget`, with usage details,
  instead of `escalated`. The workflow opens a `budget` request; if allowed, the same thread
  continues with the caps multiplied by `1 + extensions` (`AgentStepInput.budget_extensions`).

### Workflow

- `FailurePolicy {then: stop|ask|skip|goto, retries: 0..3, goto: step id}` on agent, notify and
  parallel steps, plus `policies.on_failure` as the default. A failure is an agent step ending
  `failed` or `escalated`, or a step's activity failing for good.
  - automatic `retries` first, each a fresh thread (`step#2`) given notes on what the earlier attempt
    already did, so side effects aren't repeated;
  - `ask` opens a `failure` request with options `retry`, `skip`, `stop`; a retry carries the
    operator's comment as a note;
  - `skip` continues to the next step; `goto` jumps (validated, and included in cycle detection).
- `policies.limits {max_cost_usd: float | None, max_agent_steps: 25}` is checked before each agent
  step. Over the cost limit → `budget` request; over the step limit → escalated stop.
- **Parallel steps** no longer leave a sibling running after one branch stops the run: the siblings
  are cancelled, and their pending requests are marked cancelled. Each branch applies its own failure
  policy.
- **Conversations** support `question` requests the same way as action approvals: the customer gets a
  holding reply and a follow-up once a person answers.

### Builder tools (API)

- `POST /api/workflows/check` {definition} → `{errors, warnings}`, also merged into `/draft`.
  Warnings: a step's role has no enabled agent; no member can approve a step or escalation rung; an
  unreachable step; another enabled workflow with the same trigger; inconsistent refund thresholds;
  an SMS step with no known phone source; parallel branches with the same role.
- `POST /api/workflows/preview` {definition, limit} → the paths the draft would take against the last N
  events of its trigger type (each with its run's final blackboard), grouped and counted, with events
  the trigger filter would skip. Pure: no runs are started and nothing is written.
- `GET /api/workflows/{id}/diff?from=&to=` → structured changes (steps added, removed or changed with
  field-level detail, trigger, policies).
- `POST /api/workflows/{id}/rollback` {version} → a new version copying the old definition (history
  is never rewritten), audited. Rolling back to the current version is rejected.
- Grammar phrases: `If the <role> agent fails|gets stuck, ask a manager|try again|skip it|stop`,
  `If anything fails, ask a manager`, `Spend at most $N per run`.

### Frontend

- **Approvals** renders each kind: action with editable fields (identifiers locked), question with an
  answer box and option chips, failure with Retry (+note) / Skip / Stop, budget with Allow more / Stop.
  The `A` and `R` keys keep working (approve or answer, and reject or stop).
- **Workflow builder:** check results, a path preview panel, version history with diff and rollback.
  The graph shows failure-handling badges.
- **Demo mode** (`frontend/src/demo/server.ts`) answers the new endpoints and decision fields.

## Left to the builder

Exact copy, layout details, and how warnings are worded.
