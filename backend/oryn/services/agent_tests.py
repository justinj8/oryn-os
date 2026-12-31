"""Running agent tests: each test is a practice run, graded once the run has finished.

Grading happens when results are read (any request that lists them), so it needs no hook in the
workflow and a result is never graded twice: once graded, its status is final.
"""

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.client import Client

from oryn.agents.testing import Expectation, Trace, grade
from oryn.models import Agent, AgentTest, AgentTestResult, AgentTestSuite, AgentVersion, Run, RunStatus, Span
from oryn.orchestration.models import RunInput
from oryn.workflows.dsl import AgentStep, Trigger, WorkflowDefinition

PRACTICE = "practice"
LIVE = (RunStatus.running, RunStatus.waiting_approval)
# A run that broke shows nothing about the agent: "never sends a text" would hold for one that did nothing at all.
BROKEN = {RunStatus.failed: "The run failed", RunStatus.cancelled: "The run was cancelled"}


def practice_run(
    s: AsyncSession,
    agent: Agent,
    *,
    goal: str,
    details: dict[str, Any],
    title: str,
    user_id: uuid.UUID | None,
    overrides: dict[str, Any] | None = None,
) -> RunInput:
    """Add the run row for a practice run and return what to start it with (after the commit)."""
    run_id = uuid.uuid4()
    s.add(
        Run(
            id=run_id,
            tenant_id=agent.tenant_id,
            kind=PRACTICE,
            title=title[:300],
            temporal_workflow_id=f"{agent.tenant_id}:practice:{run_id}",
            status=RunStatus.running,
            started_by_user_id=user_id,
            started_at=datetime.now(UTC),
        )
    )
    return RunInput(
        tenant_id=agent.tenant_id,
        run_id=run_id,
        definition=WorkflowDefinition(
            name=title[:200],
            trigger=Trigger(event="practice"),
            steps=[AgentStep(id="practice", role=agent.key, goal=goal)],
        ),
        trigger=details,
        started_by_user_id=user_id,
        practice=True,
        agent_overrides={agent.key: overrides} if overrides else {},
    )


async def start(client: Client, inputs: list[RunInput], task_queue: str) -> None:
    from oryn.orchestration.run_workflow import OrynRunWorkflow

    for inp in inputs:
        await client.start_workflow(
            OrynRunWorkflow.run, inp, id=f"{inp.tenant_id}:practice:{inp.run_id}", task_queue=task_queue
        )


async def latest_version(s: AsyncSession, agent_id: uuid.UUID) -> int | None:
    return await s.scalar(select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent_id))


async def run_suite(
    s: AsyncSession,
    agent: Agent,
    tests: list[AgentTest],
    user_id: uuid.UUID | None,
    overrides: dict[str, Any] | None = None,
) -> tuple[AgentTestSuite, list[RunInput]]:
    suite = AgentTestSuite(
        tenant_id=agent.tenant_id,
        agent_id=agent.id,
        draft=bool(overrides),
        version=None if overrides else await latest_version(s, agent.id),
        started_by=user_id,
    )
    s.add(suite)
    await s.flush()
    inputs = [
        practice_run(
            s,
            agent,
            goal=t.goal,
            details=t.details or {},
            title=f"Test: {t.name}",
            user_id=user_id,
            overrides=overrides,
        )
        for t in tests
    ]
    await s.flush()  # the runs exist before the results that point at them
    for t, inp in zip(tests, inputs, strict=True):
        s.add(
            AgentTestResult(
                tenant_id=agent.tenant_id, suite_id=suite.id, test_id=t.id, run_id=inp.run_id, status="running"
            )
        )
    await s.flush()
    return suite, inputs


async def trace_of(s: AsyncSession, run: Run) -> Trace:
    rows = await s.execute(
        select(Span.kind, Span.name, Span.output).where(Span.run_id == run.id).order_by(Span.started_at)
    )
    return Trace(
        status=run.status.value,
        summary=run.outcome_summary or "",
        cost_usd=Decimal(run.total_cost_usd or 0),
        spans=[{"kind": str(getattr(k, "value", k)), "name": n, "output": o} for k, n, o in rows],
    )


async def refresh(s: AsyncSession, results: list[AgentTestResult]) -> None:
    """Grade every result whose run has finished since it was last read."""
    pending = [r for r in results if r.status == "running"]
    if not pending:
        return
    tests = {
        t.id: t
        for t in (await s.execute(select(AgentTest).where(AgentTest.id.in_({r.test_id for r in pending})))).scalars()
    }
    for r in pending:
        run = await s.get(Run, r.run_id) if r.run_id else None
        if run is None:
            r.status, r.summary = "error", "The practice run for this test is gone."
            continue
        if run.status in LIVE:
            continue
        if run.status in BROKEN:
            why = run.error or run.outcome_summary
            r.status, r.summary = "error", f"{BROKEN[run.status]}{f': {why}' if why else '.'}"
            r.cost_usd = Decimal(run.total_cost_usd or 0)
            continue
        trace = await trace_of(s, run)
        expectations = [Expectation.model_validate(e) for e in (tests[r.test_id].expectations or [])]
        checks = grade(expectations, trace)
        r.checks = [c.model_dump(mode="json") for c in checks]
        r.summary = trace.summary or (run.error or "")
        r.cost_usd = trace.cost_usd
        r.status = "passed" if all(c.passed for c in checks) else "failed"
    await s.flush()
