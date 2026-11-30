"""Simulated traffic is per workspace: an HVAC company never hears about teeth whitening."""

import random
from datetime import UTC, datetime

import pytest

from oryn.seed.backfill import _events_for_day
from oryn.services.traffic import TrafficGenerator, profile_for

KINDS = ["lead.created", "ticket.created"]
HVAC_WORDS = ("furnace", "heat pump", " ac ", "duct", "thermostat", "hvac", "maintenance plan")
DENTAL_WORDS = ("tooth", "teeth", "dental", "invisalign", "filling", "gum", "patient", "implant", "whitening")


def _needs_and_issues(events: list[tuple[str, dict]]) -> tuple[set[str], set[str]]:
    needs = {p["need"] for kind, p in events if kind == "lead.created"}
    issues = {p["body"] for kind, p in events if kind == "ticket.created"}
    return needs, issues


def _mentions(texts: set[str], words: tuple[str, ...]) -> list[str]:
    return [t for t in texts if any(w in f" {t.lower()} " for w in words)]


@pytest.mark.parametrize(
    ("slug", "own", "other"),
    [("northwind", HVAC_WORDS, DENTAL_WORDS), ("brightsmile", DENTAL_WORDS, HVAC_WORDS)],
)
def test_generator_only_uses_the_workspaces_own_needs_and_issues(slug, own, other) -> None:
    gen = TrafficGenerator(random.Random(1))
    needs, issues = _needs_and_issues([gen.event(KINDS, slug=slug) for _ in range(400)])
    profile = profile_for(slug)
    assert needs == set(profile.needs)
    assert issues == set(profile.issues)
    assert _mentions(needs | issues, other) == []
    assert _mentions(needs, own) and _mentions(issues, own)


def test_unknown_workspace_gets_generic_traffic() -> None:
    gen = TrafficGenerator(random.Random(2))
    needs, issues = _needs_and_issues([gen.event(KINDS, slug="acme") for _ in range(400)])
    assert needs and issues
    assert _mentions(needs | issues, HVAC_WORDS + DENTAL_WORDS) == []


@pytest.mark.parametrize(("slug", "other"), [("northwind", DENTAL_WORDS), ("brightsmile", HVAC_WORDS)])
def test_backfill_uses_the_same_per_workspace_lists(slug, other) -> None:
    day = datetime(2026, 11, 2, tzinfo=UTC)
    gen, rng = TrafficGenerator(random.Random(3)), random.Random(4)
    events = [(kind, p) for _, kind, p in _events_for_day(day, 300, slug, KINDS, gen, rng, scheduled=False)]
    needs, issues = _needs_and_issues(events)
    profile = profile_for(slug)
    assert needs == set(profile.needs)
    # Some backfill tickets are rewritten into refund requests, which fit any workspace.
    assert {i for i in issues if not i.startswith("Please refund $")} == set(profile.issues)
    assert _mentions(needs | issues, other) == []
