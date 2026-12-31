"""A drafted workflow is held against the words it came from, whoever drafted it.

The model lists what it couldn't cover. An approval, a wait or a rule on money must not depend on that."""

import json

import pytest

from oryn.builder.drafts import draft_workflow
from oryn.builder.kept import gaps
from oryn.workflows.dsl import WorkflowDefinition
from tests.builder.test_compiler import _JsonLLM

SEND = {"id": "sales", "type": "agent", "role": "sales", "goal": "Qualify the lead and send a quote"}
YES = {"id": "yes", "type": "approval", "description": "Manager approval before sending the quote"}
WAIT = {"id": "wait", "type": "wait", "seconds": 172800}
LEAD = "When a new lead arrives, have the sales agent qualify the lead and send a quote. "


def drafted(*steps: dict, **approval: object) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(
        {
            "name": "x",
            "trigger": {"event": "lead.created"},
            "steps": list(steps),
            "policies": {"approval": approval},
        }
    )


def said(text: str, d: WorkflowDefinition) -> list[str]:
    return [x.text for x in gaps(d, text)]


def test_a_draft_that_keeps_everything_has_no_gaps() -> None:
    text = LEAD + "Wait 2 days, then get a manager's approval. Ask the owner before issuing refunds over $50."
    ask = YES | {"description": "Manager approval"}
    assert said(text, drafted(SEND, WAIT, ask, refund_usd_over=50, refund_role="owner")) == []


@pytest.mark.parametrize(
    ("words", "missing"),
    [
        ("Ask the owner before issuing refunds over $50", "Ask the owner before issuing refunds over $50"),
        ("The owner must approve discounts over 5%", "The owner must approve discounts over 5%"),
        ("Wait 2 days", "Wait 2 days"),
        ("Get the owner's approval", "Get the owner's approval"),
    ],
)
def test_what_the_words_ask_for_and_the_draft_lacks_is_listed(words: str, missing: str) -> None:
    text = f"{LEAD}{words}. Email the owner a summary."
    assert said(text, drafted(SEND)) == [missing]
    weaker = YES | {"description": "Manager approval", "min_role": "operator"}
    assert said(text, drafted(SEND, weaker, refund_usd_over=50, discount_pct_over=5)) == [missing]


def test_an_approval_after_the_work_is_listed() -> None:
    assert said(LEAD, drafted(SEND, YES)) == ["Manager approval before sending the quote"]
    assert said(LEAD, drafted(YES, SEND)) == []
    only_draft = SEND | {"goal": "Draft a quote"}
    assert said(LEAD, drafted(only_draft, YES)) == []


def test_an_approval_that_is_only_advice_is_listed() -> None:
    goal = "Draft a quote and wait for the owner's approval before sending it"
    assert said(LEAD, drafted(SEND | {"goal": goal})) == ["wait for the owner's approval before sending it"]


async def test_the_model_path_lists_gaps_once() -> None:
    text = LEAD + "Wait 2 days. Ask the owner before issuing refunds over $50."
    answer = {**drafted(SEND).model_dump(mode="json", by_alias=True), "not_covered": ["wait 2 days"]}
    r = await draft_workflow(text, _JsonLLM(json.dumps(answer)))
    assert [x.text for x in r.left_out] == ["wait 2 days", "Ask the owner before issuing refunds over $50"]
    assert r.errors == []
