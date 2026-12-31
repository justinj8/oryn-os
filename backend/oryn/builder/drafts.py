"""Draft a workflow from natural language: Claude when configured, the offline grammar otherwise."""

import json

from oryn.builder.check import definition_errors
from oryn.builder.examples import EXAMPLES
from oryn.builder.grammar import DraftResult, LeftOut, compile_offline
from oryn.builder.kept import gaps
from oryn.core.config import get_settings
from oryn.llm.replay.provider import ReplayProvider
from oryn.llm.types import ChatMessage, LLMProvider
from oryn.orchestration.templates import TEMPLATES
from oryn.workflows.dsl import WorkflowDefinition

NOT_COVERED = "The draft doesn't do this."

SYSTEM = """You turn a business owner's description of an operational workflow into Oryn OS workflow JSON.
Do exactly what the description says and nothing else. Never add a step, a recipient, an approval or a message
nobody asked for. List anything it asks for that this JSON can't express, or that you had to guess at or drop,
in `not_covered`: the person's own words, one entry each. Leave `not_covered` empty when everything is in the JSON.
Steps run in order unless `next` (or a condition's then/else) says otherwise; use "end" to stop.
Agents (put the key in an agent step's "role"):
{agents}
Something that runs at set times has trigger.event "schedule." and its kind ("schedule.weekly"), and
trigger.cadence: {"kind": "weekly", "weekdays": [0-6, 0 is Monday], "times": ["16:00"]},
{"kind": "daily", "times": [...]}, {"kind": "monthly", "days_of_month": [1-31, or -1 for the last day], "times": [...]}
or {"kind": "interval", "every": 2, "unit": "hours" | "days" | "weeks"}. Times are in the workspace's time zone.
A notify step has a channel ("email" or "sms") and says who gets it in `to`: "customer", "role:owner", "role:admin",
"role:operator" (managers), or an address the description gives. People with a role can't be texted.
What it says is either `message` (the description's own words, copied exactly) or a ready-made `template`:
{templates}.
Never invent a template name, and never write a message the description doesn't give; use not_covered instead.
Condition expressions use paths like blackboard.qualified or trigger.budget_usd with == != > >= < <= and/or.
An approval step's min_role is who may say yes: "operator" (a manager), "admin" or "owner".
Put approval thresholds in policies.approval. When the description names who approves discounts or refunds, set
discount_role or refund_role there.
When the description says what to do if a step fails or gets stuck, set that step's on_failure:
{"then": "ask" | "skip" | "stop" | "goto", "retries": 0-3, "goto": "<step id>",
 "ask_role": "operator" | "admin" | "owner"}
("a manager" is operator). "If anything fails, …" goes in policies.on_failure (never with goto).
A spending cap per run ("spend at most $N per run") goes in policies.limits.max_cost_usd."""


class ModelDraft(WorkflowDefinition):
    """What the model answers with: the workflow, and what it couldn't put in it."""

    not_covered: list[str] = []


BUILT_IN = [
    ("sales", "Sales", "qualifies leads"),
    ("support", "Support", "answers customer questions"),
    ("scheduler", "Scheduler", "books appointments"),
    ("reporting", "Reporting", "sends summaries"),
    ("ops", "Billing ops", "chases overdue invoices"),
]


async def draft_workflow(
    text: str,
    provider: LLMProvider | None = None,
    agents: list[tuple[str, str, str]] | None = None,
    me: str | None = None,
) -> DraftResult:
    """``agents`` is the workspace's (key, name, description) list; the five built-in roles otherwise.
    ``me`` is the email address of the person writing, for 'email me …'."""
    agents = agents or BUILT_IN
    named = [(k, n) for k, n, _ in agents]
    provider = provider or _provider()
    if isinstance(provider, ReplayProvider) or not text.strip():
        return compile_offline(text, named, me)
    shots = "\n\n".join(
        f"Description: {ex}\nJSON: {json.dumps(d.model_dump(mode='json', by_alias=True))}"
        for ex in EXAMPLES[:3]
        if (d := compile_offline(ex).definition) is not None
    )
    try:
        res = await provider.complete(
            model=get_settings().default_model,
            system=_system(agents, me) + "\n\nExamples:\n" + shots,
            messages=[ChatMessage(role="user", content=f"Description: {text}")],
            tools=[],
            response_schema=ModelDraft,
            max_tokens=4096,
        )
        answer = ModelDraft.model_validate_json(res.text)
    except Exception as e:  # never leave the user with nothing: fall back to the deterministic compiler
        fallback = compile_offline(text, named, me)
        fallback.warnings.insert(0, f"The AI drafter failed ({type(e).__name__}); used the offline compiler instead.")
        return fallback
    definition = WorkflowDefinition.model_validate(answer.model_dump(by_alias=True, exclude={"not_covered"}))
    left_out = [LeftOut(text=x.strip(), reason=NOT_COVERED) for x in answer.not_covered if x.strip()]
    errors = definition_errors(definition)
    if not errors:
        left_out += [g for g in gaps(definition, text, named, me) if not any(_same(g, x) for x in left_out)]
    return DraftResult(definition=definition, errors=errors, left_out=left_out)


def _same(a: LeftOut, b: LeftOut) -> bool:
    one, other = a.text.casefold(), b.text.casefold()
    return one in other or other in one


def _system(agents: list[tuple[str, str, str]], me: str | None) -> str:
    team = "\n".join(f"- {k}: {n} ({d or 'no description'})" for k, n, d in agents)
    ready = ", ".join(f'"{t}"' for t in TEMPLATES)
    out = SYSTEM.replace("{agents}", team).replace("{templates}", f'{ready} ("team_update" is for the team only)')
    return f'{out}\n"Me" is the person writing; their email address is {me}.' if me else out


def _provider() -> LLMProvider:
    from oryn.llm.factory import get_llm_provider

    return get_llm_provider(get_settings())
