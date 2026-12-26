"""The read-back: what a workflow will do, said in sentences made from the definition alone."""

import pytest

from oryn.builder.examples import EXAMPLES
from oryn.builder.explain import MAX_SENTENCES, condition_words, explain
from oryn.builder.grammar import compile_offline
from oryn.workflows.dsl import WorkflowDefinition

NAMES = {"sales": "Sales", "support": "Support", "scheduler": "Scheduler", "ops": "Billing ops"}
LEAD = "When a new lead arrives, "


def said(text: str, tz: str = "America/Chicago") -> list[str]:
    d = compile_offline(text, list(NAMES.items())).definition
    assert d is not None
    return [x for x in explain(d, NAMES, tz) if "any amount over" not in x]


def flow(*steps: dict, event: str = "lead.created", **policies) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(
        {"name": "t", "trigger": {"event": event}, "steps": list(steps), "policies": policies}
    )


def test_a_branch_and_where_it_comes_back_together() -> None:
    assert said(
        LEAD + "have the sales agent qualify it. If the lead is qualified, get a manager's approval, then have the "
        "scheduling agent book a visit, otherwise send them a nurture email. Email the owner a summary."
    ) == [
        "When a new lead comes in, Sales is asked to qualify it.",
        "If the lead is qualified, a manager or above has to say yes to “Manager approval” "
        "(if they say no, the run ends).",
        "Then Scheduler is asked to book a visit.",
        "Otherwise, the customer is emailed: “Hi [first name], thanks for your interest! We'll send a few helpful "
        "resources and follow up when you're ready to talk.”",
        "Either way, every owner is emailed a summary of what came in and what the agents did.",
    ]


def test_a_branch_with_nothing_on_one_side() -> None:
    assert said(LEAD + "have the sales agent qualify the lead unless the budget is under $500.") == [
        "When a new lead comes in, if the budget is under $500, the run ends.",
        "Otherwise, Sales is asked to qualify the lead.",
    ]
    assert said(LEAD + "if the budget is over $10,000, get an owner's approval. Then have the sales agent call.") == [
        "When a new lead comes in, if the budget is over $10,000, an owner has to say yes to “Owner approval” "
        "(if they say no, the run ends).",
        "Either way, Sales is asked to call.",
    ]


def test_a_timetable_is_in_the_workspaces_time_zone() -> None:
    assert said("Every Tuesday at 4pm, email the owner a summary.") == [
        "Every Tuesday at 16:00 (America/Chicago time), every owner is emailed a summary of what came in and "
        "what the agents did."
    ]


def test_your_own_words_are_shown_as_written() -> None:
    assert "The customer is texted: “How did it go?”" in said(
        LEAD + "wait 2 days, then text them saying How did it go?"
    )


def test_who_approves_money_is_said_as_it_will_be_enforced() -> None:
    d = compile_offline(
        LEAD + "have the sales agent call. Ask the owner before issuing refunds over $50. "
        "Ask a manager before offering any discount."
    ).definition
    assert explain(d)[-1] == (
        "Any discount needs a manager's approval, a refund over $50 needs an owner's, "
        "and any amount over $5,000 needs an owner's."
    )


def test_failures_and_limits() -> None:
    out = said(
        LEAD + "have the sales agent call. If it fails, try again once, then ask a manager. Spend at most $1 per run."
    )
    assert out[1:] == [
        "If that fails, it's tried once more, then a manager is asked what to do.",
        "Each run can spend $1 on AI, then it stops to ask for more.",
    ]


@pytest.mark.parametrize(
    ("expr", "words"),
    [
        ("trigger.budget_usd >= 5000", "the budget is $5,000 or more"),
        ("blackboard.qualified == false", "the lead isn't qualified"),
        (
            "trigger.source == 'web' and trigger.amount_usd < 9.5",
            "the event's source is web and the amount is under $9.50",
        ),
        (
            "blackboard.score > 7 or blackboard.vip",
            "what the agents recorded for 'score' is over 7 or the customer is a VIP",
        ),
        ("trigger.email == null", "the event's email is empty"),
        ("not a condition", "'not a condition' is true"),
    ],
)
def test_conditions_in_words(expr: str, words: str) -> None:
    assert condition_words(expr) == words


def test_every_step_that_can_run_is_mentioned() -> None:
    for text in EXAMPLES:
        d = compile_offline(text).definition
        out = " ".join(explain(d))
        for s in d.steps:
            assert s.type != "agent" or s.goal[1:] in out, (text, s.id)


def test_a_tangled_graph_stays_short() -> None:
    """Twelve checks that each split and never meet would otherwise double the text every time."""
    steps = [
        {"id": f"c{i}", "type": "condition", "if": "trigger.x == 1", "then": f"w{i}", "else": f"c{i + 1}"}
        for i in range(12)
    ]
    waits = [{"id": f"w{i}", "type": "wait", "seconds": 60, "next": f"c{i + 1}"} for i in range(12)]
    d = flow(*steps, *waits, {"id": "c12", "type": "wait", "seconds": 60})
    assert len(explain(d)) < 3 * MAX_SENTENCES
