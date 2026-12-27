import asyncio
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from oryn.connectors.base import ContactIn, DealIn, Slot
from oryn.connectors.errors import NonRetryableConnectorError, RetryableConnectorError
from oryn.connectors.faults import FaultInjector
from oryn.connectors.sandbox.billing import SandboxBilling
from oryn.connectors.sandbox.calendar import SandboxCalendar
from oryn.connectors.sandbox.crm import SandboxCRM
from oryn.connectors.sandbox.database import SandboxDatabase
from oryn.connectors.sandbox.docs import SandboxDocs
from oryn.connectors.sandbox.messaging import SandboxMessaging
from oryn.core.db import tenant_session
from oryn.models import SbCalendarEvent, SbDocument, SbMessage
from tests.connectors.conftest import FIXED_NOW


def _cal(session, tenant, faults):
    return SandboxCalendar(session, tenant.id, faults, tz="America/New_York", now=lambda: FIXED_NOW)


async def test_book_is_idempotent(session, tenant, no_faults) -> None:
    cal = _cal(session, tenant, no_faults)
    slot = (await cal.find_slots(30, 5, "any"))[0]
    b1 = await cal.book(slot, "Consult", None, idempotency_key="k1")
    b2 = await cal.book(slot, "Consult", None, idempotency_key="k1")
    assert b1.id == b2.id
    assert (await session.execute(select(func.count()).select_from(SbCalendarEvent))).scalar_one() == 1


async def test_find_slots_business_hours_and_skips_booked(session, tenant, no_faults) -> None:
    cal = _cal(session, tenant, no_faults)
    slots = await cal.find_slots(30, 5, "any")
    assert slots, "expected availability"
    for s in slots:
        local = s.starts_at.astimezone(cal.tz)
        assert local.weekday() < 5 and 9 <= local.hour < 17
        assert s.starts_at > FIXED_NOW
    await cal.book(slots[0], "Consult", None, idempotency_key="k1")
    again = await cal.find_slots(30, 5, "any")
    assert slots[0].starts_at not in {s.starts_at for s in again}


async def test_openings_on_the_day_a_customer_asked_for(session, tenant, no_faults) -> None:
    cal = _cal(session, tenant, no_faults)
    today = FIXED_NOW.astimezone(cal.tz).date()  # a Monday
    slots = await cal.find_slots(30, 5, "morning", today + timedelta(days=8))
    assert {s.starts_at.astimezone(cal.tz).date() for s in slots} == {today + timedelta(days=8)}
    for closed in (5, -1, 400):  # a Saturday, yesterday, and too far ahead to say
        assert await cal.find_slots(30, 5, "any", today + timedelta(days=closed)) == []


async def test_one_slot_booked_many_times_at_once_goes_to_one_customer(tenant, no_faults) -> None:
    async with tenant_session(tenant.id) as s:
        slot = (await _cal(s, tenant, no_faults).find_slots(30, 5, "any"))[0]
    ready = asyncio.Barrier(12)

    async def book(i: int) -> str:
        async with tenant_session(tenant.id) as s:
            await ready.wait()
            try:
                await _cal(s, tenant, no_faults).book(slot, f"Customer {i}", None, idempotency_key=f"k{i}")
            except NonRetryableConnectorError as e:
                # The transaction is still usable, so the agent can go on and offer another time.
                assert (await s.execute(select(func.count()).select_from(SbDocument))).scalar_one() == 0
                return str(e)
            await asyncio.sleep(0.05)  # hold the slot uncommitted, as a step that is still working does
            return "booked"

    results = await asyncio.gather(*(book(i) for i in range(12)))
    assert sorted(results) == ["booked"] + ["slot no longer available"] * 11


async def test_a_slot_another_step_is_still_booking_is_not_waited_for_long(tenant, no_faults, monkeypatch) -> None:
    from oryn.connectors.sandbox import calendar

    monkeypatch.setattr(calendar, "SLOT_WAIT", "200ms")
    async with tenant_session(tenant.id) as first, tenant_session(tenant.id) as second:
        slot = (await _cal(first, tenant, no_faults).find_slots(30, 5, "any"))[0]
        await _cal(first, tenant, no_faults).book(slot, "First", None, idempotency_key="k1")
        with pytest.raises(NonRetryableConnectorError, match="slot no longer available"):
            await _cal(second, tenant, no_faults).book(slot, "Second", None, idempotency_key="k2")


async def test_a_time_without_an_offset_is_the_business_local_time(session, tenant, no_faults) -> None:
    nine, half_past = datetime(2026, 11, 17, 9, 0), datetime(2026, 11, 17, 9, 30)
    cal = _cal(session, tenant, no_faults)
    b = await cal.book(Slot(starts_at=nine, ends_at=half_past), "Consult", None, idempotency_key="k1")
    assert b.starts_at.astimezone(UTC) == datetime(2026, 11, 17, 14, 0, tzinfo=UTC)
    with pytest.raises(NonRetryableConnectorError, match="end after it starts"):
        await cal.book(Slot(starts_at=half_past, ends_at=nine), "Backwards", None, idempotency_key="k2")


async def test_find_slots_prefers_afternoon(session, tenant, no_faults) -> None:
    slots = await _cal(session, tenant, no_faults).find_slots(30, 5, "afternoon")
    assert slots[0].starts_at.astimezone(slots[0].starts_at.tzinfo).hour >= 17  # 12:00 ET == 17:00 UTC


def test_fault_injector_rate_one_always_raises() -> None:
    f = FaultInjector(1.0, 0, random.Random(1))
    with pytest.raises(RetryableConnectorError, match="injected"):
        asyncio.run(f.maybe_fail("op"))


async def test_fault_injector_rate_zero_never_raises() -> None:
    f = FaultInjector(0.0, 0, random.Random(1))
    for _ in range(50):
        await f.maybe_fail("op")


async def test_crm_upsert_find_and_deal(session, tenant, no_faults) -> None:
    crm = SandboxCRM(session, tenant.id, no_faults)
    c = await crm.upsert_contact(ContactIn(name="Dana Reyes", email="dana@example.com", phone="+15550101"))
    assert (await crm.find_contact(email="dana@example.com")).id == c.id
    again = await crm.upsert_contact(ContactIn(name="Dana R.", email="dana@example.com"))
    assert again.id == c.id and again.name == "Dana R."
    deal = await crm.create_deal(DealIn(contact_id=c.id, title="Heat pump", amount_usd=8200), idempotency_key="d1")
    same = await crm.create_deal(DealIn(contact_id=c.id, title="Heat pump", amount_usd=8200), idempotency_key="d1")
    assert deal.id == same.id
    disc = await crm.apply_discount(deal.id, 15, idempotency_key="disc1")
    assert disc.discount_pct == Decimal(15)
    assert [d.id for d in await crm.list_deals(c.id)] == [deal.id]


async def test_two_refunds_at_once_cannot_exceed_the_invoice(tenant, no_faults) -> None:
    async with tenant_session(tenant.id) as s:
        c = await SandboxCRM(s, tenant.id, no_faults).upsert_contact(ContactIn(name="D", email="d@x.com"))
        inv = await SandboxBilling(s, tenant.id, no_faults).create_invoice(c.id, 300, idempotency_key="i1")
    ready = asyncio.Barrier(6)

    async def refund(i: int) -> bool:
        async with tenant_session(tenant.id) as s:
            await ready.wait()
            try:
                await SandboxBilling(s, tenant.id, no_faults).issue_refund(inv.id, 200, idempotency_key=f"r{i}")
            except NonRetryableConnectorError:
                return False
            return True

    assert sum(await asyncio.gather(*(refund(i) for i in range(6)))) == 1


async def test_refund_cannot_exceed_invoice(session, tenant, no_faults) -> None:
    crm = SandboxCRM(session, tenant.id, no_faults)
    c = await crm.upsert_contact(ContactIn(name="Ann", email="ann@example.com"))
    billing = SandboxBilling(session, tenant.id, no_faults, today=FIXED_NOW.date)
    inv = await billing.create_invoice(c.id, 300, idempotency_key="i1")
    refunded = await billing.issue_refund(inv.id, 200, idempotency_key="r1")
    assert refunded.refunded_usd == Decimal(200)
    with pytest.raises(NonRetryableConnectorError):
        await billing.issue_refund(inv.id, 200, idempotency_key="r2")


async def test_messaging_send_is_idempotent(session, tenant, no_faults) -> None:
    m = SandboxMessaging(session, tenant.id, no_faults, now=lambda: FIXED_NOW)
    await m.send_email("a@example.com", "Hi", "Body", idempotency_key="e1")
    await m.send_email("a@example.com", "Hi", "Body", idempotency_key="e1")
    await m.send_sms("+15550101", "Hello", idempotency_key="s1")
    rows = (await session.execute(select(SbMessage.channel))).scalars().all()
    assert sorted(rows) == ["email", "sms"]


async def test_database_query_reads_and_rejects_writes(session, tenant, no_faults) -> None:
    db = SandboxDatabase(session, tenant.id, no_faults)
    res = await db.query("select count(*) as n from sb_contacts", {})
    assert res.columns == ["n"] and res.rows == [[0]]
    for bad in (
        "delete from sb_contacts",
        "select 1; drop table sb_contacts",
        "update sb_deals set stage='x'",
        "with d as (delete from sb_contacts returning *) select * from d",
    ):
        with pytest.raises(NonRetryableConnectorError):
            await db.query(bad, {})


async def test_docs_search_ranks_by_overlap(session, tenant, no_faults) -> None:
    session.add_all(
        [
            SbDocument(tenant_id=tenant.id, title="Refund policy", body="Refunds within 30 days of service."),
            SbDocument(tenant_id=tenant.id, title="Maintenance plan", body="Annual furnace tune-up included."),
        ]
    )
    await session.flush()
    hits = await SandboxDocs(session, tenant.id, no_faults).search("what is your refund policy", k=2)
    assert hits[0].title == "Refund policy"


async def test_build_connector_set_applies_tenant_fault_settings(session, tenant) -> None:
    from oryn.connectors.registry import build_connector_set
    from oryn.core.config import Settings
    from oryn.models import Connector, ConnectorKind

    session.add(
        Connector(
            tenant_id=tenant.id,
            kind=ConnectorKind.calendar,
            provider="sandbox",
            name="Cal",
            settings={"failure_rate": 1.0},
        )
    )
    await session.flush()
    cs = await build_connector_set(session, tenant.id, Settings())
    assert cs.crm.provider == "sandbox"
    with pytest.raises(RetryableConnectorError):
        await cs.calendar.find_slots(30, 5, "any")
    await cs.crm.list_deals()  # crm has no fault override → succeeds


async def test_fault_injector_fail_attempts_is_deterministic() -> None:
    down = FaultInjector(0.0, 0, random.Random(1), fail_attempts=2, attempt=2)
    with pytest.raises(RetryableConnectorError, match="outage"):
        await down.maybe_fail("op")
    await FaultInjector(0.0, 0, random.Random(1), fail_attempts=2, attempt=3).maybe_fail("op")


async def test_docs_search_returns_the_passage_that_answers(session, tenant, no_faults) -> None:
    filler = "We are proud of our work and our people. " * 30
    answer = "Cancellations need 24 hours of notice, or a $75 fee applies."
    session.add(SbDocument(tenant_id=tenant.id, title="Handbook", body=f"{filler}\n\n{answer}\n\n{filler}"))
    session.add(SbDocument(tenant_id=tenant.id, title="Cancellation notes", body="Ask the front desk."))
    await session.flush()
    hits = await SandboxDocs(session, tenant.id, no_faults).search("what is the cancellations fee notice?", k=2)
    long = next(h for h in hits if h.title == "Handbook").snippet
    assert answer in long and len(long) <= 700
    assert long.startswith("…") and long.endswith("…")


async def test_docs_search_returns_a_short_article_whole(session, tenant, no_faults) -> None:
    body = "Refunds within 30 days of service. " * 10
    session.add(SbDocument(tenant_id=tenant.id, title="Refund policy", body=body.strip()))
    await session.flush()
    hits = await SandboxDocs(session, tenant.id, no_faults).search("refund", k=1)
    assert hits[0].snippet == body.strip()
