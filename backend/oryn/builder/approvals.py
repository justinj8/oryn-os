"""The phrases that say who has to approve what.

A refund or a discount is a rule every agent is held to (``policies/approval.py``). Anything else is a
step the run waits at.
"""

import re
from dataclasses import dataclass

from oryn.builder.phrases import MONEY, money

APPROVER = {"manager": "operator", "operator": "operator", "admin": "admin", "owner": "owner"}

_WHO = r"(?P<who>manager|admin|owner|operator)"
_A = r"(?:a|an|the|our|any)\s+"
_APPROVAL = r"(?:approval|sign[- ]?off|permission|go[- ]ahead|ok|okay)"
_THEIRS = rf"(?:{_A})?{_WHO}(?:'s?|s'?)?\s+{_APPROVAL}"  # "a manager's approval"
_FROM = rf"(?:an?\s+|the\s+)?{_APPROVAL}\s+from\s+{_A}{_WHO}"  # "approval from the owner"
_GET = r"(?:get|require|request|obtain|need|wait for)"
_APPROVE = r"(?:approve|sign off on|ok)"
_MUST = r"(?:must|has to|have to|needs? to|should)"
_ABOUT = r"(?:\s+(?:first|(?P<link>before|to|for)\s+(?P<what>.+)))?"
_ONCE = (  # "issue it once the owner approves", "… only with the owner's approval"
    rf"(?P<what>.+?),?\s+(?:but\s+)?(?:only\s+)?(?:after|once|if|when|as soon as)\s+{_A}{_WHO}\s+(?:has\s+)?"
    r"(?:approve[sd]?|agree[sd]?|sa(?:ys?|id) (?:yes|ok|okay)|sign(?:s|ed)? off)"
    r"(?:\s+(?:on\s+)?(?:it|this|that|them))?",
    rf"(?P<what>.+?),?\s+(?:but\s+)?(?:only\s+)?(?:with|after getting)\s+{_THEIRS}",
    rf"(?P<what>.+?),?\s+(?:but\s+)?(?:only\s+)?(?:with|after getting)\s+{_FROM}",
)
_ASKED = tuple(
    re.compile(rf"^{p}$", re.I)
    for p in (
        rf"{_GET}\s+{_THEIRS}{_ABOUT}",
        rf"{_GET}\s+{_FROM}{_ABOUT}",
        rf"ask\s+{_A}{_WHO}\s+for\s+(?:an?\s+|their\s+)?{_APPROVAL}{_ABOUT}",
        rf"(?:have|let|ask|get)\s+{_A}{_WHO}\s+(?:to\s+)?{_APPROVE}(?:\s+(?P<what>.+))?",
        rf"{_A}{_WHO}\s+{_MUST}\s+{_APPROVE}(?:\s+(?P<what>.+))?",
        rf"(?:get|require|request)\s+(?:an?\s+)?{_APPROVAL}{_ABOUT}",
        rf"(?:ask|check with)\s+{_A}{_WHO}\s+(?:first\s+)?(?P<link>before)\s+(?P<what>.+)",
        rf"(?:ask|check with)\s+{_A}{_WHO}\s+first",
        rf"(?:never|don'?t|do not|no)\s+(?P<what>.+?)\s+without\s+(?:first\s+)?(?:asking|checking with)\s+{_A}{_WHO}",
        rf"(?:never|don'?t|do not|no)\s+(?P<what>.+?)\s+without\s+{_THEIRS}",
        rf"(?:never|don'?t|do not|no)\s+(?P<what>.+?)\s+without\s+{_FROM}",
    )
)
_ASKED_ON_MONEY = tuple(  # said about refunds and discounts these are rules; about anything else, too loose to place
    re.compile(rf"^{p}$", re.I)
    for p in (
        rf"(?P<what>.+?)\s+(?:needs?|requires?|must have)\s+{_THEIRS}",
        rf"(?P<what>.+?)\s+(?:needs?|requires?|must have)\s+{_FROM}",
        rf"(?P<what>.+?)\s+{_MUST}\s+be\s+(?:approved|signed off|ok'?d)\s+by\s+{_A}{_WHO}",
        *(rf"(?:only\s+)?{p}" for p in _ONCE),
    )
)
_ONCE_APPROVED = tuple(re.compile(rf"^{p}$", re.I) for p in _ONCE)
_ONE_PERSON = re.compile(rf"^(?:get|require|request|wait for)\s+.*\b{_APPROVAL}\b", re.I)

_OVER = r"(?:over|above|(?:of\s+)?more than|(?:greater|bigger|larger|higher) than|exceeding)"
_GIVE = r"(?:offer|giv|appl|approv|mak|issu|process|send|pay|grant|allow)(?:e|y|ing|ying)?(?:\s+out)?"
_WHOM = r"(?:them|anyone|people|(?:the\s+)?customers?)"
_ON_MONEY = {
    kind: re.compile(
        rf"^(?:{_GIVE}\s+(?:{_WHOM}\s+)?)?(?:any\s+|an?\s+|the\s+|all\s+)?{kind}(?:s|ing)?(?:\s+{_WHOM})?"
        rf"(?:\s+(?:that\s+(?:is|are)\s+)?{_OVER}\s+(?P<over>{n})"
        rf"|\s+(?:of\s+)?(?:at least\s+(?P<least>{n})|(?P<ormore>{n})\s+or\s+(?:more|over|above)))?$",
        re.I,
    )
    for kind, n in (
        ("discount", r"\d+(?:\.\d+)?\s*(?:%|percent)"),
        ("refund", MONEY.replace("(", "(?:").replace("(?:?:", "(?:")),
    )
}
_NEXT_ON_MONEY = re.compile(rf",?\s+(?:or|and)\s+(?=(?:{_GIVE}\s+)?(?:any\s+|an?\s+|the\s+)?(?:refund|discount))", re.I)
_MONEY_WORD = re.compile(r"\b(refund|discount)(?:s|ed|ing)?\b", re.I)
USUAL = {
    "refund": (
        "'ask {who} before issuing refunds over $50'",
        "Without it, a manager can approve a refund of up to $500, and an admin a bigger one.",
    ),
    "discount": ("'ask {who} before offering discounts over 10%'", "Without it, a manager can approve any discount."),
}


@dataclass(frozen=True)
class Asked:
    """Someone has to say yes. ``what`` is what to, in the person's words; empty when they didn't say."""

    who: str
    link: str = "for"  # "before sending it", "for the quote", or "first"
    what: str = ""

    @property
    def role(self) -> str:
        return APPROVER[self.who]

    @property
    def title(self) -> str:
        return "Manager" if self.role == "operator" else self.who.title()


@dataclass(frozen=True)
class MoneyRule:
    kind: str  # refund | discount
    role: str
    over: float


def asked(text: str) -> Asked | None:
    """'Get the owner's approval before sending the quote', and the other ways of saying it."""
    for pattern in (*_ASKED, *_ASKED_ON_MONEY):
        if m := pattern.match(text):
            got = m.groupdict()
            what = (got.get("what") or "").strip(" .,;")
            if pattern in _ASKED_ON_MONEY and not _MONEY_WORD.search(what):
                continue
            link = (got.get("link") or ("to" if "without" in pattern.pattern else "for")).lower()
            if not what and re.search(r"\bfirst$", text, re.I):
                link = "first"
            return Asked((got.get("who") or "manager").lower(), link, what)
    return None


def once_approved(text: str) -> Asked | None:
    """'send a quote once a manager approves': the work is ``what``."""
    for pattern in _ONCE_APPROVED:
        if m := pattern.match(text):
            return Asked(m["who"].lower(), "to", m["what"])
    return None


def one_person(text: str) -> bool:
    """'Get Dana's approval': understood, but a request goes to a role."""
    return _ONE_PERSON.match(text) is not None


def about_money(words: str) -> str | None:
    m = _MONEY_WORD.search(words)
    return m[1].lower() if m else None


def money_rules(ask: Asked) -> list[MoneyRule] | None:
    """The rules in 'issuing refunds over $50 or discounts over 5%'. None when any of it can't be read."""
    out = []
    for part in _NEXT_ON_MONEY.split(ask.what):
        for kind, pattern in _ON_MONEY.items():
            if m := pattern.match(part):
                least = m["least"] or m["ormore"]
                n = re.search(MONEY, m["over"] or least or "0")
                assert n is not None
                over = money(n[1], n[2])
                # Rules fire above their line, so "$200 or more" is "over $199.99".
                out.append(MoneyRule(kind, ask.role, round(over - 0.01, 2) if least else over))
                break
        else:
            return None
    return out


def cannot_read(ask: Asked) -> str:
    """Why a rule about refunds or discounts was left out, how to say it, and what holds until then."""
    kind = about_money(ask.what) or "refund"
    how, without = USUAL[kind]
    who = "a manager" if ask.role == "operator" else "an admin" if ask.role == "admin" else "the owner"
    return f"I couldn't read this as a rule for {kind}s. Say it like {how.format(who=who)}. {without}"


# ------------------------------------------------------------------ whether the work is already done by then
_SEND = {"send", "email", "mail", "text", "sm", "messag", "shar", "deliver", "forward"}
_PREPARE = {  # work someone can still say no to
    "draft", "writ", "prepar", "creat", "mak", "compos", "work", "calculat", "estimat", "build", "design", "look",
    "check", "review", "research", "find", "qualify", "assess", "scor", "summariz", "gather", "collect", "read", "plan",
    "suggest", "recommend", "decid", "figur", "put", "generat",
}  # fmt: skip
_DO = _SEND | {
    "book", "schedul", "reschedul", "issu", "pay", "charg", "publish", "post", "order", "cancel", "delet", "sign",
    "clos", "cal", "reply", "answer", "respond", "bil", "refund",
}  # fmt: skip
_IRREGULAR = {"sent": "send", "made": "mak", "wrote": "writ", "written": "writ", "paid": "pay", "sms": "sm"}
_SMALL = {  # words that say nothing about which work it is
    "a", "an", "the", "to", "of", "for", "in", "on", "at", "by", "with", "from", "and", "or", "any", "all", "them",
    "they", "their", "it", "its", "this", "that", "these", "those", "him", "her", "we", "us", "our", "you", "your",
    "is", "are", "be", "been", "gets", "get", "out", "up", "about", "over", "under", "more", "less", "than", "first",
    "before", "after", "each", "every", "customer", "client", "lead", "contact", "person", "ticket", "agent",
}  # fmt: skip
_PARTS = re.compile(r"\s*[,;.]\s*|\s+(?:and|then|but|or)\s+", re.I)
_NOT = re.compile(r"^(?:don'?t|do not|never|not|without|no|only if|unless|if)\b", re.I)


def _stem(word: str) -> str:
    w = word.lower().removesuffix("'s")
    if w in _IRREGULAR:
        return _IRREGULAR[w]
    for end in ("ing", "ies", "ied", "ed", "es", "s", "e"):
        cut = w.removesuffix(end)
        if cut != w and len(cut) > 1 and re.search(r"[aeiouy]", cut):
            w = cut + "y" if end in ("ies", "ied") else cut
            break
    return w[:-1] if len(w) > 2 and w[-1] == w[-2] and w[-1] not in "aeiou" else w


def _stems(text: str) -> list[str]:
    text = re.sub(r"\b(?:go|goes|going)\s+out\b", "sent", text, flags=re.I)
    return [_stem(w) for w in re.findall(r"[a-z][\w'-]*", text, re.I) if w.lower() not in _SMALL]


def is_work(text: str) -> bool:
    """Whether a clause asks for something an agent could be given: 'qualify them', 'send a quote'."""
    return bool(words := _stems(text)) and words[0] in _PREPARE | _DO | {"propos", "remind", "handl", "updat"}


def one_action(goal: str) -> bool:
    """Whether a goal asks for a single thing: 'send a quote', not 'qualify the lead and send a quote'."""
    return len([p for p in _PARTS.split(goal) if p.strip() and not _NOT.match(p)]) == 1


def already_does(goal: str, ask: Asked) -> bool | None:
    """Whether 'send a quote' is the work a yes 'before sending it' is about. None when it can't be told."""
    what = _stems(ask.what)
    found: bool | None = False
    for part in _PARTS.split(goal):
        words = _stems(part)
        if not words or _NOT.match(part):
            continue
        verb, things = words[0], set(words[1:])
        verbs = {verb} if verb in _PREPARE else {verb, *(_stem(w) for w in re.findall(r"\bto\s+(\w+)", part, re.I))}
        same = [w for w in what if w in verbs or (w in _SEND and verbs & _SEND)]
        named = {w for w in what if w not in same}
        if same and (not named or not things or named & things):
            return True
        if ask.link == "for" and named & things and verb not in _PREPARE:
            found = True if verb in _DO or found else None
            if found:
                return True
    return found


# ------------------------------------------------------------------ an approval that is only advice to an agent
_SOMEONE = r"(?:manager|admin|owner|operator|boss|supervisor|someone|person|human|me)"
_AGREES = r"(?:approv\w+|agrees?|permission|sign[- ]?off|go[- ]ahead|signs off|says? (?:yes|ok|okay))"
_ADVICE = re.compile(
    rf"\b{_SOMEONE}(?:'s?|s'?)?\s+(?:has\s+|have\s+)?(?:{_AGREES}|(?:is|are|am)\s+(?:ok|okay|happy|fine)\s+with)\b"
    rf"|\b(?:{_AGREES})\s+(?:from|by|of)\s+(?:{_A}|my\s+)?{_SOMEONE}\b"
    rf"|\b(?:once|after|until|unless|before|when|if|wait for|get|with|without)\s+(?:it'?s\s+|it is\s+|being\s+)?"
    r"(?:approved|approval|sign[- ]?off|permission)\b",
    re.I,
)
_ASK_THEM = re.compile(
    rf"\b(?:ask(?:ing)?|(?:check|checking|confirm) with|run (?:it|this) (?:by|past))\s+(?:{_A}|my\s+)?{_SOMEONE}\b",
    re.I,
)
_GUARDED = re.compile(r"\b(?:before|until|unless|once|first|without|only|over|above|more than)\b", re.I)


def advice(goal: str) -> str | None:
    """The part of a goal that asks for someone's yes: 'only send it once a manager says yes'."""
    goal = re.sub(r" \(me: [^)]*\)$", "", goal)  # added by the grammar, so the agent knows who "me" is
    m = _ADVICE.search(goal) or (_ASK_THEM.search(goal) if _GUARDED.search(goal) else None)
    if m is None:
        return None
    start = max((j.end() for j in _PARTS.finditer(goal, 0, m.start())), default=0)
    stop = next((j.start() for j in _PARTS.finditer(goal, m.end())), len(goal))
    return re.sub(r"^(?:and|but|then)\s+", "", goal[start:stop].strip(), flags=re.I)


def advice_only(goal: str) -> str:
    """Why an approval mentioned in a goal isn't one, and how to make it one."""
    if kind := about_money(goal):
        how, _ = USUAL[kind]
        return (
            f"This is only advice to the agent, and it doesn't stop for the person you name. A {kind} always waits for "
            f"a manager's yes. To change who, or from what amount, add a rule: {how.format(who='the owner')}."
        )
    return (
        "This is only advice to the agent: the run doesn't stop for anyone's yes. To make it stop, split the step: "
        "have the agent prepare the work, then 'get a manager's approval', then have it do the rest."
    )
