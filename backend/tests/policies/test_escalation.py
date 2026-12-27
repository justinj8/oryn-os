import pytest

from oryn.core.tenancy import Role
from oryn.models import RequestKind
from oryn.policies.escalation import EscalationPolicy, may_lapse, next_escalation, wait_seconds

POL = EscalationPolicy(timeout_seconds=3600)


def test_operator_escalates_to_admin() -> None:
    d = next_escalation(Role.operator, 0, POL)
    assert (d.action, d.next_role, d.timeout_seconds) == ("escalate", Role.admin, 3600)


def test_admin_escalates_to_owner_with_doubled_timeout() -> None:
    d = next_escalation(Role.admin, 1, POL)
    assert (d.action, d.next_role, d.timeout_seconds) == ("escalate", Role.owner, 7200)


def test_top_of_ladder_auto_rejects() -> None:
    d = next_escalation(Role.owner, 2, POL)
    assert d.action == "auto_reject" and d.next_role is None and d.timeout_seconds is None
    assert d.reason == "no decision after 2 escalations"


def test_role_above_ladder_start_skips_lower_rungs() -> None:
    # An approval that already required admin escalates straight to owner.
    d = next_escalation(Role.admin, 0, POL)
    assert d.next_role is Role.owner


def test_custom_ladder() -> None:
    d = next_escalation(Role.operator, 0, EscalationPolicy(ladder=(Role.operator, Role.owner)))
    assert d.next_role is Role.owner


DAY = 86400


def test_the_last_people_asked_get_at_least_a_day() -> None:
    assert wait_seconds(Role.owner, 3600, EscalationPolicy()) == DAY
    assert wait_seconds(Role.owner, 7200, EscalationPolicy()) == DAY


def test_people_with_someone_above_them_keep_the_usual_wait() -> None:
    assert wait_seconds(Role.operator, 3600, EscalationPolicy()) == 3600
    assert wait_seconds(Role.admin, 3600, EscalationPolicy()) == 3600


def test_a_workflow_can_ask_for_a_longer_or_shorter_last_wait() -> None:
    assert wait_seconds(Role.owner, 2 * DAY, EscalationPolicy()) == 2 * DAY  # already longer than the minimum
    assert wait_seconds(Role.owner, 3600, EscalationPolicy(final_wait_seconds=3 * DAY)) == 3 * DAY
    assert wait_seconds(Role.owner, 3600, EscalationPolicy(final_wait_seconds=0)) == 3600


def test_the_last_rung_is_the_top_of_the_workflows_own_ladder() -> None:
    p = EscalationPolicy(ladder=(Role.operator, Role.admin))
    assert wait_seconds(Role.admin, 3600, p) == DAY


@pytest.mark.parametrize("kind", ["action", "gate", "failure", "budget"])
def test_requests_with_a_safe_answer_can_lapse(kind) -> None:
    assert may_lapse(RequestKind(kind))


@pytest.mark.parametrize("kind", ["question", "customer", "a kind added later"])
def test_a_request_without_a_safe_answer_never_lapses(kind) -> None:
    assert not may_lapse(kind)


def test_a_stored_policy_only_mentions_the_last_wait_when_someone_set_it() -> None:
    assert "final_wait_seconds" not in EscalationPolicy().model_dump()
    assert EscalationPolicy(final_wait_seconds=60).model_dump()["final_wait_seconds"] == 60
