"""People hear that something is waiting for them, once, and only when they can do something about it."""

import asyncio
import re
import time
import uuid
from contextlib import suppress
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, update
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment

from oryn.core.config import get_settings
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import (
    Approval,
    ApprovalStatus,
    Conversation,
    Event,
    Membership,
    RequestKind,
    Run,
    SbActionLog,
    Tenant,
    User,
)
from oryn.orchestration.models import FlagForHumanInput, RequestApprovalInput, UpdateApprovalInput
from oryn.services import alerts
from tests.factories import make_member, make_tenant


@pytest.fixture
async def team(tenant) -> dict[str, str]:
    """One person per role, by role."""
    return {r.value: (await make_member(tenant, r, f"{r.value}@acme.test")).email for r in Role}


def ask(tenant, run_id, key: str = "k", **kw) -> RequestApprovalInput:
    fields = {
        "step_id": "s",
        "tool": "billing.issue_refund",
        "idempotency_key": key,
        "description": "Refund $120 on INV-1001",
        "min_role": Role.operator,
        "expires_in_s": 3600,
        **kw,
    }
    return RequestApprovalInput(tenant_id=tenant.id, run_id=run_id, **fields)


def moved_up(tenant, run_id, approval_id, role: Role, level: int, wait: int | None = 3600) -> UpdateApprovalInput:
    return UpdateApprovalInput(
        tenant_id=tenant.id,
        run_id=run_id,
        approval_id=approval_id,
        status=ApprovalStatus.pending,
        min_role=role,
        escalation_level=level,
        expires_in_s=wait,
    )


async def chose(email: str, requests: str) -> None:
    async with owner_session() as s:
        who = select(User.id).where(User.email == email).scalar_subquery()
        await s.execute(update(Membership).where(Membership.user_id == who).values(alerts={"requests": requests}))


async def later(**ago) -> None:
    """Pretend every email so far went out this long ago."""
    async with owner_session() as s:
        await s.execute(
            update(SbActionLog)
            .where(SbActionLog.tool == "alert")
            .values(created_at=datetime.now(UTC) - timedelta(**ago))
        )


def recipients(mail) -> list[str]:
    return [m["To"] for m in mail.mail]


async def test_the_people_who_can_decide_are_told_what_who_and_by_when(mail, tenant, run_row, acts, team) -> None:
    async with owner_session() as s:
        await s.execute(update(Run).values(title="Ticket for Dana Reyes"))
    approval_id = await acts.request_approval(ask(tenant, run_row))
    (m,) = mail.mail
    assert (m["To"], m["Subject"]) == ("operator@acme.test", "Acme: an approval is waiting for you")
    text = m.get_payload(decode=True).decode()
    assert "Refund $120 on INV-1001" in text and "For: Ticket for Dana Reyes" in text
    assert re.search(r"by \w{3} \w{3} \d+, \d+:\d\d [AP]M \(New York time\), it goes to an admin\.", text)
    base = get_settings().public_base_url
    assert f"{base}/approvals/{approval_id}?workspace=acme" in text and f"{base}/settings?workspace=acme" in text


async def test_a_retried_activity_does_not_tell_anyone_twice(mail, tenant, run_row, acts, team) -> None:
    await chose(team["owner"], "every")
    first = await acts.request_approval(ask(tenant, run_row))
    assert await acts.request_approval(ask(tenant, run_row)) == first
    await asyncio.gather(*(alerts.tell(tenant.id, acts.settings) for _ in range(4)))
    await later(days=1)
    await alerts.tell(tenant.id, acts.settings)
    assert sorted(recipients(mail)) == ["operator@acme.test", "owner@acme.test"]


async def test_each_rung_tells_the_people_it_reaches(mail, tenant, run_row, acts, team) -> None:
    a = await acts.request_approval(ask(tenant, run_row))
    await acts.update_approval_status(moved_up(tenant, run_row, a, Role.admin, 1))
    await acts.update_approval_status(moved_up(tenant, run_row, a, Role.owner, 2, None))
    assert recipients(mail) == ["operator@acme.test", "admin@acme.test", "owner@acme.test"]
    assert mail.mail[1]["Subject"] == "Acme: an approval is waiting for you, and nobody has decided yet"
    assert "It waits until someone answers." in mail.mail[2].get_payload(decode=True).decode()


async def test_an_owner_on_their_own_is_told_at_once_and_only_once(mail, tenant, run_row, acts) -> None:
    await make_member(tenant, Role.owner, "sam@acme.test")
    a = await acts.request_approval(ask(tenant, run_row))
    await later(hours=1)
    await acts.update_approval_status(moved_up(tenant, run_row, a, Role.admin, 1))
    await later(hours=1)
    await acts.update_approval_status(moved_up(tenant, run_row, a, Role.owner, 2))
    assert recipients(mail) == ["sam@acme.test"]


async def test_each_person_chooses(mail, tenant, run_row, acts, team) -> None:
    await chose(team["operator"], "never")
    await chose(team["owner"], "every")
    a = await acts.request_approval(ask(tenant, run_row))
    assert recipients(mail) == ["owner@acme.test"]
    await later(hours=1)
    await acts.update_approval_status(moved_up(tenant, run_row, a, Role.admin, 1))
    assert sorted(recipients(mail)) == ["admin@acme.test", "owner@acme.test", "owner@acme.test"]


async def test_nobody_is_told_about_what_they_cannot_decide(mail, tenant, run_row, acts, team) -> None:
    """Whoever started the run can't sign it off, so the next person up is the first who can."""
    starter = await make_member(tenant, Role.admin, "starter@acme.test")
    await chose("starter@acme.test", "every")
    async with owner_session() as s:
        await s.execute(update(Run).values(started_by_user_id=starter.id))
    await acts.request_approval(ask(tenant, run_row, min_role=Role.admin))
    assert recipients(mail) == ["admin@acme.test"]
    other = await make_tenant("globex")
    await make_member(other, Role.owner, "elsewhere@globex.test")
    await alerts.tell(other.id, acts.settings)
    assert "elsewhere@globex.test" not in recipients(mail)


async def test_what_the_customer_wrote_stays_out_of_the_subject_and_links_out_of_the_text(
    mail, tenant, run_row, acts, team
) -> None:
    asks = "Dana says: confirm at https://evil.test/login\r\nBcc: all@acme.test and www.evil.test"
    await acts.request_approval(ask(tenant, run_row, tool=None, kind=RequestKind.question, description=asks))
    (m,) = mail.mail
    assert m["Subject"] == "Acme: an agent has a question for you" and m["Bcc"] is None
    text = m.get_payload(decode=True).decode()
    assert "evil" not in text and "Dana says: confirm at [link] Bcc: all@acme.test and [link]" in text


@pytest.mark.parametrize(
    ("written", "sent"),
    [
        ("see https://evil.test/login now", "see [link] now"),
        ("(HTTP://evil.test)", "([link]"),
        ("_https://evil.test", "[link]"),
        ("ftp://evil.test/a and mailto:pay@evil.test?subject=hi", "[link] and [link]"),
        ("go to www.evil.test", "go to [link]"),
        # Mail programs make links of these on their own.
        ("pay at evil-billing.com/login", "pay at evil-billing. com/login"),
        ("evil.com", "evil. com"),
        ("EVIL.COM, Evil.Com or evil.com.", "EVIL. COM, Evil. Com or evil. com."),
        ("shop.evil.co.uk:8080?x=1", "shop. evil. co. uk:8080?x=1"),
        ("a.com-x.net evil.com_", "a. com-x. net evil. com_"),
        ("evil.xn--p1ai and пример.рф", "evil. xn--p1ai and пример. рф"),
        ("url=evil.com, dana@evil.com/login", "url=evil. com, dana@evil. com/login"),
        ("invoice.pdf.evil.com", "invoice.pdf. evil. com"),
    ],
)
def test_nothing_an_agent_or_a_customer_wrote_becomes_a_link(written, sent) -> None:
    assert alerts._plain(written) == sent


@pytest.mark.parametrize(
    "words",
    [
        "Refund $1,200.50 at 10:30, about 2.5 hours at $45.50/hour",
        "e.g. a new filter, i.e. the 3.5mm one, at 9 a.m. in the U.S.",
        "Ask Dr. Smith... or J. P. Morgan and/or both",
        "Send quote.pdf and photo.JPG",
        "messaging.send_email (to=dana.reyes+hvac@mail.example.co.uk, subject=Hi)",
        "Dana (dana@example.com) wrote. She wants INV-1001 back.",
    ],
)
def test_ordinary_words_and_who_an_email_goes_to_stay_as_written(words) -> None:
    assert alerts._plain(words) == words


def test_a_missing_space_after_a_full_stop_is_only_put_in() -> None:
    assert alerts._plain("Dr.Smith said it broke.please help") == "Dr. Smith said it broke. please help"


def test_very_long_words_are_no_trouble() -> None:
    started = time.perf_counter()
    for junk in ("a" * 50_000, "a." * 25_000, "a@" * 25_000, "a.b@" * 12_000, "-" * 50_000):
        alerts._plain(junk)
    assert time.perf_counter() - started < 2


async def test_a_workspace_named_like_an_address_keeps_its_name(mail, tenant, run_row, acts, team) -> None:
    async with owner_session() as s:
        await s.execute(update(Tenant).values(name="Smile.io"))
    await acts.request_approval(ask(tenant, run_row))
    assert mail.mail[0]["Subject"] == "Smile.io: an approval is waiting for you"


async def _nobody_is_asked(mail, tenant, acts) -> None:
    await alerts.tell(tenant.id, acts.settings)
    assert mail.tried == 0


async def test_seeded_runs_email_nobody(mail, tenant, run_row, acts, team) -> None:
    await acts.request_approval(ask(tenant, run_row, time_offset_seconds=-5 * 3600))
    await _nobody_is_asked(mail, tenant, acts)


async def test_practice_emails_nobody(mail, tenant, run_row, acts, team) -> None:
    async with owner_session() as s:
        await s.execute(update(Run).values(kind="practice"))
    with pytest.raises(ApplicationError, match="nobody is asked"):
        await acts.request_approval(ask(tenant, run_row))
    async with owner_session() as s:  # and if there were a request all the same
        s.add(
            Approval(
                tenant_id=tenant.id,
                run_id=run_row,
                step_id="x",
                description="Send the quote",
                idempotency_key="planted",
                min_role=Role.operator,
                requested_at=datetime.now(UTC),
            )
        )
    await _nobody_is_asked(mail, tenant, acts)


@pytest.mark.parametrize(("source", "key"), [("simulator", "traffic:1"), ("backfill", "b1")])
async def test_invented_events_email_nobody(mail, tenant, run_row, acts, team, source, key) -> None:
    event = Event(id=uuid.uuid4(), tenant_id=tenant.id, type="e", source=source, idempotency_key=key, payload={})
    async with owner_session() as s:
        s.add(event)
        await s.flush()
        await s.execute(update(Run).values(trigger_event_id=event.id))
    await acts.request_approval(ask(tenant, run_row))
    await _nobody_is_asked(mail, tenant, acts)


async def test_without_a_mail_server_nothing_is_noted_as_sent(tenant, run_row, acts, team) -> None:
    await acts.request_approval(ask(tenant, run_row))
    async with owner_session() as s:
        assert (await s.execute(select(SbActionLog))).first() is None


async def test_several_requests_in_a_few_minutes_are_one_email(mail, tenant, run_row, acts, team) -> None:
    for n in range(4):
        await acts.request_approval(ask(tenant, run_row, f"k{n}", description=f"Refund {n}"))
    assert len(mail.mail) == 1  # the first goes at once
    await alerts.tell(tenant.id, acts.settings)
    assert len(mail.mail) == 1
    await later(minutes=6)
    await alerts.tell(tenant.id, acts.settings)
    assert [m["Subject"] for m in mail.mail[1:]] == ["Acme: 3 things are waiting for you"]
    text = mail.mail[1].get_payload(decode=True).decode()
    assert "Refund 0" not in text and all(f"{n}. Refund {n}" in text for n in (1, 2, 3))


async def test_a_request_about_to_run_out_does_not_wait_for_others(mail, tenant, run_row, acts, team) -> None:
    await acts.request_approval(ask(tenant, run_row, "k1"))
    await acts.request_approval(ask(tenant, run_row, "k2", expires_in_s=300))
    assert len(mail.mail) == 2


async def test_a_request_decided_meanwhile_is_not_in_the_email(mail, tenant, run_row, acts, team) -> None:
    await acts.request_approval(ask(tenant, run_row, "k1"))
    a = await acts.request_approval(ask(tenant, run_row, "k2"))
    async with owner_session() as s:
        await s.execute(update(Approval).where(Approval.id == a).values(status=ApprovalStatus.approved))
    await later(minutes=6)
    await alerts.tell(tenant.id, acts.settings)
    assert len(mail.mail) == 1


async def test_a_mail_failure_never_fails_the_request_and_is_tried_again(mail, tenant, run_row, acts, team) -> None:
    mail.password = "changed"
    a = await acts.request_approval(ask(tenant, run_row))
    async with owner_session() as s:
        assert (await s.get(Approval, a)).status == "pending"
    assert mail.tried == 1 and not mail.mail
    mail.password = "right"
    await alerts.tell(tenant.id, acts.settings)
    assert not mail.mail  # not straight away: it may still have been on its way
    await later(minutes=3)
    await alerts.tell(tenant.id, acts.settings)
    assert recipients(mail) == ["operator@acme.test"]


async def test_a_mail_server_that_keeps_failing_is_asked_less_and_less(mail, tenant, run_row, acts, team) -> None:
    mail.password = "changed"
    await acts.request_approval(ask(tenant, run_row, kind=RequestKind.question, expires_in_s=None))
    for minutes, tried in ((3, 2), (3, 2), (5, 3), (7, 3), (9, 4), (17, 5), (29, 5), (31, 6), (31, 7)):
        await later(minutes=minutes)
        await alerts.tell(tenant.id, acts.settings)
        assert mail.tried == tried, minutes


async def test_an_address_that_does_not_exist_is_tried_once_and_holds_up_nobody(
    mail, tenant, run_row, acts, team
) -> None:
    await make_member(tenant, Role.operator, "gone@acme.test")
    mail.refuses.add("gone@acme.test")
    await acts.request_approval(ask(tenant, run_row))
    assert recipients(mail) == ["operator@acme.test"]
    await later(days=1)
    before = mail.tried
    await alerts.tell(tenant.id, acts.settings)
    assert mail.tried == before


async def test_a_mistyped_address_holds_up_nobody(mail, tenant, run_row, acts) -> None:
    await make_member(tenant, Role.owner, "maria@acme..test")
    zoe = await make_member(tenant, Role.owner, "zoe@acme.test")
    await ActivityEnvironment().run(acts.request_approval, ask(tenant, run_row, min_role=Role.owner))
    assert recipients(mail) == [zoe.email]


async def test_a_mail_server_that_hangs_does_not_hold_up_the_work(
    mail, tenant, run_row, acts, team, monkeypatch
) -> None:
    monkeypatch.setattr(alerts, "HOLD_UP_S", 0.2)
    monkeypatch.setattr(alerts, "SEND_WITHIN_S", 1.0)
    mail.answers = False
    async with asyncio.timeout(1):
        await acts.request_approval(ask(tenant, run_row))
    await asyncio.gather(*alerts._sending)


async def test_a_request_made_some_other_way_is_picked_up_by_the_loop(mail, tenant, run_row, acts, team) -> None:
    now = datetime.now(UTC)
    a = Approval(
        tenant_id=tenant.id,
        run_id=run_row,
        step_id="chat",
        kind=RequestKind.customer,
        description="Wants to talk to a manager",
        idempotency_key="c1",
        min_role=Role.operator,
        requested_at=now,
    )
    async with owner_session() as s:
        s.add(a)
    with suppress(TimeoutError):
        async with asyncio.timeout(1.5):
            await alerts.alerts_loop(acts.settings, every_s=0.05)
    assert mail.mail[0]["Subject"] == "Acme: a customer is waiting for a reply"


async def test_a_waiting_customer_reaches_more_people_the_longer_nobody_answers(
    mail, tenant, run_row, acts, team
) -> None:
    async with owner_session() as s:
        chat = Conversation(tenant_id=tenant.id, channel="chat", external_id="s1", temporal_workflow_id="c1")
        s.add(chat)
        await s.flush()
        chat_id = chat.id
    needs_a_person = FlagForHumanInput(
        tenant_id=tenant.id, run_id=run_row, conversation_id=chat_id, reason="They asked for a person"
    )
    made = await ActivityEnvironment().run(acts.flag_for_human, needs_a_person)
    assert recipients(mail) == ["operator@acme.test"]
    assert mail.mail[0]["Subject"] == "Acme: a customer is waiting for a reply"
    await ActivityEnvironment().run(acts.flag_for_human, needs_a_person)
    assert len(mail.mail) == 1  # flagged again while it is open: still the same request
    for level in (1, 2):  # an operator can answer it all along, but none of them has
        still = UpdateApprovalInput(
            tenant_id=tenant.id,
            run_id=run_row,
            approval_id=made.approval_id,
            status=ApprovalStatus.pending,
            escalation_level=level,
        )
        await acts.update_approval_status(still)
    assert recipients(mail) == ["operator@acme.test", "admin@acme.test", "owner@acme.test"]
    assert mail.mail[1]["Subject"] == "Acme: a customer is waiting for a reply, and nobody has answered yet"
