# ADR 0006: One durable scheduler workflow per scheduled task

**Status:** accepted

## Context
Workflows could say "Every Monday …", but nothing ran them on their own. Operators also wanted tasks on
any cadence, with every behaviour optional: windows, max runs, overlap, catch-up after downtime,
jitter, an approval before each run, skipping a single run. The calendar has to show exactly what the
scheduler will do.

## Decision
- A pure cadence engine (`oryn/scheduling/cadence.py`) computes occurrences in the task's time zone,
  including DST rules (a missing local time runs right after the gap; a repeated one runs once). The
  scheduler and the calendar both use it, so they always agree.
- Each task gets one `OrynScheduleWorkflow`. It asks an activity for the next occurrence (keeping
  time-zone data out of workflow code, and making the result part of history so replays are
  deterministic), sleeps, then asks another activity to prepare the run, idempotently per (task,
  occurrence), and starts it as an abandoned child workflow.
- Edits bump a `generation`; the scheduler stops when its generation is stale and is restarted with
  the new one. Starting is terminate-then-start, not an ID-conflict policy, so it works on every
  Temporal server, including the test server.
- We considered Temporal Schedules. They fit simple cadences, but options like overlap against our own
  run status, "ask first" gates, per-run skips and catch-up would live partly in the server and partly
  in our code, and the test server can't run them.

## Consequences
- Every option is tested on the time-skipping test server; a task fires on time, stops at max runs and
  survives restarts (the worker re-starts any missing scheduler on boot).
- One workflow per task is cheap (a timer and a few activities per run) and continues as new every
  50 runs to bound history.
