"""A held action from an MCP client does exactly what was approved, and always ends its run."""

import uuid

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.mcp_server import OrynMcpTools
from oryn.models import Run, SbInvoice
from oryn.orchestration.models import ApprovalDecisionSignal
from tests.orchestration.wf_helpers import worker


async def _decided(env, tenant, acts, invoice, amount: float, **decision) -> tuple[dict, Run, SbInvoice]:
    async with worker(env.client, acts):
        out = await OrynMcpTools(tenant.id, env.client).call_tool(
            "billing__issue_refund", {"invoice_id": str(invoice), "amount_usd": amount}
        )
        h = env.client.get_workflow_handle(f"{tenant.id}:mcp:{out['run_id']}")
        await h.signal("decide_approval", ApprovalDecisionSignal(approval_id=out["approval_id"], **decision))
        res = await h.result()
    async with owner_session() as s:
        run = await s.get(Run, uuid.UUID(out["run_id"]))
        return res, run, (await s.execute(select(SbInvoice))).scalar_one()


async def test_an_edited_refund_refunds_the_edited_amount(tenant, temporal_env, acts, invoice) -> None:
    edited = {"edited_args": {"invoice_id": str(invoice), "amount_usd": 40}}
    res, run, inv = await _decided(temporal_env, tenant, acts, invoice, 100, approved=True, response=edited)
    assert res["status"] == "executed" and run.status == "completed"
    assert inv.refunded_usd == 40


async def test_a_failed_action_finishes_the_run_as_failed(tenant, temporal_env, acts, invoice) -> None:
    res, run, inv = await _decided(temporal_env, tenant, acts, invoice, 900, approved=True)
    assert res["status"] == "failed" and "exceeds refundable balance" in res["error"]
    assert run.status == "failed" and run.ended_at is not None and inv.refunded_usd == 0
    assert "exceeds refundable balance" in run.error and "didn't go through" in run.outcome_summary


async def test_a_rejected_action_finishes_as_cancelled(tenant, temporal_env, acts, invoice) -> None:
    res, run, inv = await _decided(temporal_env, tenant, acts, invoice, 100, approved=False, comment="not ours")
    assert res["status"] == "rejected" and inv.refunded_usd == 0
    assert run.status == "cancelled" and "not approved: not ours" in run.outcome_summary
