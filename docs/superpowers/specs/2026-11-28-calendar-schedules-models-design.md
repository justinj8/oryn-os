# Calendar, scheduled tasks and models from any provider

Date: 2026-11-28 · Status: requested ("build that in the same PR") · Extends the operator-loop PR

## Intent

The same daily operator, three asks:

1. **A calendar** that shows what the agents will do and what will need a person, and when. It's also
   a place to steer: schedule work, skip a run, block time.
2. **Custom scheduled tasks on any cadence,** with every behaviour an option ("set optionality for all
   things"). Today workflows that say "Every Monday …" never run on their own: nothing schedules them.
3. **Models from any provider** across agents and workflows: Claude, OpenAI, Grok (xAI) and open-weight
   models. I read "multi-modals" as *multiple models*. Image input is a separate follow-up.

## Goals

- **Scheduled tasks.** Either run a workflow (with a trigger payload) or give an agent a one-off goal,
  on a cadence:
  - once at a time
  - every N minutes, hours, days or weeks
  - daily or weekly at given times on given weekdays
  - monthly on given days (including "last day")
  - any 5-field cron expression

  All in the task's own time zone, with daylight-saving handled.

  **Options, each with a safe default:**

  | Option | Default |
  |---|---|
  | enabled | on |
  | start and end window | none |
  | max runs | unlimited |
  | if the previous run is still going | skip |
  | after downtime | catch up once, or skip missed |
  | random delay | 0 |
  | ask a person before each run | off (who asks is configurable) |
  | model override | none |
  | failure policy (agent tasks) | stop |
  | skip specific occurrences | none |
- **Calendar.** Week, month and agenda views over these layers, each toggleable:
  - upcoming scheduled runs, and past ones with their outcome
  - meetings agents booked, and blocks operators placed (the Scheduler agent never books over a block)
  - runs waiting on a timer (with their wake time)
  - deadlines on pending requests (when they escalate or auto-resolve)

  From the calendar: create a task in a clicked slot, skip one run, run now, pause a task, block or
  unblock time, and open anything.
- **Models.**
  - A catalog of current models: Claude 5, OpenAI GPT-6/5.x, xAI Grok 4.x, and open weights (gpt-oss,
    Qwen, DeepSeek, Gemma) served by any OpenAI-compatible endpoint such as Ollama, vLLM or OpenRouter.
  - The catalog has prices, context size and capabilities.
  - Each agent has a model and an ordered list of fallback models. Each workflow step (and scheduled
    agent task) can override the model.
  - The builder understands "… using grok-4.7".

## Non-goals

- Image or audio input, drag-to-reschedule, recurring blocks, calendar sync with Google or Outlook,
  per-tenant API keys (keys stay environment configuration).

## Anti-goals

- The offline demo needs an API key → it never does: with no keys every model runs on the Replay model,
  labelled simulated.
- A schedule fires twice for one occurrence → every fire is idempotent on (task, occurrence).
- An edited or deleted task keeps firing from a stale timer → each task's workflow carries a generation
  number and stops when it no longer matches.
- A missing provider key crashes a durable run → it falls back to the next model, then to the Replay
  model or a clear non-retryable error, whichever is configured.

## Approaches considered

- **Temporal Schedules (server-side)** vs **one durable scheduler workflow per task (picked).** The test
  server can't run Temporal Schedules. A workflow per task keeps every option (overlap, catch-up, skips,
  approval) in tested, replay-safe code. The calendar uses the same pure function that computes
  occurrences.
- **Official SDK per provider** vs **one OpenAI-compatible client over HTTP for OpenAI, xAI and open
  models (picked)**, plus the existing Anthropic client for Claude. All three expose the Chat
  Completions shape, so one tested adapter covers them with no new dependency.
- **A calendar library** vs **a hand-built week/month grid (picked):** the item set is small, and the
  app's design system (native-feeling, light and dark) is easier to keep with our own CSS grid.

## Design notes for the builder

- `oryn/scheduling/cadence.py` is pure. `occurrences(cadence, tz, after, limit, window)` yields UTC
  instants; `describe()` gives English. Times that don't exist because of DST run at the first instant
  after the gap; ambiguous times run once, at the first occurrence. A cadence that never fires within
  5 years is invalid.
- `schedules` table (RLS). `ScheduleWorkflow` loop: load (activity) → next occurrence (pure, from
  `workflow.now()`) → sleep, woken early by a `refresh` signal → fire (activity). It continues as new
  every 50 fires. Firing a workflow target uses the ingest with `only_workflow_id`; an agent task starts
  a one-step run. With "ask first", a gate step is put in front of the run.
- Saving a workflow whose trigger is `schedule.weekly` or `schedule.daily` creates a schedule for it if
  it has none (Monday 9:00 or daily 8:00, tenant time zone).
- `runs.schedule_id`, `runs.wake_at` and `sb_calendar_events.kind` (`booking` | `block`) feed the
  calendar. `GET /api/calendar` returns items plus per-day run totals.
- `oryn/llm/catalog.py` resolves a model id to its provider. A `RoutingProvider` picks the provider.
  The agent loop tries the step's model, then the agent's fallbacks, recording a span for each fallback.
- Settings: `LLM_PROVIDER=replay|auto` (`anthropic` is kept as an alias for `auto`),
  `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `XAI_API_KEY`, `OPEN_MODELS_BASE_URL`, `OPEN_MODELS_API_KEY`,
  `OPEN_MODEL_ALIASES`, and `LLM_UNCONFIGURED=replay|fail`.

## Left to the builder

Exact copy, layout details, which presets appear in the cadence picker.
