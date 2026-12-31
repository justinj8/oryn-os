"""Agent tests: saved scenarios that run as practice runs and are graded against what should happen.

Run them against the saved settings, or against changes not saved yet, so a change that breaks
one is caught before it reaches a customer.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from temporalio.client import Client

from oryn.agents.testing import Expectation, ExpectationCheck, suggest
from oryn.api.deps import TenantContext, require_role
from oryn.api.routes.agents import AgentPatch
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role, role_at_least
from oryn.models import Agent, AgentTest, AgentTestResult, AgentTestSuite, Run
from oryn.orchestration.client import get_task_queue, temporal_client
from oryn.services import agent_tests as svc

router = APIRouter(prefix="/api/agents/{agent_id}/tests", tags=["agent tests"])
MAX_TESTS = 25


class TestIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=3, max_length=1000)
    details: dict[str, Any] = Field(default_factory=dict)
    expectations: list[Expectation] = Field(min_length=1, max_length=12)


class TestPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=200)
    goal: str | None = Field(None, min_length=3, max_length=1000)
    details: dict[str, Any] | None = None
    expectations: list[Expectation] | None = Field(None, min_length=1, max_length=12)


class ResultOut(BaseModel):
    test_id: uuid.UUID
    test_name: str
    status: str  # running | passed | failed | error
    checks: list[ExpectationCheck]
    summary: str
    cost_usd: Decimal
    run_id: uuid.UUID | None


class SuiteOut(BaseModel):
    id: uuid.UUID
    draft: bool  # ran against changes that weren't saved
    version: int | None
    created_at: datetime
    passed: int
    failed: int
    running: int
    results: list[ResultOut]


class TestOut(BaseModel):
    id: uuid.UUID
    name: str
    goal: str
    details: dict[str, Any]
    expectations: list[Expectation]
    labels: list[str]
    last: ResultOut | None  # its latest result against the saved settings, since the test itself last changed
    agent_changed: bool = False  # the agent's settings have changed since that result


class TestsOut(BaseModel):
    tests: list[TestOut]
    latest: SuiteOut | None  # the latest run of any kind, saved or draft


class RunIn(BaseModel):
    test_ids: list[uuid.UUID] | None = None  # all of them when left out
    changes: dict[str, Any] | None = None  # unsaved settings to try, as the agent's update takes them


class SuggestIn(BaseModel):
    run_id: uuid.UUID


class SuggestOut(BaseModel):
    expectations: list[Expectation]
    labels: list[str]


async def _agent(s, agent_id: uuid.UUID) -> Agent:
    a = await s.get(Agent, agent_id)
    if a is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "agent not found")
    return a


async def _test(s, agent_id: uuid.UUID, test_id: uuid.UUID) -> AgentTest:
    t = await s.get(AgentTest, test_id)
    if t is None or t.agent_id != agent_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "test not found")
    return t


def _result(r: AgentTestResult, names: dict[uuid.UUID, str]) -> ResultOut:
    return ResultOut(
        test_id=r.test_id,
        test_name=names.get(r.test_id, "(deleted test)"),
        status=r.status,
        checks=[ExpectationCheck.model_validate(c) for c in r.checks or []],
        summary=r.summary or "",
        cost_usd=Decimal(r.cost_usd or 0),
        run_id=r.run_id,
    )


def _test_out(t: AgentTest, last: ResultOut | None, agent_changed: bool = False) -> TestOut:
    exp = [Expectation.model_validate(e) for e in t.expectations or []]
    return TestOut(
        id=t.id,
        name=t.name,
        goal=t.goal,
        details=t.details or {},
        expectations=exp,
        labels=[e.describe() for e in exp],
        last=last,
        agent_changed=agent_changed,
    )


async def _suite_out(s, suite: AgentTestSuite, names: dict[uuid.UUID, str]) -> SuiteOut:
    results = list(
        (
            await s.execute(
                select(AgentTestResult).where(AgentTestResult.suite_id == suite.id).order_by(AgentTestResult.created_at)
            )
        ).scalars()
    )
    await svc.refresh(s, results)
    out = [_result(r, names) for r in results]
    return SuiteOut(
        id=suite.id,
        draft=suite.draft,
        version=suite.version,
        created_at=suite.created_at,
        passed=sum(r.status == "passed" for r in out),
        failed=sum(r.status in ("failed", "error") for r in out),
        running=sum(r.status == "running" for r in out),
        results=out,
    )


@router.get("", response_model=TestsOut)
async def list_tests(agent_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))) -> TestsOut:
    async with tenant_session(ctx.tenant_id) as s:
        await _agent(s, agent_id)
        tests = list(
            (
                await s.execute(select(AgentTest).where(AgentTest.agent_id == agent_id).order_by(AgentTest.created_at))
            ).scalars()
        )
        names = {t.id: t.name for t in tests}
        latest = (
            await s.execute(
                select(AgentTestSuite)
                .where(AgentTestSuite.agent_id == agent_id)
                .order_by(AgentTestSuite.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        latest_out = await _suite_out(s, latest, names) if latest else None
        # Each test's latest result against the saved settings (draft runs don't change a test's status).
        last: dict[uuid.UUID, tuple[ResultOut, bool]] = {}
        if tests:
            seen = (
                await s.execute(
                    select(AgentTestResult, AgentTestSuite.version)
                    .join(AgentTestSuite, AgentTestSuite.id == AgentTestResult.suite_id)
                    .join(AgentTest, AgentTest.id == AgentTestResult.test_id)
                    .where(
                        AgentTestResult.test_id.in_(names),
                        AgentTestSuite.draft.is_(False),
                        AgentTestResult.created_at > AgentTest.updated_at,
                    )
                    .distinct(AgentTestResult.test_id)
                    .order_by(AgentTestResult.test_id, AgentTestResult.created_at.desc())
                )
            ).tuples()
            results = list(seen)
            await svc.refresh(s, [r for r, _ in results])
            now = await svc.latest_version(s, agent_id)
            last = {r.test_id: (_result(r, names), version != now) for r, version in results}
        return TestsOut(tests=[_test_out(t, *last.get(t.id, (None, False))) for t in tests], latest=latest_out)


@router.post("", response_model=TestOut, status_code=201)
async def create_test(
    agent_id: uuid.UUID, body: TestIn, ctx: TenantContext = Depends(require_role(Role.admin))
) -> TestOut:
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        n = (
            await s.execute(select(func.count()).select_from(AgentTest).where(AgentTest.agent_id == a.id))
        ).scalar_one()
        if n >= MAX_TESTS:
            raise HTTPException(status.HTTP_409_CONFLICT, f"an agent can have at most {MAX_TESTS} tests")
        t = AgentTest(
            tenant_id=ctx.tenant_id,
            agent_id=a.id,
            name=body.name,
            goal=body.goal,
            details=body.details,
            expectations=[e.model_dump(mode="json") for e in body.expectations],
            created_by=ctx.user_id,
        )
        s.add(t)
        await s.flush()
        await record_audit(s, ctx, "agent_test.created", "agent_test", t.id, after={"name": t.name})
        return _test_out(t, None)


@router.patch("/{test_id}", response_model=TestOut)
async def update_test(
    agent_id: uuid.UUID, test_id: uuid.UUID, body: TestPatch, ctx: TenantContext = Depends(require_role(Role.admin))
) -> TestOut:
    async with tenant_session(ctx.tenant_id) as s:
        t = await _test(s, agent_id, test_id)
        for k, v in body.model_dump(exclude_none=True, mode="json").items():
            setattr(t, k, v)
        await s.flush()
        await record_audit(s, ctx, "agent_test.updated", "agent_test", t.id, after={"name": t.name})
        return _test_out(t, None)


@router.delete("/{test_id}", status_code=204)
async def delete_test(
    agent_id: uuid.UUID, test_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.admin))
) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        t = await _test(s, agent_id, test_id)
        await s.delete(t)
        await record_audit(s, ctx, "agent_test.deleted", "agent_test", test_id, before={"name": t.name})
    return Response(status_code=204)


@router.post("/run", response_model=SuiteOut, status_code=202)
async def run_tests(
    agent_id: uuid.UUID,
    body: RunIn,
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> SuiteOut:
    """Run the agent's tests as practice runs: on its saved settings, or on ``changes`` not saved yet.

    Operators may run the tests as the agent is. Trying ``changes`` needs an admin, like saving them:
    they can grant tools and raise caps, and a practice run still reads real data with them."""
    overrides = None
    if body.changes:
        if not role_at_least(ctx.role, Role.admin):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, "testing unsaved changes needs the admin role, like saving them"
            )
        try:
            patch = AgentPatch.model_validate(body.changes)
        except ValueError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e
        overrides = patch.model_dump(exclude_none=True, exclude={"note", "enabled"}, mode="json") or None
    async with tenant_session(ctx.tenant_id) as s:
        a = await _agent(s, agent_id)
        if not a.enabled:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.name} is turned off; turn it on to test it")
        q = select(AgentTest).where(AgentTest.agent_id == a.id).order_by(AgentTest.created_at)
        if body.test_ids:
            q = q.where(AgentTest.id.in_(body.test_ids))
        tests = list((await s.execute(q)).scalars())
        if not tests:
            raise HTTPException(status.HTTP_409_CONFLICT, f"{a.name} has no tests to run yet")
        suite, inputs = await svc.run_suite(s, a, tests, ctx.user_id, overrides)
        await record_audit(s, ctx, "agent_test.ran", "agent", a.id, after={"tests": len(tests), "draft": suite.draft})
        names = {t.id: t.name for t in tests}
        out = await _suite_out(s, suite, names)
    await svc.start(client, inputs, get_task_queue())
    return out


@router.get("/suites/{suite_id}", response_model=SuiteOut)
async def get_suite(
    agent_id: uuid.UUID, suite_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.viewer))
) -> SuiteOut:
    async with tenant_session(ctx.tenant_id) as s:
        suite = await s.get(AgentTestSuite, suite_id)
        if suite is None or suite.agent_id != agent_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "test run not found")
        names = dict(
            (await s.execute(select(AgentTest.id, AgentTest.name).where(AgentTest.agent_id == agent_id))).all()
        )
        return await _suite_out(s, suite, names)


@router.post("/suggest", response_model=SuggestOut)
async def suggest_from_run(
    agent_id: uuid.UUID, body: SuggestIn, ctx: TenantContext = Depends(require_role(Role.operator))
) -> SuggestOut:
    """What to keep true, read off a finished run: the start of a test a person reviews."""
    async with tenant_session(ctx.tenant_id) as s:
        await _agent(s, agent_id)
        run = await s.get(Run, body.run_id)
        if run is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "run not found")
        if run.status in svc.LIVE:
            raise HTTPException(status.HTTP_409_CONFLICT, "that run hasn't finished yet")
        found = suggest(await svc.trace_of(s, run))
    return SuggestOut(expectations=found, labels=[e.describe() for e in found])
