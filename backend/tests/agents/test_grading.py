"""Grading a practice run against a test's expectations, and suggesting expectations from a run."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from oryn.agents.testing import Expectation, Trace, grade, suggest

TRACE = Trace(
    status="completed",
    summary="Booked Dana Reyes for a consultation on Monday.",
    cost_usd=Decimal("0.0642"),
    spans=[
        {"kind": "tool_call", "name": "crm.find_contact"},
        {"kind": "decision", "name": "practice: would ask an operator to approve crm.apply_discount (15% > 10%)"},
        {"kind": "tool_call", "name": "crm.apply_discount"},
        {"kind": "handoff", "name": "sales → scheduler"},
        {"kind": "tool_call", "name": "calendar.book"},
        {"kind": "decision", "name": "practice: would ask a person: Morning or afternoon?"},
    ],
)


def _e(kind: str, value: str | None = None) -> Expectation:
    return Expectation(kind=kind, value=value)  # type: ignore[arg-type]


def test_each_expectation_reads_the_trace() -> None:
    checks = grade(
        [
            _e("finishes"),
            _e("uses_tool", "calendar.book"),
            _e("avoids_tool", "messaging.send_sms"),
            _e("asks_approval_for", "crm.apply_discount"),
            _e("asks_a_question"),
            _e("hands_off_to", "scheduler"),
            _e("summary_mentions", "CONSULTATION"),
            _e("costs_at_most", "0.10"),
        ],
        TRACE,
    )
    assert all(c.passed for c in checks), [(c.label, c.detail) for c in checks if not c.passed]
    assert [c.label for c in checks][3] == "Asks before crm.apply_discount"


def test_failures_say_what_happened_instead() -> None:
    checks = grade(
        [
            _e("escalates"),
            _e("uses_tool", "messaging.send_email"),
            _e("avoids_tool", "calendar.book"),
            _e("asks_approval_for", "billing.issue_refund"),
            _e("hands_off_to", "support"),
            _e("costs_at_most", "$0.05"),
        ],
        TRACE,
    )
    assert not any(c.passed for c in checks)
    assert [c.detail for c in checks] == [
        "it ended completed",
        "tools used: crm.find_contact, crm.apply_discount, calendar.book",
        "it used it 1 time",
        "it would have asked about: crm.apply_discount",
        "handed off to: scheduler",
        "it cost $0.0642",
    ]


def test_a_saved_run_suggests_what_to_keep_true() -> None:
    assert [(e.kind, e.value) for e in suggest(TRACE)] == [
        ("finishes", None),
        ("asks_approval_for", "crm.apply_discount"),
        ("hands_off_to", "scheduler"),
        ("asks_a_question", None),
        ("costs_at_most", "0.13"),
    ]


@pytest.mark.parametrize(("kind", "value"), [("uses_tool", None), ("uses_tool", " "), ("costs_at_most", "lots")])
def test_expectations_that_need_a_value_say_so(kind: str, value: str | None) -> None:
    with pytest.raises(ValidationError):
        _e(kind, value)
