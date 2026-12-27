import pytest

from oryn.core.tenancy import Role
from oryn.models import Autonomy
from oryn.policies.approval import ProposedAction, WorkflowPolicies, evaluate_approval
from oryn.tools.registry import default_registry

POL = WorkflowPolicies()


def act(tool: str, **args) -> ProposedAction:
    return ProposedAction.from_spec(default_registry().get(tool).spec, args)


def test_read_only_never_needs_approval_even_under_suggest() -> None:
    r = evaluate_approval(act("calendar.find_slots"), Autonomy.suggest, POL)
    assert not r.required and r.min_role is None and r.reasons == ()


def test_suggest_autonomy_gates_every_side_effect() -> None:
    r = evaluate_approval(act("crm.add_note", contact_id="x", text="hi"), Autonomy.suggest, POL)
    assert r.required and r.min_role is Role.operator
    assert "this agent asks before everything it does" in r.reasons


@pytest.mark.parametrize(("autonomy", "required"), [(Autonomy.autonomous, False), (Autonomy.act_with_approval, True)])
def test_medium_risk_depends_on_autonomy(autonomy: Autonomy, required: bool) -> None:
    r = evaluate_approval(act("crm.add_note", contact_id="x", text="hi"), autonomy, POL)
    assert r.required is required
    assert r.min_role is (Role.operator if required else None)


def test_small_discount_still_gated_as_high_risk() -> None:
    r = evaluate_approval(act("crm.apply_discount", deal_id="d", discount_pct=8), Autonomy.autonomous, POL)
    assert r.required and r.min_role is Role.operator
    assert r.reasons == ("an action like this always needs a person",)


def test_discount_over_policy_adds_reason() -> None:
    r = evaluate_approval(act("crm.apply_discount", deal_id="d", discount_pct=15), Autonomy.autonomous, POL)
    assert "a discount of 15% is over the 10% limit" in r.reasons
    assert r.min_role is Role.operator


@pytest.mark.parametrize(
    ("amount", "role"),
    [(150, Role.operator), (350, Role.operator), (750, Role.admin), (6000, Role.owner)],
)
def test_refund_thresholds(amount: float, role: Role) -> None:
    r = evaluate_approval(act("billing.issue_refund", invoice_id="i", amount_usd=amount), Autonomy.autonomous, POL)
    assert r.required and r.min_role is role


def test_large_refund_accumulates_reasons() -> None:
    r = evaluate_approval(act("billing.issue_refund", invoice_id="i", amount_usd=6000), Autonomy.autonomous, POL)
    assert len(r.reasons) >= 3
    assert "anything over $5,000 needs an owner" in r.reasons


def test_policies_are_configurable() -> None:
    strict = WorkflowPolicies(discount_pct_over=5)
    r = evaluate_approval(act("crm.apply_discount", deal_id="d", discount_pct=8), Autonomy.autonomous, strict)
    assert "a discount of 8% is over the 5% limit" in r.reasons


def test_a_workflow_can_ask_for_someone_more_senior() -> None:
    owner = WorkflowPolicies(discount_pct_over=5, discount_role=Role.owner, refund_usd_over=250, refund_role=Role.owner)
    r = evaluate_approval(act("crm.apply_discount", deal_id="d", discount_pct=8), Autonomy.autonomous, owner)
    assert r.min_role is Role.owner
    r = evaluate_approval(act("billing.issue_refund", invoice_id="i", amount_usd=300), Autonomy.autonomous, owner)
    assert r.min_role is Role.owner
    # Under the line the rule doesn't fire, so the platform's own rules decide.
    r = evaluate_approval(act("billing.issue_refund", invoice_id="i", amount_usd=100), Autonomy.autonomous, owner)
    assert r.min_role is Role.operator


def test_the_workflow_role_never_lowers_the_bar() -> None:
    lax = WorkflowPolicies(refund_role=Role.operator, discount_role=Role.viewer)
    r = evaluate_approval(act("billing.issue_refund", invoice_id="i", amount_usd=750), Autonomy.autonomous, lax)
    assert r.min_role is Role.admin
    r = evaluate_approval(act("crm.apply_discount", deal_id="d", discount_pct=15), Autonomy.autonomous, lax)
    assert r.min_role is Role.operator


def test_unset_roles_leave_stored_policies_as_they_were() -> None:
    assert set(WorkflowPolicies().model_dump()) == {
        "discount_pct_over",
        "refund_usd_over",
        "admin_refund_usd_over",
        "owner_amount_usd_over",
    }
