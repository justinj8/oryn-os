from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Path, status
from pydantic import BaseModel
from sqlalchemy import select
from temporalio.client import Client

from oryn.api.deps import TenantContext, require_role
from oryn.core.db import system_session
from oryn.core.tenancy import Role
from oryn.models import Tenant
from oryn.orchestration.client import temporal_client
from oryn.services.ingest import IngestResult, ingest_event

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


class IngestOut(BaseModel):
    event_id: str
    created: bool
    run_ids: list[str]
    # Workflows switched on for this event type. 0 usually means a mistyped type: the event is stored, nothing happens.
    listening: int | None = None

    @classmethod
    def of(cls, r: IngestResult) -> "IngestOut":
        return cls(
            event_id=str(r.event_id), created=r.created, run_ids=[str(x) for x in r.run_ids], listening=r.listening
        )


async def tenant_by_slug(slug: str) -> Tenant:
    async with system_session() as s:
        t = (await s.execute(select(Tenant).where(Tenant.slug == slug))).scalar_one_or_none()
    if t is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown tenant")
    return t


@router.post("/{tenant_slug}/events/{event_type}", status_code=202, response_model=IngestOut)
async def generic_event(
    tenant_slug: str,
    event_type: str = Path(max_length=64),
    payload: dict[str, Any] = Body(...),
    idempotency_key: str | None = Header(default=None, max_length=200),
    ctx: TenantContext = Depends(require_role(Role.operator)),
    client: Client = Depends(temporal_client),
) -> IngestOut:
    """Generic inbound event from any internal system (CRM webhook, form, cron, …)."""
    if not idempotency_key:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Idempotency-Key header is required")
    tenant = await tenant_by_slug(tenant_slug)
    if tenant.id != ctx.tenant_id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "credentials do not belong to this tenant")
    r = await ingest_event(
        client,
        tenant.id,
        event_type,
        "api",
        payload,
        idempotency_key,
        started_by_user_id=ctx.user_id,
        started_by_api_key_id=ctx.api_key_id,
    )
    return IngestOut.of(r)
