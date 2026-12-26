"""A step that runs again must not text a customer again, and a deliberate second message still goes."""

import uuid
from datetime import UTC, datetime

import pytest
from pydantic import SecretStr
from sqlalchemy import select

from oryn.agents.runner import ActionOutcome, AgentStepInput, run_agent
from oryn.connectors.registry import build_connector_set
from oryn.connectors.twilio import TwilioMessaging
from oryn.core.config import Settings
from oryn.core.db import owner_session, tenant_session
from oryn.llm.types import LLMResult, ToolCall, Usage
from oryn.models import Agent, AgentRole, Autonomy, SbMessage
from tests.agents.conftest import make_deps

ANN, BOB = "+15550199", "+15550142"
FINISH = ("control.finish", {"summary": "done"})


def text(body: str, to: str = ANN) -> tuple[str, dict]:
    return ("messaging.send_sms", {"to": to, "body": body})


class RealIds:
    """Plays moves with a fresh call id every time, as a real model does; an exception is an outage."""

    def __init__(self, *moves) -> None:
        self.moves = iter(moves)

    async def complete(self, **kw) -> LLMResult:
        mv = next(self.moves)
        if isinstance(mv, Exception):
            raise mv
        calls = [ToolCall(id=f"toolu_{uuid.uuid4().hex}", name=n, arguments=a) for n, a in mv]
        return LLMResult(text="", tool_calls=calls, usage=Usage(), model="m", simulated=False, stop_reason="tool_use")


class Phone:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        phone = self

        class Messages:
            def create(self, *, to, from_, body):
                phone.sent.append((to, body))

        self.messages = Messages()


@pytest.fixture
def step(world):
    """Runs one attempt of a step in its own transaction, with real (fake) SMS."""
    t, run_id = world
    phone = Phone()
    settings = Settings(
        twilio_account_sid="AC1", twilio_auth_token=SecretStr("x"), twilio_from_number="+15550000", _env_file=None
    )

    async def _step(*moves, step_key: str = "remind", **kw):
        async with tenant_session(t.id) as s:
            cs = await build_connector_set(s, t.id, settings, now=lambda: datetime.now(UTC))
            assert isinstance(cs.messaging.sms, TwilioMessaging)
            cs.messaging.sms.client = phone
            inp = AgentStepInput(
                tenant_id=t.id,
                run_id=run_id,
                step_key=step_key,
                agent_role=AgentRole.scheduler,
                goal="Remind the customer.",
                **kw,
            )
            return await run_agent(inp, make_deps(s, cs, llm=RealIds(*moves)))

    _step.phone = phone
    return _step


async def _outbox() -> list[str]:
    async with owner_session() as s:
        return list((await s.execute(select(SbMessage.body).order_by(SbMessage.created_at))).scalars())


async def test_a_step_that_runs_again_does_not_text_again(step) -> None:
    with pytest.raises(ConnectionError):
        await step([text("Your visit is at 9.")], ConnectionError("model is down"))
    out = await step([text("Your visit is at 9am.")], [FINISH])
    assert out.status == "finished"
    assert step.phone.sent == [(ANN, "Your visit is at 9.")]
    assert await _outbox() == ["Your visit is at 9."]  # the record shows what the customer really got


async def test_a_second_message_on_purpose_still_goes(step) -> None:
    await step([text("On our way.")], [text("We're outside.")], [text("On our way.", BOB)], [FINISH])
    assert step.phone.sent == [(ANN, "On our way."), (ANN, "We're outside."), (BOB, "On our way.")]


async def test_only_the_messages_that_never_went_are_sent_when_a_step_runs_again(step) -> None:
    with pytest.raises(ConnectionError):
        await step([text("One.")], ConnectionError("down"))
    await step([text("One."), text("Two.")], [FINISH])
    assert [b for _, b in step.phone.sent] == ["One.", "Two."]


async def test_a_later_turn_of_the_same_chat_can_text_again(step) -> None:
    await step([text("Hello.")], [FINISH])
    await step([text("Hello again.")], [FINISH], inbound_message="hi?")
    assert [b for _, b in step.phone.sent] == ["Hello.", "Hello again."]


async def test_a_fresh_attempt_knows_what_the_failed_one_sent(step) -> None:
    """The failure policy retries a step as 'remind#2'. What the first attempt delivered before it was
    rolled back is not sent again; what it sent and kept doesn't block a deliberate follow-up."""
    with pytest.raises(ConnectionError):
        await step([text("One.")], ConnectionError("down"))
    await step([text("One.")], [("control.escalate_to_human", {"reason": "stuck"})], step_key="remind#2")
    assert [b for _, b in step.phone.sent] == ["One."]
    await step([text("Sorry for the wait.")], [FINISH], step_key="remind#3")
    assert [b for _, b in step.phone.sent] == ["One.", "Sorry for the wait."]


async def test_an_approved_send_uses_the_key_it_was_requested_with(step) -> None:
    async with owner_session() as s:
        a = (await s.execute(select(Agent).where(Agent.role == AgentRole.scheduler))).scalar_one()
        a.autonomy = Autonomy.act_with_approval
    first = await step([text("One.")])
    second = await step(
        [text("One.")], resume_with=ActionOutcome(approved=False, tool_call_id=first.pending_action.tool_call_id)
    )
    assert first.status == second.status == "pending_action"
    # A declined request is never mistaken for the next one: each has its own key.
    assert first.pending_action.idempotency_key != second.pending_action.idempotency_key
    assert step.phone.sent == []
