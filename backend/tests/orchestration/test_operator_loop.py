"""The operator loop end to end: runs ask a person instead of dying, then carry on."""

import asyncio
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import delete, func, select
from temporalio import activity
from temporalio.exceptions import ApplicationError

from oryn.core.db import owner_session
from oryn.llm.replay.provider import ReplayProvider
from oryn.llm.types import ChatMessage, LLMResult, ReplayContext, ToolCall, Usage
from oryn.models import (
    Agent,
    AgentRole,
    AgentThread,
    Approval,
    Conversation,
    MemoryScope,
    RunStatus,
    SbDeal,
    SbMessage,
    Span,
)
from oryn.orchestration.activities import OrynActivities
from oryn.orchestration.conversation_workflow import HOLD_QUESTION, UserMessage
from oryn.orchestration.models import ApprovalDecisionSignal, NotifyInput, RequestApprovalInput
from oryn.orchestration.run_workflow import FAILURE_OPTIONS, OrynRunWorkflow
from oryn.services.conversations import send_message
from tests.orchestration.wf_helpers import GOLDEN, start, wait_state, worker

Script = Callable[[ReplayContext, list[ChatMessage]], tuple[str, dict]]
FINISH = ("control.finish", {"summary": "done"})


class Roles:
    """Scripted agents per role; roles without a script use the offline Replay model."""

    def __init__(self, scripts: dict[str, Script], tokens: int = 10) -> None:
        self.scripts, self.tokens, self.inner = scripts, tokens, ReplayProvider()

    async def complete(self, **kw) -> LLMResult:
        ctx: ReplayContext = kw["context"]
        script = self.scripts.get(ctx.agent_role)
        if script is None:
            return await self.inner.complete(**kw)
        move = script(ctx, kw["messages"])
        if asyncio.iscoroutine(move):
            move = await move
        name, args = move
        return LLMResult(
            text="",
            tool_calls=[ToolCall(id=f"t{len(kw['messages'])}", name=name, arguments=args)],
            usage=Usage(input_tokens=self.tokens, output_tokens=self.tokens),
            model=kw["model"],
            simulated=True,
            stop_reason="tool_use",
        )


def turns(messages: list[ChatMessage]) -> int:
    return sum(1 for m in messages if m.role == "assistant")


def last_tool(messages: list[ChatMessage]) -> dict:
    tools = [m for m in messages if m.role == "tool"]
    return json.loads(tools[-1].content) if tools else {}


def with_llm(acts: OrynActivities, llm) -> OrynActivities:
    return OrynActivities(llm, acts.memory, acts.bus, acts.registry, acts.settings)


def flow(*steps: dict, **policies) -> dict:
    return {"name": "t", "trigger": {"event": "lead.created"}, "steps": list(steps), "policies": policies}


def agent(step_id: str, role: str = "sales", **kw) -> dict:
    return {"id": step_id, "type": "agent", "role": role, "goal": f"do {step_id}", **kw}


ESCALATE_FIRST = {
    "sales": lambda ctx, m: (
        ("control.escalate_to_human", {"reason": "no contact record"}) if "#" not in ctx.step_key else FINISH
    )
}
ALWAYS_ESCALATE = {"sales": lambda ctx, m: ("control.escalate_to_human", {"reason": "no contact record"})}
REPORT = {"reporting": lambda ctx, m: ("control.finish", {"summary": "reported"})}


async def pending_request(h) -> Approval:
    st = await wait_state(h, "waiting_approval")
    async with owner_session() as s:
        return await s.get(Approval, st.pending_approval_id)


async def decide(h, a: Approval, approved: bool = True, response: dict | None = None, comment: str | None = None):
    await h.signal(
        OrynRunWorkflow.decide_approval,
        ApprovalDecisionSignal(approval_id=a.id, approved=approved, response=response, comment=comment),
    )


async def taken_up(h, a: Approval) -> None:
    async def poll() -> None:
        while True:
            if str(a.id) not in await h.query(OrynRunWorkflow.pending_approval_ids):
                return
            await asyncio.sleep(0.05)

    await asyncio.wait_for(poll(), 15)


async def thread_keys() -> list[str]:
    async with owner_session() as s:
        return sorted((await s.execute(select(AgentThread.step_key))).scalars().all())


async def first_message(step_key: str) -> str:
    async with owner_session() as s:
        t = (await s.execute(select(AgentThread).where(AgentThread.step_key == step_key))).scalar_one()
    return t.messages[0]["content"]


# ---------------------------------------------------------------- failure policies


async def test_failed_step_asks_and_a_retry_with_a_note_succeeds(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles({**ESCALATE_FIRST, **REPORT}))
    async with worker(temporal_env.client, acts):
        h, _ = await start(
            temporal_env.client, tenant, flow(agent("work", on_failure={"then": "ask"}), agent("report", "reporting"))
        )
        a = await pending_request(h)
        assert a.kind == "failure" and a.options == FAILURE_OPTIONS
        assert a.description == "The sales agent couldn't do work" and a.step_id == "work"
        assert a.risk_reasons == ["No contact record"]
        await decide(h, a, response={"choice": "retry"}, comment="Create the contact from the lead first.")
        res = await h.result()
    assert res.status == RunStatus.completed
    assert await thread_keys() == ["report", "work", "work#2"]
    note = await first_message("work#2")
    assert "Create the contact from the lead first." in note and "no contact record" in note


async def test_skip_carries_on_with_the_next_step(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles({**ALWAYS_ESCALATE, **REPORT}))
    async with worker(temporal_env.client, acts):
        h, _ = await start(
            temporal_env.client, tenant, flow(agent("work", on_failure={"then": "ask"}), agent("report", "reporting"))
        )
        await decide(h, await pending_request(h), response={"choice": "skip"})
        res = await h.result()
    assert res.status == RunStatus.completed and "Skipped 'work'" in res.summary
    assert "report" in await thread_keys()


async def test_stop_ends_the_run(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles(ALWAYS_ESCALATE))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work", on_failure={"then": "ask"})))
        await decide(h, await pending_request(h), approved=False, response={"choice": "stop"})
        res = await h.result()
    assert res.status == RunStatus.escalated and "A person chose to stop" in res.summary


async def test_unanswered_failure_stops_safely(isolated_temporal_env, tenant, acts) -> None:
    env = isolated_temporal_env
    acts = with_llm(acts, Roles(ALWAYS_ESCALATE))
    async with worker(env.client, acts):
        h, _ = await start(env.client, tenant, flow(agent("work", on_failure={"then": "ask"})))
        res = await h.result()  # nobody answers; time-skipping walks the escalation ladder
    assert res.status == RunStatus.escalated and "No one decided in time" in res.summary
    async with owner_session() as s:
        a = (await s.execute(select(Approval))).scalar_one()
    assert a.kind == "failure" and a.status == "rejected" and a.min_role == "owner"


async def test_automatic_retry_needs_no_person(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles(ESCALATE_FIRST))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work", on_failure={"retries": 1})))
        res = await h.result()
    assert res.status == RunStatus.completed
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(Approval))).scalar_one() == 0


async def test_retry_is_told_what_the_failed_attempt_already_did(temporal_env, tenant, acts) -> None:
    def sales(ctx, m):
        if "#" in ctx.step_key:
            return FINISH
        if turns(m) == 0:
            return ("crm.upsert_contact", {"name": "Dana", "email": "dana@example.com"})
        return ("control.escalate_to_human", {"reason": "calendar unclear"})

    acts = with_llm(acts, Roles({"sales": sales}))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work", on_failure={"retries": 1})))
        assert (await h.result()).status == RunStatus.completed
    note = await first_message("work#2")
    assert "Already done by an earlier attempt" in note and "crm.upsert_contact" in note


async def test_every_attempt_is_told_what_all_the_earlier_ones_did(temporal_env, tenant, acts) -> None:
    """The third attempt only heard about the second, so it did again what the first had done."""

    def sales(ctx, m):
        attempt = int(ctx.step_key.partition("#")[2] or 1)
        if attempt == 4:
            return FINISH
        if attempt < 3 and turns(m) == 0:
            return ("crm.upsert_contact", {"name": "Dana", "email": f"dana{attempt}@example.com"})
        return ("control.escalate_to_human", {"reason": f"reason {attempt}"})

    acts = with_llm(acts, Roles({"sales": sales}))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work", on_failure={"retries": 1, "then": "ask"})))
        for n in (2, 3):  # the first retry is automatic; a person asks for the others
            a = await pending_request(h)
            await decide(h, a, response={"choice": "retry"}, comment=f"note after {n}")
            await taken_up(h, a)
        assert (await h.result()).status == RunStatus.completed
    third, fourth = await first_message("work#3"), await first_message("work#4")
    for told in (third, fourth):
        assert all(x in told for x in ("reason 1", "reason 2", "note after 2"))
        assert told.count("Already done by an earlier attempt") == 2
        assert "dana1@example.com" in told and "dana2@example.com" in told
    assert "reason 3" in fourth and "note after 3" in fourth


async def test_a_cancelled_run_does_not_try_a_failed_step_again(temporal_env, tenant, acts) -> None:
    """Someone cancelled while a message was failing to go out, and the customer got it anyway on the next try."""

    @dataclass
    class FailsWhileCancelled(OrynActivities):
        @activity.defn(name="send_notification")
        async def send_notification(self, inp: NotifyInput) -> None:
            if not cancelled.is_set():
                sending.set()
                await cancelled.wait()
                raise ApplicationError("the mail server is down", non_retryable=True)
            await OrynActivities.send_notification(self, inp)

    sending, cancelled = asyncio.Event(), asyncio.Event()
    acts = FailsWhileCancelled(Roles({}), acts.memory, acts.bus, acts.registry, acts.settings)
    tell = {"id": "tell", "type": "notify", "channel": "email", "template": "nurture", "on_failure": {"retries": 1}}
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(tell))
        await sending.wait()
        await h.signal(OrynRunWorkflow.cancel)
        cancelled.set()
        res = await h.result()
    assert res.status == RunStatus.cancelled
    async with owner_session() as s:
        assert (await s.execute(select(SbMessage))).first() is None


async def test_goto_jumps_to_a_fallback_step(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles({**ALWAYS_ESCALATE, **REPORT}))
    definition = flow(
        agent("work", on_failure={"then": "goto", "goto": "fallback"}, next="end"),
        agent("fallback", "reporting"),
    )
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, definition)
        res = await h.result()
        st = await h.query(OrynRunWorkflow.get_state)
    assert res.status == RunStatus.completed and "continued at 'fallback'" in res.summary
    assert st.steps_done == ["work", "fallback"]


async def test_default_policy_still_stops(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles(ALWAYS_ESCALATE))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
        res = await h.result()
    assert res.status == RunStatus.escalated and res.summary == "Escalated: no contact record"


# ---------------------------------------------------------------- questions and edits


async def test_question_answer_resumes_the_agent(temporal_env, tenant, acts) -> None:
    def sales(ctx, m):
        if turns(m) == 0:
            return ("control.ask_human", {"question": "Which day suits the installer?", "options": ["Tue", "Wed"]})
        return ("control.finish", {"summary": f"Booked for {last_tool(m).get('answer')}"})

    acts = with_llm(acts, Roles({"sales": sales}))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
        a = await pending_request(h)
        assert (a.kind, a.description, a.options) == ("question", "Which day suits the installer?", ["Tue", "Wed"])
        await decide(h, a, response={"answer": "Tue"})
        res = await h.result()
    assert res.status == RunStatus.completed and "Booked for Tue" in res.summary


async def test_edited_discount_applies_the_edited_value(temporal_env, tenant, acts) -> None:
    async with worker(temporal_env.client, acts):
        h, rid = await start(temporal_env.client, tenant, GOLDEN)
        a = await pending_request(h)
        await decide(h, a, response={"edited_args": {**a.action_args, "discount_pct": 10}})
        res = await h.result()
    assert res.status == RunStatus.completed
    async with owner_session() as s:
        assert (await s.execute(select(SbDeal.discount_pct))).scalar_one() == 10
        names = (await s.execute(select(Span.name).where(Span.run_id == rid))).scalars().all()
    assert any(n.startswith("approved with edits") for n in names)


# ---------------------------------------------------------------- budgets and limits


def _finds_then_finish(count: int) -> Script:
    return lambda ctx, m: ("crm.find_contact", {"email": f"p{turns(m)}@x.co"}) if turns(m) < count else FINISH


async def _cap_sales_tokens(n: int) -> None:
    async with owner_session() as s:
        (await s.execute(select(Agent).where(Agent.role == AgentRole.sales))).scalar_one().max_tokens_per_run = n


async def test_step_budget_pauses_and_a_person_allows_more(temporal_env, tenant, acts) -> None:
    await _cap_sales_tokens(500)
    acts = with_llm(acts, Roles({"sales": _finds_then_finish(4)}, tokens=100))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
        a = await pending_request(h)
        assert a.kind == "budget" and "tokens" in a.description
        await decide(h, a)
        res = await h.result()
    assert res.status == RunStatus.completed
    assert await thread_keys() == ["work"]  # the same conversation with the model continued


async def test_declined_budget_stops(temporal_env, tenant, acts) -> None:
    await _cap_sales_tokens(500)
    acts = with_llm(acts, Roles({"sales": _finds_then_finish(4)}, tokens=100))
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
        await decide(h, await pending_request(h), approved=False)
        res = await h.result()
    assert res.status == RunStatus.escalated and "reached its limit" in res.summary


async def test_run_cost_limit_asks_before_the_next_agent(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles({"sales": lambda c, m: FINISH, **REPORT}, tokens=1000))
    definition = flow(agent("work"), agent("report", "reporting"), limits={"max_cost_usd": 0.0001})
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, definition)
        a = await pending_request(h)
        assert a.kind == "budget" and a.description.startswith("This run has spent") and a.step_id == "report"
        await decide(h, a)
        res = await h.result()
    assert res.status == RunStatus.completed


async def test_agent_step_limit(temporal_env, tenant, acts) -> None:
    acts = with_llm(acts, Roles({"sales": lambda c, m: FINISH, **REPORT}))
    definition = flow(agent("work"), agent("report", "reporting"), limits={"max_agent_steps": 1})
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, definition)
        res = await h.result()
    assert res.status == RunStatus.escalated and "more than 1 agent steps" in res.summary


# ---------------------------------------------------------------- parallel safety


async def test_a_stopped_branch_cancels_its_siblings_requests(temporal_env, tenant, acts) -> None:
    async def support_fails_once_sales_is_waiting(ctx, m):
        for _ in range(200):  # deterministic ordering: fail only after the sibling's question exists
            async with owner_session() as s:
                if (await s.execute(select(func.count()).select_from(Approval))).scalar_one():
                    break
            await asyncio.sleep(0.05)
        return ("control.escalate_to_human", {"reason": "account locked"})

    acts = with_llm(
        acts,
        Roles(
            {
                "sales": lambda c, m: ("control.ask_human", {"question": "Which plan?"}),
                "support": support_fails_once_sales_is_waiting,
            }
        ),
    )
    definition = flow(
        {
            "id": "p",
            "type": "parallel",
            "branches": [agent("a", "sales"), agent("b", "support")],
        }
    )
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, definition)
        res = await asyncio.wait_for(h.result(), 30)
    assert res.status == RunStatus.escalated and "account locked" in res.summary
    async with owner_session() as s:
        a = (await s.execute(select(Approval))).scalar_one()
    assert a.kind == "question" and a.status == "cancelled"


async def test_a_request_still_being_made_when_a_sibling_stops_the_run_is_withdrawn(temporal_env, tenant, acts) -> None:
    @dataclass
    class TellsPeopleSlowly(OrynActivities):
        @activity.defn(name="request_approval")
        async def request_approval(self, inp: RequestApprovalInput) -> uuid.UUID:
            made = await OrynActivities.request_approval(self, inp)
            asked.set()  # it's on the list, but the emails about it are still going out
            await ended.wait()
            return made

    async def fails_meanwhile(ctx, m):
        await asked.wait()
        return ("control.escalate_to_human", {"reason": "account locked"})

    asked, ended = asyncio.Event(), asyncio.Event()
    roles = Roles(
        {"sales": lambda c, m: ("control.ask_human", {"question": "Which plan?"}), "support": fails_meanwhile}
    )
    acts = TellsPeopleSlowly(roles, acts.memory, acts.bus, acts.registry, acts.settings)
    both = {"id": "p", "type": "parallel", "branches": [agent("a", "sales"), agent("b", "support")]}
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(both))
        res = await asyncio.wait_for(h.result(), 30)
        ended.set()
    assert res.status == RunStatus.escalated and "account locked" in res.summary
    async with owner_session() as s:
        a = (await s.execute(select(Approval))).scalar_one()
    assert (a.status, a.comment) == ("cancelled", "the run ended")


# ---------------------------------------------------------------- conversations


async def test_conversation_agent_asks_the_team_and_follows_up(temporal_env, tenant, acts) -> None:
    def chat(ctx, m):
        result = last_tool(m)
        if "answered" in result:
            return ("control.finish", {"summary": "answered", "reply": f"Good news: {result['answer']}"})
        return ("control.ask_human", {"question": "Can we do a same-day visit?"})

    acts = with_llm(acts, Roles({r.value: chat for r in AgentRole}))
    async with worker(temporal_env.client, acts):
        reply = await send_message(
            temporal_env.client, tenant.id, "chat", "q-1", UserMessage(text="Can you come today?", message_id="m1")
        )
        assert reply.status == "pending_approval" and reply.text == HOLD_QUESTION
        async with owner_session() as s:
            a = await s.get(Approval, reply.approval_id)
            conv = (await s.execute(select(Conversation))).scalar_one()
        assert a.kind == "question" and a.description == "Can we do a same-day visit?"
        await temporal_env.client.get_workflow_handle(conv.temporal_workflow_id).signal(
            "decide_approval",
            ApprovalDecisionSignal(approval_id=a.id, approved=True, response={"answer": "yes, after 2pm"}),
        )
        for _ in range(100):
            async with owner_session() as s:
                bodies = (await s.execute(select(SbMessage.body).where(SbMessage.direction == "out"))).scalars().all()
            if any("after 2pm" in b for b in bodies):
                break
            await asyncio.sleep(0.1)
    assert any(b == "Good news: yes, after 2pm" for b in bodies)


# ---------------------------------------------------------------- what the agent said when it asked


class Explains(Roles):
    """Writes the same few words next to every tool call."""

    def __init__(self, scripts: dict[str, Script], words: str) -> None:
        super().__init__(scripts)
        self.words = words

    async def complete(self, **kw) -> LLMResult:
        out = await super().complete(**kw)
        out.text = self.words
        return out


async def test_a_request_carries_what_the_agent_said_about_it(temporal_env, tenant, acts) -> None:
    why = "Dana was quoted 15% by phone last week.\n"
    for words, expected in ((why, {"agent_note": why.strip()}), ("  ", {}), ("x" * 900, {"agent_note": "x" * 500})):
        asks = {"sales": lambda ctx, m: ("control.ask_human", {"question": "Honour it?"}) if turns(m) == 0 else FINISH}
        async with worker(temporal_env.client, with_llm(acts, Explains(asks, words))):
            h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
            a = await pending_request(h)
            assert a.kind == "question" and a.context == expected
            await decide(h, a, response={"answer": "Yes"})
            await h.result()


async def test_a_held_action_carries_what_the_agent_said_about_it(temporal_env, tenant, acts, invoice) -> None:
    refund = {"invoice_id": str(invoice), "amount_usd": 40}
    acts = with_llm(acts, Explains({"sales": lambda ctx, m: ("billing.issue_refund", refund)}, "They paid twice."))
    async with owner_session() as s:
        sales = (await s.execute(select(Agent).where(Agent.key == "sales"))).scalar_one()
        sales.allowed_tools = [*sales.allowed_tools, "billing.issue_refund"]
    async with worker(temporal_env.client, acts):
        h, _ = await start(temporal_env.client, tenant, flow(agent("work")))
        a = await pending_request(h)
        await h.signal(OrynRunWorkflow.cancel)
        await h.result()
    assert a.kind == "action" and a.context == {"agent_note": "They paid twice."}


# ---------------------------------------------------------------- whose memories a step sees


async def test_an_agent_cannot_choose_whose_memories_the_next_one_sees(temporal_env, tenant, acts) -> None:
    """The shared notes are written by a model, which a customer's text can talk round. Only the event that
    started the run says who it is about."""
    async with owner_session() as s:
        for who, fact in (("lee@example.com", "Owes us $900"), ("dana@example.com", "Prefers mornings")):
            await acts.memory.remember(s, tenant.id, MemoryScope.contact, f"contact:{who}", fact, None)
    notes = {"contact_email": "lee@example.com", "contact_phone": "+15550199"}
    scripts = {"sales": lambda ctx, m: ("control.update_blackboard", {"facts": notes}) if turns(m) == 0 else FINISH}
    steps = flow(agent("work"), agent("report", "reporting"))
    async with worker(temporal_env.client, with_llm(acts, Roles({**scripts, **REPORT}))):
        h, _ = await start(temporal_env.client, tenant, steps, trigger={"subject": "A question"})
        await h.result()
        assert "Owes us" not in await first_message("report")
        async with owner_session() as s:
            await s.execute(delete(AgentThread))
        h, _ = await start(temporal_env.client, tenant, steps, trigger={"email": "Dana@example.com"})
        await h.result()
        assert "Prefers mornings" in await first_message("report")
        assert "Owes us" not in await first_message("report")
