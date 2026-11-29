"""The workflow DSL: a validated JSON document that the Temporal workflow interprets."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, SerializerFunctionWrapHandler, model_serializer, model_validator

from oryn.core.tenancy import Role
from oryn.models import AgentKey
from oryn.policies.approval import WorkflowPolicies
from oryn.policies.escalation import EscalationPolicy
from oryn.workflows.conditions import ConditionSyntaxError, parse

END = "end"


class FailurePolicy(BaseModel):
    """What happens when a step fails or its agent escalates.

    ``retries`` fresh attempts run first (each told what the earlier attempt already did). Then:
    ``stop`` ends the run (today's behaviour), ``ask`` puts the failure in front of a person who
    chooses retry (with an optional note to the agent), skip or stop, ``skip`` carries on with the
    next step, and ``goto`` jumps to a fallback step.
    """

    then: Literal["stop", "ask", "skip", "goto"] = "stop"
    retries: int = Field(0, ge=0, le=3)
    goto: str | None = None
    ask_role: Role = Role.operator

    @model_validator(mode="after")
    def _goto_target(self) -> "FailurePolicy":
        if self.then == "goto" and not self.goto:
            raise ValueError("on_failure 'goto' needs a target step")
        if self.then != "goto" and self.goto:
            raise ValueError("on_failure has a goto target but doesn't jump; set then: goto")
        return self


class RunLimits(BaseModel):
    """Run-wide guards, on top of each agent's own per-step caps."""

    max_cost_usd: float | None = Field(None, gt=0)  # past this a person must allow more
    max_agent_steps: int = Field(25, ge=1, le=200)  # handoffs and retries included


class _Step(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    id: str = Field(pattern=r"^[a-z0-9_\-]{1,40}$")
    next: str | None = None

    @model_serializer(mode="wrap")
    def _omit_default_failure_policy(self, handler: SerializerFunctionWrapHandler):
        # Stored definitions only mention a failure policy where one was set.
        data = handler(self)
        if isinstance(data, dict):
            for optional in ("on_failure", "model"):
                if data.get(optional) is None:
                    data.pop(optional, None)
        return data


class AgentStep(_Step):
    type: Literal["agent"] = "agent"
    role: AgentKey  # the key of the agent that does this step
    goal: str
    on_failure: FailurePolicy | None = None
    model: str | None = None  # this step's model, over the agent's own (its fallbacks still apply)


class ConditionStep(_Step):
    type: Literal["condition"] = "condition"
    if_: str = Field(alias="if")
    then: str
    else_: str = Field(alias="else")


class ApprovalStep(_Step):
    type: Literal["approval"] = "approval"
    description: str
    min_role: Role = Role.operator


class WaitStep(_Step):
    type: Literal["wait"] = "wait"
    seconds: int = Field(ge=1, le=60 * 60 * 24 * 30)


class NotifyStep(_Step):
    type: Literal["notify"] = "notify"
    channel: Literal["email", "sms"]
    template: str
    to: str | None = None
    on_failure: FailurePolicy | None = None


class ParallelStep(_Step):
    type: Literal["parallel"] = "parallel"
    branches: list[AgentStep] = Field(min_length=2, max_length=5)
    on_failure: FailurePolicy | None = None  # for branches without their own


Step = Annotated[
    AgentStep | ConditionStep | ApprovalStep | WaitStep | NotifyStep | ParallelStep, Field(discriminator="type")
]


class Trigger(BaseModel):
    event: str
    filter: dict[str, str | int | float | bool] = {}

    def accepts(self, payload: dict) -> bool:
        """Does an event payload pass this trigger's filter? (Compared as text, like the ingest.)"""
        return all(str(payload.get(k)) == str(v) for k, v in self.filter.items())


class PolicySet(BaseModel):
    approval: WorkflowPolicies = WorkflowPolicies()
    escalation: EscalationPolicy = EscalationPolicy()
    on_failure: FailurePolicy = FailurePolicy()  # for steps without their own
    limits: RunLimits = RunLimits()

    @model_serializer(mode="wrap")
    def _omit_untouched_defaults(self, handler: SerializerFunctionWrapHandler):
        # Keep stored definitions as they were before these policies existed, unless one was set.
        data = handler(self)
        if isinstance(data, dict):
            if self.on_failure == FailurePolicy():
                data.pop("on_failure", None)
            if self.limits == RunLimits():
                data.pop("limits", None)
        return data


class WorkflowDefinition(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    name: str
    trigger: Trigger
    steps: list[Step]
    policies: PolicySet = PolicySet()

    def step(self, step_id: str) -> Step:
        for s in self.steps:
            if s.id == step_id:
                return s
        raise KeyError(step_id)

    def next_of(self, step_id: str) -> str:
        """The explicit ``next`` or the following step; the last step defaults to end."""
        s = self.step(step_id)
        if s.next:
            return s.next
        ids = [x.id for x in self.steps]
        i = ids.index(step_id)
        return ids[i + 1] if i + 1 < len(ids) else END

    @property
    def first(self) -> str:
        return self.steps[0].id if self.steps else END

    def failure_policy(
        self, step: "AgentStep | NotifyStep | ParallelStep", parent: "ParallelStep | None" = None
    ) -> "FailurePolicy":
        """A step's own policy, else its parallel parent's, else the workflow's default."""
        return step.on_failure or (parent.on_failure if parent else None) or self.policies.on_failure


def _targets(d: WorkflowDefinition, s: Step) -> list[str]:
    if isinstance(s, ConditionStep):
        return [s.then, s.else_]
    out = [d.next_of(s.id)]
    if isinstance(s, AgentStep | NotifyStep | ParallelStep):
        policy = d.failure_policy(s)
        if policy.then == "goto" and policy.goto:
            out.append(policy.goto)
    return out


step_targets = _targets  # public: the steps a step can lead to (next, branches, failure jump)


def validate_definition(d: WorkflowDefinition) -> list[str]:
    errors: list[str] = []
    if not d.steps:
        return ["workflow has no steps"]
    seen: set[str] = set()
    for s in d.steps:
        if s.id in seen:
            errors.append(f"duplicate step id '{s.id}'")
        seen.add(s.id)
    if errors:
        return errors
    from oryn.llm.catalog import resolve

    for s in d.steps:
        for a in s.branches if isinstance(s, ParallelStep) else [s] if isinstance(s, AgentStep) else []:
            if a.model and resolve(a.model) is None:
                errors.append(f"step '{a.id}' uses unknown model '{a.model}'")
    if d.policies.on_failure.then == "goto":
        errors.append("the workflow-wide on_failure can't jump to a step; set goto on the steps that need it")
    for s in d.steps:
        if isinstance(s, ParallelStep):
            for b in s.branches:
                if d.failure_policy(b, s).then == "goto":
                    errors.append(
                        f"step '{s.id}': parallel branch '{b.id}' can't jump on failure; use skip, ask or stop"
                    )
        if isinstance(s, ConditionStep):
            try:
                parse(s.if_)
            except ConditionSyntaxError as e:
                errors.append(f"step '{s.id}' has an invalid condition: {e}")
        errors += [f"step '{s.id}' points to unknown step '{t}'" for t in _targets(d, s) if t != END and t not in seen]
    if errors:
        return errors
    # cycle detection (workflows are DAGs; loops belong in agents, not in the graph)
    state: dict[str, int] = {}

    def visit(node: str, path: list[str]) -> str | None:
        if node == END:
            return None
        if state.get(node) == 1:
            return " → ".join([*path, node])
        if state.get(node) == 2:
            return None
        state[node] = 1
        for t in _targets(d, d.step(node)):
            if cyc := visit(t, [*path, node]):
                return cyc
        state[node] = 2
        return None

    for s in d.steps:
        if cyc := visit(s.id, []):
            errors.append(f"workflow contains a cycle: {cyc}")
            break
    return errors
