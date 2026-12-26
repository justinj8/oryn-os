from oryn.scheduling.cadence import Cadence, describe
from oryn.workflows.dsl import Trigger, WorkflowDefinition, validate_definition

SPEC_EXAMPLE = {
    "name": "Inbound lead to booked meeting",
    "trigger": {"event": "lead.created"},
    "steps": [
        {"id": "qualify", "type": "agent", "role": "sales", "goal": "Qualify the lead and propose a quote"},
        {"id": "gate", "type": "condition", "if": "blackboard.qualified == true", "then": "book", "else": "nurture"},
        {
            "id": "book",
            "type": "agent",
            "role": "scheduler",
            "goal": "Book a 30-min consult within 5 business days",
            "next": "end",
        },
        {"id": "nurture", "type": "notify", "channel": "email", "template": "nurture"},
    ],
    "policies": {"approval": {"discount_pct_over": 10, "refund_usd_over": 200}},
}


def test_spec_example_parses_and_validates() -> None:
    d = WorkflowDefinition.model_validate(SPEC_EXAMPLE)
    assert validate_definition(d) == []
    assert d.policies.approval.discount_pct_over == 10
    assert d.step("gate").then == "book"
    assert d.next_of("qualify") == "gate" and d.next_of("book") == "end" and d.next_of("nurture") == "end"


def _with(steps) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate({"name": "x", "trigger": {"event": "e"}, "steps": steps})


def test_unknown_next_reference_error() -> None:
    errs = validate_definition(_with([{"id": "a", "type": "wait", "seconds": 5, "next": "zzz"}]))
    assert errs == ["step 'a' points to unknown step 'zzz'"]


def test_cycle_detected() -> None:
    d = _with(
        [{"id": "a", "type": "wait", "seconds": 1, "next": "b"}, {"id": "b", "type": "wait", "seconds": 1, "next": "a"}]
    )
    assert any("cycle" in e for e in validate_definition(d))


def test_duplicate_ids() -> None:
    d = _with([{"id": "a", "type": "wait", "seconds": 1}, {"id": "a", "type": "wait", "seconds": 2}])
    assert "duplicate step id 'a'" in validate_definition(d)


def test_empty_steps() -> None:
    assert "workflow has no steps" in validate_definition(_with([]))


def test_bad_condition_reported() -> None:
    d = _with([{"id": "c", "type": "condition", "if": "blackboard.x ===", "then": "end", "else": "end"}])
    assert any(e.startswith("step 'c' has an invalid condition") for e in validate_definition(d))


def test_roundtrip_json() -> None:
    d = WorkflowDefinition.model_validate(SPEC_EXAMPLE)
    again = WorkflowDefinition.model_validate(d.model_dump(mode="json", by_alias=True))
    assert again == d


# ---------------------------------------------------------------- failure policies and limits

import pytest  # noqa: E402
from pydantic import ValidationError  # noqa: E402

AGENT = {"type": "agent", "role": "sales", "goal": "g"}


def test_new_fields_default_to_todays_behaviour() -> None:
    d = WorkflowDefinition.model_validate(SPEC_EXAMPLE)
    assert d.failure_policy(d.step("qualify")).then == "stop"
    assert d.policies.limits.max_cost_usd is None and d.policies.limits.max_agent_steps == 25


def test_step_policy_overrides_parallel_and_workflow_defaults() -> None:
    d = WorkflowDefinition.model_validate(
        {
            "name": "x",
            "trigger": {"event": "e"},
            "policies": {"on_failure": {"then": "ask"}},
            "steps": [
                {
                    "id": "p",
                    "type": "parallel",
                    "on_failure": {"then": "skip"},
                    "branches": [
                        {"id": "a", **AGENT},
                        {"id": "b", **AGENT, "on_failure": {"then": "stop", "retries": 2}},
                    ],
                },
                {"id": "c", **AGENT},
            ],
        }
    )
    p = d.step("p")
    assert d.failure_policy(p.branches[0], p).then == "skip"
    assert d.failure_policy(p.branches[1], p).retries == 2
    assert d.failure_policy(d.step("c")).then == "ask"
    assert validate_definition(d) == []


def test_goto_needs_a_target_and_only_with_goto() -> None:
    with pytest.raises(ValidationError, match="needs a target"):
        _with([{"id": "a", **AGENT, "on_failure": {"then": "goto"}}])
    with pytest.raises(ValidationError, match="doesn't jump"):
        _with([{"id": "a", **AGENT, "on_failure": {"then": "skip", "goto": "b"}}])


def test_goto_target_must_exist() -> None:
    errs = validate_definition(_with([{"id": "a", **AGENT, "on_failure": {"then": "goto", "goto": "nope"}}]))
    assert errs == ["step 'a' points to unknown step 'nope'"]


def test_goto_back_to_an_earlier_step_is_a_cycle() -> None:
    errs = validate_definition(
        _with(
            [
                {"id": "a", **AGENT},
                {"id": "b", **AGENT, "on_failure": {"then": "goto", "goto": "a"}},
            ]
        )
    )
    assert errs and "cycle" in errs[0]


def test_goto_forward_to_a_fallback_is_fine() -> None:
    d = _with(
        [
            {"id": "a", **AGENT, "on_failure": {"then": "goto", "goto": "fallback"}, "next": "end"},
            {"id": "fallback", "type": "notify", "channel": "email", "template": "follow_up"},
        ]
    )
    assert validate_definition(d) == []


def test_workflow_wide_goto_is_rejected() -> None:
    d = WorkflowDefinition.model_validate(
        {
            "name": "x",
            "trigger": {"event": "e"},
            "policies": {"on_failure": {"then": "goto", "goto": "a"}},
            "steps": [{"id": "a", **AGENT}],
        }
    )
    assert any("workflow-wide" in e for e in validate_definition(d))


def test_parallel_branches_cannot_jump() -> None:
    d = _with(
        [
            {
                "id": "p",
                "type": "parallel",
                "branches": [{"id": "a", **AGENT, "on_failure": {"then": "goto", "goto": "z"}}, {"id": "b", **AGENT}],
            },
            {"id": "z", **AGENT},
        ]
    )
    assert any("can't jump" in e for e in validate_definition(d))


def test_limits_are_bounded() -> None:
    with pytest.raises(ValidationError):
        WorkflowDefinition.model_validate(
            {"name": "x", "trigger": {"event": "e"}, "steps": [], "policies": {"limits": {"max_cost_usd": 0}}}
        )


def test_stored_definitions_only_mention_policies_that_were_set() -> None:
    plain = WorkflowDefinition.model_validate(SPEC_EXAMPLE).model_dump(mode="json", by_alias=True)
    assert "on_failure" not in plain["steps"][0] and set(plain["policies"]) == {"approval", "escalation"}
    custom = _with([{"id": "a", **AGENT, "on_failure": {"then": "ask"}}])
    custom.policies.limits.max_cost_usd = 2.5
    dumped = custom.model_dump(mode="json", by_alias=True)
    assert dumped["steps"][0]["on_failure"]["then"] == "ask" and dumped["policies"]["limits"]["max_cost_usd"] == 2.5
    assert WorkflowDefinition.model_validate(dumped) == custom  # round-trips through storage and Temporal


def test_step_models_must_be_known() -> None:
    assert validate_definition(_with([{"id": "a", **AGENT, "model": "grok-4.7"}])) == []
    assert validate_definition(_with([{"id": "a", **AGENT, "model": "mystery-9"}])) == [
        "step 'a' uses unknown model 'mystery-9'"
    ]
    dumped = _with([{"id": "a", **AGENT}]).model_dump(mode="json", by_alias=True)
    assert "model" not in dumped["steps"][0]


# ---------------------------------------------------------------- timetables, recipients and messages


def _notify(**step) -> list[str]:
    return validate_definition(_with([{"id": "n", "type": "notify", "channel": "email", **step}]))


def test_a_timetable_is_kept_and_old_definitions_still_mean_what_they_did() -> None:
    d = _with([{"id": "w", "type": "wait", "seconds": 5}])
    assert d.model_dump(mode="json")["trigger"] == {"event": "e", "filter": {}} and d.trigger.runs_on is None
    old = Trigger.model_validate({"event": "schedule.weekly", "filter": {}})
    assert describe(old.runs_on) == "Every Monday at 09:00"
    assert old.model_dump(mode="json") == {"event": "schedule.weekly", "filter": {}}
    new = Trigger(event="schedule.weekly", cadence=Cadence(kind="weekly", weekdays=[1], times=["16:00"]))
    dumped = new.model_dump(mode="json")
    assert dumped["cadence"] == {"kind": "weekly", "weekdays": [1], "times": ["16:00"]}
    assert Trigger.model_validate(dumped) == new and describe(new.runs_on) == "Every Tuesday at 16:00"


def test_an_event_workflow_cannot_also_have_a_timetable() -> None:
    d = WorkflowDefinition(
        name="x",
        trigger=Trigger(event="lead.created", cadence=Cadence(kind="daily", times=["08:00"])),
        steps=[{"id": "w", "type": "wait", "seconds": 5}],
    )
    assert any("can't also run at set times" in e for e in validate_definition(d))


def test_an_unknown_ready_made_message_is_an_error() -> None:
    assert _notify(template="the_owner_a_summary") == [
        "step 'n' sends 'the_owner_a_summary', which isn't a ready-made message. Pick one, or write your own."
    ]
    assert _notify(template="nurture") == [] and _notify(message="We'll call you today.") == []
    assert "no message" in _notify()[0]
    # Older workflows could hold the text itself where the template's name goes.
    assert _notify(template="Hi {{first_name}}, your tech is on the way") == []


def test_recipients_are_the_customer_a_role_or_an_address() -> None:
    for to in (None, "customer", "role:owner", "role:operator", "sam@example.com", "{{trigger.email}}"):
        assert _notify(template="nurture", to=to) == [], to
    assert "isn't an email address" in _notify(template="nurture", to="the owner")[0]
    assert "isn't an email address" in _notify(template="nurture", to="role:boss")[0]
    assert "isn't a phone number" in _notify(template="nurture", to="sam@example.com", channel="sms")[0]


def test_a_notify_step_without_the_new_fields_dumps_as_before() -> None:
    d = _with([{"id": "n", "type": "notify", "channel": "sms", "template": "follow_up"}])
    assert d.model_dump(mode="json")["steps"][0] == {
        "id": "n",
        "next": None,
        "type": "notify",
        "channel": "sms",
        "template": "follow_up",
        "to": None,
    }
