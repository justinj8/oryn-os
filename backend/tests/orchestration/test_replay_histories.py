"""Runs already in flight must survive a deploy.

``histories/`` holds real workflow histories, one per distinct shape (approvals, questions, budget
and failure requests, waits, cancellations, parallel branches, handoffs, conversations with several
turns, MCP actions, schedules). Temporal rebuilds a running workflow by replaying its history against
the *current* code, so if a change adds, removes or reorders a command without a
``workflow.patched(...)`` guard, replay fails here instead of on a customer's open run.

A failure here means: guard the change with ``workflow.patched("<name>")`` and keep the old branch.
Don't re-record a history to make it pass; add new ones for new behaviour (see ``record`` below).
"""

import asyncio
import gzip
import json
from pathlib import Path

import pytest
from temporalio.client import WorkflowHistory
from temporalio.contrib.pydantic import pydantic_data_converter
from temporalio.worker import Replayer

from oryn.orchestration.worker import workflows

HISTORIES = sorted((Path(__file__).parent / "histories").glob("*.json.gz"))


def load(path: Path) -> WorkflowHistory:
    return WorkflowHistory.from_json(path.name, json.loads(gzip.decompress(path.read_bytes())))


async def record(client, workflow_id: str, path: Path) -> None:
    """Save a workflow's history: ``record(await get_temporal_client(), "<workflow id>", Path(...))``."""
    history = json.loads((await client.get_workflow_handle(workflow_id).fetch_history()).to_json())
    packed = gzip.compress(json.dumps(history, separators=(",", ":")).encode(), 9, mtime=0)
    await asyncio.to_thread(path.write_bytes, packed)


def test_every_workflow_type_has_a_recorded_history():
    kinds = {p.name.rsplit("_", 1)[0] for p in HISTORIES}
    assert {"run", "conversation", "mcp_action", "schedule"} <= kinds


@pytest.mark.parametrize("path", HISTORIES, ids=lambda p: p.name.removesuffix(".json.gz"))
async def test_running_work_survives_a_deploy(path):
    replayer = Replayer(workflows=workflows(), data_converter=pydantic_data_converter)
    await replayer.replay_workflow(load(path))
