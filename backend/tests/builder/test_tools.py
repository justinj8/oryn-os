"""Builder tools that don't need the database: static checks, path walking, diffs."""

import uuid

from oryn.builder.check import static_findings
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
    assert steps == ["check_budget", "approval"] and any("approved" in n for n in notes)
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


def test_diff_of_identical_definitions_is_empty() -> None:
    assert diff_definitions(LEAD_FLOW, LEAD_FLOW) == []


def test_diff_notices_reordering() -> None:
    steps = [{"id": "a", "role": "sales", **AGENT}, {"id": "b", "role": "support", **AGENT}]
    base = {"name": "t", "trigger": {"event": "e"}, "steps": steps}
    changes = diff_definitions(base, {**base, "steps": steps[::-1]})
    assert [c.kind for c in changes] == ["moved", "moved"]
