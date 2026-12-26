"""Builder tools that don't need the database: static checks, path walking, diffs."""

import uuid

from oryn.builder.check import check_against, static_findings
from oryn.builder.diff import diff_definitions
from oryn.builder.preview import Sample, preview_paths, walk
from oryn.workflows.dsl import WorkflowDefinition
from tests.builder.goldens import GOLDENS

LEAD_FLOW = GOLDENS[0][1]  # sales → qualified? → scheduler : nurture email


def d(definition: dict) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(definition)


def flow(*steps: dict, event: str = "lead.created", **policies) -> WorkflowDefinition:
    return d({"name": "t", "trigger": {"event": event}, "steps": list(steps), "policies": policies})


AGENT = {"type": "agent", "goal": "g"}

# ---------------------------------------------------------------- static checks


def messages(defn: WorkflowDefinition) -> list[str]:
    return [f.message for f in static_findings(defn)]


def test_the_golden_workflows_have_no_findings() -> None:
    for _, golden in GOLDENS:
        assert static_findings(d(golden)) == [], golden["name"]


def test_unreachable_step() -> None:
    defn = flow({"id": "a", "role": "sales", **AGENT, "next": "end"}, {"id": "orphan", "role": "support", **AGENT})
    f = static_findings(defn)
    assert [(x.step_id, x.level) for x in f] == [("orphan", "warning")] and "never runs" in f[0].message


def test_inverted_refund_thresholds() -> None:
    defn = flow(
        {"id": "a", "role": "support", **AGENT}, approval={"refund_usd_over": 600, "admin_refund_usd_over": 300}
    )
    assert any("admin refund threshold ($300) is below" in m for m in messages(defn))


def test_parallel_branches_with_the_same_agent() -> None:
    defn = flow(
        {
            "id": "p",
            "type": "parallel",
            "branches": [{"id": "x", "role": "sales", **AGENT}, {"id": "y", "role": "sales", **AGENT}],
        }
    )
    assert any("both use the sales agent" in m for m in messages(defn))


def test_scheduled_notification_without_a_recipient() -> None:
    defn = flow({"id": "n", "type": "notify", "channel": "sms", "template": "follow_up"}, event="schedule.weekly")
    assert any("no customer" in m for m in messages(defn))
    ok = flow(
        {"id": "n", "type": "notify", "channel": "sms", "template": "follow_up", "to": "+1555"}, event="schedule.weekly"
    )
    assert messages(ok) == []


def test_viewer_cannot_decide_an_approval_step() -> None:
    defn = flow({"id": "g", "type": "approval", "description": "OK?", "min_role": "viewer"})
    assert any("Viewers can't decide" in m for m in messages(defn))


def test_an_approval_that_leads_nowhere() -> None:
    gate = {"id": "g", "type": "approval", "description": "OK?", "min_role": "owner"}
    assert any(
        "Nothing happens after the yes" in m for m in messages(flow({"id": "a", "role": "sales", **AGENT}, gate))
    )
    assert messages(flow(gate, {"id": "a", "role": "sales", **AGENT})) == []


def test_messages_that_would_not_arrive_or_would_read_wrong() -> None:
    def said(event: str = "lead.created", **notify) -> list[str]:
        return messages(flow({"id": "n", "type": "notify", "channel": "email", **notify}, event=event))

    assert any("no phone number" in m for m in said(channel="sms", to="role:owner", message="Hi"))
    assert any("written to a customer" in m for m in said(to="role:owner", template="nurture"))
    assert any("your team's summary" in m for m in said(template="team_update"))
    assert any("no customer" in m for m in said("schedule.weekly", to="customer", message="Hi"))
    assert said(to="role:owner", template="team_update") == said(message="Hi", to="customer") == []


def test_a_schedule_with_no_days_or_times() -> None:
    defn = flow({"id": "a", "role": "sales", **AGENT}, event="schedule.custom")
    assert any("which days and times" in m for m in messages(defn))


def test_a_check_on_facts_before_any_agent_has_run() -> None:
    check = {"id": "c", "type": "condition", "if": "blackboard.qualified == true", "then": "a", "else": "end"}
    agent = {"id": "a", "role": "sales", **AGENT}
    assert any("nothing to go on" in m for m in messages(flow(check, agent)))
    first = {"id": "f", "role": "sales", **AGENT}
    assert messages(flow(first, check, agent)) == []


def test_conditions_recent_events_say_can_never_be_true() -> None:
    def said(expr: str, payloads: list[dict], facts: list[dict] | None = None) -> list[tuple[str, str]]:
        check = {"id": "c", "type": "condition", "if": expr, "then": "a", "else": "end"}
        defn = flow({"id": "f", "role": "sales", **AGENT}, check, {"id": "a", "role": "sales", **AGENT})
        return [(f.level, f.message) for f in check_against(defn, payloads, facts or [])]

    small = [{"budget_usd": 100}] * 5
    assert said("trigger.budget_usd > 50", small) == []
    assert said("trigger.budgit_usd > 50", small) == [
        ("warning", "None of the last 5 lead.created events had 'budgit_usd', so this check can't tell them apart.")
    ]
    assert said("trigger.budget_usd > 5000", small) == [
        ("info", "This wasn't true for any of the last 5 lead.created events.")
    ]
    assert said("trigger.budgit_usd > 50", small[:2]) == []  # two events prove nothing
    assert said("blackboard.vip == true", [], [{"qualified": True}] * 4) == [
        ("info", "No agent recorded 'vip' in the last 4 finished runs. Ask for it in the agent's goal.")
    ]
    assert said("blackboard.qualified == true", [], [{"qualified": False}] * 4) == []


def test_a_filter_nothing_recent_passes() -> None:
    defn = d({**LEAD_FLOW, "trigger": {"event": "lead.created", "filter": {"source": "fax"}}})
    (f,) = check_against(defn, [{"source": "web"}] * 3, [])
    assert "None of the last 3" in f.message and "filter" in f.message


# ---------------------------------------------------------------- paths


def test_walk_follows_conditions_on_trigger_and_blackboard() -> None:
    defn = d(LEAD_FLOW)
    assert walk(defn, {}, {"qualified": True})[0] == ["sales", "check_qualified", "scheduler"]
    assert walk(defn, {}, {"qualified": False})[0] == ["sales", "check_qualified", "notify_email"]


def test_walk_notes_assumptions() -> None:
    from oryn.builder.examples import EXAMPLES
    from oryn.builder.grammar import compile_offline

    defn = compile_offline(next(e for e in EXAMPLES if "owner's approval" in e)).definition  # budget > $10k → owner
    steps, notes = walk(defn, {"budget_usd": 20000}, {})
    assert steps == ["check_budget", "approval", "sales"] and any("approved" in n for n in notes)
    steps, notes = walk(d(LEAD_FLOW), {}, {})
    assert any("no finished run" in n for n in notes)


def test_preview_counts_guessed_branches_instead_of_flagging_the_whole_path() -> None:
    samples = [
        Sample(trigger={}, blackboard={"qualified": False}),
        Sample(trigger={}, blackboard={"qualified": False}),
        Sample(trigger={}, blackboard={}),  # still running: its branch is a guess
    ]
    (path,) = preview_paths(d(LEAD_FLOW), samples).paths
    assert (path.count, path.guessed, path.notes) == (3, 1, [])


def test_preview_groups_samples_and_counts_filter_skips() -> None:
    defn = d({**LEAD_FLOW, "trigger": {"event": "lead.created", "filter": {"source": "web"}}})
    samples = [
        Sample(event_id=uuid.uuid4(), trigger={"source": "web"}, blackboard={"qualified": True}),
        Sample(event_id=uuid.uuid4(), trigger={"source": "web"}, blackboard={"qualified": True}),
        Sample(event_id=uuid.uuid4(), trigger={"source": "web"}, blackboard={"qualified": False}),
        Sample(event_id=uuid.uuid4(), trigger={"source": "phone"}, blackboard={"qualified": True}),
    ]
    r = preview_paths(defn, samples)
    assert (r.sampled, r.skipped_by_filter) == (4, 1)
    assert [(p.steps[-1], p.count) for p in r.paths] == [("scheduler", 2), ("notify_email", 1)]
    assert len(r.paths[0].examples) == 2


def test_preview_with_no_history_says_so() -> None:
    r = preview_paths(d(LEAD_FLOW), [])
    assert r.sampled == 0 and r.paths == [] and "No lead.created events" in (r.message or "")


# ---------------------------------------------------------------- diffs


def test_diff_reports_added_removed_changed_and_policies() -> None:
    before = LEAD_FLOW
    after = {
        **LEAD_FLOW,
        "steps": [
            {**LEAD_FLOW["steps"][0], "goal": "Qualify the lead", "on_failure": {"then": "ask"}},
            *LEAD_FLOW["steps"][1:3],
            {"id": "thanks", "type": "notify", "channel": "email", "template": "thank_you"},
        ],
        "policies": {
            **LEAD_FLOW["policies"],
            "approval": {**LEAD_FLOW["policies"]["approval"], "discount_pct_over": 15},
        },
    }
    changes = {(c.kind, c.path): c for c in diff_definitions(before, after)}
    assert ("added", "steps.thanks") in changes and ("removed", "steps.notify_email") in changes
    goal = changes[("changed", "steps.sales.goal")]
    assert (goal.before, goal.after) == ("Qualify the lead and propose a quote", "Qualify the lead")
    assert ("changed", "steps.sales.on_failure") in changes
    pct = changes[("changed", "policies.approval.discount_pct_over")]
    assert (pct.before, pct.after) == (10.0, 15.0) and "10 → 15" in pct.summary


def test_diff_says_days_and_times_in_words() -> None:
    old = {**LEAD_FLOW, "trigger": {"event": "schedule.weekly"}}  # before days could be named: Monday at 09:00
    new = {"event": "schedule.weekly", "cadence": {"kind": "weekly", "weekdays": [1], "times": ["16:00"]}}
    (c,) = diff_definitions(old, {**old, "trigger": new})
    assert c.summary == "Runs: Every Monday at 09:00 → Every Tuesday at 16:00"


def test_diff_of_identical_definitions_is_empty() -> None:
    assert diff_definitions(LEAD_FLOW, LEAD_FLOW) == []


def test_diff_notices_reordering() -> None:
    steps = [{"id": "a", "role": "sales", **AGENT}, {"id": "b", "role": "support", **AGENT}]
    base = {"name": "t", "trigger": {"event": "e"}, "steps": steps}
    changes = diff_definitions(base, {**base, "steps": steps[::-1]})
    assert [c.kind for c in changes] == ["moved", "moved"]
