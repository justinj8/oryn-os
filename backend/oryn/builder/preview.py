"""Preview which path a workflow would take, using recent real events and how their runs turned out.

Pure: nothing is started or written. Conditions on ``trigger.*`` are exact for the sampled event;
conditions on ``blackboard.*`` use the facts the agents recorded when that event last ran (possibly
under another workflow or version), so the preview is an estimate, and says what it assumed.
"""

import uuid
from typing import Any

from pydantic import BaseModel

from oryn.workflows.conditions import evaluate
from oryn.workflows.dsl import END, ApprovalStep, ConditionStep, WorkflowDefinition

NO_FACTS = "was decided without the agents' facts (no finished run for this event yet)."


class Sample(BaseModel):
    trigger: dict[str, Any]
    blackboard: dict[str, Any] = {}
    event_id: uuid.UUID | None = None
    run_id: uuid.UUID | None = None


class PathGroup(BaseModel):
    steps: list[str]
    count: int
    # Of ``count``, events whose branch was decided without the agents' facts (no finished run yet).
    guessed: int = 0
    examples: list[uuid.UUID] = []  # event ids, newest first
    notes: list[str] = []


class PreviewResult(BaseModel):
    sampled: int
    skipped_by_filter: int = 0
    paths: list[PathGroup] = []
    message: str | None = None


def walk(d: WorkflowDefinition, trigger: dict[str, Any], blackboard: dict[str, Any]) -> tuple[list[str], list[str]]:
    """The steps a run would visit (assuming every step succeeds), and what that assumed."""
    steps: list[str] = []
    notes: list[str] = []
    current = d.first
    for _ in range(len(d.steps) + 1):  # definitions are acyclic; this is only a guard
        if current == END:
            break
        step = d.step(current)
        steps.append(step.id)
        if isinstance(step, ConditionStep):
            if "blackboard." in step.if_ and not blackboard:
                notes.append(f"'{step.id}' {NO_FACTS}")
            taken = evaluate(step.if_, {"trigger": trigger, "blackboard": blackboard})
            current = step.then if taken else step.else_
            continue
        if isinstance(step, ApprovalStep):
            notes.append(f"Assumes '{step.description}' is approved.")
        current = d.next_of(step.id)
    return steps, notes


def preview_paths(d: WorkflowDefinition, samples: list[Sample]) -> PreviewResult:
    if not samples:
        return PreviewResult(
            sampled=0, message=f"No {d.trigger.event} events yet. Fire one from Simulators to preview this workflow."
        )
    groups: dict[tuple[str, ...], PathGroup] = {}
    skipped = 0
    for sample in samples:
        if not d.trigger.accepts(sample.trigger):
            skipped += 1
            continue
        steps, notes = walk(d, sample.trigger, sample.blackboard)
        g = groups.setdefault(tuple(steps), PathGroup(steps=steps, count=0))
        g.count += 1
        if any(n.endswith(NO_FACTS) for n in notes):
            g.guessed += 1  # counted, not noted: a note would make the whole path look uncertain
        if sample.event_id and len(g.examples) < 5:
            g.examples.append(sample.event_id)
        g.notes += [n for n in notes if n not in g.notes and not n.endswith(NO_FACTS)]
    paths = sorted(groups.values(), key=lambda g: -g.count)
    message = None
    if skipped == len(samples):
        message = f"The trigger filter skips all {skipped} recent events, so this workflow wouldn't have started."
    return PreviewResult(sampled=len(samples), skipped_by_filter=skipped, paths=paths, message=message)
