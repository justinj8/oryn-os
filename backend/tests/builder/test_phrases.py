"""What people actually type, and what the offline compiler makes of it.

The rule under test: every part of a sentence is either in the workflow or in ``left_out``."""

import time

import pytest

from oryn.builder.grammar import DraftResult, compile_offline
from oryn.scheduling.cadence import describe

TEAM = [("sales", "Sales"), ("support", "Support"), ("scheduler", "Scheduler"), ("reporting", "Reporting")]
ME = "dana@northwind.test"
LEAD = "When a new lead arrives, "
TICKET = "When a new ticket comes in, have the support agent answer. "


def draft(text: str) -> DraftResult:
    return compile_offline(text, TEAM, ME)


def steps(text: str) -> list[str]:
    """Each step in a few words, for the tests that care about what was drafted and in what order."""
    r = draft(text)
    assert r.definition is not None and r.errors == [], (text, r.errors, r.left_out)
    out = []
    for s in r.definition.model_dump(mode="json", by_alias=True)["steps"]:
        match s["type"]:
            case "agent":
                out.append(f"{s['role']}: {s['goal']}")
            case "wait":
                out.append(f"wait {s['seconds']}")
            case "notify":
                out.append(f"{s['channel']} {s['to'] or 'customer'}: {s.get('message') or s['template']}")
            case "approval":
                out.append(f"{s['min_role']}: {s['description']}")
            case "condition":
                out.append(f"if {s['if']} → {s['then']} | {s['else']}")
            case "parallel":
                out.append(" + ".join(f"{b['role']}: {b['goal']}" for b in s["branches"]))
    return out


def left_out(text: str) -> list[str]:
    return [x.text for x in draft(text).left_out]


# ---------------------------------------------------------------- when it runs


@pytest.mark.parametrize(
    ("words", "means"),
    [
        ("Every Tuesday", "Every Tuesday at 09:00"),
        ("Every Friday at 4pm", "Every Friday at 16:00"),
        ("Every Monday and Thursday", "Mondays and Thursdays at 09:00"),
        ("Every Monday morning", "Every Monday at 09:00"),
        ("On Mondays at 9:30", "Every Monday at 09:30"),
        ("Every weekday", "Weekdays at 08:00"),
        ("Every Friday afternoon at 4:30", "Every Friday at 16:30"),
        ("Every evening at 7", "Every day at 19:00"),
        ("Every evening at 6:30", "Every day at 18:30"),
        ("Every morning at 6:30", "Every day at 06:30"),
        ("Every morning at 7", "Every day at 07:00"),
        ("Every night at 11", "Every day at 23:00"),
        ("Every night at 12", "Every day at 00:00"),
        ("Every night at 2", "Every day at 02:00"),
        ("Every day at 7 in the evening", "Every day at 19:00"),
        ("Every day at 9 at night", "Every day at 21:00"),
        ("Every Monday afternoon at 12:15", "Every Monday at 12:15"),
        ("At 7 every evening", "Every day at 19:00"),
        ("Every evening at 21:00", "Every day at 21:00"),
        ("Every day at 04:30", "Every day at 04:30"),
        ("Every night at 7am", "Every day at 07:00"),
        ("Every weekday at 7:30am", "Weekdays at 07:30"),
        ("Every weekend at noon", "Weekends at 12:00"),
        ("Every morning", "Every day at 08:00"),
        ("Every day at 9 a.m.", "Every day at 09:00"),
        ("Every day at 9am and 5pm", "Every day at 09:00 and 17:00"),
        ("At 4pm every Friday", "Every Friday at 16:00"),
        ("Every month", "Monthly on the 1st at 09:00"),
        ("Every month on the 15th at 10am", "Monthly on the 15th at 10:00"),
        ("On the first of the month", "Monthly on the 1st at 09:00"),
        ("On the last day of every month at 5pm", "Monthly on the last day at 17:00"),
        ("Every 2 hours", "Every 2 hours"),
        ("Every other week", "Every 2 weeks"),
        ("Every week", "Every Monday at 09:00"),
    ],
)
def test_a_timetable_runs_when_it_says(words: str, means: str) -> None:
    r = draft(f"{words}, have the reporting agent send the weekly KPI report to the owner.")
    assert r.errors == [] and r.left_out == [] and r.definition is not None
    assert r.definition.trigger.cadence is not None and describe(r.definition.trigger.cadence) == means


@pytest.mark.parametrize("said", ["at 4", "at 4:30", "at 25:00", "at 9 and 5pm"])
def test_a_time_it_cannot_read_is_left_out_and_said(said: str) -> None:
    r = draft(f"Every Friday {said}, have the reporting agent send the report.")
    assert [x.text for x in r.left_out] == [said] and "at 4pm" in r.left_out[0].reason
    assert "it runs at 09:00" in r.left_out[0].reason


def test_a_time_that_does_not_fit_the_part_of_the_day_is_left_out() -> None:
    r = draft("Every Friday evening at 2, have the reporting agent send the report.")
    assert [x.text for x in r.left_out] == ["at 2"] and "it runs at 18:00" in r.left_out[0].reason


def test_a_time_on_a_repeat_is_left_out_in_your_words() -> None:
    r = draft("Every other day at 8, have the reporting agent send the report.")
    assert [x.text for x in r.left_out] == ["at 8"] and "counts from when you save it" in r.left_out[0].reason


@pytest.mark.parametrize(
    ("words", "event"),
    [
        ("When a customer texts us", "message.received"),
        ("When we get a new lead", "lead.created"),
        ("When someone calls", "call.received"),
        ("When an invoice becomes overdue", "invoice.overdue"),
    ],
)
def test_other_ways_to_say_when_it_starts(words: str, event: str) -> None:
    r = draft(f"{words}, have the support agent answer.")
    assert r.definition is not None and r.definition.trigger.event == event and r.left_out == []


def test_a_new_invoice_is_not_an_overdue_one() -> None:
    r = draft("When a new invoice is created, email them a thank you.")
    assert r.definition is None and "when an invoice is overdue" in r.errors[0]


def test_words_that_narrow_the_start_are_kept_or_said() -> None:
    assert steps("When a lead comes in and the budget is over $10,000, have the sales agent propose a quote.") == [
        "if trigger.budget_usd > 10000 → sales | end",
        "sales: Propose a quote",
    ]
    assert left_out("When a new lead arrives from our website, have the sales agent qualify it.") == [
        "from our website"
    ]
    assert left_out("When an invoice is more than 30 days overdue, have the ops agent chase it.") == [
        "more than 30 days"
    ]


def test_a_second_trigger_is_never_mixed_into_the_first_workflow() -> None:
    text = "When an invoice is overdue, email them a payment reminder. When a new lead arrives, wait 1 day. Email them."
    assert steps(text) == ["email customer: payment_reminder"]
    assert left_out(text) == ["When a new lead arrives, wait 1 day. Email them"]


# ---------------------------------------------------------------- messages


@pytest.mark.parametrize(
    ("words", "means"),
    [
        ("email the owner a summary", "email role:owner: team_update"),
        ("let the owner know", "email role:owner: team_update"),
        ("text the owner a heads up", "sms role:owner: team_update"),
        ("email the managers a summary", "email role:operator: team_update"),
        ("email me a summary", f"email {ME}: team_update"),
        ("send a summary to sam@example.com", "email sam@example.com: team_update"),
        ("tell the owner that a big lead came in", "email role:owner: A big lead came in."),
        ("send them a text saying we got your request", "sms customer: We got your request"),
        ('text them "Got it. We\'ll call today."', "sms customer: Got it. We'll call today."),
        (
            "send them an email saying thanks for contacting us, we'll call you today",
            "email customer: Thanks for contacting us, we'll call you today",
        ),
        ("send a thank you email to the customer", "email customer: thank_you"),
        ("text the customer a follow-up", "sms customer: follow_up"),
    ],
)
def test_a_message_goes_to_who_and_says_what_was_asked(words: str, means: str) -> None:
    assert steps(LEAD + words) == [means]
    assert left_out(LEAD + words) == []


@pytest.mark.parametrize(
    "words",
    [
        "send them a contract to sign",
        "send them a text",
        "email them a summary",
        "email the owner a follow up",
        "send the sales team an email",
        "email the owner and the admin a summary",
        "text them an appointment reminder the day before",
        "text them a follow up if they haven't replied",
    ],
)
def test_a_message_it_cannot_send_as_asked_is_left_out_whole(words: str) -> None:
    text = f"{LEAD}have the sales agent qualify the lead. {words}."
    assert steps(text) == ["sales: Qualify the lead"]
    assert left_out(text) == [words]


def test_words_a_ready_made_message_wont_say_are_listed() -> None:
    assert left_out(LEAD + "email them a nurture email with our price list.") == ["with our price list"]


def test_what_follows_a_quoted_message_is_read_like_anything_else() -> None:
    for after in ("Wait 2 days. Text them a follow up.", "wait 2 days, then text them a follow up."):
        for words in ('"Thanks!"', '"Thanks"', '"Did we get it right?"'):
            got = steps(f"{LEAD}text them {words} {after}")
            assert got[1:] == ["wait 172800", "sms customer: follow_up"], (words, after)
    r = draft(LEAD + 'text them "Thanks!" Ask the owner before offering discounts over 5%. Have sales send a quote.')
    assert r.definition is not None and r.left_out == []
    assert r.definition.policies.approval.discount_role == "owner"
    assert steps(LEAD + 'if the budget is over $5,000, text them "Thanks!" and email the owner a summary.') == [
        "if trigger.budget_usd > 5000 → notify_sms | end",
        "sms customer: Thanks!",
        "email role:owner: team_update",
    ]


@pytest.mark.parametrize(
    "words",
    [
        'text them "Your visit is tomorrow" the day before the visit',
        'text them "Are you still there?" after they stop answering',
        'text them tomorrow saying "Hello"',
        'email the owner "New lead" but only on weekdays',
        'email the owner and the admin "New lead"',
        'text Bob "New lead"',
        'text our clients "New lead"',
    ],
)
def test_a_quoted_message_it_cannot_time_or_address_is_left_out_whole(words: str) -> None:
    r = draft(f"{LEAD}have the sales agent qualify the lead. {words}.")
    assert r.definition is not None and [s.type for s in r.definition.steps] == ["agent"]
    assert len(r.left_out) == 1 and r.left_out[0].text.startswith(words.split('"')[0].removesuffix("saying ").strip())


def test_words_after_a_quoted_message_that_change_nothing_are_listed() -> None:
    text = LEAD + 'text the new lead "We got it" with our price list.'
    assert steps(text) == ["sms customer: We got it"]
    assert left_out(text) == ["with our price list"]
    for words in ('send them a booking confirmation saying "See you soon"', 'text them back "See you soon"'):
        assert left_out(f"{LEAD}{words}.") == []


def test_unquoted_words_stop_where_the_next_step_starts() -> None:
    thanks = "sms customer: Thanks for reaching out"
    say = LEAD + "text them saying thanks for reaching out"
    assert steps(f"{say} and email the owner a summary.") == [thanks, "email role:owner: team_update"]
    assert steps(f"{say}, wait 2 days, and email them a follow up.") == [
        thanks,
        "wait 172800",
        "email customer: follow_up",
    ]
    assert steps(f"{say} and email the owner saying a lead came in.")[1] == "email role:owner: A lead came in."
    assert steps(f"{say} if the budget is over $5,000.") == ["if trigger.budget_usd > 5000 → notify_sms | end", thanks]
    assert left_out(f"{say} and send them a contract.") == ["send them a contract"]


@pytest.mark.parametrize(
    "words",
    [
        "thanks for contacting us, we'll call you today",
        "we got your request and will call within 2 hours",
        "thanks for writing, email us any time and ask for Sam",
        "we're on it, and if you need anything, let us know",
        "your visit is in 2 days",
    ],
)
def test_unquoted_words_that_only_talk_to_the_customer_stay_whole(words: str) -> None:
    text = f"{LEAD}text them saying {words}."
    assert steps(text) == [f"sms customer: {words[0].upper()}{words[1:]}."] and left_out(text) == []


@pytest.mark.parametrize(
    ("words", "doubt"),
    [
        ("we'll look into it and email the owner a summary", "email the owner a summary"),
        ("are you still interested 3 days later", "3 days later"),
    ],
)
def test_words_that_could_be_the_message_or_a_step_are_said(words: str, doubt: str) -> None:
    r = draft(f"{LEAD}text them saying {words}.")
    assert [x.text for x in r.left_out] == [doubt] and "part of the message" in r.left_out[0].reason


# ---------------------------------------------------------------- waits, rules and approvals


@pytest.mark.parametrize("words", ["wait 6 weeks", "wait 45 days", "wait 0 days", "wait 2 business days"])
def test_a_wait_it_cannot_do_says_what_happens_without_it(words: str) -> None:
    r = draft(f"{LEAD}{words}, then email them a follow up.")
    assert r.errors == [] and [x.text for x in r.left_out] == [words]
    assert r.left_out[0].reason.endswith("Without it, 'email them a follow up' happens straight away.")


@pytest.mark.parametrize(
    ("words", "seconds"),
    [("wait two days", 172800), ("wait a week", 604800), ("wait 90 minutes", 5400), ("wait half an hour", 1800)],
)
def test_waits_in_words(words: str, seconds: int) -> None:
    assert steps(f"{LEAD}{words}, then text them a follow up.")[0] == f"wait {seconds}"


@pytest.mark.parametrize("words", ["After 2 days, text them a follow up", "Text them a follow up in 2 days"])
def test_a_delay_said_another_way(words: str) -> None:
    assert steps(f"{LEAD}{words}.") == ["wait 172800", "sms customer: follow_up"]


@pytest.mark.parametrize("words", ["email them to ask how it went", "email them asking how things are going"])
def test_asking_how_it_went_is_a_follow_up(words: str) -> None:
    assert steps(f"{TICKET}Then wait 1 day and {words}.")[1:] == ["wait 86400", "email customer: follow_up"]
    assert steps(f"{TICKET}Then wait 1 day and {words.replace('email', 'text')}.")[2] == "sms customer: follow_up"
    for other in ("check in with them", "follow up with them", "check in with the customer by email"):
        assert steps(f"{TICKET}Wait 1 day, then {other}.")[1:] == ["wait 86400", "email customer: follow_up"]
    assert steps(f"{TICKET}Wait 1 day and check in with them by text.")[2] == "sms customer: follow_up"


def test_no_limit_of_zero_dollars() -> None:
    assert left_out(LEAD + "have the sales agent qualify it. Spend at most $0 per run.") == ["Spend at most $0 per run"]


@pytest.mark.parametrize(
    ("words", "policy"),
    [
        ("Ask an owner before issuing refunds over $250", {"refund_usd_over": 250, "refund_role": "owner"}),
        ("Ask a manager before issuing refunds over $250", {"refund_usd_over": 250}),
        ("Ask the owner before offering discounts over 5%", {"discount_pct_over": 5, "discount_role": "owner"}),
        ("Ask a manager before offering any discounts", {"discount_pct_over": 0}),
        ("Never issue refunds over $1k without asking an admin", {"refund_usd_over": 1000, "refund_role": "admin"}),
        ("Ask a manager before issuing refunds of $100 or more", {"refund_usd_over": 99.99}),
        (
            "Ask a manager before issuing refunds over $50. Ask an admin before issuing refunds over $400",
            {"refund_usd_over": 50, "admin_refund_usd_over": 400},
        ),
    ],
)
def test_who_decides_a_discount_or_refund_is_kept(words: str, policy: dict) -> None:
    r = draft(f"{TICKET}{words}.")
    assert r.definition is not None and r.left_out == []
    defaults = {"discount_pct_over": 10, "refund_usd_over": 200, "admin_refund_usd_over": 500}
    got = r.definition.policies.approval.model_dump(mode="json")
    assert {k: v for k, v in got.items() if v != defaults.get(k, 5000)} == policy


ROLE_KEY = {"manager": None, "admin": "admin", "owner": "owner"}


@pytest.mark.parametrize("who", ["manager", "admin", "owner"])
@pytest.mark.parametrize(
    ("kind", "line"),
    [("refunds", "over $50"), ("discounts", "over 5%"), ("refunds", "of $50.01 or more"), ("discounts", "above 5%")],
)
def test_every_way_of_asking_for_a_yes_on_money_is_the_rule(who: str, kind: str, line: str) -> None:
    giving = "issuing" if kind == "refunds" else "offering"
    a = "an" if who != "manager" else "a"
    said = (
        f"Ask {a} {who} before {kind} {line}",
        f"Ask {a} {who} before {giving} {kind} {line}",
        f"Check with the {who} before giving anyone {kind} {line}",
        f"The {who} must approve {kind} {line}",
        f"Have {a} {who} approve any {kind} {line}",
        f"Get the {who}'s approval for {kind} {line}",
        f"Get approval from the {who} for {kind} {line}",
        f"Ask the {who} for permission to give {kind} {line}",
        f"{kind.title()} {line} need the {who}'s approval",
        f"{kind.title()} {line} must be approved by {a} {who}",
        f"Don't offer {kind} {line} without asking the {who}",
        f"Only give {kind} {line} with the {who}'s approval",
        f"No {kind} {line} without the {who}'s approval",
        f"Before giving {kind} {line}, ask the {who}",
    )
    for words in said:
        r = draft(f"{TICKET}{words}. Email the owner a summary.")
        assert r.definition is not None and r.left_out == [], (words, r.left_out)
        assert [s.type for s in r.definition.steps] == ["agent", "notify"], words
        got = r.definition.policies.approval
        over, role = (got.refund_usd_over, got.refund_role)
        if kind == "discounts":
            over, role = got.discount_pct_over, got.discount_role
        assert (over, role) == (50 if kind == "refunds" else 5, ROLE_KEY[who]), words


@pytest.mark.parametrize(
    ("words", "policy"),
    [
        ("Ask the owner before refunding more than $100", {"refund_usd_over": 100, "refund_role": "owner"}),
        ("The owner must approve any refund", {"refund_usd_over": 0, "refund_role": "owner"}),
        ("Ask an admin before refunding anyone", {"refund_usd_over": 0, "refund_role": "admin"}),
        ("Get approval before issuing refunds over $75", {"refund_usd_over": 75}),
        (
            "Ask the owner before issuing refunds over $50 or discounts over 5%",
            {"refund_usd_over": 50, "refund_role": "owner", "discount_pct_over": 5, "discount_role": "owner"},
        ),
    ],
)
def test_other_ways_of_saying_which_refunds(words: str, policy: dict) -> None:
    test_who_decides_a_discount_or_refund_is_kept(words, policy)


@pytest.mark.parametrize(
    "words",
    [
        "Ask the owner before issuing refunds to new customers",
        "Ask the owner before issuing refunds under $50",
        "The owner must approve refunds between $50 and $100",
        "Get the owner's approval for a 20% discount",
        "Ask a manager before offering discounts over 10% and the owner over 25%",
    ],
)
def test_a_rule_on_money_it_cannot_read_is_never_a_step(words: str) -> None:
    r = draft(f"{TICKET}{words}.")
    assert r.definition is not None and [s.type for s in r.definition.steps] == ["agent"]
    assert [x.text for x in r.left_out] == [words]
    assert "Say it like 'ask" in r.left_out[0].reason and "Without it" in r.left_out[0].reason


def test_a_rule_on_money_inside_a_goal_is_the_rule_too() -> None:
    lead = "When a new ticket comes in, have the support agent "
    for goal in (
        "answer and never issue refunds over $50 without asking the owner",
        "answer, but ask the owner before issuing refunds over $50",
    ):
        r = draft(f"{lead}{goal}.")
        assert r.definition is not None and r.left_out == []
        assert [s.goal for s in r.definition.steps] == ["Answer"]
        assert (r.definition.policies.approval.refund_usd_over, r.definition.policies.approval.refund_role) == (
            50,
            "owner",
        )
    r = draft(f"{lead}issue refunds over $50 only if the owner approves.")
    assert r.definition is not None and r.definition.policies.approval.refund_role == "owner" and r.left_out == []


def test_a_rule_inside_an_if_is_left_out_rather_than_applied_to_everyone() -> None:
    text = TICKET + "If the customer is a VIP, get a manager's approval before issuing a refund."
    assert steps(text) == ["support: Answer"]
    assert left_out(text) == ["get a manager's approval before issuing a refund"]


@pytest.mark.parametrize(
    ("words", "means"),
    [
        ("get approval from the owner", "owner: Owner approval"),
        ("get a manager's approval before sending it", "operator: Manager approval before sending it"),
        ("ask the owner to approve the quote", "owner: Owner approval for the quote"),
        ("the owner must approve the quote", "owner: Owner approval for the quote"),
        ("require admin approval", "admin: Admin approval"),
    ],
)
def test_who_approves_is_kept(words: str, means: str) -> None:
    assert steps(f"{LEAD}{words}, then have the sales agent send a quote.") == [means, "sales: Send a quote"]


@pytest.mark.parametrize("who", ["Dana's", "a supervisor's", "my"])
def test_an_approval_by_one_person_is_left_out_loudly(who: str) -> None:
    r = draft(f"{LEAD}get {who} approval, then have the sales agent send a quote.")
    assert [x.text for x in r.left_out] == [f"get {who} approval"]
    assert "go to a role" in r.left_out[0].reason and "happens straight away" in r.left_out[0].reason


def test_an_approval_comes_before_the_work_it_is_about() -> None:
    quote = LEAD + "have the sales agent send a quote"
    before = ["owner: Owner approval before sending it", "sales: Send a quote"]
    assert steps(f"{quote}. Get the owner's approval before sending it.") == before
    assert steps(f"{quote}, but get the owner's approval first.") == ["owner: Owner approval", "sales: Send a quote"]
    assert steps(f"{quote} after a manager approves.") == ["operator: Manager approval to send a quote", before[1]]
    assert steps(f"{quote} only with the owner's approval.") == ["owner: Owner approval to send a quote", before[1]]
    assert steps(LEAD + 'text them "Hi". Ask a manager before texting them. Email the owner a summary.') == [
        "operator: Manager approval before texting them",
        "sms customer: Hi",
        "email role:owner: team_update",
    ]
    assert steps(
        LEAD + "if the budget is over $5,000, have the sales agent send a quote, but ask the owner first."
    ) == [
        "if trigger.budget_usd > 5000 → approval | end",
        "owner: Owner approval",
        "sales: Send a quote",
    ]


def test_a_yes_can_go_in_front_of_a_wait_or_another_yes() -> None:
    qualify = "sales: Qualify the lead"
    wait = "wait 172800"
    assert steps(LEAD + "wait 2 days, but ask the owner first.") == ["owner: Owner approval", wait]
    asked = steps(LEAD + "have the sales agent qualify the lead, wait 2 days, but ask the owner first.")
    assert asked == [qualify, "owner: Owner approval", wait]
    twice = steps(LEAD + "get a manager's approval, but ask the owner first.")
    assert twice == ["owner: Owner approval", "operator: Manager approval"]
    inside = steps(LEAD + "if the budget is over $5,000, wait 2 days, but ask the owner first.")
    assert inside[1:] == ["owner: Owner approval", wait]


def test_an_if_after_the_work_is_only_blamed_when_it_is_the_problem() -> None:
    def why(words: str) -> str:
        (x,) = draft(LEAD + "have the sales agent qualify the lead. " + words).left_out
        return x.reason

    assert "condition" not in why("Email us if the budget is over $5,000.")
    assert "covers every run" in why("Spend at most $1 per run if the budget is over $5,000.")
    assert "Didn't understand the condition 'the moon is full'" in why("Email the owner if the moon is full.")


@pytest.mark.parametrize(
    "words",
    [
        "have the sales agent qualify the lead and send a quote. Get a manager's approval before sending the quote",
        "have the sales agent look up the price and email it. Ask a manager before emailing them",
        "have the sales agent qualify the lead and send a quote. The owner must approve the quote",
        "have the sales agent propose a quote. Get a manager's approval for the quote",
        "have the sales agent send a quote. Wait 1 day. Get a manager's approval before sending the quote",
        "if the budget is over $5,000, have the sales agent send a quote. Ask the owner before sending quotes",
        "have the sales agent and the support agent call them at the same time. Ask a manager before calling them",
    ],
)
def test_an_approval_that_would_come_too_late_is_left_out_with_what_to_do(words: str) -> None:
    r = draft(f"{LEAD}{words}. Email the owner a summary.")
    assert r.definition is not None and "approval" not in [s.type for s in r.definition.steps]
    assert [x.text for x in r.left_out] == [words.split(". ")[-1]]
    assert "too late" in r.left_out[0].reason and "Split that step" in r.left_out[0].reason


def test_an_approval_after_the_work_is_only_prepared_stays_where_it_is() -> None:
    for goal, ask in (
        ("write a quote", "get the owner's approval for the quote"),
        ("draft an email", "ask the owner before sending it"),
        ("qualify the lead", "get the owner's approval for the lead"),
        ("draft a reply, don't send it", "get the owner's approval before sending it"),
        ("answer their questions", "get the owner's approval before booking a visit"),
    ):
        r = draft(f"{LEAD}have the sales agent {goal}. {ask}. Have the scheduling agent call them.")
        assert r.definition is not None and r.left_out == [], (goal, r.left_out)
        assert [s.type for s in r.definition.steps] == ["agent", "approval", "agent"], goal


def test_an_approval_step_that_names_an_amount_says_it_asks_every_time() -> None:
    r = draft(LEAD + "have the sales agent send a quote. The owner must approve quotes over $5,000.")
    assert r.definition is not None and [s.type for s in r.definition.steps] == ["approval", "agent"]
    assert [x.text for x in r.left_out] == ["over $5000"] and "every time" in r.left_out[0].reason


@pytest.mark.parametrize(
    ("goal", "advice"),
    [
        ("draft a reply and only send it once a manager says yes", "only send it once a manager says yes"),
        ("qualify the lead and send a quote after the owner approves", "send a quote after the owner approves"),
        ("send them a quote if my boss is ok with it and call them", "Send them a quote if my boss is ok with it"),
        ("call them, and ask me before promising a date", "ask me before promising a date"),
        ("give refunds up to $50 and ask a manager for anything over that", "ask a manager for anything over that"),
        ("send a quote once approved", "Send a quote once approved"),
        ("tell them the owner will call back", None),
        ("ask the owner what to do", None),
    ],
)
def test_an_approval_only_mentioned_in_a_goal_is_said(goal: str, advice: str | None) -> None:
    r = draft(f"{LEAD}have the sales agent {goal}.")
    assert r.definition is not None and len(r.definition.steps) == 1
    assert [x.text for x in r.left_out] == ([advice] if advice else [])
    assert all("doesn't stop" in x.reason for x in r.left_out)


# ---------------------------------------------------------------- sentences with several parts


def test_two_agents_in_one_sentence_are_two_steps() -> None:
    assert steps(LEAD + "have the sales agent qualify the lead and have the scheduling agent book a visit.") == [
        "sales: Qualify the lead",
        "scheduler: Book a visit",
    ]


def test_an_approval_hidden_in_a_goal_is_a_step() -> None:
    assert steps(
        "When a new ticket comes in, have the support agent draft a reply and get a manager's approval before sending."
    ) == ["support: Draft a reply", "operator: Manager approval before sending"]


def test_a_goal_with_and_in_it_stays_whole() -> None:
    assert steps(LEAD + "have the sales agent qualify the lead, call them, and send them a quote.") == [
        "sales: Qualify the lead, call them, and send them a quote"
    ]


def test_two_agents_at_the_same_time() -> None:
    assert steps(LEAD + "have the sales agent and the support agent work on it at the same time.") == [
        "sales: Work on it + support: Work on it"
    ]


def test_agents_can_be_named_without_the_word_agent() -> None:
    assert steps(LEAD + "have sales qualify the lead, then have scheduling book a visit.") == [
        "sales: Qualify the lead",
        "scheduler: Book a visit",
    ]
    assert left_out(LEAD + "have our sales rep call them. Wait 1 day.") == ["have our sales rep call them"]


def test_lists_are_steps() -> None:
    for marks in (("-", "-", "-"), ("1.", "2.", "3."), ("•", "•", "•")):
        items = ["have the sales agent qualify the lead", "wait 1 day", "email them a follow up"]
        text = "When a new lead arrives:\n" + "\n".join(f"{m} {i}" for m, i in zip(marks, items, strict=True))
        assert steps(text) == ["sales: Qualify the lead", "wait 86400", "email customer: follow_up"]
        assert left_out(text) == []


def test_otherwise_as_its_own_sentence() -> None:
    assert steps(
        LEAD + "have the sales agent qualify it. If the lead is not qualified, send them a nurture email. "
        "Otherwise have the scheduling agent book a visit. Email the owner a summary."
    ) == [
        "sales: Qualify it",
        "if blackboard.qualified == false → notify_email | scheduler",
        "email customer: nurture",
        "scheduler: Book a visit",
        "email role:owner: team_update",
    ]


def test_every_step_of_an_if_sentence_hangs_on_it() -> None:
    r = draft(
        LEAD + "have the sales agent qualify it. If the lead is qualified, get a manager's approval, then have the "
        "scheduling agent book a visit, otherwise send them a nurture email. Email the owner a summary."
    )
    d = r.definition
    assert d is not None and r.left_out == []
    check = d.step("check_qualified")
    assert (check.then, check.else_) == ("approval", "notify_email")
    assert d.next_of("approval") == "scheduler"
    assert d.next_of("scheduler") == d.next_of("notify_email") == "notify_email_2"


@pytest.mark.parametrize(
    ("words", "expr"),
    [
        ("the budget is $5,000 or more", "trigger.budget_usd >= 5000"),
        ("the budget is at least $5k", "trigger.budget_usd >= 5000"),
        ("the budget is between $5,000 and $10,000", "trigger.budget_usd >= 5000 and trigger.budget_usd <= 10000"),
        (
            "the lead is qualified and the budget is over $5,000",
            "blackboard.qualified == true and trigger.budget_usd > 5000",
        ),
        ("the lead isn't qualified", "blackboard.qualified == false"),
        ("they're not a VIP", "blackboard.vip != true"),
    ],
)
def test_conditions(words: str, expr: str) -> None:
    text = f"{LEAD}have the sales agent qualify it. If {words}, email the owner a summary."
    assert steps(text)[1] == f"if {expr} → notify_email | end"


def test_a_condition_at_the_end_of_a_step() -> None:
    assert steps(LEAD + "have the sales agent qualify the lead unless the budget is under $500.") == [
        "if trigger.budget_usd < 500 → end | sales",
        "sales: Qualify the lead",
    ]
    assert steps(
        LEAD + "have the sales agent qualify it, then if the budget is over $5,000, get an owner's approval."
    ) == [
        "sales: Qualify it",
        "if trigger.budget_usd > 5000 → approval | end",
        "owner: Owner approval",
    ]


# ---------------------------------------------------------------- when a step fails


def failing(text: str) -> dict[str, tuple[int, str]]:
    """What each step, and each agent in a step taken together, does when it fails."""
    r = draft(text)
    assert r.definition is not None and r.errors == [], (text, r.errors)
    each = [x for s in r.definition.steps for x in (s, *getattr(s, "branches", []))]
    return {s.id: (p.retries, p.then) for s in each if (p := getattr(s, "on_failure", None))}


QUALIFY = LEAD + "have the sales agent qualify the lead. "


def test_more_tries_than_there_can_be_are_said() -> None:
    text = QUALIFY + "If it fails, try again 5 times, then ask a manager."
    assert failing(text) == {"sales": (3, "ask")}
    [x] = draft(text).left_out
    assert x.text == "try again 5 times" and "tried 3 more times" in x.reason


@pytest.mark.parametrize(
    ("words", "then", "unused"),
    [
        ("ask a manager, then skip it", "ask", "skip it"),
        ("skip it, then ask a manager", "ask", "skip it"),
        ("skip it, then stop", "skip", "stop"),
        ("ask a manager and then stop", "ask", "stop"),
        ("try again and ask the owner, then ask a manager", "ask", "ask a manager"),
    ],
)
def test_only_one_thing_happens_last_and_the_rest_is_said(words: str, then: str, unused: str) -> None:
    text = QUALIFY + f"If it fails, {words}."
    [x] = draft(text).left_out
    assert failing(text)["sales"][1] == then and x.text == unused


BOTH = LEAD + "have the sales agent and the support agent call them at the same time. "


@pytest.mark.parametrize("who", ["it", "either of them", "one of them", "any of them", "either agent", "one"])
def test_a_failure_after_two_agents_together_covers_both(who: str) -> None:
    assert failing(BOTH + f"If {who} fails, ask a manager.") == {"together": (0, "ask")}
    assert failing(BOTH + "If they fail, ask a manager.") == {"together": (0, "ask")}


def test_a_failure_of_one_agent_of_two_is_only_about_that_one() -> None:
    assert failing(BOTH + "If the sales agent fails, skip it.") == {"sales": (0, "skip")}


@pytest.mark.parametrize("who", ["they fail", "one of them fails"])
def test_a_failure_it_cannot_place_is_left_out(who: str) -> None:
    text = QUALIFY + f"Have the support agent call them. If {who}, ask a manager."
    assert failing(text) == {} and left_out(text) == [f"If {who}, ask a manager"]


def test_a_failure_of_both_agents_is_left_out() -> None:
    assert failing(BOTH + "If both fail, ask a manager.") == {}
    [x] = draft(BOTH + "If both fail, ask a manager.").left_out
    assert x.text == "If both fail, ask a manager" and "if one of them fails" in x.reason


def test_a_failure_inside_an_if_is_about_the_step_there() -> None:
    text = QUALIFY + "If the lead is qualified, have the scheduling agent book a visit, if it fails, ask a manager."
    assert failing(text) == {"scheduler": (0, "ask")}


# ---------------------------------------------------------------- stopping early


@pytest.mark.parametrize(
    "stop", ["stop", "stop there", "stop here", "end the run", "end there", "end it there", "do nothing", "give up"]
)
def test_a_branch_can_end_the_run(stop: str) -> None:
    text = QUALIFY + f"If the lead isn't qualified, {stop}. Have the scheduling agent book a visit."
    assert steps(text)[1:] == [
        "if blackboard.qualified == false → end | scheduler",
        "scheduler: Book a visit",
    ]
    assert left_out(text) == []


@pytest.mark.parametrize(
    "words",
    [
        "If the lead isn't qualified, stop. Otherwise, have the scheduling agent book a visit.",
        "If the lead isn't qualified, end the run, otherwise have the scheduling agent book a visit.",
        "Stop if the lead isn't qualified. Have the scheduling agent book a visit.",
        "If the lead isn't qualified then stop. Then have the scheduling agent book a visit.",
    ],
)
def test_ways_to_end_the_run(words: str) -> None:
    assert steps(QUALIFY + words)[1] == "if blackboard.qualified == false → end | scheduler"
    assert left_out(QUALIFY + words) == []


def test_a_branch_can_end_the_run_after_its_own_steps() -> None:
    text = QUALIFY + "If the lead isn't qualified, send them a nurture email and stop. Then wait 2 days."
    d = draft(text).definition
    assert d is not None and left_out(text) == []
    assert [d.next_of("notify_email"), d.step("check_qualified").else_] == ["end", "wait"]


def test_nothing_is_added_after_a_stop() -> None:
    text = QUALIFY + "If the lead isn't qualified, stop and email the owner a summary. Have the scheduling agent call."
    assert steps(text)[1] == "if blackboard.qualified == false → end | scheduler"
    [x] = draft(text).left_out
    assert x.text == "email the owner a summary" and "after 'stop'" in x.reason


def test_a_word_that_may_be_the_agents_own_work_is_not_a_stop() -> None:
    assert steps(LEAD + "have the sales agent call them and finish.") == ["sales: Call them and finish"]


def test_a_stop_outside_an_if_is_only_said_when_more_follows() -> None:
    assert left_out(QUALIFY + "Then stop.") == []
    [x] = draft(QUALIFY + "Then stop. Text them a follow up.").left_out
    assert x.text == "stop" and "'if'" in x.reason
    assert steps(QUALIFY + "Then stop. Text them a follow up.")[1:] == ["sms customer: follow_up"]


def test_a_check_inside_an_if_is_left_out_for_what_it_is() -> None:
    text = QUALIFY + "If the lead is qualified, text them a thank you unless the budget is under $500."
    [x] = draft(text).left_out
    assert x.text == "text them a thank you unless the budget is under $500" and "inside an 'if'" in x.reason


def test_unless_can_start_a_sentence() -> None:
    text = QUALIFY + "Unless the lead is qualified, send them a nurture email. Otherwise, text them a thank you."
    assert steps(text)[1] == "if blackboard.qualified == true → notify_sms | notify_email"
    assert left_out(text) == []
    assert steps(QUALIFY + "Unless the lead is qualified, stop. Text them a thank you.")[1] == (
        "if blackboard.qualified == true → notify_sms | end"
    )


# ---------------------------------------------------------------- not understood


def test_it_suggests_the_closest_phrase_it_knows() -> None:
    r = draft(LEAD + "wiat 2 days, then have the sales agent qualify it.")
    assert "The closest I know is 'wait 2 days'." in r.left_out[0].reason
    r = draft("When a new leed arrives, have the sales agent qualify it.")
    assert r.errors == ["Missing trigger — did you mean 'When a new lead arrives'?"]
    r = draft(LEAD + "have the slaes agent qualify the lead.")
    assert "Did you mean the sales agent?" in r.warnings[0]


def test_work_that_names_nobody_says_how_to_give_it_to_an_agent() -> None:
    def hint(text: str, agents: list[tuple[str, str]] | None = None) -> list[str]:
        return [x.reason for x in compile_offline(text, agents).left_out]

    [qualify, quote] = hint(LEAD + "qualify them. Then send a quote.")
    assert qualify.endswith("If an agent should do it, say which: 'have the sales agent qualify them'.")
    assert quote.endswith("If an agent should do it, say which: 'have the sales agent send a quote'.")
    assert "have the support agent draft a reply" in hint("When a ticket comes in, draft a reply.")[0]
    assert "have the sales agent propose a quote" in hint(LEAD + "propose a quote.")[0]
    assert "have the billing agent call them" in hint("When an invoice is overdue, call them.")[0]
    assert "have the front desk agent qualify them" in hint(LEAD + "qualify them.", [("front_desk", "Front desk")])[0]
    # What it suggests is something it can read.
    assert steps(LEAD + "have the sales agent qualify them. Then have the sales agent send a quote.") == [
        "sales: Qualify them",
        "sales: Send a quote",
    ]
    assert "agent" not in hint(LEAD + "do a backflip.")[0]


def test_it_never_suggests_what_was_ruled_out() -> None:
    r = draft(LEAD + "have the sales agent qualify it. Do not email them a follow up.")
    assert steps(LEAD + "have the sales agent qualify it. Do not email them a follow up.") == ["sales: Qualify it"]
    assert "closest" not in r.left_out[0].reason and "agent's instructions" in r.left_out[0].reason


def test_an_agent_told_to_write_to_me_knows_who_that_is() -> None:
    assert steps("Every morning, have the reporting agent email me yesterday's numbers.") == [
        f"reporting: Email me yesterday's numbers (me: {ME})"
    ]
    r = compile_offline(LEAD + "have the sales agent qualify it. Email me a summary.")
    assert [x.text for x in r.left_out] == ["Email me a summary"]


@pytest.mark.parametrize(
    "text",
    [
        "«0»",
        LEAD + "text them «7»",
        LEAD + '"" then',
        "when " * 800,
        LEAD + "and " * 900,
        LEAD + "have the sales agent call them and " * 100,
        LEAD + "have the " + "a " * 1900,
        LEAD + "have the sales agent, the " * 150,
        LEAD + "wait " + "1 " * 1900,
        "every monday and " * 230,
        "every " + "monday, " * 480,
        LEAD + "if the budget is over $1 and " * 60 + "wait 1 day",
        LEAD + "text them a " + "reminder " * 440,
        LEAD + "get " + "approval " * 440,
    ],
)
def test_odd_input_is_read_quickly_and_never_raises(text: str) -> None:
    began = time.perf_counter()
    compile_offline(text, TEAM, ME)
    assert time.perf_counter() - began < 2
