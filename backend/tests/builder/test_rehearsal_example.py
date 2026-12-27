"""The example a rehearsal starts from: right shape, invented details, never a real customer's."""

import json

from oryn.builder.rehearsal_example import example_for, shape_of
from oryn.services.traffic import profile_for
from oryn.workflows.dsl import WorkflowDefinition

THANKS = {"id": "thanks", "type": "notify", "channel": "email", "template": "thank_you"}
REAL = {
    "name": "Marta Quist",
    "email": "marta@quist.dk",
    "phone": "+4520304050",
    "budget_usd": 91234,
    "vip": True,
    "utm_campaign": "spring-dk",
    "address": {"city": "Aarhus"},
    "bad key!": "zebra note",
}


def d(event="lead.created", steps=None, **trigger) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(
        {"name": "t", "trigger": {"event": event, **trigger}, "steps": steps or [THANKS]}
    )


def test_a_lead_looks_like_a_lead_from_this_kind_of_business():
    x = example_for(d(), {}, profile_for("northwind"))
    assert list(x.example) == ["name", "email", "phone", "company", "need", "budget_usd", "source"]
    assert x.example["need"] == "heat pump install" and x.example["email"].endswith("@example.com")
    kinds = {f.path: (f.label, f.kind) for f in x.fields}
    assert kinds["budget_usd"] == ("Budget ($)", "number") and kinds["name"] == ("Name", "text")
    ticket = example_for(d("ticket.created"), {}, profile_for("brightsmile"))
    assert next(f for f in ticket.fields if f.path == "body").kind == "long_text"


def test_recent_events_lend_their_field_names_and_never_their_details():
    shape = shape_of([REAL, {"name": "Jo", "vip": False}])
    assert shape == {
        "name": "text",
        "email": "text",
        "phone": "text",
        "budget_usd": "number",
        "vip": "yes_no",
        "utm_campaign": "text",
    }
    x = example_for(d(), shape, profile_for("x"))
    said = json.dumps([x.example, [f.model_dump() for f in x.fields]])
    assert not [v for v in REAL.values() if isinstance(v, str) and v in said] and "91234" not in said
    assert "utm_campaign" in {f.path for f in x.fields}
    assert "utm_campaign" not in x.example  # offered, but empty: we don't know what usually goes there


def test_what_the_workflow_looks_at_is_filled_in_so_there_is_something_to_see():
    steps = [
        {
            "id": "big",
            "type": "condition",
            "if": "trigger.budget_usd > 10000 and trigger.region == 'north'",
            "then": "x",
            "else": "end",
        },
        {**THANKS, "id": "x", "to": "{{trigger.manager_email}}", "message": "Ref {{trigger.ref}}"},
        {"id": "y", "type": "condition", "if": "trigger.customer.vip == true", "then": "end", "else": "end"},
    ]
    x = example_for(d(steps=steps, filter={"source": "referral"}), {}, profile_for("x"))
    assert x.example["budget_usd"] == 12000 and x.example["region"] == "north" and x.example["source"] == "referral"
    assert x.example["manager_email"].endswith("@example.com") and x.example["ref"] == "Example ref"
    assert x.example["customer"] == {"vip": True}
    hints = {f.path: f.hint for f in x.fields}
    assert hints["budget_usd"] == "The workflow checks whether the budget is over $10,000."
    assert hints["source"] == "It only starts when this is referral."


def test_a_scheduled_workflow_has_nothing_to_fill_in():
    x = example_for(d("schedule.weekly"), {}, profile_for("x"))
    assert x.example == {} and x.fields == []
