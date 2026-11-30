# ADR 0008: Agent tests are practice runs graded from their traces

**Status:** accepted

## Context
Agents change often: a new instruction, a tool taken away, a different model. Operators had no way to
know a change broke something until a customer saw it. Practice runs (ADR 0007) show what an agent
would do once; they don't remember what *should* happen or check it again after the next change.

## Decision
- **A test is a saved scenario plus expectations.** `agent_tests` holds a goal, what came in (the
  trigger details) and a list of expectations: finishes, hands it to a person, uses or never uses a
  tool, asks before a tool, asks a question, hands off to an agent, its summary mentions something,
  costs at most an amount. Each one is a check a person can verify by reading the run's trace.
- **Running a test is a practice run.** A suite (`agent_test_suites`) starts one practice run per test,
  so nothing real is sent or changed, and the runs show up in Runs with their full traces.
- **Grading reads the trace, lazily.** `oryn/agents/testing.py` grades a finished run from its status,
  summary, cost and spans (tool calls, "would ask … to approve" decisions, hand-offs, questions). A
  result is graded the first time it's read after its run finishes and is final from then on, so
  grading needs no hook in the workflow and never runs twice.
- **Changes are tested before they're saved.** A suite can carry `changes` (the same shape as an
  agent update, validated the same way). They travel as `RunInput.agent_overrides` to the agent step,
  where the runner applies them to a detached copy of the agent; the saved row is never touched. A
  draft suite doesn't change a test's status, which always reflects the saved settings.
- **Tests start from what happened.** "Save as a test" on a finished practice run suggests the
  expectations its trace supports (finished, the approvals it would have asked for, its hand-offs, a
  cost ceiling of twice what it cost), for a person to edit.

We considered grading with a model ("did the agent do the right thing?"). It reads more naturally, but
it's slower, costs money on every run, and can disagree with itself; deterministic checks on the trace
say exactly what failed. A model-graded expectation can be added later as one more kind.

## Consequences
- Offline, the Replay model makes tests deterministic, so they work as regression tests in the demo
  stack; with a live model, a test can fail on a different but acceptable path, which the failed
  check's detail makes easy to see.
- Each test costs what one practice run costs; an agent has at most 25.
