"""The small phrases the offline compiler reads: times, amounts, conditions and messages.

Each reader is pure. It returns what the words mean, or None when it can't say. Nothing here guesses:
a time without am or pm, or a message nobody wrote, comes back as a problem to show the person.
"""

import re
from dataclasses import dataclass, field
from typing import Any

from oryn.scheduling.cadence import Cadence
from oryn.workflows.dsl import ROLE_TO

# ------------------------------------------------------------------ numbers and durations
NUMBER_WORDS = {
    "a couple of": 2, "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12,
}  # fmt: skip
UNITS = {"minute": 60, "min": 60, "hour": 3600, "hr": 3600, "day": 86400, "week": 604800}
MAX_WAIT = 30 * 86400
COUNT = r"(?:\d+|" + "|".join(NUMBER_WORDS) + ")"
DURATION = rf"(?:half an hour|{COUNT}\s+(?:minute|min|hour|hr|day|week)s?)"
MONEY = r"\$?\s?(\d+(?:\.\d+)?)\s?(k)?\b"

_DURATION = re.compile(rf"^(?P<n>{COUNT})\s+(?P<unit>minute|min|hour|hr|day|week)s?$", re.I)


def count(word: str) -> int:
    w = " ".join(word.lower().split())
    return int(w) if w.isdigit() else NUMBER_WORDS[w]


def seconds(text: str) -> int | None:
    if text.strip().lower() == "half an hour":
        return 1800
    m = _DURATION.match(text.strip())
    return count(m["n"]) * UNITS[m["unit"].lower()] if m else None


def money(number: str, k: str | None) -> float:
    return float(number) * (1000 if k else 1)


def plain(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


# ------------------------------------------------------------------ timetables
_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_DAY = r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?"
_AND = r"(?:\s*,\s*(?:and\s+)?|\s+and\s+|\s*&\s*|\s+or\s+)"
_DAY_LIST = re.compile(rf"(?:on\s+)?(?P<days>{_DAY}(?:{_AND}(?:every\s+|on\s+)?{_DAY})*)\b", re.I)
_CLOCK = r"(?:noon|midnight|\d{1,2}(?::\d{2})?\s*[ap]m|\d{1,2}(?::\d{2})?)\b"
_TIMES = re.compile(rf"(?:at|@)\s+(?P<times>{_CLOCK}(?:{_AND}(?:at\s+)?{_CLOCK})*)", re.I)
_PART = {"morning": None, "afternoon": "15:00", "evening": "18:00", "night": "21:00"}
_HOURS = {  # what a bare hour means in each part of the day: 'evening at 7' is 19:00
    "morning": {h: h for h in range(1, 12)},
    "afternoon": {12: 12} | {h: h + 12 for h in range(1, 8)},
    "evening": {h: h + 12 for h in range(4, 12)},
    "night": {12: 0} | {h: h for h in range(1, 6)} | {h: h + 12 for h in range(6, 12)},
}
_ORDINALS = {
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "tenth": 10, "fifteenth": 15,
    "twentieth": 20, "last": -1,
}  # fmt: skip
_NTH = r"(?:\d{1,2}(?:st|nd|rd|th)?|" + "|".join(_ORDINALS) + ")"
_NTH_LIST = re.compile(
    rf"(?:on\s+)?the\s+(?P<nth>{_NTH}(?:{_AND}(?:the\s+)?{_NTH})*)(?:\s+day)?(?P<of>\s+of\s+(?:the|every|each)\s+month)?\b",
    re.I,
)
EVENT_FOR = {
    "daily": "schedule.daily",
    "weekly": "schedule.weekly",
    "monthly": "schedule.monthly",
    "interval": "schedule.interval",
}


@dataclass
class Timetable:
    cadence: Cadence
    said: str  # the words that were read
    rest: str  # what follows them
    problems: list[tuple[str, str]] = field(default_factory=list)  # (words, why they were left out)

    @property
    def event(self) -> str:
        return EVENT_FOR[self.cadence.kind]


def _clock(word: str, part: str | None = None) -> str | None:
    """'4pm' → '16:00'. None when it isn't a time, or could be morning or evening ('4', '4:30')."""
    w = word.lower().replace(" ", "")
    if w in ("noon", "midnight"):
        return "12:00" if w == "noon" else "00:00"
    half = w[-2:] if w.endswith(("am", "pm")) else None
    hour, _, minute = (w[:-2] if half else w).partition(":")
    h, mm = int(hour), int(minute or 0)
    if half:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if half == "pm" else 0)
    elif 1 <= h <= 12 and not hour.startswith("0"):
        if part in _HOURS:
            h = _HOURS[part].get(h, 24)
        elif not minute or h < 7:  # '9:30' is a time of day; '4:30' is nearly always in the afternoon
            return None
    return f"{h:02d}:{mm:02d}" if h < 24 and mm < 60 else None


def timetable(text: str) -> Timetable | None:
    """'Every Tuesday and Thursday at 4pm, have …' → the cadence, and the words after it."""
    s, said_times, part, problems = text, None, None, []

    def take(pattern: re.Pattern[str]) -> re.Match[str] | None:
        nonlocal s
        m = pattern.match(s.lstrip())
        if m:
            s = s.lstrip()[m.end() :]
        return m

    def read_times() -> None:
        nonlocal said_times
        said_times = take(_TIMES)

    def read_part() -> None:
        nonlocal part
        if m := take(re.compile(r"(?:(?:in the|at)\s+)?(morning|afternoon|evening|night)s?\b", re.I)):
            part = m[1].lower()

    read_times()
    kind: str | None = None
    days: list[int] = []
    nth: list[int] = []
    every, unit = None, "hours"

    def read_days() -> bool:
        nonlocal days
        m = take(_DAY_LIST)
        if m:
            days = sorted({_DAYS.index(d.lower().removesuffix("s")) for d in re.findall(_DAY, m["days"], re.I)})
        return m is not None

    def read_nth(of_month: bool) -> bool:
        nonlocal nth, s
        before, m = s, take(_NTH_LIST)
        if m and (m["of"] or not of_month):
            words = [w.lower() for w in re.findall(_NTH, m["nth"], re.I)]
            nth = [_ORDINALS[w] if w in _ORDINALS else int(re.sub(r"\D", "", w)) for w in words]
            if all(d == -1 or 1 <= d <= 31 for d in nth):
                return True
        s = before
        return False

    if m := take(re.compile(r"(daily|weekly|monthly)\b", re.I)):
        kind = m[1].lower()
    elif read_nth(of_month=True):
        kind = "monthly"
    elif lead := take(re.compile(r"(every|each|on)\s+", re.I)):
        if read_days():
            kind = "weekly"
        elif m := take(re.compile(r"(weekday|weekend|business day|work ?day|working day)s?\b", re.I)):
            kind, days = "daily", [5, 6] if m[1].lower() == "weekend" else [0, 1, 2, 3, 4]
        elif lead[1].lower() == "on":
            return None
        elif m := take(re.compile(r"(day|morning|afternoon|evening|night)\b", re.I)):
            kind, part = "daily", m[1].lower()
        elif m := take(re.compile(rf"(other|{COUNT})\s+(minute|hour|day|week)s?\b", re.I)):
            kind, every, unit = (
                "interval",
                2 if m[1].lower() == "other" else count(m[1]),
                m[2].lower() + "s",
            )
        elif m := take(re.compile(r"(minute|hour|week|month)\b", re.I)):
            word = m[1].lower()
            kind = {"week": "weekly", "month": "monthly"}.get(word, "interval")
            every, unit = (1, word + "s") if kind == "interval" else (None, unit)
    if kind is None:
        return None
    if kind == "weekly" and not days:
        read_days()
    if kind == "monthly" and not nth:
        read_nth(of_month=False)
    read_part()
    if said_times is None:
        read_times()
        read_part()
    if every == 0:
        return None
    at = [_PART.get(part or "") or ("08:00" if kind == "daily" else "09:00")]
    if said_times:
        said, found = said_times[0].strip(), [_clock(w, part) for w in re.findall(_CLOCK, said_times["times"], re.I)]
        if kind == "interval":
            problems.append((said, "A repeat like this counts from when you save it, not from a set time."))
        elif None in found:
            why = f"I can't tell what time '{said}' means, so it runs at {at[0]}. Say it like 'at 4pm' or 'at 16:00'."
            problems.append((said, why))
        else:
            at = [t for t in found if t]
    if kind == "interval":
        cadence = Cadence(kind="interval", every=every, unit=unit)
    elif kind == "weekly":
        cadence = Cadence(kind="weekly", weekdays=days or [0], times=at)
    elif kind == "monthly":
        cadence = Cadence(kind="monthly", days_of_month=nth or [1], times=at)
    else:
        cadence = Cadence(kind="daily", weekdays=days, times=at)
    return Timetable(cadence, text[: len(text) - len(s)].strip(" ,:"), s, problems)


# ------------------------------------------------------------------ conditions
_SUBJECT = r"(?:the\s+|this\s+)?(?:lead|customer|client|contact|deal|it|they|he|she)"
_BE = r"(?P<be>isn'?t|aren'?t|is not|are not|is|are)"
_QUALIFIED = re.compile(
    rf"^{_SUBJECT}\s+(?:{_BE}\s+(?P<un>un)?qualified|(?P<verb>(?:do(?:es)?n'?t\s+)?qualif(?:y|ies)))$", re.I
)
_VIP = re.compile(rf"^{_SUBJECT}\s+{_BE}\s+(?:a\s+)?vip$", re.I)
_FIELD = (
    r"(?:(?:the|their|its|a)\s+)?"
    r"(?P<field>budget|amount|invoice|bill|balance|total|deal value|deal size|deal|it)(?:'s)?"
)
_MORE = r"over|above|more than|greater than|higher than|bigger than|exceeds|exceeding"
_LESS = r"under|below|less than|lower than|smaller than"
_NUMERIC = re.compile(
    rf"^{_FIELD}\s*(?:(?:is|was|of)\s+)?"
    rf"(?:(?P<op>{_MORE}|{_LESS}|at least|no less than|at most|no more than|up to)\s+)?"
    rf"{MONEY}(?P<plus>\+|\s+(?:or|and)\s+(?:more|above|over|higher|up|less|under|below|lower))?$",
    re.I,
)
_BETWEEN = re.compile(rf"^{_FIELD}\s+(?:is\s+)?between\s+{MONEY}\s+and\s+{MONEY}$", re.I)
_BARE_NUMERIC = re.compile(rf"^(?:is\s+)?(?:{_MORE}|{_LESS}|at least|at most)\s", re.I)


def _path(name: str, event: str | None) -> tuple[str, str] | None:
    word = name.lower()
    if word == "budget":
        return "trigger.budget_usd", "budget"
    if word.startswith("deal"):
        return "blackboard.deal_amount_usd", "deal"
    if word in ("amount", "total", "balance", "bill", "invoice") or event == "invoice.overdue":
        return "trigger.amount_usd", "amount"
    return None  # "it" is only an amount when the workflow is about an invoice


def _one(text: str, event: str | None) -> tuple[str, str] | None:
    if m := _QUALIFIED.match(text):
        said = (m["verb"] or m["be"]).lower()
        no = bool(m["un"]) != ("n't" in said or " not" in said or "nt " in said)
        return f"blackboard.qualified == {'false' if no else 'true'}", "qualified"
    if m := _VIP.match(text):
        no = "n't" in m["be"].lower() or "not" in m["be"].lower()
        return f"blackboard.vip {'!=' if no else '=='} true", "vip"
    if m := _BETWEEN.match(text):
        if not (where := _path(m["field"], event)):
            return None
        low, high = money(m[2], m[3]), money(m[4], m[5])
        return f"{where[0]} >= {plain(low)} and {where[0]} <= {plain(high)}", where[1]
    if m := _NUMERIC.match(text):
        where, plus, said = _path(m["field"], event), (m["plus"] or "").lower(), (m["op"] or "").lower()
        if where is None or bool(plus) == bool(said):  # "over $5 or more", or a bare number: which is it?
            return None
        if plus:
            op = "<=" if re.search(r"less|under|below|lower", plus) else ">="
        elif said in ("at least", "no less than"):
            op = ">="
        elif said in ("at most", "no more than", "up to"):
            op = "<="
        else:
            op = ">" if re.fullmatch(_MORE, said) else "<"
        return f"{where[0]} {op} {plain(money(m[3], m[4]))}", where[1]
    return None


def condition(text: str, event: str | None = None) -> tuple[str, str] | None:
    """'the budget is over $5,000' → ('trigger.budget_usd > 5000', 'budget'). ``event`` starts the workflow."""
    text = re.sub(r"\b(they|you)'re\b", r"\1 are", re.sub(r"\b(it|he|she)'s\b", r"\1 is", text, flags=re.I), flags=re.I)
    text = " ".join(text.split())
    if whole := _one(text, event):
        return whole
    parts = re.split(r"\s+(and|or)\s+", text, flags=re.I)
    if len(parts) < 3:
        return None
    out, key, subject = "", None, ""
    for i, part in enumerate(parts):
        if i % 2:
            out += f" {part.lower()} "
            continue
        if _BARE_NUMERIC.match(part) and subject:  # "over $5,000 and under $10,000"
            part = f"{subject} {part}"
        got = _one(part, event)
        if got is None:
            return None
        if m := re.match(_FIELD, part, re.I):
            subject = m[0]
        out, key = out + got[0], key or got[1]
    return out, key or "it"


# ------------------------------------------------------------------ messages
_PERSON = r"(?:customer|client|lead|contact|caller|patient|homeowner|person|prospect)"
_CUSTOMER = rf"(?:them|him|her|(?:the|this|our)\s+(?:new\s+)?{_PERSON})"
_TEAM = r"(?:the|a|an|our|all(?:\s+the)?|every)\s+(?P<role>owner|admin|manager|operator)s?"
_ADDRESS = r"(?P<address>[^\s@,]+@[^\s@,]+\.[a-z]{2,}|\+\d[\d\s().-]{6,}\d)"
_WHO = rf"(?:(?P<customer>{_CUSTOMER})|{_TEAM}|(?P<me>me|myself)|{_ADDRESS})(?![\w'])"
NAMED = rf"\b(?:{_CUSTOMER}|{_TEAM}|{_ADDRESS})(?![\w'])"  # someone a message can go to, by role or address
_NOTIFY = re.compile(r"^(?P<verb>send|e-?mail|text|sms|notify|tell|alert|let)\s+(?P<rest>.+)$", re.I)
_WHO_FIRST = re.compile(rf"^{_WHO}\s*(?P<what>.*)$", re.I)
_WHO_LAST = re.compile(rf"^(?P<head>.*?)\s*\bto\s+{_WHO}(?P<tail>.*)$", re.I)
_GROUP = re.compile(
    r"(?:^|\bto\s+)(?:(?:the|our|my|your)\s+(?:[\w-]+\s+){0,2}(?:team|staff|office|group|department|crew|boss)|every(?:one|body)|us)\b",
    re.I,
)
_WHEN = re.compile(
    r"\b(?:before|after|later|until|once|when|if|unless|tomorrow|tonight|today|next|at \d|within|minutes?|hours?|days?|"
    r"weeks?|months?|morning|evening|every|only|except|during|while|weekdays?|weekends?|"
    r"(?:mon|tues|wednes|thurs|fri|satur|sun)days?)\b",
    re.I,
)
QUOTE = re.compile(r"«(\d+)»")
_BY = re.compile(r"\s*\b(?:(?:by|via|in|as|with)\s+)?(?:an?\s+)?(?:e-?mail|text message|text|sms)\b", re.I)
_TEAM_WORDS = re.compile(
    r"\b(?:summary|update|heads[- ]?up|recap|notification|notice|alert|details|know|note|about (?:it|this)|copy)\b",
    re.I,
)
_HOW = (  # "how it went"
    r"how (?:it|things|everything|that|they|(?:the|their) \w+)(?:'s|'re)?"
    r"(?: (?:is|are|was|were|went|has been|have been))?(?: (?:going|doing|feeling))?"
)
CHECK_IN = re.compile(  # "check in with them", "ask them how it went"
    rf"^(?:(?:check in|follow up|touch base)\s+with\s+(?P<who>.+)|ask\s+(?P<them>{_CUSTOMER})\s+{_HOW}(?P<more>.*))$",
    re.I,
)
_READY_MADE = (
    ("appointment_reminder", r"appointment reminder|reminder (?:about|of|for) (?:the|their|an|your) (?:upcoming )?"
                             r"(?:appointment|visit|booking)"),
    ("payment_reminder", r"(?:payment|invoice|billing|past[- ]due|overdue) reminder|"
                         r"reminder (?:to pay|(?:about|of|for) (?:the|their|an|your) (?:overdue |unpaid )?"
        r"(?:invoice|payment|balance|bill))"),
    ("nurture", r"nurture|nurturing|welcome|(?:helpful )?resources"),
    ("thank_you", r"thank[- ]?you|thanks"),
    ("follow_up", rf"follow[- ]?ups?|check[- ]?in|ask(?:ing)? {_HOW}"),
)  # fmt: skip
_FILLER = re.compile(
    r"\b(?:a|an|the|our|your|their|my|this|quick|short|friendly|polite|nice|warm|gentle|kind|personal|another|second|"
    r"final|one more|more|last|message|note|as well|too|again|about|for|with|of|to|please|now|immediately|"
    r"right away|straight away)\b|[^\w]+",
    re.I,
)
READY_MADE = {
    "nurture": "a nurture email",
    "follow_up": "a follow up",
    "appointment_reminder": "an appointment reminder",
    "payment_reminder": "a payment reminder",
    "thank_you": "a thank you",
}
SAY_IT = "Use " + ", ".join(list(READY_MADE.values())[:-1]) + " or a thank you, or write it: 'text them saying …'."


@dataclass
class Message:
    """What a 'text them …' clause means. ``why`` is set when it can't be sent as asked."""

    step: dict[str, Any]
    why: str | None = None
    extra: str | None = None  # words the ready-made message won't say
    unknown: bool = False  # nothing ready-made says it, but an agent might


def _written(step: dict[str, Any], words: str, around: tuple[str, str], *, known: bool) -> Message:
    """A message in the person's own words. What stands around them, and would change it, is said."""
    before, after = (" ".join(_BY.sub(" ", w).split()).strip(" ,.:") for w in around)
    before = re.sub(r"\s*\b(?:saying|that|which|says)$", "", before, flags=re.I)
    for part in (before, after):
        if re.match(r"(?:and|or)\b", part, re.I):
            return Message(step, "One message goes to one group. Give each its own: 'email the owner a summary'.")
        if _WHEN.search(part):
            return Message(step, f"I can't time a message by '{part}'. Put a wait before it: 'wait 2 days, then …'.")
    if not known and _FILLER.sub("", before):
        return Message(
            step,
            f"I can't tell who '{before}' is. Send it to the customer ('text them …'), to everyone with a role "
            "('email the owner …') or to an address.",
        )
    before = re.sub(r"^(?:an?|another|the|our|your)\s.+|\bback\b", "", before, flags=re.I)  # "a booking confirmation"
    extra = " ".join(w for w in (before, after) if _FILLER.sub("", w))
    return Message(step | {"message": words}, extra=extra or None)


def message(text: str, quotes: list[str], me: str | None, event: str | None, booked: bool) -> Message | None:
    """'text them a follow up', 'email the owner a summary', 'text them saying «0»'. None: not a message at all.

    ``me`` is the address of the person writing; ``booked`` says an agent has booked something earlier."""
    if m := CHECK_IN.match(text):
        text = f"send a follow up to {m['who'] or m['them'] + m['more']}"
    m = _NOTIFY.match(text)
    if not m:
        return None
    verb, rest = m["verb"].lower().replace("-", ""), m["rest"]
    who = _WHO_FIRST.match(rest)
    if who:
        what = who["what"]
    elif who := _WHO_LAST.match(rest):
        what = f"{who['head']} {who['tail']}"
    else:
        what = rest
    if verb == "let":
        if not who or not re.match(r"know\b", what, re.I):
            return None
        what = what[4:]
    if not who and _GROUP.search(rest):
        return Message(
            {}, "I can send to the customer, to everyone with a role ('email the owner …'), or to an address."
        )
    quote = QUOTE.search(what)
    around = (what[: quote.start()], what[quote.end() :]) if quote else ("", "")
    said = QUOTE.sub("", what)
    if verb in ("text", "sms") or (verb == "send" and re.search(r"\b(?:text|sms)\b", said, re.I)):
        channel = "sms"
    else:
        channel = "email"
    what = " ".join(_BY.sub(" ", said).split()).strip(" ,.")
    step: dict[str, Any] = {"type": "notify", "channel": channel}
    team = False
    if who and who["role"]:
        step["to"], team = f"{ROLE_TO}{ {'manager': 'operator'}.get(who['role'].lower(), who['role'].lower()) }", True
    elif who and who["me"]:
        if not me:
            return Message(step, "Say which address: 'email sam@example.com …', or use a role: 'email the owner …'.")
        step["to"], team = me, True
    elif who and who["address"]:
        step["to"], team = who["address"], True
        if ("@" in who["address"]) != (channel == "email"):
            return Message(step, "Text a phone number, or email an email address.")
    if verb in ("notify", "tell", "alert", "let") and not team:
        return Message(step, "Say whether to email or text them: 'text them saying …'.")
    if quote:
        return _written(step, quotes[int(quote[1])], around, known=who is not None)
    if verb in ("notify", "tell", "alert", "let") and (m := re.match(r"(?:that|when)\s+(.+)$", what, re.I)):
        return Message(step | {"message": m[1][:1].upper() + m[1][1:] + "."})
    if team:
        if re.match(r"(?:and|or|,)", what, re.I):
            return Message(step, "One message goes to one group. Give each its own: 'email the owner a summary'.")
        if not _FILLER.sub("", _TEAM_WORDS.sub("", what)):
            return Message(step | {"template": "team_update"})
        return Message(
            step, "I can send your team a summary of the run, or your own words: 'email the owner saying …'."
        )
    if not _FILLER.sub("", what):
        return Message(step, f"Say what it should say. {SAY_IT}")
    for name, words in _READY_MADE:
        if found := re.search(rf"\b(?:{words})\b", what, re.I):
            before, after = what[: found.start()].strip(), what[found.end() :].strip()
            extra = after if _FILLER.sub("", after) else before if _FILLER.sub("", before) else None
            if extra and _WHEN.search(extra):
                why = f"I can't time a message by '{extra}'. Put a wait before it: 'wait 2 days, then …'."
                return Message(step, why)
            return Message(step | {"template": name}, extra=extra)
    if re.fullmatch(r"(?:an?\s+)?(?:\w+\s+)?reminder", what, re.I) and (booked or event == "invoice.overdue"):
        return Message(
            step | {"template": "payment_reminder" if event == "invoice.overdue" else "appointment_reminder"}
        )
    if _TEAM_WORDS.search(what):
        return Message(step, "A summary is for your team. Say who gets it: 'email the owner a summary'.")
    return Message(step, f"There's no ready-made message for that. {SAY_IT}", unknown=True)
