"""The agent loop as a LangGraph state machine.

    think ──(tool calls)──▶ act ──▶ think ...
      │                      │
      └──(status set)──▶ END ◀┘

The important design decision lives in ``act``: before any side-effecting tool runs, the
approval policy is evaluated. If a human must approve, the loop *stops* and returns a
``PendingAction`` to the Temporal workflow instead of executing it. The workflow waits
durably (minutes or days, surviving restarts), then executes the action in a separate,
idempotent activity and resumes this same thread with the outcome.
"""

import hashlib
import json
import re
from decimal import Decimal
from itertools import takewhile
from typing import TYPE_CHECKING, Any

from langgraph.graph import END, START, StateGraph

from oryn.agents import model_call
from oryn.agents.practice import declined_result, simulated_result, would_ask
from oryn.agents.state import (
    BudgetUsage,
    ExecutedAction,
    GraphState,
    Handoff,
    PendingAction,
    Requirement,
    StepScope,
)
from oryn.connectors.errors import ErrorClass, classify_error
from oryn.core.tenancy import Role
from oryn.llm.pricing import cost_usd, price_note
from oryn.llm.types import ChatMessage, LLMResult, ReplayContext, ToolCall
from oryn.models import Agent, MemoryScope, OutcomeType, SpanKind
from oryn.policies.approval import ProposedAction, evaluate_approval
from oryn.services.pausing import paused
from oryn.tools.registry import ToolArgsError, ToolContext

if TYPE_CHECKING:
    from oryn.agents.runner import AgentDeps

MAX_AGENT_ITERATIONS = 8
MAX_QUESTIONS_PER_STEP = 3
# The Nth identical call (same tool, same arguments) in one task: at WARN it isn't executed and the
# agent is told to change course; at STUCK the step ends so the workflow's failure policy takes over.
REPEAT_WARN_AT = 3
REPEAT_STUCK_AT = 5
# These reach a customer the moment they run, even if the step around them is rolled back and runs again.
SENDS = {"messaging.send_email", "messaging.send_sms"}
# What an agent may write memories about (never an agent, or the whole workspace).
CUSTOMER_SCOPES = {MemoryScope.contact, MemoryScope.account}


def _tool_msg(call: ToolCall, payload: dict[str, Any]) -> ChatMessage:
    return ChatMessage(role="tool", tool_call_id=call.id, content=json.dumps(payload, default=str))


def _signature(call: ToolCall) -> str:
    return call.name + json.dumps(call.arguments, sort_keys=True, default=str)


def _times_called(turn: list[ToolCall], call: ToolCall, actions: set[str]) -> int:
    """How often this exact call was made in the turn. For a lookup, count from the last action: booking,
    or losing, a slot changes what looking for slots returns."""
    sig, n = _signature(call), 0
    for c in turn:
        if _signature(c) == sig:
            n += 1
        elif c.name in actions and call.name not in actions:
            n = 0
    return n


def step_without_attempt(step_key: str) -> str:
    """The step itself: a failure policy's fresh attempts at 'remind' are 'remind#2', 'remind#3', …"""
    return re.sub(r"#\d+", "", step_key)


def _recipient(call: ToolCall) -> str:
    to = str(call.arguments.get("to") or "")
    return re.sub(r"\D", "", to) if call.name == "messaging.send_sms" else to.strip().lower()


def _send_key(scope: StepScope, call: ToolCall, messages: list[ChatMessage]) -> str:
    """What makes a delivery the same delivery: the step, the channel, who it's for, and how many messages
    the step has already sent them there. The model's call id is new every time a step runs again, so a key
    made from it would send everything twice."""
    before = [
        *(cr for thread in scope.earlier_attempts for cr in _calls_with_results(thread)),
        *takewhile(lambda cr: cr[0].id != call.id, _calls_with_results(messages)),
    ]
    to = _recipient(call)
    n = sum(1 for c, r in before if c.name == call.name and r and "message" in r and _recipient(c) == to)
    who = hashlib.sha256(to.encode()).hexdigest()[:16]
    return f"{scope.inp.run_id}:{step_without_attempt(scope.inp.step_key)}:{call.name}:{who}:{n}"


def _normalize(question: str) -> str:
    return " ".join(question.lower().split())


def _turn(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Messages since the latest user message: a workflow step's whole task, or one conversation turn."""
    last_user = max((i for i, m in enumerate(messages) if m.role == "user"), default=-1)
    return messages[last_user + 1 :]


def _calls_with_results(messages: list[ChatMessage]) -> list[tuple[ToolCall, dict[str, Any] | None]]:
    results: dict[str, dict[str, Any]] = {}
    for m in messages:
        if m.role == "tool" and m.tool_call_id:
            try:
                results[m.tool_call_id] = json.loads(m.content or "{}")
            except json.JSONDecodeError:
                results[m.tool_call_id] = {}
    return [(c, results.get(c.id)) for m in messages if m.role == "assistant" for c in m.tool_calls]


def build_agent_graph(deps: "AgentDeps", agent: Agent, scope: StepScope):
    inp = scope.inp
    specs = deps.registry.specs_for(agent.allowed_tools)
    allowed = {s.name for s in specs}
    actions = {s.name for s in specs if s.side_effect}

    mult = scope.budget_multiplier
    caps = (MAX_AGENT_ITERATIONS * mult, scope.max_tokens * mult, scope.max_cost * mult)

    def over_budget(state: GraphState) -> GraphState | None:
        """Caps pause the step (the workflow asks a person whether to allow more) rather than end it."""
        iterations = state["iterations"] - scope.base_iterations
        tokens = state["usage"].input_tokens + state["usage"].output_tokens - scope.base_tokens
        cost = state["cost"] - scope.base_cost
        reason = (
            "iterations"
            if iterations >= caps[0]
            else "tokens"
            if tokens > caps[1]
            else "cost"
            if cost > caps[2]
            else None
        )
        if reason is None:
            return None
        usage = BudgetUsage(
            reason=reason,
            iterations=iterations,
            tokens=tokens,
            cost_usd=cost,
            max_iterations=caps[0],
            max_tokens=caps[1],
            max_cost_usd=caps[2],
        )
        return {
            "status": "over_budget",
            "budget": usage,
            "summary": f"Paused: per-step budget reached ({usage.describe()}).",
        }

    async def ask_model(messages: list[ChatMessage], context: ReplayContext) -> tuple[LLMResult, Decimal]:
        # The step's model first, then the agent's fallbacks: a provider outage, a missing key, a slow or a
        # retired model moves the step to the next model instead of failing it.
        for i, model in enumerate(scope.models):
            last = i + 1 == len(scope.models)
            span = await deps.spans.start(
                SpanKind.llm_call, model, {"messages": len(messages)}, scope.agent_span, scope.agent_id
            )
            try:
                call = deps.llm.complete(
                    model=model,
                    system=scope.system,
                    messages=messages,
                    tools=specs,
                    max_tokens=model_call.max_output(model),
                    context=context,
                )
                res = await model_call.within_time(call, model, last, deps.heartbeat)
            except Exception as e:
                await deps.spans.end(span, {"error": str(e)}, status="error")
                if last:
                    raise
                switch = await deps.spans.start(
                    SpanKind.decision,
                    f"model fallback: {model} → {scope.models[i + 1]}",
                    {"error": str(e)},
                    scope.agent_span,
                    scope.agent_id,
                )
                await deps.spans.end(switch, {"next": scope.models[i + 1]})
                continue
            cost = cost_usd(res.model, res.usage)
            note = price_note(res.model)
            await deps.spans.end(
                span,
                {
                    "text": res.text,
                    "tool_calls": [c.model_dump() for c in res.tool_calls],
                    "stop_reason": res.stop_reason,
                    **({"cost_note": note} if note else {}),
                },
                usage=res.usage,
                cost=cost,
                simulated=res.simulated,
            )
            return res, cost
        raise AssertionError("an agent always has a model")

    async def stopped() -> GraphState | None:
        """Someone paused this agent: nothing more is asked of it, and nothing more is done."""
        why = None if inp.practice else await paused(deps.session, scope.agent_id)
        return {"status": "paused", "summary": why} if why else None

    async def think(state: GraphState) -> GraphState:
        deps.heartbeat()
        if ended := await stopped() or over_budget(state):
            return ended
        context = ReplayContext(
            agent_role=agent.role.value,  # offline behaviour follows what the agent is built on
            step_key=inp.step_key,
            trigger=inp.trigger,
            blackboard={**inp.blackboard, **state["blackboard_updates"]},
        )
        res, cost = await ask_model(state["messages"], context)
        usage, asked = res.usage, 1
        if model_call.cut_off(res):
            first = res
            res, more = await ask_model([*state["messages"], *model_call.after_cut_off(first)], context)
            usage, cost, asked = usage + res.usage, cost + more, 2
            res = model_call.joined(first, res)
        update: GraphState = {
            "iterations": state["iterations"] + asked,
            "usage": state["usage"] + usage,
            "cost": state["cost"] + cost,
        }
        if ended := await stopped():  # paused while it was thinking: it decides afresh once it's back
            return update | ended
        if model_call.cut_off(res):  # still unfinished: a person takes over rather than sending half an answer
            note = ChatMessage(role="assistant", content="(This answer was too long to finish, so it wasn't used.)")
            return update | {
                "messages": [*state["messages"], note],
                "queued_calls": [],
                "status": "escalated",
                "summary": "The answer was too long to finish, so nothing was sent.",
            }
        update |= {
            "messages": [
                *state["messages"],
                ChatMessage(
                    role="assistant", content=res.text, tool_calls=res.tool_calls, raw=res.raw, model=res.model
                ),
            ],
            "queued_calls": res.tool_calls,
        }
        if res.stop_reason == "refusal":
            update |= {"status": "escalated", "summary": "The model declined this request."}
        elif not res.tool_calls:
            update |= {"status": "finished", "summary": res.text or "Done.", "reply": res.text or None}
        return update

    async def act(state: GraphState) -> GraphState:
        messages = list(state["messages"])
        bb = dict(state["blackboard_updates"])
        executed = list(state["executed"])
        out: GraphState = {}
        calls = list(state["queued_calls"])
        turn_calls = [c for c, _ in _calls_with_results(_turn(messages))]
        not_done = ""
        for i, call in enumerate(calls):
            deps.heartbeat()
            if i and not out.get("status") and (ended := await stopped()):
                out |= ended
                not_done = "Not done: you were paused before this. Do it now if it's still right."
            if out.get("status"):  # an earlier call ended the step; answer the rest so history stays valid
                messages.append(_tool_msg(call, {"skipped": True, "reason": not_done}))
                continue
            not_done = f"Not done: {call.name} came first."  # if it does end the step
            name, args = call.name, call.arguments
            if name not in allowed:
                messages.append(
                    _tool_msg(
                        call, {"error": f"tool '{name}' is not available to this agent", "class": "non_retryable"}
                    )
                )
                continue
            if error := _bad_arguments(call):
                messages.append(_tool_msg(call, {"error": error, "class": "non_retryable"}))
                continue
            if name == "control.update_blackboard":
                bb.update(args.get("facts") or {})
                messages.append(_tool_msg(call, {"ok": True}))
            elif name == "control.remember" and inp.practice:
                span = await deps.spans.start(
                    SpanKind.decision, "practice: would remember", call.arguments, scope.agent_span, scope.agent_id
                )
                await deps.spans.end(span, {"performed": False})
                messages.append(_tool_msg(call, {"ok": True, "practice": True, "note": "Practice run: not saved."}))
            elif name == "control.remember":
                # The run decides whose record this goes on. Agents read customers' messages, so a model must
                # not be able to write on another customer's record, or its own or the workspace's memory.
                about = next((k for k in inp.subject_keys if k[0] in CUSTOMER_SCOPES), None)
                if about is None:
                    error = "Not saved: there's no customer on this run to remember it about."
                    messages.append(_tool_msg(call, {"error": error, "class": "non_retryable"}))
                    continue
                await deps.memory.remember(deps.session, inp.tenant_id, *about, args["fact"], inp.run_id)
                messages.append(_tool_msg(call, {"ok": True}))
            elif name == "control.finish":
                out |= {
                    "status": "finished",
                    "summary": args.get("summary") or "Done.",
                    "reply": args.get("reply"),
                    "outcome": OutcomeType(args["outcome"]) if args.get("outcome") else None,
                    "outcome_value": args.get("outcome_value_usd"),
                }
                messages.append(_tool_msg(call, {"ok": True}))
            elif name == "control.handoff":
                h = Handoff.model_validate(args)
                if scope.teammates is not None and h.role not in scope.teammates:
                    known = ", ".join(sorted(scope.teammates)) or "none"
                    error = f"no teammate called '{h.role}' (yours: {known})"
                    messages.append(_tool_msg(call, {"error": error, "class": "non_retryable"}))
                    continue
                bb.update(h.context)
                who = (scope.teammates or {}).get(h.role, h.role)
                out |= {"status": "handoff", "handoff": h, "summary": f"Handed off to {who}: {h.goal}"}
                messages.append(_tool_msg(call, {"ok": True}))
            elif name == "control.escalate_to_human":
                out |= {"status": "escalated", "summary": f"Escalated: {args.get('reason', '')}"}
                messages.append(_tool_msg(call, {"ok": True}))
            elif name == "control.ask_human":
                asked = await _ask_human(call, messages)
                if isinstance(asked, PendingAction):
                    out |= {
                        "status": "pending_action",
                        "pending": asked,
                        "summary": f"Asking a person: {asked.question}",
                    }
                    continue  # the answer becomes its tool_result when it comes back
                messages.append(_tool_msg(call, asked))
            else:
                repeats = _times_called(turn_calls, call, actions)
                if repeats >= REPEAT_WARN_AT:
                    span = await deps.spans.start(
                        SpanKind.decision, f"repeat detected: {name}", call.arguments, scope.agent_span, scope.agent_id
                    )
                    await deps.spans.end(span, {"identical_calls": repeats}, status="error")
                    if repeats >= REPEAT_STUCK_AT:
                        out |= {
                            "status": "escalated",
                            "summary": f"Stuck: called {name} {repeats} times with the same arguments.",
                        }
                        reason = "Not done: the same call was made too many times."
                        messages.append(_tool_msg(call, {"skipped": True, "reason": reason}))
                        continue
                    messages.append(
                        _tool_msg(
                            call,
                            {
                                "error": f"You already called {name} {repeats - 1} times with the same arguments; "
                                "the result won't change. Use the earlier result, try a different approach, "
                                "or ask a person with control.ask_human.",
                                "class": "non_retryable",
                            },
                        )
                    )
                    continue
                result = await _business_tool(call, messages)
                if isinstance(result, PendingAction):
                    out |= {"status": "pending_action", "pending": result, "summary": f"Waiting for approval: {name}"}
                    continue  # its tool_result is appended when the decision comes back
                payload, executed_action = result
                if executed_action:
                    executed.append(executed_action)
                messages.append(_tool_msg(call, payload))
        return out | {"messages": messages, "blackboard_updates": bb, "executed": executed, "queued_calls": []}

    def _bad_arguments(call: ToolCall) -> str | None:
        """What's wrong with a call before anything acts on it, in words the model can fix it from.
        Business tools check their own; a question is only trimmed, since asking matters more than its shape."""
        if "_unparsed" in call.arguments:
            return f"The arguments for {call.name} weren't complete, valid JSON. Make the call again."
        if deps.registry.get(call.name).spec.is_control and call.name != "control.ask_human":
            try:
                deps.registry.validate_args(call.name, call.arguments)
            except ToolArgsError as e:
                return str(e)
        return None

    async def _ask_human(call: ToolCall, messages: list[ChatMessage]) -> PendingAction | dict[str, Any]:
        question = str(call.arguments.get("question") or "").strip()
        if not question:
            return {"error": "ask_human needs a question", "class": "non_retryable"}
        key = _normalize(question)
        earlier = [
            (c, r) for c, r in _calls_with_results(messages) if c.name == "control.ask_human" and c.id != call.id
        ]
        for c, r in earlier:  # the same question was answered earlier in this thread: don't bother a person
            if r and r.get("answered") and _normalize(str(c.arguments.get("question") or "")) == key:
                return {
                    "answered": True,
                    "answer": r.get("answer"),
                    "reused": True,
                    "note": "You already asked this; this is the answer you got.",
                }
        in_turn = {c.id for c, _ in _calls_with_results(_turn(messages))}
        asked = [c for c, r in earlier if c.id in in_turn and r is not None and "error" not in r]
        if len(asked) >= MAX_QUESTIONS_PER_STEP:
            return {
                "error": f"You have already asked {MAX_QUESTIONS_PER_STEP} questions in this task. "
                "Decide with what you know, or use control.escalate_to_human.",
                "class": "non_retryable",
            }
        options = [str(o) for o in (call.arguments.get("options") or [])][:5]
        if inp.practice:
            span = await deps.spans.start(
                SpanKind.decision,
                f"practice: would ask a person: {question}"[:200],
                call.arguments,
                scope.agent_span,
                scope.agent_id,
            )
            await deps.spans.end(span, {"options": options})
            return {
                "answered": False,
                "practice": True,
                "note": "Practice run: no one answers questions here. Continue with your best judgment.",
            }
        span = await deps.spans.start(
            SpanKind.decision, f"asks a person: {question}", call.arguments, scope.agent_span, scope.agent_id
        )
        await deps.spans.end(span, {"options": options})
        return PendingAction(
            kind="question",
            tool=call.name,
            args=call.arguments,
            question=question,
            options=options,
            idempotency_key=f"{inp.run_id}:{inp.step_key}:{call.id}",
            tool_call_id=call.id,
            requirement=Requirement(min_role=Role.operator, reasons=["the agent needs information only a person has"]),
            agent_id=scope.agent_id,
        )

    async def _practice_tool(call: ToolCall, spec, key: str) -> dict[str, Any]:
        """Practice: record who would have been asked, and answer as if they had decided and the action had worked."""
        req = evaluate_approval(ProposedAction.from_spec(spec, call.arguments), agent.autonomy, inp.policies)
        if req.required:
            assert req.min_role is not None
            note = would_ask(req.min_role.value, call.name, list(req.reasons))
            span = await deps.spans.start(
                SpanKind.decision, note[:200], call.arguments, scope.agent_span, scope.agent_id
            )
            decision = "declined" if inp.if_asked == "decline" else "approved"
            asked = {"min_role": req.min_role.value, "reasons": list(req.reasons), "tool": call.name}
            await deps.spans.end(span, {**asked, "decision": decision})
            if inp.if_asked == "decline":
                return declined_result()
        span = await deps.spans.start(SpanKind.tool_call, call.name, call.arguments, scope.agent_span, scope.agent_id)
        result = simulated_result(call.name, call.arguments, key)
        await deps.spans.end(span, result)
        return result

    async def _business_tool(call: ToolCall, messages: list[ChatMessage]):
        spec = deps.registry.get(call.name).spec
        key = f"{inp.run_id}:{inp.step_key}:{call.id}"
        try:
            deps.registry.validate_args(call.name, call.arguments)
        except ToolArgsError as e:
            return {"error": str(e), "class": "non_retryable"}, None
        if spec.side_effect and inp.practice:
            return await _practice_tool(call, spec, key), None
        if spec.side_effect:
            req = evaluate_approval(ProposedAction.from_spec(spec, call.arguments), agent.autonomy, inp.policies)
            if req.required:
                assert req.min_role is not None
                span = await deps.spans.start(
                    SpanKind.decision,
                    f"approval required: {call.name}",
                    {"args": call.arguments},
                    scope.agent_span,
                    scope.agent_id,
                )
                await deps.spans.end(span, {"min_role": req.min_role.value, "reasons": list(req.reasons)})
                return PendingAction(
                    tool=call.name,
                    args=call.arguments,
                    idempotency_key=key,
                    tool_call_id=call.id,
                    requirement=Requirement(min_role=req.min_role, reasons=list(req.reasons)),
                    agent_id=scope.agent_id,
                )
        span = await deps.spans.start(SpanKind.tool_call, call.name, call.arguments, scope.agent_span, scope.agent_id)
        ctx = ToolContext(
            tenant_id=inp.tenant_id,
            run_id=inp.run_id,
            agent_id=scope.agent_id,
            session=deps.session,
            connectors=deps.connectors,
            idempotency_key=_send_key(scope, call, messages) if call.name in SENDS else key,
        )
        try:
            async with deps.session.begin_nested():  # a failed tool must not poison the step's transaction
                result = await deps.registry.invoke(call.name, ctx, call.arguments)
        except Exception as e:
            cls = classify_error(e)
            await deps.spans.end(span, {"error": str(e), "class": cls.value}, status="error")
            if cls is not ErrorClass.non_retryable:
                # Transient: fail the whole step so Temporal retries it from a clean transaction.
                raise
            # Permanent: tell the model so it can choose another path.
            return {"error": str(e), "class": cls.value}, None
        await deps.spans.end(span, result)
        return result, (
            ExecutedAction(tool=call.name, idempotency_key=key, result=result) if spec.side_effect else None
        )

    def route(state: GraphState) -> str:
        return END if state.get("status") else "act"

    def route_after_act(state: GraphState) -> str:
        return END if state.get("status") else "think"

    g = StateGraph(GraphState)
    g.add_node("think", think)
    g.add_node("act", act)
    g.add_edge(START, "think")
    g.add_conditional_edges("think", route, {"act": "act", END: END})
    g.add_conditional_edges("act", route_after_act, {"think": "think", END: END})
    return g.compile()


def initial_state(messages: list[ChatMessage], iterations: int, usage, cost: Decimal) -> GraphState:
    return {
        "messages": messages,
        "queued_calls": [],
        "iterations": iterations,
        "usage": usage,
        "cost": cost,
        "blackboard_updates": {},
        "executed": [],
        "status": None,
        "summary": "",
        "reply": None,
        "handoff": None,
        "pending": None,
        "outcome": None,
        "outcome_value": None,
        "budget": None,
    }
