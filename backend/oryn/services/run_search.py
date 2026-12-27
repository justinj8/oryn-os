"""Finding runs the way people ask for them: by title, or by who they were for."""

import re
from typing import Any

from sqlalchemy import func, or_, select

from oryn.models import Conversation, Event, Run, SbContact

MIN_PHONE_DIGITS = 4


def text_matches(column: Any, text: str) -> Any:
    """Substring match where %, _ and \\ in the user's text are literal characters, not wildcards."""
    escaped = text.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return column.ilike(f"%{escaped}%", escape="\\")


def _digits(column: Any) -> Any:
    return func.regexp_replace(column, r"\D", "", "g")


def _phone(text: str) -> str | None:
    """The digits of something typed as a phone number, however it is spaced; None if it isn't one."""
    digits = re.sub(r"\D", "", text)
    return digits if len(digits) >= MIN_PHONE_DIGITS and re.fullmatch(r"[\d\s()+.\-]+", text.strip()) else None


def run_matches(text: str) -> Any:
    """Runs titled like this, or for a customer with this name, company, email or phone.

    The customer is whoever the event or the conversation names, or the contact with that address: a message that
    only carries an email address is still found by the name on file."""
    phone = _phone(text)

    def any_of(name: Any, company: Any, email: Any, number: Any) -> Any:
        found = [text_matches(c, text) for c in (name, company, email, number)]
        return or_(*found, *([_digits(number).contains(phone)] if phone else []))

    said = {k: Event.payload[k].astext for k in ("name", "company", "email", "phone")}
    people = any_of(SbContact.name, SbContact.company, SbContact.email, SbContact.phone)
    emails = select(func.lower(SbContact.email)).where(people, SbContact.email.is_not(None))
    phones = select(_digits(SbContact.phone)).where(people, _digits(SbContact.phone) != "")
    events = select(Event.id).where(
        or_(
            any_of(said["name"], said["company"], said["email"], said["phone"]),
            func.lower(said["email"]).in_(emails),
            _digits(said["phone"]).in_(phones),
        )
    )
    address = Conversation.external_id
    chats = select(Conversation.run_id).where(
        Conversation.run_id.is_not(None),
        or_(
            Conversation.contact_id.in_(select(SbContact.id).where(people)),
            Conversation.channel.in_(["sms", "voice", "email"])
            & or_(
                text_matches(address, text),
                func.lower(address).in_(emails),
                _digits(address).in_(phones),
                *([_digits(address).contains(phone)] if phone else []),
            ),
        ),
    )
    return or_(text_matches(Run.title, text), Run.trigger_event_id.in_(events), Run.id.in_(chats))
