"""The operator's calendar: what agents will do, what they did, and what needs a person, by when.

Layers (each optional): upcoming and past scheduled runs, meetings agents booked and time operators
blocked, runs asleep in a wait step (with their wake time), and deadlines on pending requests. Blocks
are calendar events the Scheduler agent's slot finder already treats as busy, so blocking time is how
an operator keeps agents from booking into it.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import and_, func, or_, select

from oryn.api.deps import TenantContext, require_role
from oryn.core.audit import record_audit
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Approval, ApprovalStatus, Run, RunStatus, SbCalendarEvent, Schedule, Workflow
from oryn.scheduling.cadence import CadenceError, zone
from oryn.services import agents
from oryn.services import schedules as svc

router = APIRouter(prefix="/api/calendar", tags=["calendar"])

Layer = Literal["scheduled", "runs", "bookings", "timers", "deadlines"]
ALL_LAYERS: tuple[Layer, ...] = ("scheduled", "runs", "bookings", "timers", "deadlines")
MAX_RANGE = timedelta(days=62)
LIVE = (RunStatus.running, RunStatus.waiting_approval)


class CalendarItem(BaseModel):
    id: str
    kind: Literal["scheduled", "run", "booking", "block", "timer", "deadline"]
    title: str
    subtitle: str = ""
    starts_at: datetime
    ends_at: datetime | None = None
    status: str = ""
    href: str | None = None
    schedule_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None
    approval_id: uuid.UUID | None = None
    skipped: bool = False


class DaySummary(BaseModel):
    date: date
    runs: int
    failed: int


class CalendarOut(BaseModel):
    start: datetime
    end: datetime
    timezone: str
    items: list[CalendarItem]
    days: list[DaySummary]


class BlockIn(BaseModel):
    starts_at: datetime
    ends_at: datetime
    title: str = Field("Blocked", min_length=1, max_length=200)

    @model_validator(mode="after")
    def _span(self) -> "BlockIn":
        if self.starts_at.tzinfo is None or self.ends_at.tzinfo is None:
            raise ValueError("times need a time zone offset")
        if self.ends_at <= self.starts_at:
            raise ValueError("a block must end after it starts")
        if self.ends_at - self.starts_at > timedelta(days=14):
            raise ValueError("a block can be at most 14 days long")
        return self


class BlockOut(BaseModel):
    id: uuid.UUID
    title: str
    starts_at: datetime
    ends_at: datetime
    overlaps: int  # bookings already inside the block (they stay; agents just won't add more)


@router.get("", response_model=CalendarOut)
async def calendar(
    start: datetime,
    end: datetime,
    layers: str | None = Query(None, description="comma-separated: " + ",".join(ALL_LAYERS)),
    tz: str | None = None,
    ctx: TenantContext = Depends(require_role(Role.viewer)),
) -> CalendarOut:
    if start.tzinfo is None or end.tzinfo is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "start and end need a time zone offset")
    if end <= start or end - start > MAX_RANGE:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "the range must be positive and at most 62 days")
    wanted = set(ALL_LAYERS) if not layers else {x.strip() for x in layers.split(",") if x.strip()}
    if unknown := wanted - set(ALL_LAYERS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"unknown layers: {', '.join(sorted(unknown))}")
    now = datetime.now(UTC)
    items: list[CalendarItem] = []
    async with tenant_session(ctx.tenant_id) as s:
        timezone = tz or await svc.tenant_timezone(s, ctx.tenant_id)
        try:
            zone(timezone)
        except CadenceError as e:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e

        if "scheduled" in wanted and end > now:
            on = and_(Workflow.enabled.is_(True), Workflow.archived_at.is_(None))
            due = (
                select(Schedule)
                .outerjoin(Workflow, Workflow.id == Schedule.workflow_id)
                .where(Schedule.enabled.is_(True), or_(Schedule.workflow_id.is_(None), on))
            )
            paused = await agents.paused_users(s)
            for sched in (await s.execute(due)).scalars():
                about = svc.describe_schedule(sched)
                if names := paused.get(sched.workflow_id or sched.id):
                    about += f" · {' and '.join(names)} {'is' if len(names) == 1 else 'are'} paused"
                for at, skipped in svc.upcoming(sched, max(start, now), end, limit=200, now=now):
                    items.append(
                        CalendarItem(
                            id=f"scheduled:{sched.id}:{at.isoformat()}",
                            kind="scheduled",
                            title=sched.name,
                            subtitle=about,
                            starts_at=at,
                            status="skipped" if skipped else "upcoming",
                            href=f"/schedules/{sched.id}",
                            schedule_id=sched.id,
                            skipped=skipped,
                        )
                    )

        if "runs" in wanted:
            q = select(Run).where(Run.schedule_id.is_not(None), Run.started_at >= start, Run.started_at < end)
            for run in (await s.execute(q.order_by(Run.started_at).limit(500))).scalars():
                items.append(
                    CalendarItem(
                        id=f"run:{run.id}",
                        kind="run",
                        title=run.title,
                        starts_at=run.started_at,
                        ends_at=run.ended_at,
                        status=run.status.value,
                        href=f"/runs/{run.id}",
                        schedule_id=run.schedule_id,
                        run_id=run.id,
                    )
                )

        if "bookings" in wanted:
            events = select(SbCalendarEvent).where(
                SbCalendarEvent.status == "confirmed", SbCalendarEvent.starts_at < end, SbCalendarEvent.ends_at > start
            )
            for ev in (await s.execute(events.order_by(SbCalendarEvent.starts_at).limit(500))).scalars():
                items.append(
                    CalendarItem(
                        id=f"{ev.kind}:{ev.id}",
                        kind="block" if ev.kind == "block" else "booking",
                        title=ev.title,
                        subtitle="Agents won't book here" if ev.kind == "block" else "Booked by an agent",
                        starts_at=ev.starts_at,
                        ends_at=ev.ends_at,
                        status=ev.status,
                    )
                )

        if "timers" in wanted:
            q = select(Run).where(Run.wake_at >= start, Run.wake_at < end, Run.status.in_(LIVE))
            for run in (await s.execute(q.limit(500))).scalars():
                assert run.wake_at is not None
                items.append(
                    CalendarItem(
                        id=f"timer:{run.id}",
                        kind="timer",
                        title=f"{run.title} resumes",
                        subtitle="Waiting in a wait step",
                        starts_at=run.wake_at,
                        status=run.status.value,
                        href=f"/runs/{run.id}",
                        run_id=run.id,
                    )
                )

        if "deadlines" in wanted:
            pending = select(Approval).where(
                Approval.status == ApprovalStatus.pending, Approval.expires_at >= start, Approval.expires_at < end
            )
            for a in (await s.execute(pending.limit(500))).scalars():
                assert a.expires_at is not None
                final = a.escalation_level >= 2 or a.min_role is Role.owner
                items.append(
                    CalendarItem(
                        id=f"deadline:{a.id}",
                        kind="deadline",
                        title=a.description,
                        subtitle="Resolves to its safe default if nobody decides"
                        if final
                        else "Escalates to a more senior person if nobody decides",
                        starts_at=a.expires_at,
                        status=a.kind,
                        href=f"/approvals/{a.id}",
                        run_id=a.run_id,
                        approval_id=a.id,
                    )
                )

        local_day = func.date(func.timezone(timezone, Run.started_at))
        rows = await s.execute(
            select(
                local_day,
                func.count(),
                func.count().filter(Run.status.in_([RunStatus.failed, RunStatus.escalated])),
            )
            .where(Run.started_at >= start, Run.started_at < end, Run.kind != "practice")
            .group_by(local_day)
            .order_by(local_day)
        )
        days = [DaySummary(date=d, runs=n, failed=f) for d, n, f in rows]
    items.sort(key=lambda i: (i.starts_at, i.kind, i.title))
    return CalendarOut(start=start, end=end, timezone=timezone, items=items, days=days)


@router.post("/blocks", response_model=BlockOut, status_code=201)
async def block_time(body: BlockIn, ctx: TenantContext = Depends(require_role(Role.operator))) -> BlockOut:
    async with tenant_session(ctx.tenant_id) as s:
        overlaps = (
            await s.execute(
                select(func.count())
                .select_from(SbCalendarEvent)
                .where(
                    SbCalendarEvent.status == "confirmed",
                    SbCalendarEvent.kind == "booking",
                    SbCalendarEvent.starts_at < body.ends_at,
                    SbCalendarEvent.ends_at > body.starts_at,
                )
            )
        ).scalar_one()
        ev = SbCalendarEvent(
            tenant_id=ctx.tenant_id,
            title=body.title,
            starts_at=body.starts_at,
            ends_at=body.ends_at,
            status="confirmed",
            kind="block",
        )
        s.add(ev)
        await s.flush()
        await record_audit(s, ctx, "calendar.blocked", "calendar_event", ev.id, after={"title": body.title})
        return BlockOut(id=ev.id, title=ev.title, starts_at=ev.starts_at, ends_at=ev.ends_at, overlaps=overlaps)


@router.delete("/blocks/{block_id}", status_code=204)
async def unblock(block_id: uuid.UUID, ctx: TenantContext = Depends(require_role(Role.operator))) -> Response:
    async with tenant_session(ctx.tenant_id) as s:
        ev = await s.get(SbCalendarEvent, block_id)
        if ev is None or ev.kind != "block":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "block not found (bookings can't be removed here)")
        await s.delete(ev)
        await record_audit(s, ctx, "calendar.unblocked", "calendar_event", block_id, before={"title": ev.title})
    return Response(status_code=204)
