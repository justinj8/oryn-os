import pytest

from oryn.builder.grammar import compile_offline
from oryn.workflows.dsl import validate_definition
from tests.builder.goldens import GOLDENS


@pytest.mark.parametrize(("text", "expected"), GOLDENS, ids=[g[1]["name"] for g in GOLDENS])
def test_golden(text: str, expected: dict) -> None:
    r = compile_offline(text)
    assert r.errors == [] and r.warnings == []
    assert r.definition is not None
    assert r.definition.model_dump(mode="json", by_alias=True) == expected
    assert validate_definition(r.definition) == []


def test_unknown_phrase_becomes_warning() -> None:
    r = compile_offline("When a new lead arrives, have the sales agent qualify it. Do a backflip.")
    assert r.definition is not None and len(r.definition.steps) == 1
    assert r.warnings == ["Didn't understand: 'Do a backflip' — it was not added."]
    assert [c.rule for c in r.clauses] == ["trigger", "agent", None]


def test_empty_text_returns_error() -> None:
    r = compile_offline("   ")
    assert r.definition is None and r.errors


def test_missing_trigger_error() -> None:
    r = compile_offline("Have the sales agent qualify the lead.")
    assert r.definition is None
    assert r.errors == ["Missing trigger — start with 'When …' (e.g. 'When a new lead arrives') or 'Every …'."]


def test_trigger_without_steps_is_error() -> None:
    r = compile_offline("When a new lead arrives.")
    assert r.definition is None and "no steps" in r.errors[0]


def test_approval_gate_and_vip_condition() -> None:
    r = compile_offline(
        "When a new lead arrives, get an admin's approval. If the customer is a VIP, have the "
        "sales agent call them personally."
    )
    steps = r.definition.model_dump(mode="json", by_alias=True)["steps"]
    assert steps[0] == {
        "id": "approval",
        "next": None,
        "type": "approval",
        "description": "Admin approval",
        "min_role": "admin",
    }
    assert steps[1]["if"] == "blackboard.vip == true" and steps[1]["else"] == "end"


def test_amount_condition() -> None:
    r = compile_offline(
        "When a new lead arrives, if the budget is over $5,000, have the sales agent escalate "
        "it to the owner, otherwise have the sales agent qualify it."
    )
    cond = r.definition.model_dump(mode="json", by_alias=True)["steps"][0]
    assert cond["if"] == "trigger.budget_usd > 5000"


class _JsonLLM:
    def __init__(self, text: str) -> None:
        self.text = text

    async def complete(self, **kw):
        from oryn.llm.types import LLMResult, Usage

        assert kw["response_schema"] is not None
        return LLMResult(
            text=self.text, tool_calls=[], usage=Usage(), model="m", simulated=False, stop_reason="end_turn"
        )


async def test_llm_draft_is_validated() -> None:
    import json

    from oryn.builder.drafts import draft_workflow
    from tests.builder.goldens import GOLDENS

    r = await draft_workflow("anything", _JsonLLM(json.dumps(GOLDENS[1][1])))
    assert r.errors == [] and r.definition.trigger.event == "ticket.created"


async def test_what_the_model_could_not_cover_is_listed_not_dropped() -> None:
    import json

    from oryn.builder.drafts import draft_workflow
    from tests.builder.goldens import GOLDENS

    r = await draft_workflow("anything", _JsonLLM(json.dumps({**GOLDENS[1][1], "not_covered": ["post it on Slack"]})))
    assert [(x.text, x.reason) for x in r.left_out] == [("post it on Slack", "The draft doesn't do this.")]
    assert "not_covered" not in r.definition.model_dump()


async def test_a_model_cannot_invent_a_message_name() -> None:
    import json

    from oryn.builder.drafts import draft_workflow

    made_up = {
        "name": "x",
        "trigger": {"event": "lead.created"},
        "steps": [{"id": "n", "type": "notify", "channel": "email", "template": "the_owner_a_summary"}],
    }
    r = await draft_workflow("anything", _JsonLLM(json.dumps(made_up)))
    assert any("isn't a ready-made message" in e for e in r.errors)


async def test_llm_failure_falls_back_to_offline() -> None:
    from oryn.builder.drafts import draft_workflow
    from tests.builder.goldens import GOLDENS

    r = await draft_workflow(GOLDENS[0][0], _JsonLLM("not json"))
    assert r.definition is not None and r.definition.trigger.event == "lead.created"
    assert any("offline" in w for w in r.warnings)


def test_ui_examples_compile_cleanly() -> None:
    from oryn.builder.examples import EXAMPLES

    for ex in EXAMPLES:
        r = compile_offline(ex)
        assert r.definition is not None and r.errors == [] and r.warnings == [], ex


def test_failure_phrases_attach_to_the_named_agent() -> None:
    r = compile_offline(
        "When a new lead arrives, have the sales agent qualify it, then have the scheduling agent book a call. "
        "If the sales agent fails, skip it. If it gets stuck, try again twice, then ask an admin."
    )
    assert r.warnings == []
    steps = {s.id: s for s in r.definition.steps}
    assert steps["sales"].on_failure.then == "skip"
    assert (steps["scheduler"].on_failure.retries, steps["scheduler"].on_failure.then) == (2, "ask")
    assert steps["scheduler"].on_failure.ask_role == "admin"


def test_workflow_wide_failure_phrase_and_limit() -> None:
    r = compile_offline(
        "When a new ticket comes in, have the support agent resolve it. If anything fails, ask a manager. "
        "Keep each run under $0.50."
    )
    assert r.warnings == [] and r.definition.policies.on_failure.then == "ask"
    assert r.definition.policies.limits.max_cost_usd == 0.5
    assert [c.rule for c in r.clauses] == ["trigger", "agent", "on_failure", "limit"]


def test_failure_phrase_without_a_matching_agent_is_a_warning() -> None:
    r = compile_offline("When a new lead arrives, have the sales agent qualify it. If the support agent fails, stop.")
    assert r.warnings == [
        "'If the support agent fails, stop' has no earlier step for the support agent to apply to, so it was not added."
    ]
    assert r.definition.steps[0].on_failure is None


def test_unknown_failure_action_is_a_warning() -> None:
    r = compile_offline("When a new lead arrives, have the sales agent qualify it. If it fails, call my mom.")
    assert "Didn't understand what to do when it fails: 'call my mom'" in r.warnings[0]


def test_a_step_can_name_its_model() -> None:
    r = compile_offline("When a new lead arrives, have the sales agent qualify the lead using grok-4.7.")
    assert r.warnings == [] and (r.definition.steps[0].model, r.definition.steps[0].goal) == (
        "grok-4.7",
        "Qualify the lead",
    )
    r = compile_offline("When a new lead arrives, have the sales agent qualify the lead using wizard-9.")
    assert r.definition.steps[0].model is None and "Unknown model 'wizard-9'" in r.warnings[0]


TEAM = [("sales", "Sales"), ("collections", "Collections"), ("front_desk", "Front desk agent")]


def test_the_workspace_agents_are_known_by_name_and_key() -> None:
    r = compile_offline(
        "When an invoice is overdue, have the collections agent chase the customer, "
        "then have the front desk agent book a call back. "
        "If the collections agent gets stuck, ask a manager.",
        TEAM,
    )
    assert r.errors == [] and r.warnings == []
    steps = r.definition.steps
    assert [(s.id, s.role) for s in steps] == [("collections", "collections"), ("front_desk", "front_desk")]
    assert steps[0].on_failure.then == "ask"


def test_an_agent_the_workspace_doesnt_have_is_drafted_with_a_warning() -> None:
    r = compile_offline("When a ticket is opened, have the refunds agent look into it.", TEAM)
    assert r.definition.steps[0].role == "refunds"
    assert r.warnings == [
        "There's no refunds agent yet. Make one on the Agents page, or use one of: collections, front_desk, sales."
    ]


def test_the_built_in_role_words_still_work_without_a_workspace() -> None:
    r = compile_offline("When a lead arrives, have the scheduling agent book a visit.")
    assert r.definition.steps[0].role == "scheduler" and r.warnings == []
