"""The read-back: what a workflow will do, said in sentences made from the definition alone."""

import itertools
import random
import re

import pytest

from oryn.builder.examples import EXAMPLES
from oryn.builder.explain import MAX_SENTENCES, condition_words, explain
from oryn.builder.grammar import compile_offline
from oryn.builder.preview import Sample, preview_paths
from oryn.workflows.dsl import WorkflowDefinition

NAMES = {"sales": "Sales", "support": "Support", "scheduler": "Scheduler", "ops": "Billing ops"}
LEAD = "When a new lead arrives, "


def said(text: str, tz: str = "America/Chicago") -> list[str]:
    d = compile_offline(text, list(NAMES.items())).definition
    assert d is not None
    return [x for x in explain(d, NAMES, tz) if "any amount over" not in x]


def flow(*steps: dict, event: str = "lead.created", **policies) -> WorkflowDefinition:
    return WorkflowDefinition.model_validate(
        {"name": "t", "trigger": {"event": event}, "steps": list(steps), "policies": policies}
    )


def test_a_branch_and_where_it_comes_back_together() -> None:
    assert said(
        LEAD + "have the sales agent qualify it. If the lead is qualified, get a manager's approval, then have the "
        "scheduling agent book a visit, otherwise send them a nurture email. Email the owner a summary."
    ) == [
        "When a new lead comes in, Sales is asked to qualify it.",
        "If the lead is qualified, a manager or above has to say yes to “Manager approval” "
        "(if they say no, the run ends).",
        "Then Scheduler is asked to book a visit.",
        "Otherwise, the customer is emailed: “Hi [first name], thanks for your interest! We'll send a few helpful "
        "resources and follow up when you're ready to talk.”",
        "Either way, every owner is emailed a summary of what came in and what the agents did.",
    ]


def test_a_branch_with_nothing_on_one_side() -> None:
    assert said(LEAD + "have the sales agent qualify the lead unless the budget is under $500.") == [
        "When a new lead comes in, if the budget is under $500, the run ends.",
        "Otherwise, Sales is asked to qualify the lead.",
    ]
    assert said(LEAD + "if the budget is over $10,000, get an owner's approval. Then have the sales agent call.") == [
        "When a new lead comes in, if the budget is over $10,000, an owner has to say yes to “Owner approval” "
        "(if they say no, the run ends).",
        "Either way, Sales is asked to call.",
    ]


def test_steps_after_an_otherwise_are_not_for_everyone() -> None:
    text = LEAD + "have the sales agent qualify it. If the lead is qualified, have the scheduling agent book a visit "
    assert said(text + "and stop. Otherwise, text them saying Hello. Wait 2 days.")[1:] == [
        "If the lead is qualified, Scheduler is asked to book a visit.",
        "Then the run ends.",
        "Otherwise, the customer is texted: “Hello.”",
        "Then the run waits 2 days.",
    ]


def test_a_timetable_is_in_the_workspaces_time_zone() -> None:
    assert said("Every Tuesday at 4pm, email the owner a summary.") == [
        "Every Tuesday at 16:00 (America/Chicago time), every owner is emailed a summary of what came in and "
        "what the agents did."
    ]


def test_your_own_words_are_shown_as_written() -> None:
    assert "The customer is texted: “How did it go?”" in said(
        LEAD + "wait 2 days, then text them saying How did it go?"
    )


def test_who_approves_money_is_said_as_it_will_be_enforced() -> None:
    d = compile_offline(
        LEAD + "have the sales agent call. Ask the owner before issuing refunds over $50. "
        "Ask a manager before offering any discount."
    ).definition
    assert explain(d)[-1] == (
        "Any discount needs a manager's approval, a refund over $50 needs an owner's, "
        "and any amount over $5,000 needs an owner's."
    )


def test_what_happens_when_agents_working_together_fail() -> None:
    out = said(
        LEAD + "have the sales agent and the support agent call them at the same time. If the sales agent fails, "
        "skip it. If either of them fails, try again once, then ask a manager. Wait 1 day."
    )
    assert out[1:] == [
        "If Sales fails, it's skipped and the run carries on.",
        "If another of them fails, it's tried once more, then a manager is asked what to do.",
        "The run waits 1 day.",
    ]


def test_failures_and_limits() -> None:
    out = said(
        LEAD + "have the sales agent call. If it fails, try again once, then ask a manager. Spend at most $1 per run."
    )
    assert out[1:] == [
        "If that fails, it's tried once more, then a manager is asked what to do.",
        "Each run can spend $1 on AI, then it stops to ask for more.",
    ]


@pytest.mark.parametrize(
    ("expr", "words"),
    [
        ("trigger.budget_usd >= 5000", "the budget is $5,000 or more"),
        ("blackboard.qualified == false", "the lead isn't qualified"),
        (
            "trigger.source == 'web' and trigger.amount_usd < 9.5",
            "the event's source is web and the amount is under $9.50",
        ),
        (
            "blackboard.score > 7 or blackboard.vip",
            "what the agents recorded for 'score' is over 7 or the customer is a VIP",
        ),
        ("trigger.email == null", "the event's email is empty"),
        ("not a condition", "'not a condition' is true"),
    ],
)
def test_conditions_in_words(expr: str, words: str) -> None:
    assert condition_words(expr) == words


def test_every_step_that_can_run_is_mentioned() -> None:
    for text in EXAMPLES:
        d = compile_offline(text).definition
        out = " ".join(explain(d))
        for s in d.steps:
            assert s.type != "agent" or s.goal[1:] in out, (text, s.id)


def test_a_tangled_graph_stays_short() -> None:
    """Twelve checks that each split and never meet would otherwise double the text every time."""
    steps = [
        {"id": f"c{i}", "type": "condition", "if": "trigger.x == 1", "then": f"w{i}", "else": f"c{i + 1}"}
        for i in range(12)
    ]
    waits = [{"id": f"w{i}", "type": "wait", "seconds": 60, "next": f"c{i + 1}"} for i in range(12)]
    d = flow(*steps, *waits, {"id": "c12", "type": "wait", "seconds": 60})
    assert len(explain(d)) < 3 * MAX_SENTENCES


# ---------------------------------------------------------------- the words against the path a run takes


def anything(rng: random.Random) -> WorkflowDefinition:
    """Checks and messages wired together at random, always forwards."""
    n = rng.randint(2, 8)
    steps: list[dict] = []
    for i in range(n):
        onwards = [*(f"s{j}" for j in range(i + 1, n)[:4]), "end"]
        if rng.random() < 0.5:
            then, other = rng.choice(onwards), rng.choice(onwards)
            steps.append(
                {"id": f"s{i}", "type": "condition", "if": f"trigger.c{i} == true", "then": then, "else": other}
            )
        else:
            steps.append(
                {"id": f"s{i}", "type": "notify", "channel": "email", "message": f"m{i}", "next": rng.choice(onwards)}
            )
    return flow(*steps)


def followed(sentences: list[str], facts: dict[str, bool]) -> list[str]:
    """The messages a person who follows the sentences to the letter would send."""
    sent: list[str] = []
    checks: list[list] = []  # [what is checked, whether this run gets there, the side being read]
    ended = False

    def here() -> bool:
        return not checks or (checks[-1][1] and facts[checks[-1][0]] == checks[-1][2])

    def back_to(name: str) -> None:
        while checks[-1][0] != name:
            checks.pop()

    for said in sentences:
        rest, for_all, still_going = said.removeprefix("When a new lead comes in, "), False, False
        while m := re.match(
            r"(?i)(then |otherwise, |either way, |if the run is still going, )"
            r"|(if|unless|whether or not) the event's (c\d) is yes, ",
            rest,
        ):
            rest, word = rest[m.end() :], (m[1] or m[2]).lower().strip(" ,")
            if word == "otherwise" or word == "unless":
                if m[3]:
                    back_to(m[3])
                assert checks[-1][2] is True, (said, "an 'otherwise' with no 'if'")
                checks[-1][2] = False
            elif word == "either way" or word == "whether or not":
                if m[3]:
                    back_to(m[3])
                checks.pop()
                for_all = True
            elif word == "if the run is still going":
                still_going = True
            elif word == "if":
                checks.append([m[3], here(), True])
        if for_all and not still_going:
            assert not (ended and here()), (said, "not either way: this run has ended")
        if not here() or ended:
            continue
        if rest.lower().startswith("the run ends"):
            ended = True
        elif sending := re.search(r"“(m\d)”", rest):
            sent.append(sending[1])
        else:
            assert rest.lower().startswith("it goes straight on"), said
    return sent


def test_the_sentences_agree_with_the_path_every_run_takes() -> None:
    rng = random.Random(7)
    for _ in range(1500):
        d = anything(rng)
        checks = [s.id.replace("s", "c") for s in d.steps if s.type == "condition"]
        sentences = [x for x in explain(d) if x != "When a new lead comes in."]
        assert not any("and so on" in x for x in sentences)
        for values in itertools.product([True, False], repeat=len(checks)):
            facts = dict(zip(checks, values, strict=True))
            path = preview_paths(d, [Sample(trigger=facts)]).paths[0].steps
            runs = [d.step(x).message for x in path if d.step(x).type == "notify"]
            assert followed(sentences, facts) == runs, (sentences, facts)


def test_a_check_inside_a_check_says_which_one_otherwise_means() -> None:
    vip, budget = "blackboard.vip == true", "trigger.budget_usd > 5000"
    d = flow(
        {"id": "a", "type": "condition", "if": budget, "then": "b", "else": "m3"},
        {"id": "b", "type": "condition", "if": vip, "then": "m1", "else": "m2"},
        {"id": "m1", "type": "notify", "channel": "email", "message": "one", "next": "end"},
        {"id": "m2", "type": "notify", "channel": "email", "message": "two", "next": "last"},
        {"id": "m3", "type": "notify", "channel": "email", "message": "three"},
        {"id": "last", "type": "wait", "seconds": 60},
    )
    assert explain(d) == [
        "When a new lead comes in, if the budget is over $5,000, then if the customer is a VIP, "
        "the customer is emailed: “one”.",
        "Then the run ends.",
        "Otherwise, the customer is emailed: “two”.",
        "Unless the budget is over $5,000, the customer is emailed: “three”.",
        "Whether or not the budget is over $5,000, if the run is still going, the run waits 1 minute.",
    ]


def test_steps_only_a_failure_leads_to_are_described() -> None:
    d = flow(
        {
            "id": "call",
            "type": "agent",
            "role": "sales",
            "goal": "Call them",
            "next": "end",
            "on_failure": {"then": "goto", "goto": "sorry"},
        },
        {"id": "sorry", "type": "notify", "channel": "email", "message": "Sorry"},
    )
    assert explain(d, NAMES)[1:3] == [
        "If that fails, the run jumps to 'sorry'.",
        "After a jump to 'sorry', the customer is emailed: “Sorry”.",
    ]
