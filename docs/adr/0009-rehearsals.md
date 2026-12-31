# ADR 0009: A rehearsal is the real workflow with one flag, and reads back from its trace

**Status:** accepted

## Context
A workflow could be read back in sentences and walked over recent events, but the first time all of it
ran together was on a customer. A practice run (ADR 0007) tries one agent, not the messages, approvals,
waits and branches around it. An admin should be able to see what every step would do, saved or not,
and it has to be impossible for that to reach anyone.

## Decision
- **The same workflow runs, with `RunInput.practice`.** There's no second interpreter to drift from the
  first. Messages are written down instead of sent, waits are skipped and say how long, conditions and
  failure policies behave as they would.
- **People are never asked.** Every question the workflow can ask goes through one method, `_ask`. In
  practice it writes down who would be asked and what the request says, and takes the answer chosen
  before the run started (`if_asked`: approve or decline everything). Running into a cost or step limit
  always ends a rehearsal, whatever the answer, so "approve everything" can't spend without end.
- **Two locks, not one.** The flag travels with the run's input, and every activity that could reach
  somebody also looks up the run's own row: if its kind is `practice`, it simulates or refuses,
  whatever it was told. The list below is kept by a test (`WHY_SAFE` in
  `tests/orchestration/test_rehearsal.py`): calling a new activity from the workflow fails it until
  somebody writes down why a rehearsal is safe with it.
- **It belongs to nothing.** The run has kind `practice` and points at no workflow, event or schedule,
  so nothing that counts, reruns or recovers runs by those can pick it up. What it rehearsed is in its
  first span. Practice runs, an agent's included, are left out of the run list and its counts, search,
  the calendar and every number; the page that started one links to its trace.
- **The result is read from the trace.** `builder/rehearsal_result.py` turns spans into sentences on every
  request, so it's live while the run goes, needs no table, and can't say something the trace doesn't.
- **The example is invented.** Its shape comes from the trigger, the conditions and which details recent
  events carried, never their values. A real customer's details come in only when a person picks a
  past event.

| Activity | In a rehearsal |
|---|---|
| `run_agent_step` | reads are real; anything with a side effect, a question or a memory is simulated |
| `send_notification` | writes down the message and who it's for; returns before any provider is used |
| `execute_action` | answers with a simulated result |
| `request_approval` | not called; refuses if it is, before anyone is emailed (and the emails skip practice runs too) |
| `read_approval`, `update_approval_status` | only follow `request_approval` |
| `record_outcome`, `compensate` | not called; do nothing if they are |
| `mark_run`, `finalize_run`, `record_span_event` | only the run's own row and trace; it never gets a wake-up time |

We considered a separate simulator that walks the definition with stubs. It would be free and instant,
but it couldn't say what the agents would do, which is the part people can't predict by reading.

## Consequences
- With a live model a rehearsal costs about what a real run does. The page says so, shows the cost, and
  the workflow's own limits apply.
- It can't tell you whether a message arrives, what a customer or colleague would do, or what changes
  during a wait. The result says this, for the steps the workflow has.
- An agent reads real data, so a rehearsal made from a past event shows that customer's details in its
  trace, to anyone in the workspace who can open a run.
