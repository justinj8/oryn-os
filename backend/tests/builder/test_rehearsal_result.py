"""A rehearsal's trace, put into plain words."""

import uuid
from datetime import UTC, datetime, timedelta

from oryn.builder.rehearsal_result import Heard, read_rehearsal
from oryn.core.tenancy import Role
from oryn.workflows.dsl import WorkflowDefinition

T0 = datetime(2026, 12, 28, 14, tzinfo=UTC)
STEPS = [
    {"id": "qualify", "type": "agent", "role": "sales", "goal": "Qualify the lead"},
    {"id": "big", "type": "condition", "if": "trigger.budget_usd > 5000", "then": "ok", "else": "end"},
    {"id": "ok", "type": "approval", "description": "Send the quote", "min_role": "admin"},
    {"id": "rest", "type": "wait", "seconds": 259200},
    {"id": "thanks", "type": "notify", "channel": "email", "template": "thank_you"},
]


class Trace:
    def __init__(self) -> None:
        self.spans: list[Heard] = []

    def add(self, kind, name, data=None, *, status="ok", parent=None, input=None) -> uuid.UUID:
        sid = uuid.uuid4()
        at = T0 + timedelta(seconds=len(self.spans))
        self.spans.append(Heard(sid, parent, kind, name, status, input or data or {}, data or {}, at))
        return sid


def read(trace: Trace, *, status="completed", steps=STEPS, example=None, people=None, **kw):
    d = WorkflowDefinition.model_validate(
        {"name": "Leads", "trigger": {"event": "lead.created", "filter": kw.pop("filter", {})}, "steps": steps}
    )
    return read_rehearsal(
        d,
        trace.spans,
        status=status,
        example=example if example is not None else {"budget_usd": 8200, "email": "a@b.c"},
        names={"sales": "Maya", "scheduler": "Sam"},
        people=people if people is not None else [("Ada Park", Role.admin), ("Olu Reed", Role.owner)],
        tz="America/New_York",
        simulated=kw.pop("simulated", True),
        **kw,
    )


def failed(t: Trace, step: str, attempt: int, summary: str, **policy) -> None:
    data = {"step": step, "attempt": attempt, "summary": summary, "policy": {"retries": 0, "goto": None, **policy}}
    t.add("decision", f"{step} failed (attempt {attempt}): {summary}", data, status="error")


def full() -> Trace:
    t = Trace()
    maya = t.add("agent", "Maya · qualify", {"status": "handoff", "summary": "Handed off to Sam"})
    t.add("tool_call", "crm.find_contact", {"found": False, "contact": None}, parent=maya, input={"email": "a@b.c"})
    asked = {"min_role": "operator", "tool": "crm.apply_discount", "decision": "approved"}
    t.add(
        "decision",
        "practice: would ask an operator to approve crm.apply_discount (a discount of 15% is over the 10% limit)",
        {**asked, "reasons": ["a discount of 15% is over the 10% limit"]},
        parent=maya,
        input={"deal_id": "x", "discount_pct": 15},
    )
    t.add(
        "tool_call", "crm.apply_discount", {"practice": True}, parent=maya, input={"deal_id": "x", "discount_pct": 15}
    )
    t.add("handoff", "sales → scheduler", {"goal": "Book a visit"})
    sam = t.add(
        "agent", "Sam · qualify.h1", {"status": "finished", "summary": "Booked it."}, input={"goal": "Book a visit"}
    )
    slot = {"title": "Visit", "starts_at": "2026-12-29T14:00:00Z", "ends_at": "2026-12-29T14:30:00Z"}
    t.add("tool_call", "calendar.book", {"practice": True, **slot}, parent=sam, input=slot)
    seen = {"step": "big", "result": True, "went": "ok", "facts": {"trigger.budget_usd": 8200}}
    t.add("decision", "big: trigger.budget_usd > 5000 → ok", seen)
    gate = {"step": "ok", "kind": "gate", "min_role": "admin", "description": "Send the quote", "reasons": []}
    t.add("decision", "practice: would ask an admin: Send the quote", {**gate, "decision": "approved"})
    t.add("wait", "practice: would wait 3 days", {"step": "rest", "seconds": 259200})
    mail = {"channel": "email", "to": ["a@b.c"], "subject": "Thank you!", "body": "Hi"}
    t.add("notify", "practice: would email a@b.c", {"step": "thanks", **mail})
    return t


def lines(step) -> list[str]:
    return [x.text for x in step.lines]


def test_every_kind_of_step_in_plain_words():
    r = read(full())
    assert [s.status for s in r.steps] == ["done"] * 5
    qualify, big, ok, rest, thanks = r.steps
    assert qualify.title == "Maya: Qualify the lead"
    assert lines(qualify) == [
        "Looked for the customer in your contacts: not there yet.",
        "Would first ask a manager whether to take 15% off the deal, because a discount of 15% is over the 10% limit. "
        "In this rehearsal they say yes.",
        "Would take 15% off the deal.",
        "Took over from Maya: Book a visit.",
        "Would book “Visit” for Tue Dec 29, 9:00 AM.",
        "Would report back: “Booked it”.",
    ]
    assert [x.who for x in qualify.lines][-1] == "Sam"
    assert big.title == "Check whether the budget is over $5,000"
    assert lines(big) == ["Yes: the budget is $8,200.", "So it went on to “Ask an admin: Send the quote”."]
    assert lines(ok) == [
        "Would ask an admin or above: “Send the quote”. Here that's Ada Park or Olu Reed.",
        "In this rehearsal they say yes, so it goes on.",
    ]
    assert lines(rest) == ["Would wait 3 days. Skipped here."]
    assert lines(thanks) == ["Would email a@b.c."]
    assert thanks.lines[0].message.body == "Hi" and thanks.lines[0].message.subject == "Thank you!"
    assert r.problems == [] and r.ending == "It ran to the end."


def test_it_says_what_a_rehearsal_cant_tell():
    said = " ".join(read(full()).cannot_tell)
    for part in ("What a real customer", "an admin would really decide", "3 days", "next time", "offline model"):
        assert part in said, part
    only_wait = Trace()
    only_wait.add("wait", "practice: would wait 3 days", {"step": "rest", "seconds": 259200})
    said = " ".join(read(only_wait, steps=[STEPS[3]], simulated=False).cannot_tell)
    assert "customer would" not in said and "offline" not in said


def test_live_while_it_runs():
    t = Trace()
    t.add("agent", "Maya · qualify", {}, status="running")
    r = read(t, status="running")
    assert [s.status for s in r.steps] == ["running", "waiting", "waiting", "waiting", "waiting"]
    assert r.ending == "" and r.problems == []
    assert [s.status for s in read(Trace(), status="running").steps] == ["waiting"] * 5


def test_a_no_ends_it_there_and_the_rest_isnt_reached():
    t = Trace()
    gate = {"step": "ok", "kind": "gate", "min_role": "admin", "description": "Send the quote", "decision": "declined"}
    t.add("decision", "practice: would ask an admin: Send the quote", gate)
    r = read(t, steps=STEPS[2:])
    assert lines(r.steps[0])[-1] == "In this rehearsal they say no, so the run ends here."
    assert [s.status for s in r.steps] == ["done", "not_reached", "not_reached"]
    assert r.ending == "It ended at “Ask an admin: Send the quote”, because the answer was no."


def test_problems_come_with_where_they_happened():
    t = Trace()
    failed(t, "qualify", 1, "Escalated: no availability", then="skip", retries=1)
    failed(t, "qualify", 2, "Escalated: no availability", then="skip", retries=1)
    seen = {"step": "big", "result": False, "went": "end", "facts": {"trigger.budget_usd": None}}
    t.add("decision", "big: …", seen)
    r = read(t, example={"name": "Al"}, filter={"source": "web"})
    assert r.steps[0].status == "problem"
    assert lines(r.steps[0]) == [
        "Couldn't finish: no availability.",
        "Tried again, as the step says.",
        "Couldn't finish: no availability.",
        "Skipped the step and went on, as it says to when it fails.",
    ]
    assert lines(r.steps[1]) == [
        "No: the example has no budget.",
        "So the run ended there.",
        "The example has no budget, so this check couldn't really tell.",
    ]
    assert [(p.step_id, p.text) for p in r.problems] == [
        (None, "This example wouldn't have started the workflow: it only starts when source is web."),
        ("qualify", "Couldn't finish: no availability."),
        ("big", "The example has no budget, so this check couldn't really tell."),
    ]


def test_a_request_nobody_could_answer_is_a_problem():
    t = Trace()
    gate = {"step": "ok", "kind": "gate", "min_role": "admin", "description": "Send the quote", "decision": "approved"}
    t.add("decision", "practice: would ask an admin: Send the quote", gate)
    r = read(t, steps=STEPS[2:3], people=[("Vi", Role.viewer), ("Op", Role.operator)])
    assert (
        r.problems[0].text
        == "Nobody here is an admin or above, so in a real run this would wait and then be turned down."
    )


def test_a_failed_step_that_asks_and_a_limit_that_stops():
    t = Trace()
    failed(t, "qualify", 1, "x", then="ask")
    ask = {"step": "qualify", "kind": "failure", "min_role": "operator", "description": "Maya couldn't", "options": []}
    t.add("decision", "practice: would ask a manager: Maya couldn't", {**ask, "decision": "skip"})
    budget = {
        "step": "again",
        "kind": "budget",
        "min_role": "operator",
        "description": "It has spent $2",
        "decision": "stop",
    }
    t.add("decision", "practice: would ask a manager: It has spent $2", budget)
    again = {**STEPS[0], "id": "again"}
    r = read(t, steps=[STEPS[0], again], status="escalated", people=[("Op", Role.operator)])
    assert lines(r.steps[0])[1:] == [
        "Would ask a manager or above what to do: try again, skip it or stop. Here that's Op.",
        "In this rehearsal they say to skip it, so it goes on.",
    ]
    assert r.steps[1].status == "problem"
    assert lines(r.steps[1]) == [
        "Reached the workflow's own cost limit. In a real run a manager would be asked whether to spend more; "
        "a rehearsal stops here."
    ]
    assert r.ending == "It stopped before the end."


def test_questions_messages_and_memories():
    t = Trace()
    a = t.add("agent", "Maya · qualify", {"status": "finished", "summary": "Done"})
    t.add(
        "decision",
        "practice: would ask a person: Which visit?",
        {"options": []},
        parent=a,
        input={"question": "Which visit?"},
    )
    t.add("decision", "practice: would remember", {"fact": "Likes mornings"}, parent=a)
    text = {"to": "+1555", "body": "Hello"}
    t.add("tool_call", "messaging.send_sms", {"practice": True}, parent=a, input=text)
    t.add("tool_call", "docs.search", {"error": "timeout"}, parent=a, status="error", input={"query": "x"})
    r = read(t, steps=STEPS[:1])
    assert lines(r.steps[0]) == [
        "Would ask your team: “Which visit?” Nobody answers in a rehearsal, so it went on without an answer.",
        "Would remember about the customer: “Likes mornings”.",
        "Would text +1555.",
        "Searched your documents: that didn't work (timeout).",
        "Would report back: “Done”.",
    ]
    assert r.steps[0].lines[2].message.body == "Hello"
    assert r.steps[0].lines[2].would is True and r.steps[0].lines[3].would is False


def test_a_rehearsal_that_never_got_going():
    r = read(Trace(), status="failed")
    assert r.ending == "It never started. Try again in a minute."
    assert [s.status for s in r.steps] == ["not_reached"] * 5


def test_a_step_the_handoff_already_did_is_done_not_missed():
    t = Trace()
    sam = t.add("agent", "Sam · qualify.h1", {"status": "finished", "summary": "Booked it."}, input={"goal": "Book"})
    t.add("tool_call", "crm.add_note", {"practice": True}, parent=sam, input={"text": "Likes mornings."})
    t.add("decision", "book: scheduler already handled via handoff — skipped")
    r = read(t, steps=[STEPS[0], {"id": "book", "type": "agent", "role": "scheduler", "goal": "Book a visit"}])
    assert r.steps[1].status == "done"
    assert lines(r.steps[1]) == ["Nothing left to do: Sam already did this after the hand-off."]
    assert "Would add a note to the contact: “Likes mornings”." in lines(r.steps[0])


def test_a_message_to_the_team_isnt_a_question_about_customers():
    steps = [{"id": "n", "type": "notify", "channel": "email", "to": "role:owner", "message": "Hi"}]
    t = Trace()
    t.add("notify", "practice: would email o@w.c", {"step": "n", "channel": "email", "to": ["o@w.c"], "body": "Hi"})
    said = read(t, steps=steps, example={"email": "a@b.c"}).cannot_tell
    assert said == ["Whether a message would really reach the people it's for."]


def test_it_says_a_real_run_would_wait_for_a_paused_agent():
    t = Trace()
    t.add("agent", "Maya · qualify", status="ok")
    [problem] = read(t, steps=[STEPS[0]], paused=["Maya"]).problems
    assert problem.step_id is None
    assert problem.text == "Maya is paused, so a real run would wait for Maya to be resumed."
