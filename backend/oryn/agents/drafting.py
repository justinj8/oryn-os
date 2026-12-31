"""Draft a new agent from a plain-words description: a model when one is live, keyword rules otherwise.

Either way the result is only a draft. A person reviews every field before the agent exists, and the
drafter never gives an agent more independence than the description asks for, or a tool it rules out.
"""

import fnmatch
import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field

from oryn.agents.templates import TEMPLATES, AgentTemplate
from oryn.core.config import get_settings
from oryn.llm.catalog import CATALOG
from oryn.llm.replay.provider import ReplayProvider
from oryn.llm.types import ChatMessage, LLMProvider
from oryn.models import AgentKey, AgentRole, Autonomy, agent_key_from
from oryn.tools.registry import default_registry


class AgentDraft(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    key: AgentKey
    description: str = Field("", max_length=300)
    role: AgentRole
    system_prompt: str = ""
    allowed_tools: list[str] = []
    autonomy: Autonomy = Autonomy.act_with_approval
    max_tokens_per_run: int = 20000
    max_cost_usd_per_run: Decimal = Decimal("0.50")
    model: str | None = None
    template: str | None = None


class AgentDraftResult(BaseModel):
    draft: AgentDraft
    notes: list[str] = []  # what the drafter assumed, so a person knows what to check
    source: Literal["model", "offline"] = "offline"


class _ModelDraft(BaseModel):
    """What the model is asked for; the key, limits and safety rules are applied afterwards."""

    name: str
    description: str
    role: AgentRole
    instructions: str
    allowed_tools: list[str]
    autonomy: Autonomy


# ---- the offline drafter ----------------------------------------------------------------------------

LEAD_IN = re.compile(
    r"^\s*(?:i\s+(?:want|need|would like)\s+)?(?:an?\s+|the\s+)?(?:new\s+)?"
    r"(?:ai\s+)?(?:agent|assistant|bot|helper|someone)\s+(?:that|who|which|to)\s+",
    re.I,
)
CALLED = re.compile(r"\b(?:called|named)\s+[\"“']?([A-Za-z][\w&' -]{0,38}?)[\"”']?(?=[.,;:!?]|\s+(?:that|who|to)\b|$)")
BUDGET = re.compile(
    r"(?:\$\s?(\d+(?:\.\d{1,2})?)|(\d{1,2})\s*(?:cents?|¢))\s*(?:per|a|each|every)\s*(?:run|task|job|time)", re.I
)
RULE = re.compile(r"\b(?:never|always|don't|do not|only|must|should|avoid|make sure)\b", re.I)

# (words, tool, why) — tools a description asks for by mentioning what they do
MENTIONS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("email", "e-mail"), "messaging.send_email", "email"),
    (("text", "sms", "texts"), "messaging.send_sms", "texting"),
    (("book", "appointment", "calendar", "reschedule"), "calendar.*", "booking"),
    (("refund",), "billing.issue_refund", "refunds"),
    (("overdue", "unpaid", "invoices"), "billing.list_overdue", "overdue invoices"),
    (("note", "notes", "log it", "record"), "crm.add_note", "keeping notes"),
    (("knowledge base", "policy", "policies", "faq", "docs"), "docs.search", "the knowledge base"),
    (("report", "numbers", "metrics", "revenue"), "db.query", "numbers"),
    (("discount",), "crm.apply_discount", "discounts"),
)
SUGGEST = ("draft", "suggest", "for me to send", "for a person to send", "don't send", "never send", "for review")
AUTONOMOUS = ("on its own", "automatically", "without asking", "no need to ask", "don't ask", "fully autonomous")
ASK_FIRST = (
    "check with",
    "checks with",
    "ask me",
    "asks me",
    "ask first",
    "asks first",
    "approval",
    "approve",
    "before sending",
    "before it sends",
)
ONE_THING = re.compile(r"[,;!?]\s*|\.(?:\s+|$)|\s+but\s+|\s+and\s+(?=(?:can|may|could|is allowed to)\b)", re.I)
ADDED_ON = re.compile(
    r"^(?:and\s+)?(?:can|may|could|is allowed to)\s+"
    r"(?!(?:also\s+)?(?:work|act|run|operate|do (?:this|it|that|its|every\w*))\b)",
    re.I,
)
AMOUNT = re.compile(r"\$\s?\d|\b\d+(?:\.\d+)?\s*(?:%|percent|dollars?|usd)", re.I)
NOT_ALONE = re.compile(
    r"\b(?:never|not|don't|doesn't|shouldn't|mustn't|can't|cannot)\b[^.;!?]*?"
    r"\b(?:on its own|on their own|automatically|without (?:asking|checking|approval|permission))\b",
    re.I,
)

# "Never …", "don't …", "no refunds": what follows is ruled out, not asked for.
NEGATED = re.compile(
    r"\b(?:never|(?:do|does|should|must|can|will|may)(?:n't| not)|won't|cannot|not (?:to|allowed to)|avoid"
    r"|(?:^\s*|(?<=\bbut )|(?<=\band ))not(?!\s+(?:only|just|limited|sure|yet|necessarily|always)\b)"
    r"|instead of|rather than"
    r"|no(?=\s+(?:refund|discount|e-?mail|text|sms|cancel)\w*)"
    r"|without(?=\s+(?:giv|offer|issu|send|text|email|touch|chang|book|cancel|refund|discount)\w*ing\b))(?!\w)",
    re.I,
)
PASSIVE = re.compile(
    r"\b(refunds?|discounts?|e-?mails?|texts?|cancellations?)\s+(?:are|is)\s+(?:not|never|n't)\s+(?:allowed|ok(?:ay)?)\b",
    re.I,
)
# "customers who don't answer the phone" is about the customer, unless it's about what they get.
THEIRS = re.compile(
    r"\b(?:who|they|customers|clients|people|leads)\s+(?:do|can|will|may)(?:n't| not)$|\bwho\s+won't$", re.I
)
GETS = re.compile(r"^\s+(?:get|receive|be given|have)\b", re.I)
# A limit on when, who or how much is a rule to follow; it doesn't take the tool away.
LIMIT = re.compile(
    r"\b(?:over|above|under|below|more than|less than|at least|before|after|without|unless|until|if|when|except|during|"
    r"outside|twice|again|at night|on (?:the )?(?:week\w*|holidays?|\w+days?))\b|\d",
    re.I,
)
# "only by email", "by text only": the other way to write to someone is ruled out.
_BY = r"(?:by|via|over|through)"
_CHANNEL = r"(?:e-?mails?|texts?|text messages?|sms)"
ONLY_BY = re.compile(rf"(?<!\bnot )\bonly\s+{_BY}\s+{_CHANNEL}(?=\s*$)|\b{_BY}\s+{_CHANNEL}\s+only\b", re.I)
TURN = re.compile(r"\s+(?:but|instead|however)\b|\s+and\s+(?=(?:always|only|just)\b)", re.I)
SAID_AS_RULE = re.compile(r"\b(?:always|only|make sure|asks? me|asks? first|checks? with)\b.*$", re.I | re.S)
CONTINUES = re.compile(r"\b(?:or|nor)\b|^(?:and\s+)?(?:refund|discount)|\b(?:refund|discount)", re.I)

# (what is ruled out, the tools that do it)
RULED_OUT: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"\brefund|money back", ("billing.issue_refund",)),
    (r"\bdiscount|money off|%\s*off|price cuts?\b", ("crm.apply_discount",)),
    (r"\be-?mail", ("messaging.send_email",)),
    (r"\b(?:text|sms)", ("messaging.send_sms",)),
    (
        r"\b(?:contact|messag|write to|reach out to)\w*\s+(?:the\s+|our\s+|any\s+)?"
        r"(?:customer|client|people|person|anyone|anybody|them|lead)|\bsend(?:ing|s)?\s+(?:anything|messages?)\b",
        ("messaging.*",),
    ),
    (r"\bcancel", ("calendar.cancel",)),
    (r"\b(?:re)?(?:book|schedul)(?!\w*[^.]*\bcancel)", ("calendar.book",)),
    (
        r"\b(?:creat|send|issu|rais|mak|writ)\w*\s+(?:\w+\s+)?(?:invoice|bill)|\b(?:charg|bill|invoic)(?:e|ing)?\b",
        ("billing.create_invoice",),
    ),
    (r"\b(?:creat|open|mak|add)\w*\s+(?:\w+\s+)?deals?\b", ("crm.create_deal",)),
    (r"\bnotes?\b", ("crm.add_note",)),
    (r"\b(?:touch|us|access|open|look)\w*\s+(?:\w+\s+){0,2}(?:crm|customer records?)\b", ("crm.*",)),
    (
        r"\b(?:crm|(?:customer|contact) (?:record|detail|info)\w*)\b",
        ("crm.upsert_contact", "crm.add_note", "crm.create_deal", "crm.apply_discount"),
    ),
    (r"\b(?:touch|us|access|chang|edit)\w*\s+(?:\w+\s+){0,2}calendar\b", ("calendar.*",)),
    (r"\b(?:touch|us|access|chang|edit)\w*\s+(?:\w+\s+){0,2}(?:billing|invoices)\b", ("billing.*",)),
)


INVOICING = re.compile(
    r"\b(?:creat|issu|rais|mak|writ|send)\w*\s+(?:\w+\s+){0,2}?invoices?\b(?!\s+(?:reminder|follow|chas))"
    r"|\binvoices?\s+(?:customers|clients|them)\b",
    re.I,
)


def _has(text: str, words: tuple[str, ...]) -> list[str]:
    return [w for w in words if re.search(rf"(?<![\w-]){re.escape(w)}(?:s|es)?(?![\w-])", text)]


def _pick(asked: str, text: str) -> tuple[AgentTemplate, list[str]]:
    asked = re.sub(r"\bhelp\s+(?:me|us|with)\b", "", asked)  # that's a request, not the help desk
    # Most keyword hits wins, in what's asked for and then in everything said ("never cancel an appointment" is still
    # about appointments); on a tie the more specific job (listed later) wins.
    scored = [(len(_has(asked, t.keywords)), len(_has(text, t.keywords)), i) for i, t in enumerate(TEMPLATES)]
    hits, _, i = max(scored)
    if hits == 0:
        return next(t for t in TEMPLATES if t.id == "support"), []
    return TEMPLATES[i], _has(asked, TEMPLATES[i].keywords)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _sentence(s: str) -> str:
    s = s.strip().rstrip(".!?;,")
    return (s[:1].upper() + s[1:] + ".") if s else ""


def _covered(tool: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(tool, p) or p == tool for p in patterns)


def _tools() -> dict[str, tuple[str, bool]]:
    """Every tool an agent can be given: its description, and whether it changes anything."""
    return {s.name: (s.description, s.side_effect) for s in default_registry().all_specs() if not s.is_control}


@dataclass
class _Said:
    """The description, split into what it asks for and what it rules out."""

    asked: str  # without the parts that say what not to do
    rules: list[str] = field(default_factory=list)
    nevers: list[str] = field(default_factory=list)  # the rules that rule something out
    banned: dict[str, str] = field(default_factory=dict)  # tool -> the words that ruled it out


def _ruled_out(clause: str) -> set[str]:
    patterns = [p for words, tools in RULED_OUT if re.search(words, clause, re.I) for p in tools]
    return {t for t in _tools() if _covered(t, patterns)}


def _read(text: str) -> _Said:
    said = _Said(asked="")
    for n, sentence in enumerate(_sentences(PASSIVE.sub(r"no \1", text.replace("\u2019", "'")))):
        parts = [p for p in re.split(r"[,;]\s*|\s+(?=(?:but|however)\s)", sentence) if p.strip()]
        asked: list[str] = []
        nevers: list[str] = []
        k = 0
        while k < len(parts):
            part, k = parts[k], k + 1
            m = NEGATED.search(part)
            if only := ONLY_BY.search(part.rstrip(" .!?")):
                other = "messaging.send_sms" if "mail" in only.group().lower() else "messaging.send_email"
                said.banned.setdefault(other, only.group())
            if m is None:
                asked.append(part)
                if n == 0 and (rule := SAID_AS_RULE.search(part)):
                    said.rules.append(_sentence(rule.group()))
                continue
            theirs = THEIRS.search(part[: m.end()]) and not GETS.match(part[m.end() :])
            scope = part[m.start() :]
            if turn := TURN.search(scope):
                parts.insert(k, scope[turn.end() :])
                scope = scope[: turn.start()]
            else:  # "never issue refunds, give discounts or cancel appointments"
                while k < len(parts) and CONTINUES.search(parts[k]) and not NEGATED.search(parts[k]):
                    if re.match(r"(?:but|however|always|only|just)\b", parts[k], re.I):
                        break
                    scope, k = f"{scope}, {parts[k]}", k + 1
            asked.append(part[: m.start()])
            if theirs:
                continue
            clause = scope.strip().rstrip(".!?")
            nevers.append(clause)
            if not LIMIT.search(scope[m.end() - m.start() :]):
                for tool in _ruled_out(clause):
                    said.banned.setdefault(tool, clause)
        said.nevers += [_sentence(c) for c in nevers]
        if n == 0:
            said.rules += [_sentence(c) for c in nevers]
        elif nevers or RULE.search(sentence):
            said.rules.append(_sentence(sentence))
        said.asked += ", ".join(a.strip() for a in asked if a.strip()) + "\n"
    return said


def _without(tools: list[str], said: _Said, notes: list[str]) -> list[str]:
    """The tools minus everything the description rules out. 'billing.*' becomes the ones that are left."""
    out: list[str] = []
    dropped: dict[str, list[str]] = {}
    for pattern in tools:
        covers = [t for t in _tools() if _covered(t, [pattern])]
        banned = [t for t in covers if t in said.banned]
        for t in banned:
            dropped.setdefault(said.banned[t], []).append(t)
        out += [pattern] if not banned else [t for t in covers if t not in banned]
    notes += [f"Left out {', '.join(dict.fromkeys(t))} because you said '{why}'." for why, t in dropped.items()]
    return list(dict.fromkeys(out))


def alone_on_one_thing(text: str) -> str | None:
    """'can refund up to $50 without asking': a go-ahead for one action or up to an amount, not for everything."""
    found = None
    for part in ONE_THING.split(BUDGET.sub("", text.replace("\u2019", "'"))):
        if not _has(part.lower(), AUTONOMOUS):
            continue
        if not (AMOUNT.search(part) or ADDED_ON.match(part)):
            return None  # they said it about the whole job as well
        found = found or part.strip()
    return found


def autonomy_asked(text: str) -> tuple[Autonomy | None, str | None]:
    low = text.lower().replace("\u2019", "'")
    if hit := _has(low, SUGGEST):
        return Autonomy.suggest, hit[0]
    if m := NOT_ALONE.search(low):
        return Autonomy.act_with_approval, m.group()
    if hit := _has(low, ASK_FIRST):
        return Autonomy.act_with_approval, hit[0]
    if hit := [] if alone_on_one_thing(text) else _has(low, AUTONOMOUS):
        return Autonomy.autonomous, hit[0]
    return None, None


def _one_thing_note(said: str) -> str:
    more = " A refund always waits for a person's yes." if re.search(r"\brefund", said, re.I) else ""
    return (
        f"You said '{said}'. An agent can't be let off asking for one thing only, so it asks before every change.{more}"
    )


def draft_offline(text: str, taken: set[str]) -> AgentDraftResult:
    text = text.strip()
    low = text.lower()
    said = _read(text)
    asked = said.asked.lower()
    notes: list[str] = []
    template, hits = _pick(asked, low)
    if hits:
        notes.append(f"Built on {template.name} because you mentioned {', '.join(repr(h) for h in hits[:3])}.")
    else:
        notes.append(
            "Couldn't tell what kind of work this is, so it's built on Support and can only look things up. "
            "Change that if it's wrong, and add the tools it needs."
        )

    called = CALLED.search(text)
    name = called.group(1).strip().title() if called else template.name
    sentences = _sentences(text)
    first = CALLED.sub("", sentences[0]) if sentences and called else (sentences[0] if sentences else "")
    first = LEAD_IN.sub("", " ".join(first.split())).strip(" ,")
    description = _sentence(first)[:300] if first else template.description

    tools = list(template.allowed_tools)
    if not hits:  # a guess doesn't get to change anything
        tools = [t for p in tools for t, (_, changes) in _tools().items() if _covered(t, [p]) and not changes]
    tools = _without(tools, said, notes)
    for words, tool, purpose in MENTIONS:
        more = [t for t in _without([tool], said, []) if not _covered(t, tools)]
        if more and _has(asked, words):
            tools += more
            notes.append(f"Added {', '.join(more)} for {purpose}.")
    bill = "billing.create_invoice"
    if INVOICING.search(asked) and bill not in said.banned and not _covered(bill, tools):
        tools.append(bill)
        notes.append(f"Added {bill} for making invoices.")

    autonomy, why = autonomy_asked(text)
    one = alone_on_one_thing(text)
    if autonomy is None:
        autonomy = template.autonomy
        if autonomy is Autonomy.act_with_approval and not one:
            notes.append("It asks before changing anything; say 'on its own' if it shouldn't.")
    else:
        notes.append(f"Autonomy set from '{why}'.")
    if one:
        notes.append(_one_thing_note(one))

    rules = list(dict.fromkeys(said.rules))
    if rules:
        notes.append(f"Added your {'rule' if len(rules) == 1 else f'{len(rules)} rules'} to its instructions.")
    instructions = "\n".join([template.instructions, *(f"- {r}" for r in rules)])

    cost = Decimal("0.50")
    if m := BUDGET.search(text):
        cost = Decimal(m.group(1)) if m.group(1) else Decimal(m.group(2)).scaleb(-2)
        notes.append(f"Spends at most ${cost} per run, as you said.")

    model = next((m.id for m in CATALOG if m.id in low or m.label.lower() in low), None)
    if model:
        notes.append(f"Uses {model}.")

    return AgentDraftResult(
        draft=AgentDraft(
            name=name[:200],
            key=agent_key_from(name, taken),
            description=description,
            role=template.role,
            system_prompt=instructions,
            allowed_tools=tools,
            autonomy=autonomy,
            max_cost_usd_per_run=cost,
            model=model,
            template=template.id,
        ),
        notes=notes,
    )


# ---- the model drafter ------------------------------------------------------------------------------

SYSTEM = """You design one AI agent for a small business on Oryn OS from the owner's description.
Pick what it's built on (role): sales, support, scheduler, reporting or ops.
Choose only tools from this list, as few as the job needs:
{tools}
Autonomy: suggest (a person approves every action), act_with_approval (reads freely, asks before changing
anything) or autonomous (only risky actions need approval). Use autonomous only if the description asks
for it. Instructions: short rules in the owner's voice, one per line. Description: one sentence."""


async def draft_agent(text: str, taken: set[str], provider: LLMProvider | None = None) -> AgentDraftResult:
    provider = provider or _provider()
    offline = draft_offline(text, taken)
    if isinstance(provider, ReplayProvider) or not text.strip():
        return offline
    tools = {n: d for n, (d, _) in _tools().items()}
    try:
        res = await provider.complete(
            model=get_settings().default_model,
            system=SYSTEM.format(tools="\n".join(f"- {n}: {d}" for n, d in tools.items())),
            messages=[ChatMessage(role="user", content=f"Description: {text}")],
            tools=[],
            response_schema=_ModelDraft,
            max_tokens=2048,
        )
        got = _ModelDraft.model_validate_json(res.text)
    except Exception as e:  # never leave the person with nothing
        offline.notes.insert(0, f"The model couldn't draft it ({type(e).__name__}), so these are keyword rules.")
        return offline
    notes: list[str] = []
    kept = [t for t in got.allowed_tools if t in tools]
    if dropped := [t for t in got.allowed_tools if t not in tools]:
        notes.append(f"Left out tools that don't exist: {', '.join(dropped)}.")
    said = _read(text)
    kept = _without(kept, said, notes)
    # What the person ruled out is too important to leave to a paraphrase.
    nevers = [f"- {r}" for r in dict.fromkeys(said.nevers) if r.rstrip(".").lower() not in got.instructions.lower()]
    asked, _ = autonomy_asked(text)
    autonomy = got.autonomy
    if autonomy is Autonomy.autonomous and asked is not Autonomy.autonomous:
        autonomy = Autonomy.act_with_approval
        one = alone_on_one_thing(text)
        what = "It asks before changing anything; the description didn't ask for it to act on its own."
        notes.append(_one_thing_note(one) if one else what)
    d = offline.draft
    return AgentDraftResult(
        draft=d.model_copy(
            update={
                "name": got.name[:200] or d.name,
                "key": agent_key_from(got.name or d.name, taken),
                "description": got.description[:300],
                "role": got.role,
                "system_prompt": "\n".join([got.instructions, *nevers]),
                "allowed_tools": kept or d.allowed_tools,
                "autonomy": autonomy,
                "template": None,
            }
        ),
        notes=notes,
        source="model",
    )


def _provider() -> LLMProvider:
    from oryn.llm.factory import get_llm_provider

    return get_llm_provider(get_settings())
