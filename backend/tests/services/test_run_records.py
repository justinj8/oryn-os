import uuid

from oryn.core.db import owner_session, tenant_session
from oryn.models import RunStatus, SbActionLog
from oryn.orchestration.models import FinalizeInput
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
