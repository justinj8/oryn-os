import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from itertools import count, islice
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from oryn.connectors.base import BookingDTO, Preference, Slot
from oryn.connectors.errors import NonRetryableConnectorError
from oryn.connectors.faults import FaultInjector
from oryn.connectors.sandbox._common import SandboxBase
from oryn.models import SbCalendarEvent

OPEN_HOUR, CLOSE_HOUR, MAX_SLOTS, MAX_DAYS_AHEAD = 9, 17, 6, 365
# How long to wait for another agent that has taken the slot but whose step hasn't finished yet.
SLOT_WAIT = "5s"
# What Postgres says when someone else has the slot: overlap refused, still held after the wait, deadlock.
SLOT_TAKEN = {"23P01", "55P03", "40P01"}


class SandboxCalendar(SandboxBase):
    def __init__(
        self,
        session,
        tenant_id: uuid.UUID,
        faults: FaultInjector,
        tz: str = "America/New_York",
        now: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(session, tenant_id, faults)
        self.tz = ZoneInfo(tz)
        self.now = now or (lambda: datetime.now(UTC))

    async def find_slots(
        self, duration_min: int, within_days: int, prefer: Preference, day: date | None = None
    ) -> list[Slot]:
        """The next open slots within so many business days, or those on one ``day``."""
        await self.faults.maybe_fail("calendar.find_slots")
        now = self.now()
        today = now.astimezone(self.tz).date()
        if day and not today <= day <= today + timedelta(days=MAX_DAYS_AHEAD):
            return []
        horizon = now + timedelta(days=((day - today).days if day else within_days) + 3)  # +3 for the weekend
        busy = (
            await self.s.execute(
                select(SbCalendarEvent.starts_at, SbCalendarEvent.ends_at).where(
                    SbCalendarEvent.status == "confirmed",
                    SbCalendarEvent.ends_at > now,
                    SbCalendarEvent.starts_at < horizon,
                )
            )
        ).all()
        step, dur = timedelta(minutes=30), timedelta(minutes=duration_min)
        candidates: list[Slot] = []
        weekdays = (d for i in count() if (d := today + timedelta(days=i)).weekday() < 5)
        for d in [day] if day else islice(weekdays, within_days):
            if d.weekday() < 5:
                t = datetime.combine(d, time(OPEN_HOUR), self.tz)
                close = datetime.combine(d, time(CLOSE_HOUR), self.tz)
                while t + dur <= close:
                    start, end = t.astimezone(UTC), (t + dur).astimezone(UTC)
                    if start > now and not any(b0 < end and start < b1 for b0, b1 in busy):
                        candidates.append(Slot(starts_at=start, ends_at=end))
                    t += step
        if prefer != "any":

            def is_pref(s: Slot) -> bool:
                hour = s.starts_at.astimezone(self.tz).hour
                return hour < 12 if prefer == "morning" else hour >= 12

            candidates.sort(key=lambda s: (not is_pref(s), s.starts_at))
        return candidates[:MAX_SLOTS]

    async def book(self, slot: Slot, title: str, contact_id: uuid.UUID | None, idempotency_key: str) -> BookingDTO:
        if (prior := await self._replay(idempotency_key)) is not None:
            return BookingDTO.model_validate(prior)
        await self.faults.maybe_fail("calendar.book")
        slot = Slot(starts_at=self._aware(slot.starts_at), ends_at=self._aware(slot.ends_at))
        if slot.ends_at <= slot.starts_at:
            raise NonRetryableConnectorError("the appointment has to end after it starts", provider="sandbox")
        clash = (
            await self.s.execute(
                select(SbCalendarEvent.id).where(
                    SbCalendarEvent.status == "confirmed",
                    SbCalendarEvent.starts_at < slot.ends_at,
                    SbCalendarEvent.ends_at > slot.starts_at,
                )
            )
        ).first()
        if clash:
            raise self._taken()
        ev = SbCalendarEvent(
            tenant_id=self.tenant_id,
            title=title,
            contact_id=contact_id,
            starts_at=slot.starts_at,
            ends_at=slot.ends_at,
            status="confirmed",
        )
        # Two agents can both pass the check above; the database lets only one of them book. The savepoint
        # keeps the rest of the step's work when it says no.
        try:
            async with self.s.begin_nested():
                await self.s.execute(text(f"SET LOCAL lock_timeout = '{SLOT_WAIT}'"))
                self.s.add(ev)
                await self.s.flush()
                await self.s.execute(text("SET LOCAL lock_timeout TO DEFAULT"))
        except DBAPIError as e:
            if getattr(e.orig, "sqlstate", None) in SLOT_TAKEN:
                raise self._taken() from e
            raise
        dto = BookingDTO.model_validate(ev)
        await self._record("calendar.book", idempotency_key, dto.model_dump(mode="json"))
        return dto

    def _aware(self, t: datetime) -> datetime:
        """A time written without an offset is the business's own local time."""
        return t if t.tzinfo else t.replace(tzinfo=self.tz)

    @staticmethod
    def _taken() -> NonRetryableConnectorError:
        return NonRetryableConnectorError("slot no longer available", provider="sandbox", status_code=409)

    async def cancel(self, booking_id: uuid.UUID, idempotency_key: str) -> None:
        if await self._replay(idempotency_key) is not None:
            return
        await self.faults.maybe_fail("calendar.cancel")
        ev = await self.s.get(SbCalendarEvent, booking_id)
        if not ev:
            raise NonRetryableConnectorError("booking not found", provider="sandbox", status_code=404)
        ev.status = "cancelled"
        await self._record("calendar.cancel", idempotency_key, {"id": str(booking_id)})
