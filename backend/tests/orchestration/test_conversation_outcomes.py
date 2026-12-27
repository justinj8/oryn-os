"""A chat counts as one resolved ticket however many turns it takes, and as none once a person has to step in."""

from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.models import Outcome, Run
from oryn.orchestration.conversation_workflow import ConversationWorkflow
from tests.orchestration.test_conversation_decisions import handle, say
from tests.orchestration.test_operator_loop import Roles, with_llm
from tests.orchestration.wf_helpers import worker


def _support(ctx, messages) -> tuple[str, dict]:
    said = next(m.content for m in reversed(messages) if m.role == "user")
    if "person" in said:
        return "control.escalate_to_human", {"reason": "asked for a person"}
    outcome = "meeting_booked" if "book" in said else "ticket_resolved"
    return "control.finish", {"summary": "done", "reply": "There you go.", "outcome": outcome}


async def _outcomes() -> list[str]:
    async with owner_session() as s:
        return sorted((await s.execute(select(Outcome.type))).scalars().all())


async def test_a_chat_is_one_resolved_ticket_and_a_new_chat_is_another(temporal_env, tenant, acts) -> None:
    async with worker(temporal_env.client, with_llm(acts, Roles({"support": _support}))):
        for text in ("how do I reset it?", "and the app?", "thanks"):
            await say(temporal_env, tenant, text)
        assert await _outcomes() == ["ticket_resolved"]
        h = await handle(temporal_env)
        run_id = (await h.describe()).run_id
        await h.signal(ConversationWorkflow.close)
        await temporal_env.client.get_workflow_handle(h.id, run_id=run_id).result()

        await say(temporal_env, tenant, "a different problem")  # weeks later, on the same number or page
        assert await _outcomes() == ["ticket_resolved", "ticket_resolved"]


async def test_a_chat_that_ends_up_with_a_person_was_not_resolved(temporal_env, tenant, acts) -> None:
    async with worker(temporal_env.client, with_llm(acts, Roles({"support": _support}))):
        await say(temporal_env, tenant, "how do I reset it?")
        await say(temporal_env, tenant, "please book me in")
        assert await _outcomes() == ["meeting_booked", "ticket_resolved"]
        assert (await say(temporal_env, tenant, "I want a person")).status == "escalated"
        assert await _outcomes() == ["meeting_booked"]  # the booking still happened
        assert (await say(temporal_env, tenant, "ok thanks")).status == "with_person"
        assert await _outcomes() == ["meeting_booked"]


async def test_a_chat_shows_what_it_has_cost_so_far(temporal_env, tenant, acts) -> None:
    """It used to say $0 until the chat ended, half an hour after the last message."""
    seen = []
    async with worker(temporal_env.client, with_llm(acts, Roles({"support": _support}))):
        for text in ("how do I reset it?", "and the app?"):
            await say(temporal_env, tenant, text)
            async with owner_session() as s:
                seen.append((await s.execute(select(Run))).scalar_one())
    assert [r.total_input_tokens for r in seen] == [10, 20]
    assert 0 < seen[0].total_cost_usd < seen[1].total_cost_usd
    assert seen[1].status == "running" and seen[1].simulated_cost
