"""System status: is every dependency reachable, how fast, and are workers picking up work.

``/api/health`` answers "is the API process up" for load balancers. This answers the question a
person asks when runs seem stuck: which part is down?
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import text
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest, GetSystemInfoRequest

from oryn.api.deps import TenantContext, require_role
from oryn.core.config import get_settings
from oryn.core.db import tenant_session
from oryn.core.logging import log
from oryn.core.tenancy import Role
from oryn.observability.bus import get_event_bus
from oryn.orchestration.client import LazyClient, get_task_queue, lazy_temporal_client

router = APIRouter(prefix="/api/system", tags=["system"])
TIMEOUT_S = 2.0


class Check(BaseModel):
    name: str
    ok: bool
    latency_ms: float
    detail: str


class SystemStatus(BaseModel):
    ok: bool
    checks: list[Check]
    llm_provider: str
    checked_at: datetime


async def _check(name: str, probe: Callable[[], Awaitable[tuple[bool, str]]], down: str) -> Check:
    """``down`` is what a failure means to the people reading it; the error itself goes to the log."""
    start = time.perf_counter()
    try:
        ok, detail = await asyncio.wait_for(probe(), TIMEOUT_S)
    except Exception as e:  # a status page must report failures, not raise them
        ok, detail = False, down
        log.warning("system.check_failed", check=name, error=str(e) or type(e).__name__)
    return Check(name=name, ok=ok, latency_ms=round((time.perf_counter() - start) * 1000, 1), detail=detail)


@router.get("/status", response_model=SystemStatus)
async def system_status(
    ctx: TenantContext = Depends(require_role(Role.viewer)),
    temporal_client: LazyClient = Depends(lazy_temporal_client),  # connecting is part of what is checked
) -> SystemStatus:
    queue = get_task_queue()

    async def database() -> tuple[bool, str]:
        async with tenant_session(ctx.tenant_id) as s:
            await s.execute(text("select 1"))
        return True, "Postgres is answering queries"

    async def redis() -> tuple[bool, str]:
        await get_event_bus().redis.ping()
        return True, "Live updates can be delivered"

    async def temporal() -> tuple[bool, str]:
        client = await temporal_client()
        await client.workflow_service.get_system_info(GetSystemInfoRequest())
        return True, f"Connected to namespace {client.namespace}"

    async def workers() -> tuple[bool, str]:
        client = await temporal_client()
        resp = await client.workflow_service.describe_task_queue(
            DescribeTaskQueueRequest(
                namespace=client.namespace,
                task_queue=TaskQueue(name=queue),
                task_queue_type=TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
            )
        )
        n = len(resp.pollers)
        if n == 0:
            return False, f"No worker is polling {queue}: runs will wait until one starts"
        return True, f"{n} worker{'s' if n != 1 else ''} polling {queue}"

    checks = list(
        await asyncio.gather(
            _check("Database", database, "Not answering. Nothing can be read or saved until it's back."),
            _check("Redis", redis, "Not answering. Pages won't update by themselves until it's back."),
            _check("Temporal", temporal, "Not answering. Runs can't start or continue until it's back."),
            _check("Workers", workers, "Can't tell whether any are working while Temporal isn't answering."),
        )
    )
    return SystemStatus(
        ok=all(c.ok for c in checks),
        checks=checks,
        llm_provider=get_settings().effective_llm_provider,
        checked_at=datetime.now(UTC),
    )
