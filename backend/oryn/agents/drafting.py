"""Draft a new agent from a plain-words description: a model when one is live, keyword rules otherwise.

Either way the result is only a draft. A person reviews every field before the agent exists, and the
drafter never gives an agent more independence than the description asks for.
"""

import fnmatch
import re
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
BUDGET = re.compile(r"\$\s?(\d+(?:\.\d{1,2})?)\s*(?:per|a|each|every)\s*(?:run|task|job|time)", re.I)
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
ASK_FIRST = ("check with", "ask me", "ask first", "approval", "approve", "before sending", "before it sends")


def _has(text: str, words: tuple[str, ...]) -> list[str]:
    return [w for w in words if re.search(rf"(?<![\w-]){re.escape(w)}(?:s|es)?(?![\w-])", text)]


def _pick(text: str) -> tuple[AgentTemplate, list[str]]:
    scored = [(len(_has(text, t.keywords)), i, t) for i, t in enumerate(TEMPLATES)]
    # Most keyword hits wins; on a tie the more specific job (listed later) wins.
    best = max(scored, key=lambda x: (x[0], x[1]))
    if best[0] == 0:
        return next(t for t in TEMPLATES if t.id == "support"), []
    return best[2], _has(text, best[2].keywords)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def _sentence(s: str) -> str:
    s = s.strip().rstrip(".!?;,")
    return (s[:1].upper() + s[1:] + ".") if s else ""


def _covered(tool: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(tool, p) or p == tool for p in patterns)


def autonomy_asked(text: str) -> tuple[Autonomy | None, str | None]:
    low = text.lower()
    if hit := _has(low, SUGGEST):
        return Autonomy.suggest, hit[0]
    if hit := _has(low, ASK_FIRST):
        return Autonomy.act_with_approval, hit[0]
    if hit := _has(low, AUTONOMOUS):
        return Autonomy.autonomous, hit[0]
    return None, None


def draft_offline(text: str, taken: set[str]) -> AgentDraftResult:
    text = text.strip()
    low = text.lower()
    notes: list[str] = []
    template, hits = _pick(low)
    if hits:
        notes.append(f"Built on {template.name} because you mentioned {', '.join(repr(h) for h in hits[:3])}.")
    else:
        notes.append("Couldn't tell what kind of work this is, so it's built on Support. Change it if that's wrong.")

    called = CALLED.search(text)
    name = called.group(1).strip().title() if called else template.name
    sentences = _sentences(text)
    first = CALLED.sub("", sentences[0]) if sentences and called else (sentences[0] if sentences else "")
    first = LEAD_IN.sub("", " ".join(first.split())).strip(" ,")
    description = _sentence(first)[:300] if first else template.description

    tools = list(template.allowed_tools)
    for words, tool, purpose in MENTIONS:
        if _has(low, words) and not _covered(tool, tools):
            tools.append(tool)
            notes.append(f"Added {tool} for {purpose}.")

    autonomy, why = autonomy_asked(text)
    if autonomy is None:
        autonomy = template.autonomy
        if autonomy is Autonomy.act_with_approval:
            notes.append("It asks before changing anything; say 'on its own' if it shouldn't.")
    else:
        notes.append(f"Autonomy set from '{why}'.")

    rules = [_sentence(s) for s in sentences[1:] if RULE.search(s)]
    if rules:
        notes.append(f"Added your {'rule' if len(rules) == 1 else f'{len(rules)} rules'} to its instructions.")
    instructions = "\n".join([template.instructions, *(f"- {r}" for r in rules)])

    cost = Decimal("0.50")
    if m := BUDGET.search(text):
        cost = Decimal(m.group(1))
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
    tools = {s.name: s.description for s in default_registry().all_specs() if not s.is_control}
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
    asked, _ = autonomy_asked(text)
    autonomy = got.autonomy
    if autonomy is Autonomy.autonomous and asked is not Autonomy.autonomous:
        autonomy = Autonomy.act_with_approval
        notes.append("It asks before changing anything; the description didn't ask for it to act on its own.")
    d = offline.draft
    return AgentDraftResult(
        draft=d.model_copy(
            update={
                "name": got.name[:200] or d.name,
                "key": agent_key_from(got.name or d.name, taken),
                "description": got.description[:300],
                "role": got.role,
                "system_prompt": got.instructions,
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
