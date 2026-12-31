import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from oryn.core.db import owner_session, tenant_session
from oryn.models import AuditLog, Event, SbCalendarEvent
from tests.factories import make_tenant


async def test_every_tenant_table_has_rls() -> None:
    async with owner_session() as s:
        tables = (
            (
                await s.execute(
                    text(
                        "select c.table_name from information_schema.columns c "
                        "where c.table_schema='public' and c.column_name='tenant_id'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(tables) >= 20
        for t in tables:
            row = (
                await s.execute(
                    text("select relrowsecurity, relforcerowsecurity from pg_class where relname=:t"),
                    {"t": t},
                )
            ).one()
            assert row == (True, True), t
            pol = (
                await s.execute(
                    text("select count(*) from pg_policies where tablename=:t and policyname='tenant_isolation'"),
                    {"t": t},
                )
            ).scalar_one()
            assert pol == 1, t


async def test_event_idempotency_unique() -> None:
    t = await make_tenant()
    with pytest.raises(IntegrityError):
        async with owner_session() as s:
            for _ in range(2):
                s.add(
                    Event(
                        id=uuid.uuid4(),
                        tenant_id=t.id,
                        type="lead.created",
                        source="web",
                        idempotency_key="k1",
                        payload={},
                    )
                )
                await s.flush()


async def _book(tenant_id: uuid.UUID, start: datetime, minutes: int = 30, **over: object) -> None:
    async with owner_session() as s:
        s.add(
            SbCalendarEvent(
                tenant_id=tenant_id,
                title="Estimate visit",
                starts_at=start,
                ends_at=start + timedelta(minutes=minutes),
                status="confirmed",
                **over,
            )
        )


async def test_the_database_refuses_a_double_booking() -> None:
    a, b = await make_tenant("acme"), await make_tenant("globex")
    ten = datetime(2030, 1, 7, 10, tzinfo=UTC)
    await _book(a.id, ten)
    with pytest.raises(IntegrityError, match="no_overlap"):
        await _book(a.id, ten + timedelta(minutes=15))
    await _book(a.id, ten + timedelta(minutes=30))  # back to back is fine
    await _book(b.id, ten)  # another workspace has its own calendar
    await _book(a.id, ten, minutes=240, kind="block")  # blocking time over a booking is a person's call


async def test_the_app_cannot_rewrite_the_audit_log() -> None:
    t = await make_tenant()
    async with tenant_session(t.id) as s:
        s.add(AuditLog(tenant_id=t.id, action="agent.updated", target_type="agent"))
    for sql in ("update audit_log set action = 'nothing.happened'", "delete from audit_log"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with tenant_session(t.id) as s:
                await s.execute(text(sql))
