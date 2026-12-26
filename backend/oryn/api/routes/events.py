import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from sse_starlette.sse import EventSourceResponse

from oryn.api.deps import stream_tenant
from oryn.observability.bus import EventBus, get_event_bus

router = APIRouter(prefix="/api", tags=["events"])


async def stream_events(bus: EventBus, tenant_id: uuid.UUID, request: Any) -> AsyncIterator[dict[str, str]]:
    # ``ready`` comes first: it opens the stream at once (a proxy holds the headers back until the first bytes),
    # and after a dropped connection it tells the page to catch up on what it missed.
    async for ev in bus.subscribe(tenant_id, announce=True):
        if await request.is_disconnected():
            break
        yield {"event": ev.type, "data": json.dumps(ev.model_dump(mode="json"))}


@router.get("/events/stream")
async def events_stream(request: Request, tenant_id: uuid.UUID = Depends(stream_tenant)) -> EventSourceResponse:
    """Server-sent events for one tenant, opened with a one-time ticket from ``POST /api/events/ticket``."""
    return EventSourceResponse(stream_events(get_event_bus(), tenant_id, request), ping=15)
