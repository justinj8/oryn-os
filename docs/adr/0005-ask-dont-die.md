# ADR 0005: When an agent can't finish, it asks a person (one typed request queue)

**Status:** accepted

## Context
Most of an operator's day is the moments an agent can't finish alone. Before this decision, almost every
such moment ended the run: a step that escalated or failed, a per-step budget cap, an agent repeating the
same call until the iteration cap, missing information only a person has. The only remedy was to re-run
from scratch. Approvals (ADR 0004) already gave risky actions a durable, escalating, audited wait, but
they could only say yes or no to a tool call.

## Decision
- **One queue, typed requests.** An approval has a `kind`: `action` (a held tool call), `gate` (a
  workflow approval step), `question` (`control.ask_human`), `failure` (a step failed: retry, skip or
  stop) and `budget` (an agent or the run hit a cap: allow more or stop). Each kind accepts only the
  decision fields that fit it (`services/approvals.py`), and every kind reuses the durable wait,
  escalation ladder, role checks, no-self-approval rule and audit log from ADR 0004.
- **Safe timeouts per kind.** An unanswered request walks the ladder, then resolves to the safe default:
  reject the action, stop the run. (Changed later: a question used to continue without an answer. It now waits for a
  person, and nothing is turned down before the last people asked have had a day.)
- **Approve with edits.** A reviewer may change scalar arguments of a held action, but never an
  identifier (`id`, `*_id`) or add new ones. The edited arguments are re-validated against the tool's
  schema, and the approval policy is re-run for the *reviewer's* role, so an edit can't approve what
  that person couldn't. The agent is told what was asked for and what ran.
- **Failure policies in the DSL.** Agent, notify and parallel steps take `on_failure {then, retries, goto,
  ask_role}`, with a workflow-wide default. The default is `stop`, today's behaviour. Each retry is a
  fresh agent thread (`step#2`) told what earlier attempts already did, so side effects aren't repeated.
- **Prevention in the loop.** The 3rd identical tool call in a task isn't executed (the agent is told to
  change course); the 5th ends the step as stuck, so the failure policy decides. An identical question
  that was already answered gets the earlier answer back. Per-step caps pause instead of ending the
  step; an allowed extension continues the same thread. `policies.limits` caps a run's spend and agent
  steps.
- **Parallel branches don't outlive the run.** When one branch stops the run, its siblings are
  cancelled and their pending requests marked cancelled.

## Consequences
- An operator sees every "needs a person" moment in one place, with the choices that make sense for it,
  and the run carries on from where it stopped.
- Existing workflow definitions behave exactly as before; stored definitions only mention the new
  policies where they were set.
- With the offline Replay model, retrying a deterministic failure fails the same way again; the
  `max_agent_steps` limit bounds how many times. With Claude, the operator's note can change the outcome.
- A person can always keep a run going (retry, allow more), so limits remain the backstop against cost:
  each allowed extension is one more limit's worth beyond what was spent, never unbounded.
