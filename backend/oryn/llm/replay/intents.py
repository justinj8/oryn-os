"""Keyword intent classifier used by the offline Replay model."""

import re
from datetime import date, timedelta
from enum import StrEnum


class Intent(StrEnum):
    book_appointment = "book_appointment"
    reschedule = "reschedule"
    select_slot = "select_slot"
    pricing = "pricing"
    refund = "refund"
    billing_question = "billing_question"
    support_issue = "support_issue"
    person = "person"
    greeting = "greeting"
    goodbye = "goodbye"
    unknown = "unknown"


_RULES: list[tuple[Intent, tuple[str, ...]]] = [
    # Questions *about* a policy are knowledge-base questions, not requests to act.
    (Intent.support_issue, ("policy", "policies", "how do refunds work")),
    (Intent.refund, ("refund", "money back", "chargeback", "overcharged")),
    (Intent.reschedule, ("reschedule", "move my appointment", "change my appointment", "cancel my appointment")),
    (
        Intent.select_slot,
        (
            "first one",
            "second one",
            "third one",
            "that works",
            "works for me",
            "option 1",
            "option 2",
            "option 3",
            "the first",
            "the second",
            "the third",
        ),
    ),
    (
        Intent.book_appointment,
        (
            "book",
            "appointment",
            "schedule",
            "visit",
            "consult",
            "come out",
            "availability",
            "available",
            "cleaning",
            "checkup",
        ),
    ),
    (Intent.pricing, ("price", "cost", "quote", "how much", "estimate", "pricing")),
    (Intent.billing_question, ("invoice", "bill", "payment", "charge", "receipt")),
    (
        Intent.support_issue,
        (
            "broken",
            "not working",
            "noise",
            "leak",
            "problem",
            "issue",
            "help",
            "error",
            "won't",
            "doesn't",
            "stopped",
            "warranty",
            "policy",
            "hours",
            "pain",
            "tooth",
        ),
    ),
    (Intent.goodbye, ("thanks", "thank you", "bye", "that's all")),
    (Intent.greeting, ("hello", "hi ", "hey", "good morning", "good afternoon")),
]


_PERSON = re.compile(
    r"\b(?:need|want|get|give me|like|speak|talk|chat)\b[^.?!]{0,30}\b(?:person|human|representative|manager)\b"
    r"|\b(?:speak|talk|chat) (?:to|with) (?:someone|somebody|an agent)\b"
    r"|\b(?:someone|somebody|anyone|you) (?:please )?(?:call|phone|ring) me\b"
    r"|^(?:an? )?(?:real |live )?(?:person|human|representative)(?:,? please)?$"
)
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def classify(text: str) -> Intent:
    if _PERSON.search(text.lower().strip(" .!?")):
        return Intent.person
    t = f" {text.lower().strip()} "
    for intent, words in _RULES:
        if any(w in t for w in words):
            return intent
    if re.fullmatch(r"\s*(hi|hey|hello)[!. ]*", t):
        return Intent.greeting
    return Intent.unknown


def day_asked(text: str, today: date) -> date | None:
    """The day a customer names: "tomorrow", "Tuesday", "next Friday"."""
    t = text.lower()
    if "tomorrow" in t:
        return today + timedelta(days=1)
    if re.search(r"\btoday\b", t):
        return today
    if m := re.search(rf"\b(next )?({'|'.join(_DAYS)})\b", t):
        ahead = (_DAYS.index(m[2]) - today.weekday()) % 7
        return today + timedelta(days=ahead or (7 if m[1] else 0))
    return None


_NTH = (("first", "1st"), ("second", "2nd"), ("third", "3rd"))
_NUMBER = {"1": 0, "one": 0, "2": 1, "two": 1, "3": 2, "three": 2}
# "2", "option 2 please", "I'll take two", but not "Tuesday at 1", "2pm" or "one of us"
_BY_NUMBER = re.compile(
    r"(?:^\W*|\b(?:option|number|slot|choice|time|take|pick|choose|go with)\s+#?)(1|2|3|one|two|three)\b"
    r"(?!\s*(?::|\.\d|am\b|pm\b|a\.m|p\.m|o'clock|of\b))"
)


def slot_choice(text: str) -> int | None:
    """Which of the times just offered a customer picks: "the second one" is 1. None if they don't say."""
    t = text.lower()
    for i, words in enumerate(_NTH):
        if any(re.search(rf"\b{w}\b", t) for w in words):
            return i
    if m := _BY_NUMBER.search(t):
        return _NUMBER[m[1]]
    if any(w in t for w in ("that works", "works for me", "yes", "sounds good", "perfect")):
        return 0
    return None
