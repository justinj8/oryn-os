import json
import uuid
from datetime import date, timedelta

import pytest

from oryn.agents.runner import resume_payload
from oryn.agents.state import ActionOutcome
from oryn.llm.replay.intents import Intent, classify, day_asked, slot_choice
from oryn.llm.replay.provider import ReplayProvider
from oryn.llm.types import ChatMessage, ReplayContext, ToolCall
from oryn.tools.registry import default_registry

CID, DID = str(uuid.uuid4()), str(uuid.uuid4())
LEAD = {
    "name": "Dana Reyes",
    "email": "dana@example.com",
    "phone": "+15550101",
    "company": "Reyes Dental",
    "need": "heat pump install",
    "budget_usd": 8200,
    "requested_discount_pct": 15,
    "source": "web",
}

FAKE_RESULTS = {
    "crm.find_contact": {"found": False, "contact": None},
    "crm.upsert_contact": {"contact": {"id": CID, "name": "Dana Reyes", "email": "dana@example.com"}},
    "crm.create_deal": {"deal": {"id": DID, "amount_usd": "8200.00"}},
    "crm.apply_discount": {"deal": {"id": DID, "discount_pct": "15"}},
    "calendar.find_slots": {"slots": [{"starts_at": "2026-11-17T14:00:00Z", "ends_at": "2026-11-17T14:30:00Z"}]},
    "calendar.book": {"id": str(uuid.uuid4()), "starts_at": "2026-11-17T14:00:00Z"},
}


async def drive(
    role: str,
    trigger: dict,
    first_user: str = "Handle this lead.",
    results=FAKE_RESULTS,
    max_steps: int = 12,
    blackboard: dict | None = None,
) -> list[str]:
    p = ReplayProvider(seed=7)
    specs = default_registry().all_specs()
    msgs = [ChatMessage(role="user", content=first_user)]
    names: list[str] = []
    ctx = ReplayContext(agent_role=role, step_key="s1", trigger=trigger, blackboard=blackboard or {})
    for _ in range(max_steps):
        r = await p.complete(model="m", system="sys", messages=msgs, tools=specs, context=ctx)
        assert len(r.tool_calls) == 1
        call = r.tool_calls[0]
        names.append(call.name)
        if call.name in ("control.handoff", "control.finish", "control.escalate_to_human"):
            return names
        msgs.append(ChatMessage(role="assistant", tool_calls=[call]))
        msgs.append(
            ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(results.get(call.name, {"ok": True})))
        )
    return names


async def test_replay_is_deterministic() -> None:
    p = ReplayProvider(seed=7)
    ctx = ReplayContext(agent_role="sales", step_key="s1", trigger=LEAD)
    args = dict(
        model="m",
        system="s",
        messages=[ChatMessage(role="user", content="go")],
        tools=default_registry().all_specs(),
        context=ctx,
    )
    assert (await p.complete(**args)) == (await p.complete(**args))


async def test_sales_golden_sequence() -> None:
    assert await drive("sales", LEAD) == [
        "crm.find_contact",
        "crm.upsert_contact",
        "control.update_blackboard",
        "crm.create_deal",
        "crm.apply_discount",
        "control.remember",
        "control.handoff",
    ]


async def test_unqualified_lead_finishes_nurtured() -> None:
    names = await drive("sales", {**LEAD, "budget_usd": 400, "requested_discount_pct": None})
    assert names[-1] == "control.finish"
    assert "crm.create_deal" not in names


async def test_scheduler_books_and_confirms() -> None:
    bb = {"contact_id": CID, "contact_email": "dana@example.com", "contact_name": "Dana Reyes", "deal_amount_usd": 8200}
    assert await drive("scheduler", LEAD, blackboard=bb) == [
        "calendar.find_slots",
        "calendar.book",
        "messaging.send_email",
        "control.finish",
    ]


def _slots(*hours: int) -> dict:
    return {
        "slots": [{"starts_at": f"2026-11-17T{h}:00:00Z", "ends_at": f"2026-11-17T{h}:30:00Z"} for h in hours],
    }


async def _drive_calendar(step_key: str, first_user: str, taken: set[str], openings: list[dict]) -> list[ToolCall]:
    """Run the scheduler against a calendar where some slots are lost to other customers."""
    p, specs = ReplayProvider(seed=7), default_registry().all_specs()
    msgs = [ChatMessage(role="user", content=first_user)]
    ctx = ReplayContext(agent_role="scheduler", step_key=step_key, trigger=LEAD)
    seen: list[ToolCall] = []
    looks = iter(openings)
    for _ in range(12):
        call = (await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)).tool_calls[0]
        seen.append(call)
        if call.name in ("control.finish", "control.escalate_to_human"):
            break
        result = {"ok": True}
        if call.name == "calendar.find_slots":
            result = next(looks)
        elif call.name == "calendar.book":
            start = call.arguments["starts_at"]
            result = {"error": "slot no longer available"} if start in taken else {"id": "b", "starts_at": start}
        msgs += [
            ChatMessage(role="assistant", tool_calls=[call]),
            ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(result)),
        ]
    return seen


async def test_scheduler_looks_again_when_the_slot_is_taken() -> None:
    first = "2026-11-17T14:00:00Z"
    seen = await _drive_calendar("book", "Book Dana.", {first}, [_slots(14, 15), _slots(15, 16)])
    assert [c.name for c in seen] == [
        "calendar.find_slots",
        "calendar.book",
        "calendar.find_slots",
        "calendar.book",
        "messaging.send_email",
        "control.finish",
    ]
    assert seen[1].arguments["starts_at"] == first and seen[3].arguments["starts_at"] != first


async def test_scheduler_asks_a_person_when_every_slot_it_tries_is_taken() -> None:
    every = {s["starts_at"] for s in _slots(14, 15, 16, 17)["slots"]}
    seen = await _drive_calendar("book", "Book Dana.", every, [_slots(14, 15, 16, 17)] * 4)
    assert [c.name for c in seen].count("calendar.book") == 3
    assert seen[-1].name == "control.escalate_to_human"


async def test_a_customer_whose_slot_was_taken_is_offered_other_times() -> None:
    p, specs = ReplayProvider(seed=7), default_registry().all_specs()
    ctx = ReplayContext(agent_role="scheduler", step_key="conv-scheduler", trigger=LEAD)
    msgs = [ChatMessage(role="user", content="Can I book a visit?")]
    replies: list[str] = []
    results = iter([_slots(14, 15), None, {"error": "slot no longer available"}, _slots(15, 16), None])
    for _ in range(5):
        call = (await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)).tool_calls[0]
        msgs.append(ChatMessage(role="assistant", tool_calls=[call]))
        msgs.append(ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(next(results) or {"ok": True})))
        if call.name == "control.finish":
            replies.append(call.arguments["reply"])
            msgs.append(ChatMessage(role="user", content="The first one please"))
    assert len(replies) == 2 and "just taken" in replies[1]
    assert "15:00" in replies[1] and "16:00" in replies[1]


async def test_support_unknown_twice_escalates() -> None:
    p = ReplayProvider()
    specs = default_registry().all_specs()
    ctx = ReplayContext(agent_role="support", step_key="conv", trigger={})
    msgs = [ChatMessage(role="user", content="blorp zzzt")]
    r1 = await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)
    assert r1.tool_calls[0].name == "control.finish"
    msgs += [
        ChatMessage(role="assistant", tool_calls=r1.tool_calls),
        ChatMessage(role="tool", tool_call_id=r1.tool_calls[0].id, content="{}"),
        ChatMessage(role="user", content="qwfp arst"),
    ]
    r2 = await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)
    assert r2.tool_calls[0].name == "control.escalate_to_human"


async def test_repeated_tool_error_escalates() -> None:
    errs = {**FAKE_RESULTS, "crm.find_contact": {"error": "boom", "class": "retryable"}}
    names = await drive("sales", LEAD, results=errs)
    assert names == ["crm.find_contact", "crm.find_contact", "control.escalate_to_human"]


async def test_usage_nonzero_and_simulated() -> None:
    r = await ReplayProvider().complete(
        model="claude-opus-5-5",
        system="You are a sales agent.",
        messages=[ChatMessage(role="user", content="go")],
        tools=default_registry().all_specs(),
        context=ReplayContext(agent_role="sales", step_key="s", trigger=LEAD),
    )
    assert r.simulated and r.usage.input_tokens > 0 and r.usage.output_tokens > 0
    assert r.model == "claude-opus-5-5"


def test_intents() -> None:
    assert classify("Can I book an appointment for Tuesday?") is Intent.book_appointment
    assert classify("I want a refund for invoice INV-1001") is Intent.refund
    assert classify("how much does a heat pump cost?") is Intent.pricing
    assert classify("hello there") is Intent.greeting
    assert classify("my furnace is making a weird noise") is Intent.support_issue
    assert classify("xyzzy") is Intent.unknown
    assert classify("What is your refund policy?") is Intent.support_issue


# ---------------------------------------------------------------- support asks a person


async def _drive_support(
    trigger: dict, answer: str | None = None, *, decided: ActionOutcome | None = None
) -> list[tuple[str, dict]]:
    """Run the support script on a ticket; invoices other than INV-1003 don't exist."""
    p = ReplayProvider(seed=7)
    specs = default_registry().all_specs()
    msgs = [ChatMessage(role="user", content="Resolve the ticket.")]
    ctx = ReplayContext(agent_role="support", step_key="resolve", trigger=trigger)
    seen: list[tuple[str, dict]] = []
    for _ in range(10):
        call = (await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)).tool_calls[0]
        seen.append((call.name, call.arguments))
        if call.name in ("control.finish", "control.escalate_to_human"):
            break
        if call.name == "db.query":
            found = call.arguments["params"]["n"] == "INV-1003"
            result = {"rows": [[str(uuid.uuid4()), 400, 0]] if found else []}
        elif call.name == "control.ask_human":
            result = {"answered": True, "answer": answer} if answer else {"answered": False, "note": "no one"}
        elif call.name == "billing.issue_refund" and decided:
            result = resume_payload(decided)
        else:
            result = {"invoice": {"refunded_usd": 120}}
        msgs += [
            ChatMessage(role="assistant", tool_calls=[call]),
            ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(result)),
        ]
    return seen


async def test_support_asks_the_team_about_an_unknown_invoice_and_uses_the_answer() -> None:
    seen = await _drive_support({"body": "Please refund $120 on INV-1099"}, answer="It's INV-1003, sorry")
    names = [n for n, _ in seen]
    assert names == ["db.query", "control.ask_human", "db.query", "billing.issue_refund", "control.finish"]
    assert "INV-1099" in seen[1][1]["question"]
    assert seen[2][1]["params"] == {"n": "INV-1003"}


async def test_support_tells_the_customer_when_nobody_knows_the_invoice() -> None:
    seen = await _drive_support({"body": "Please refund $120 on INV-1099"}, answer=None)
    assert [n for n, _ in seen] == ["db.query", "control.ask_human", "control.finish"]
    assert "couldn't find" in seen[-1][1]["reply"]


@pytest.mark.parametrize(
    ("decided", "told"),
    [
        (None, "has been processed"),
        (
            ActionOutcome(tool_call_id="t", approved=False, comment="We refund up to 30 days"),
            "couldn't approve it: We refund up to",
        ),
        (ActionOutcome(tool_call_id="t", approved=False), "couldn't approve it."),
    ],
)
async def test_a_customer_who_wrote_a_ticket_is_emailed_what_was_decided(decided, told) -> None:
    ticket = {"name": "Ann Lee", "email": "ann@example.com", "subject": "Refund", "body": "Refund $120 on INV-1003"}
    seen = await _drive_support(ticket, decided=decided)
    assert [n for n, _ in seen] == ["db.query", "billing.issue_refund", "messaging.send_email", "control.finish"]
    mail = seen[2][1]
    assert (mail["to"], mail["subject"]) == ("ann@example.com", "Re: Refund")
    assert mail["body"].startswith("Hi Ann,") and told in mail["body"]


async def _chat(
    role: str, *said: str, openings: dict[str | None, list[dict]] | None = None
) -> tuple[ToolCall, list[dict]]:
    """What the agent ends a chat turn with, and the days it searched. It is Sunday 27 December."""
    p, specs = ReplayProvider(seed=7), default_registry().all_specs()
    ctx = ReplayContext(agent_role=role, step_key="conv", trigger={})
    now = "Sunday 27 December 2026, 10:00 (America/New_York)"
    msgs = [ChatMessage(role="user", content=t, now=now) for t in said]
    searched: list[dict] = []
    while True:
        call = (await p.complete(model="m", system="s", messages=msgs, tools=specs, context=ctx)).tool_calls[0]
        if call.name != "calendar.find_slots":
            return call, searched
        searched.append(call.arguments)
        found = {"slots": (openings or {}).get(call.arguments.get("day"), [])}
        msgs.append(ChatMessage(role="assistant", tool_calls=[call]))
        msgs.append(ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(found)))


@pytest.mark.parametrize(
    "asked",
    [
        "I want to talk to a real person about my bill",
        "Can someone call me? I need a person",
        "speak to a human please",
        "Could you get me your manager?",
        "Real person, please",
    ],
)
@pytest.mark.parametrize("role", ["support", "scheduler"])
async def test_asking_for_a_person_gets_one(role, asked) -> None:
    call, _ = await _chat(role, asked)
    assert call.name == "control.escalate_to_human" and "asked for a person" in call.arguments["reason"]


@pytest.mark.parametrize(
    "said", ["How much is a visit per person?", "Is this the person who came last week's number?", "I need a quote"]
)
def test_mentioning_a_person_is_not_asking_for_one(said) -> None:
    assert classify(said) is not Intent.person


async def test_the_day_a_customer_asks_for_is_the_day_that_is_searched() -> None:
    tuesday = {"starts_at": "2026-12-29T14:00:00Z", "ends_at": "2026-12-29T14:30:00Z", "when": "Tue Dec 29, 9:00 AM"}
    call, searched = await _chat("scheduler", "Can I book for Tuesday morning?", openings={"2026-12-29": [tuesday]})
    assert [(s["day"], s["prefer"]) for s in searched] == [("2026-12-29", "morning")]
    assert "Tue Dec 29, 9:00 AM" in call.arguments["reply"] and "UTC" not in call.arguments["reply"]


async def test_a_full_day_is_said_to_be_full() -> None:
    monday = {"starts_at": "2026-12-28T14:00:00Z", "ends_at": "2026-12-28T14:30:00Z", "when": "Mon Dec 28, 9:00 AM"}
    call, searched = await _chat(
        "scheduler", "Could you come out tomorrow week, on Saturday?", openings={None: [monday]}
    )
    assert len(searched) == 2 and "day" not in searched[1]
    assert call.arguments["reply"].startswith("There's nothing open on ")


@pytest.mark.parametrize(
    "said,day",
    [
        ("tomorrow", 28),
        ("today if you can", 27),
        ("Tuesday morning", 29),
        ("this sunday", 27),
        ("next Sunday", 34),
        ("whenever suits you", None),
    ],
)
def test_which_day_a_customer_means(said, day) -> None:
    sunday = date(2026, 12, 27)
    assert day_asked(said, sunday) == (sunday + timedelta(days=day - 27) if day else None)


@pytest.mark.parametrize(
    ("said", "picked"),
    [
        ("The first one works", 0),
        ("the second one", 1),
        ("The third one, please", 2),
        ("yes, the 2nd", 1),
        ("2", 1),
        ("Option 3 please", 2),
        ("I'll take two", 1),
        ("One.", 0),
        ("That works", 0),
        ("Tuesday at 1 would be better", None),
        ("2pm would be better", None),
        ("the 10:30 one", None),
        ("One of my colleagues will be there", None),
    ],
)
def test_the_time_booked_is_the_one_the_customer_picked(said: str, picked: int | None) -> None:
    assert slot_choice(said) == picked
