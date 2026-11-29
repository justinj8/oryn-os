# Operator loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stuck agents ask a person and carry on (typed human requests, failure policies, budgets,
repeat detection), plus builder tools (check, path preview, diff, rollback, new phrases).

**Architecture:** Generalize the existing `approvals` table and durable approval loop into typed
requests. The agent loop returns new pending kinds and statuses, and `OrynRunWorkflow` interprets
them using per-step `FailurePolicy` and run-wide `RunLimits`. Builder tools are pure functions over
`WorkflowDefinition` (plus tenant reads) exposed under `/api/workflows`.

**Tech Stack:** Python 3.13, FastAPI, Temporal, LangGraph, SQLAlchemy/Alembic, React 19 + TanStack Query.

**Spec:** `docs/superpowers/specs/2026-11-28-operator-loop-design.md`

## Global Constraints

- Every new DSL or policy field defaults to today's behaviour; the existing 257 tests keep passing, except the few that pin behaviour this plan deliberately replaces (budget caps pause instead of escalating, the control tool list, the ticket example's text), which are updated.
- Workflow code stays replay-safe: no I/O in `run_workflow.py`, `approval_loop.py` or `policies/`.
- Every human request times out to a safe default through `next_escalation`.
- Edited action args: only existing keys, never `id`/`*_id`, schema-valid, and the policy for the edited args needs a role ≤ the decider's.
- `ruff`, `ruff format`, `mypy oryn`, `pnpm typecheck`, `pnpm lint`, `vitest` stay clean.
- The hosted demo (`frontend/src/demo/server.ts`) answers every new endpoint.

## Review Focus

1. A decision for the wrong kind (`answer` on an action, `choice` not in options, edit on reject) → 422, nothing recorded.
2. A parallel branch stops the run while a sibling waits on approval → the sibling's request ends `cancelled` and no action runs after finalize.
3. A step retried after side effects → the new attempt is told what already happened, and its idempotency keys differ only for genuinely new calls.
4. An agent re-asks an identical answered question → it gets the stored answer and no new request is created.
5. Rollback to the current version, or a diff of unknown versions → 409/404, never a silent no-op.

---

### Task 1: Data model and decision validation
**Files:** `migrations/versions/0005_human_requests.py`, `oryn/models/workflows.py`, `oryn/models/enums.py` (`RequestKind`), `oryn/orchestration/models.py`, `oryn/services/approvals.py`, `oryn/api/routes/approvals.py`, `oryn/api/routes/runs.py` (`ApprovalOut`); test `tests/api/test_human_requests.py`.
**Produces:** `RequestKind(action|gate|question|failure|budget)`; `Approval.kind/options/response`; `ApprovalDecisionSignal(+edited_args, answer, choice)`; `RequestApprovalInput(+kind, options)`; `decide(..., edited_args=None, answer=None, choice=None)` raising `DecisionError(422, …)` per the spec table; `ApprovalOut(+kind, options, response, editable_fields)`.
- [ ] Tests: question without answer → 422; failure choice outside options → 422; edit changing `deal_id` → 422; edit raising discount above the operator's limit by an operator → 403; valid edit → `response.edited_args` stored and signal carries it.
- [ ] Implement, migrate, run `pytest tests/api -q`, commit.

### Task 2: Agent loop: ask_human, repeat detection, over_budget
**Files:** `oryn/tools/control.py`, `oryn/agents/state.py`, `oryn/agents/graph.py`, `oryn/agents/runner.py`, `oryn/agents/prompts.py`; test `tests/agents/test_agent_loop_extras.py`.
**Produces:** `PendingAction.kind: Literal["action","question"]`, `.question`, `.options`; `Status += "over_budget"`; `AgentStepOutput.budget: BudgetUsage | None`; `AgentStepInput.budget_extensions: int = 0`, `.notes: list[str] = []`; `ActionOutcome(+answer, applied_args, original_args)`. Constants `MAX_QUESTIONS_PER_STEP = 3`, `REPEAT_WARN_AT = 3`, `REPEAT_STUCK_AT = 5`.
- [ ] Tests (scripted fake LLM): ask_human → pending question; 4th question → error message to model; identical answered question → answer reused; 3rd identical call not executed; 5th → escalated "stuck"; token cap → `over_budget`, extension 1 continues the same thread; notes appear in the first task message.
- [ ] Implement, run `pytest tests/agents -q`, commit.

### Task 3: Workflow: failure policies, limits, typed requests, parallel safety
**Files:** `oryn/workflows/dsl.py` (`FailurePolicy`, `RunLimits`, `on_failure` on agent/notify/parallel, `PolicySet.on_failure/limits`, goto in `_targets`), `oryn/orchestration/run_workflow.py`, `oryn/orchestration/approval_loop.py` (kind, options; cancellation marks the request cancelled), `oryn/orchestration/activities.py` (`request_approval` stores kind/options), `oryn/orchestration/conversation_workflow.py` (question requests); tests `tests/workflows/test_dsl.py`, `tests/orchestration/test_operator_loop.py`.
- [ ] Tests: escalated step with `then: ask` → failure request; `retry` with comment → fresh thread with the note, completes; `skip` → next step; `stop` / timeout → escalated; `retries: 1` auto-retries once; `goto` validated and taken; question answered → agent resumes with the answer; edited discount applied at 10%; budget request allow → completes; `max_cost_usd` exceeded → budget request; parallel branch failure cancels the sibling's pending request; conversation question → holding reply, then follow-up.
- [ ] Implement, run `pytest tests/orchestration tests/workflows -q`, commit.

### Task 4: Replay scripts for the demo paths
**Files:** `oryn/llm/replay/scripts/support.py` (ask_human when a refund lacks an order reference: trigger `needs_answer: true`), `oryn/seed/fixtures.py` (tools/prompts mention ask_human; one demo workflow with `on_failure: ask`); test `tests/llm/test_replay.py`.
- [ ] Test the scripted question, implement, commit.

### Task 5: Builder tools
**Files:** create `oryn/builder/check.py` (`check_definition(s, d) -> CheckResult{errors, warnings}`), `oryn/builder/preview.py` (`preview_paths(d, samples) -> list[PathGroup]`, pure `walk(d, scope) -> list[str]`), `oryn/builder/diff.py` (`diff_definitions(a, b) -> list[Change]`); modify `oryn/builder/grammar.py`, `oryn/builder/drafts.py`, `oryn/api/routes/workflows.py`; tests `tests/builder/test_tools.py`, `tests/api/test_workflows_api.py`.
- [ ] Tests: each check warning fires on a crafted definition and not on the golden one; walk follows conditions with trigger and blackboard; preview groups 3 events into 2 paths and counts filter skips; diff reports added, removed and changed steps and policy fields; rollback creates v3 equal to v1; rollback to current → 409; new phrases compile.
- [ ] Implement, run `pytest tests/builder tests/api -q`, commit.

### Task 6: Frontend
**Files:** `frontend/openapi.json`, `frontend/src/api/schema.d.ts` (regenerated), `frontend/src/pages/Approvals.tsx`, create `frontend/src/components/approvals/RequestDecision.tsx`, `frontend/src/pages/WorkflowBuilder.tsx`, create `frontend/src/components/workflow/BuilderTools.tsx` (check, preview, history/diff/rollback), `frontend/src/components/workflow/WorkflowGraph.tsx` (failure badges), `frontend/src/demo/server.ts`; tests `frontend/src/pages/__tests__/Approvals.test.tsx` and a new `BuilderTools.test.tsx`.
- [ ] Tests: question renders an answer box and posts `answer`; edit posts `edited_args` with ids locked; failure buttons post `choice`; builder shows check warnings and preview counts.
- [ ] Implement, `pnpm typecheck && pnpm lint && pnpm vitest run && pnpm exec vite build`, commit.

### Task 7: Docs and final verification
**Files:** `README.md`, `docs/architecture.md`, `docs/demo.md`.
- [ ] Document the operator loop and builder tools; run the full backend suite, lint, mypy and `scripts/check_doc_links.py`; commit and push; open a draft PR.
