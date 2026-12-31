"""The agent drafter never hands over a tool the description rules out, and keeps every rule."""

import json

import pytest

from oryn.agents.drafting import _covered, draft_agent, draft_offline
from oryn.models import Autonomy

REFUND, DISCOUNT = "billing.issue_refund", "crm.apply_discount"
EMAIL, SMS = "messaging.send_email", "messaging.send_sms"


def can(text: str, tool: str) -> bool:
    return _covered(tool, draft_offline(text, set()).draft.allowed_tools)


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("An agent that answers customer questions but should never issue refunds", REFUND),
        ("Support agent. Never issue refunds.", REFUND),
        ("Handles tickets and complaints. It must not give refunds or discounts.", DISCOUNT),
        ("Chases overdue invoices, no refunds", REFUND),
        ("collections agent, be nice, don't give discounts", DISCOUNT),
        ("Sells upgrades to old leads. Do not offer a discount.", DISCOUNT),
        ("Qualify leads. Never issue refunds, give discounts or cancel appointments.", DISCOUNT),
        ("Books jobs for the front desk. Don't ever cancel an appointment.", "calendar.cancel"),
        ("Chase unpaid invoices by email. Never text anyone.", SMS),
        ("Reads our numbers every morning. Do not touch the CRM.", "crm.upsert_contact"),
        ("Qualify new leads without giving discounts", DISCOUNT),
        ("Answers tickets. Refunds are not allowed.", REFUND),
        ("Answer tickets. Customers don't get refunds.", REFUND),
        ("An agent that writes to leads by email, not by text", SMS),
        ("Follows up leads by email, not SMS. Works on its own.", SMS),
        ("Follows up with leads by text instead of email", EMAIL),
        ("Follows up with leads by email rather than text", SMS),
        ("Books visits on its own but not cancels them", "calendar.cancel"),
        ("Creates invoices on its own but not send emails", EMAIL),
        ("Follows up with leads, only by email", SMS),
        ("Chases overdue invoices by text only", EMAIL),
    ],
)
def test_a_tool_the_words_forbid_is_never_granted(text: str, tool: str) -> None:
    assert not can(text, tool)


def test_taking_one_tool_out_leaves_the_rest_of_its_group() -> None:
    got = draft_offline("Handles tickets and customer complaints. Never issue refunds.", set())
    assert "billing.*" not in got.draft.allowed_tools and "billing.list_overdue" in got.draft.allowed_tools
    assert any(n == "Left out billing.issue_refund because you said 'Never issue refunds'." for n in got.notes)


@pytest.mark.parametrize(
    ("text", "tool"),
    [
        ("Texts people the day before their appointment, never before 9am", SMS),
        ("Chases overdue invoices by email. Never contact customers on weekends.", EMAIL),
        ("Answers tickets and gives refunds. Never refund more than $50.", REFUND),
        ("Emails customers who don't answer the phone", EMAIL),
        ("Don't give discounts, but do email past customers", EMAIL),
        ("Texts people about their appointment, but not on weekends", SMS),
        ("Follows up with leads by email and text, not only by email", SMS),
        ("Follows up with leads only by email or text", SMS),
        ("Texts leads, only after 9am", SMS),
        ("Creates invoices and emails them", "billing.create_invoice"),
        ("Sends invoices to customers after a visit", "billing.create_invoice"),
    ],
)
def test_a_limit_on_when_or_how_much_does_not_take_the_tool_away(text: str, tool: str) -> None:
    assert can(text, tool)


@pytest.mark.parametrize(
    ("text", "rule"),
    [
        ("An agent that answers customer questions but should never issue refunds", "- Never issue refunds."),
        ("collections agent, be nice, don't give discounts", "- Don't give discounts."),
        ("An agent called Penny that books cleanings by text, never before 9am", "- Never before 9am."),
        ("Chase unpaid invoices. Never text after 8pm.", "- Never text after 8pm."),
        ("Refunds customers under $50 on its own but asks me above that", "- Asks me above that."),
    ],
)
def test_rules_are_kept_wherever_they_are_said(text: str, rule: str) -> None:
    assert rule in draft_offline(text, set()).draft.system_prompt.splitlines()


@pytest.mark.parametrize(
    ("text", "autonomy"),
    [
        ("Answers tickets. Never issue refunds without asking me.", Autonomy.act_with_approval),
        ("Books appointments. It should never act on its own.", Autonomy.act_with_approval),
        ("Refunds customers under $50 on its own but asks me above that", Autonomy.act_with_approval),
        ("Books appointments without asking", Autonomy.autonomous),
        ("Handles tickets and can refund up to $50 without asking", Autonomy.act_with_approval),
        ("Books visits and may reschedule them without asking", Autonomy.act_with_approval),
        ("Answers questions, and can work on its own", Autonomy.autonomous),
        ("Works on its own and spends at most $2 per run", Autonomy.autonomous),
        ("Chases invoices 30 days overdue on its own", Autonomy.autonomous),
        ("Works on its own. Can refund up to $50 without asking.", Autonomy.autonomous),
    ],
)
def test_it_only_acts_alone_when_the_words_say_so(text: str, autonomy: Autonomy) -> None:
    assert draft_offline(text, set()).draft.autonomy is autonomy


def test_a_go_ahead_for_one_thing_is_put_in_the_notes() -> None:
    got = draft_offline("Answers questions and can refund up to $50 without asking", set())
    note = next(n for n in got.notes if "can refund up to $50 without asking" in n)
    assert "one thing" in note and "asks before" in note


def test_reminders_about_an_invoice_do_not_let_it_make_one() -> None:
    assert not can("Sends overdue invoice reminders by text", "billing.create_invoice")


@pytest.mark.parametrize("text", ["Help me write job posts and screen resumes", "A bot that replies to google reviews"])
def test_a_job_it_does_not_recognise_starts_read_only(text: str) -> None:
    got = draft_offline(text, set())
    assert got.draft.allowed_tools == ["docs.search", "db.query", "billing.list_overdue", "crm.find_contact"]
    assert "Couldn't tell what kind of work this is" in got.notes[0] and "only look things up" in got.notes[0]


def test_what_is_ruled_out_still_says_what_the_job_is_about() -> None:
    got = draft_offline("Front desk: answers calls and books jobs. Don't ever cancel an appointment.", set()).draft
    assert got.template in ("scheduler", "receptionist") and "calendar.book" in got.allowed_tools


def test_a_budget_in_cents() -> None:
    got = draft_offline("Follows up with leads. Spend no more than 20 cents each time.", set())
    assert str(got.draft.max_cost_usd_per_run) == "0.20"


class _Model:
    async def complete(self, **kw):
        from oryn.llm.types import LLMResult, Usage

        reply = {
            "name": "Helper",
            "description": "Answers questions.",
            "role": "support",
            "instructions": "Be kind.",
            "allowed_tools": ["docs.search", REFUND],
            "autonomy": "suggest",
        }
        return LLMResult(
            text=json.dumps(reply), tool_calls=[], usage=Usage(), model="m", simulated=False, stop_reason="end"
        )


async def test_a_live_model_is_held_to_the_same_rules() -> None:
    got = await draft_agent("Answers questions but should never issue refunds", set(), provider=_Model())  # type: ignore[arg-type]
    assert got.source == "model" and got.draft.allowed_tools == ["docs.search"]
    assert got.draft.system_prompt == "Be kind.\n- Never issue refunds."
    assert any("Left out billing.issue_refund" in n for n in got.notes)
