import uuid

import pytest
from sqlalchemy import select
from temporalio.exceptions import ApplicationError

from oryn.core.db import owner_session, tenant_session
from oryn.core.tenancy import Role
from oryn.models import Approval, RunStatus, SbActionLog
from oryn.orchestration.models import FinalizeInput, RequestApprovalInput
from oryn.services.approvals import DecisionError, decide
from oryn.services.run_records import already_done


async def _did(tenant, *actions: tuple[str, str]) -> None:
    async with owner_session() as s:
        s.add_all(SbActionLog(tenant_id=tenant.id, tool=tool, idempotency_key=key, result={}) for tool, key in actions)


async def test_a_cancelled_run_says_what_it_already_did(tenant, run_row, acts) -> None:
    await _did(
        tenant,
        ("messaging.send_email", f"{run_row}:s1:a"),
        ("delivered:smtp", f"{run_row}:s1:a:delivered"),  # the same email, not a second one
        ("billing.issue_refund", f"{run_row}:s1:b"),
        ("billing.issue_refund", f"{run_row}:s2:c"),
        ("calendar.book", f"{run_row}:s2:d"),
        ("calendar.cancel", f"{run_row}:s2:d:compensate"),  # taken back
        ("messaging.send_email", f"{uuid.uuid4()}:s1:a"),  # another run's
    )
    from oryn.models import Run

    fin = FinalizeInput(tenant_id=tenant.id, run_id=run_row, status=RunStatus.cancelled, summary="Run cancelled.")
    await acts.finalize_run(fin)
    async with owner_session() as s:
        run = await s.get(Run, run_row)
    assert run.outcome_summary == "Run cancelled. One email was already sent. Two refunds were already made."


async def test_a_delivery_counts_even_if_its_step_never_finished(tenant, run_row) -> None:
    await _did(tenant, ("delivered:twilio", f"{run_row}:s1:a:delivered"))
    async with tenant_session(tenant.id) as s:
        assert await already_done(s, run_row) == "One text was already sent."
        assert await already_done(s, uuid.uuid4()) == ""


def _refund(tenant, run_id) -> RequestApprovalInput:
    return RequestApprovalInput(
        tenant_id=tenant.id,
        run_id=run_id,
        step_id="s",
        tool="billing.issue_refund",
        idempotency_key="k",
        description="Refund $250",
        min_role=Role.operator,
        expires_in_s=None,
    )


async def _requests() -> list[tuple[str, str | None]]:
    async with owner_session() as s:
        return [(a.status, a.comment) for a in (await s.execute(select(Approval))).scalars()]


async def test_a_run_that_ends_withdraws_what_it_was_still_asking(tenant, run_row, acts, priya) -> None:
    """It stayed on the list, and approving it said yes to something nobody was going to do."""
    approval_id = await acts.request_approval(_refund(tenant, run_row))
    fin = FinalizeInput(tenant_id=tenant.id, run_id=run_row, status=RunStatus.failed, summary="It failed.")
    await acts.finalize_run(fin)
    assert await _requests() == [("cancelled", "the run ended")]
    with pytest.raises(DecisionError) as e:
        await decide(None, priya, approval_id, True, None)
    assert e.value.status_code == 409
    assert e.value.detail == "This was withdrawn, so there's nothing left to decide. The run ended."


async def test_a_run_that_has_ended_asks_for_nothing_more(tenant, run_row, acts) -> None:
    """A step can still be asking while the run stops, and would leave its request behind."""
    fin = FinalizeInput(tenant_id=tenant.id, run_id=run_row, status=RunStatus.failed, summary="It failed.")
    await acts.finalize_run(fin)
    with pytest.raises(ApplicationError, match="has ended") as e:
        await acts.request_approval(_refund(tenant, run_row))
    assert not e.value.non_retryable  # a chat that is just being opened again asks once it is
    assert await _requests() == []
