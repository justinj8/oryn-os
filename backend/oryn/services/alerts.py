"""Emails people when a request is waiting for them, so nobody has to watch the screen.

Who is told is worked out from what is waiting, not passed in: whoever can decide it (``decision_rules``), as far as
they want to be told (``memberships.alerts``). The activities that create or escalate a request call ``tell_soon``;
a small loop in the worker calls ``tell`` once a minute for whatever they couldn't do:

* a person hears about each request once per rung of the ladder. The note that they were told commits before the email
  goes, so a retried activity or a second worker can't send it again;
* after an email a person is left alone for a few minutes, and what came in meanwhile goes out as one;
* an email that didn't go is tried again a little later, then less and less often. It never fails the work that
  asked for it.

Invented and past work (seeded history, practice, made-up traffic) asks nobody, and without SMTP nothing is sent."""

import asyncio
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from oryn.connectors.smtp import MailError, SmtpServer
from oryn.core.config import Settings
from oryn.core.db import system_session, tenant_session
from oryn.core.logging import log
from oryn.core.tenancy import Role
from oryn.models import (
    Approval,
    ApprovalStatus,
    Event,
    Membership,
    RequestKind,
    Run,
    SbActionLog,
    Tenant,
    User,
    WorkflowVersion,
)
from oryn.policies.escalation import EscalationPolicy, next_escalation
from oryn.services.decision_rules import blocked_reason

GATHER = timedelta(minutes=5)  # after an email, what comes in for this long goes out together
TRY_AGAIN = timedelta(minutes=2)  # an email not known to have gone by now didn't; doubles with each try
TRY_AGAIN_MOST = timedelta(minutes=30)
EVERY_S = 60.0
SEND_WITHIN_S = 10.0  # for one workspace, so a mail server that hangs can't hold everything up
HOLD_UP_S = 3.0  # the most a request waits for its emails: someone may be on the phone while it is made
MAX_LISTED = 10
TOLD = "alert"  # sb_action_log.tool


class Wants(StrEnum):
    every = "every"  # every request they can decide, and again each time it moves up
    reaches_me = "reaches_me"  # once, when nobody more junior is left to decide it, or none answered a customer
    never = "never"


# An owner can decide everything, and would hear about everything.
DEFAULT = Wants.reaches_me


def wants(alerts: dict[str, Any] | None) -> Wants:
    try:
        return Wants((alerts or {}).get("requests", DEFAULT))
    except ValueError:
        return DEFAULT


@dataclass
class Letter:
    to: str
    subject: str
    body: str
    keys: list[str]


@dataclass
class _Waiting:
    approval: Approval
    run: Run
    policy: EscalationPolicy


# ------------------------------------------------------------------ who, and when
async def tell(tenant_id: uuid.UUID, settings: Settings, within_s: float = SEND_WITHIN_S) -> None:
    """Email everyone in this workspace who has something waiting that they haven't heard about."""
    if not settings.smtp_url:
        return
    letters = await _claim(tenant_id, settings)
    server = SmtpServer(settings.smtp_url, settings.smtp_from)
    until = asyncio.get_running_loop().time() + within_s
    for letter in letters:
        left = until - asyncio.get_running_loop().time()
        if left <= 0:
            break  # the loop tries the rest again
        try:
            await server.send(letter.to, letter.subject, letter.body, letter.keys[0], within_s=left)
        except MailError as e:
            log.warning("alerts.not_sent", to=letter.to, error=str(e), gave_up=e.refused)
            if not e.refused:
                continue
        await _settle(tenant_id, letter.keys)


async def _claim(tenant_id: uuid.UUID, settings: Settings) -> list[Letter]:
    now = datetime.now(UTC)
    async with tenant_session(tenant_id) as s:
        # One at a time per workspace: two requests made at the same moment become one email, not two.
        await s.execute(text("select pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"alerts:{tenant_id}"})
        found = await _requests(s, now)
        waiting = [(a, r) for a, r in found if a.status == ApprovalStatus.pending]
        if not waiting:
            return []
        q = select(Membership, User).join(User, User.id == Membership.user_id).order_by(User.email)
        members = [(m, u) for m, u in await s.execute(q)]
        roles = {m.user_id: m.role for m, _ in members}
        keys = [_key(a, n, u) for a, _ in found for n in range(a.escalation_level + 1) for u in roles]
        told = await _told(s, keys, now)
        policies = await _policies(s, [r for _, r in waiting])
        tenant = (await s.execute(select(Tenant).where(Tenant.id == tenant_id))).scalar_one()
        letters: list[Letter] = []
        for m, user in members:
            due = [
                _Waiting(a, r, policies.get(r.workflow_version_id, EscalationPolicy()))
                for a, r in waiting
                if _due(a, r, m, roles, told)
            ]
            mine = [at for k, at in told.items() if k.endswith(f":{user.id}")]
            just_told = any(at > now - GATHER for at in mine)
            soon = any(w.approval.expires_at and w.approval.expires_at < now + 2 * GATHER for w in due)
            if not due or (just_told and not soon):
                continue
            keys = [_key(w.approval, w.approval.escalation_level, user.id) for w in due]
            letters.append(Letter(user.email, *_write(due, tenant, settings.public_base_url, now), keys))
            await _note(s, tenant_id, keys, now)
    return letters


async def _requests(s: AsyncSession, now: datetime) -> list[tuple[Approval, Run]]:
    """What is waiting, and what was until a few minutes ago (people may just have been told about it)."""
    q = (
        select(Approval, Run)
        .join(Run, Run.id == Approval.run_id)
        .outerjoin(Event, Event.id == Run.trigger_event_id)
        .where(
            or_(Approval.status == ApprovalStatus.pending, Approval.updated_at > now - GATHER),
            Run.kind != "practice",
            Approval.requested_at > Approval.created_at - timedelta(minutes=1),  # else it stands for the past
            or_(
                Event.id.is_(None),
                # Seeded events (the latest are shifted by only seconds), and the made-up traffic.
                and_(Event.source != "backfill", Event.idempotency_key.not_like("traffic:%")),
            ),
        )
        .order_by(Approval.requested_at)
    )
    return [(a, r) for a, r in await s.execute(q)]


def _key(a: Approval, level: int, user_id: uuid.UUID) -> str:
    return f"alert:{a.id}:{level}:{user_id}"


async def _told(s: AsyncSession, keys: Sequence[str], now: datetime) -> dict[str, datetime]:
    """Which of these are done, or being done right now, and when."""
    q = select(SbActionLog.idempotency_key, SbActionLog.created_at, SbActionLog.result).where(
        SbActionLog.idempotency_key.in_(keys)
    )
    return {k: at for k, at, result in await s.execute(q) if result.get("sent") or at > now - _pause(result)}


def _pause(result: dict[str, Any]) -> timedelta:
    return min(TRY_AGAIN * 2 ** min(result.get("tries", 1) - 1, 10), TRY_AGAIN_MOST)


def _due(a: Approval, run: Run, m: Membership, roles: dict[uuid.UUID, Role], told: dict[str, datetime]) -> bool:
    choice = wants(m.alerts)
    if choice is Wants.never or blocked_reason(a, run, user_id=m.user_id, role=m.role, people=roles):
        return False
    if choice is Wants.every:
        return _key(a, a.escalation_level, m.user_id) not in told
    can = [r for u, r in roles.items() if blocked_reason(a, run, user_id=u, role=r, people=roles) is None]
    reached = min(r.rank for r in can)
    if a.kind == RequestKind.customer:  # stays an operator's to answer, so who hears that nobody has is the level's
        reached += a.escalation_level
    if m.role.rank > reached:
        return False
    return not any(_key(a, n, m.user_id) in told for n in range(a.escalation_level + 1))


async def _note(s: AsyncSession, tenant_id: uuid.UUID, keys: Sequence[str], now: datetime) -> None:
    first = {"sent": False, "tries": 1}
    rows = [
        dict(id=uuid.uuid4(), tenant_id=tenant_id, tool=TOLD, idempotency_key=k, result=first, created_at=now)
        for k in keys
    ]
    tries = SbActionLog.result["tries"].as_integer() + 1
    await s.execute(
        insert(SbActionLog)
        .values(rows)
        .on_conflict_do_update(
            index_elements=["tenant_id", "idempotency_key"],
            set_={"created_at": now, "result": func.jsonb_build_object("sent", False, "tries", tries)},
        )
    )


async def _settle(tenant_id: uuid.UUID, keys: Sequence[str]) -> None:
    async with tenant_session(tenant_id) as s:
        await s.execute(update(SbActionLog).where(SbActionLog.idempotency_key.in_(keys)).values(result={"sent": True}))


async def _policies(s: AsyncSession, runs: Sequence[Run]) -> dict[uuid.UUID | None, EscalationPolicy]:
    versions = {r.workflow_version_id for r in runs if r.workflow_version_id}
    if not versions:
        return {}
    q = select(WorkflowVersion.id, WorkflowVersion.definition).where(WorkflowVersion.id.in_(versions))
    return {
        i: EscalationPolicy.model_validate((d.get("policies") or {}).get("escalation") or {})
        for i, d in await s.execute(q)
    }


# ------------------------------------------------------------------ what it says
SUBJECT = {
    RequestKind.action: "an approval is waiting for you",
    RequestKind.gate: "an approval is waiting for you",
    RequestKind.question: "an agent has a question for you",
    RequestKind.failure: "a step failed and needs a decision",
    RequestKind.budget: "an agent reached its limit and needs a decision",
    RequestKind.customer: "a customer is waiting for a reply",
}
STOPS = (RequestKind.failure, RequestKind.budget)
GOES_TO = {Role.operator: "an operator", Role.admin: "an admin", Role.owner: "an owner"}


_LINK = re.compile(r"[\w+.-]{0,20}://\S+|\b(?:www\.|mailto:)\S+", re.IGNORECASE)
_EMAIL = r"[\w.+-]{1,64}@(?:[\w-]{1,63}\.){1,8}[^\W\d_]{2,}(?![\w/@-]|\.\w|:\d)"
# A dot that could be inside a web address: letters follow it. Not a tool's name (send_email) or a file's ending.
_DOT = (
    r"(?<=\w)([.\uff0e\u3002\uff61])(?!(?:pdf|docx?|xlsx?|csv|txt|jpe?g|png)\b)"
    r"(?=(?:xn--[\w-]+|[^\W\d_]{2,})(?!_*[^\W_]))"
)
_ADDRESS = re.compile(f"({_EMAIL})|{_DOT}", re.IGNORECASE)


def _line(words: str, limit: int) -> str:
    line = " ".join(words.split())
    return line[: limit - 1].rstrip() + "…" if len(line) > limit else line


def _plain(words: str, limit: int = 300) -> str:
    """Words an agent or a customer may have written, as one line with nothing to click: an email from Oryn OS must not
    be a way to send the team somewhere. Mail programs make links of bare addresses too, so those get a space after
    each dot, which does no harm where it was only a missing space. Email addresses stay: who a message goes to is
    often what is being decided."""
    words = _LINK.sub("[link]", words)
    return _line(_ADDRESS.sub(lambda m: m[1] or f"{m[2]} ", words), limit)


def _deadline(w: _Waiting, tz: str) -> str:
    a = w.approval
    if a.expires_at is None:
        return "It waits until someone answers."
    at = a.expires_at.astimezone(ZoneInfo(tz))
    place = tz.rsplit("/", 1)[-1].replace("_", " ")
    step = next_escalation(a.min_role, a.escalation_level, w.policy)
    if step.next_role:
        then = f"it goes to {GOES_TO.get(step.next_role, step.next_role.value)}"
    else:
        then = "the run stops" if a.kind in STOPS else "it counts as a no"
    return f"If nobody decides by {at:%H:%M} on {at:%a %b} {at.day} ({place} time), {then}."


def _item(w: _Waiting, tz: str, base_url: str, workspace: str) -> str:
    about = _plain(w.run.title, 160)
    return "\n".join(
        [
            _plain(w.approval.description) or "A request",
            *([f"For: {about}"] if about else []),
            _deadline(w, tz),
            f"{base_url}/approvals/{w.approval.id}?workspace={workspace}",
        ]
    )


def _write(due: Sequence[_Waiting], tenant: Tenant, base_url: str, now: datetime) -> tuple[str, str]:
    """Subject and text. The subject shows on a locked phone, so it never says who the customer is or what they said."""
    base_url, name = base_url.rstrip("/"), _line(tenant.name, 60)
    items = [_item(w, tenant.timezone, base_url, tenant.slug) for w in due[:MAX_LISTED]]
    if len(due) == 1:
        a = due[0].approval
        what = SUBJECT.get(a.kind, "something is waiting for you")
        subject, lines = f"{name}: {what}", items
        if a.escalation_level:
            subject += f", and nobody has {'answered' if a.kind == RequestKind.customer else 'decided'} yet"
    else:
        subject = f"{name}: {len(due)} things are waiting for you"
        lines = [f"{len(due)} things are waiting for you.", *(f"{n}. {i}" for n, i in enumerate(items, 1))]
        if len(due) > MAX_LISTED:
            lines.append(f"And {len(due) - MAX_LISTED} more: {base_url}/approvals?workspace={tenant.slug}")
    foot = (
        f"You get this because you can decide requests in {name}. "
        f"Choose which emails you get, or none: {base_url}/settings?workspace={tenant.slug}"
    )
    return subject, "\n\n".join([*lines, f"--\n{foot}"]) + "\n"


async def send_test(to: str, workspace: str, settings: Settings) -> str | None:
    """Sends one email to show that they arrive. Returns what went wrong, or None."""
    if not settings.smtp_url:
        return "Email isn't set up, so nothing was sent. Whoever runs Oryn OS should set SMTP_URL and SMTP_FROM."
    name = _line(workspace, 60)
    body = "This is the test you asked for in Settings. It arrived, so emails from Oryn OS reach you.\n"
    try:
        server = SmtpServer(settings.smtp_url, settings.smtp_from)
        await server.send(to, f"{name}: your test email", body, f"alert:test:{uuid.uuid4()}", within_s=SEND_WITHIN_S)
    except MailError as e:
        return str(e)
    return None


# ------------------------------------------------------------------ from activities, and the loop
_sending: set[asyncio.Task[None]] = set()


async def tell_soon(tenant_id: uuid.UUID, settings: Settings) -> None:
    """For an activity that made or moved a request. Never raises. A slow mail server is left to finish on its own;
    if the worker stops first, the loop finds that nobody was told."""
    if not settings.smtp_url:
        return
    task = asyncio.create_task(_tell_quietly(tenant_id, settings))
    _sending.add(task)
    task.add_done_callback(_sending.discard)
    await asyncio.wait({task}, timeout=HOLD_UP_S)


async def _tell_quietly(tenant_id: uuid.UUID, settings: Settings) -> None:
    try:
        await tell(tenant_id, settings)
    except Exception as e:
        log.warning("alerts.failed", tenant_id=str(tenant_id), error=str(e))


async def alerts_loop(settings: Settings, every_s: float = EVERY_S) -> None:
    if not settings.smtp_url:
        return
    while True:
        await asyncio.sleep(every_s)
        try:
            async with system_session() as s:
                tenants = (await s.execute(select(Tenant.id))).scalars().all()
            for tenant_id in tenants:
                await _tell_quietly(tenant_id, settings)
        except Exception as e:
            log.warning("alerts.tick_failed", error=str(e))
