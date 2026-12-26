"""The MCP server over HTTP: every request carries a key, and the key decides whose data it sees."""

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.mcp_server import http_app, parse_args
from oryn.models import ApiKey, AuditLog, Run, SbContact
from tests.factories import auth_headers, make_api_key, make_member, make_tenant
from tests.orchestration.wf_helpers import worker

ACCEPT = {"Accept": "application/json, text/event-stream"}
INIT = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}


@asynccontextmanager
async def _client(temporal_env):
    app = http_app(temporal_env.client, host="127.0.0.1")
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1:8765") as c,
    ):
        yield c


async def _rpc(c: AsyncClient, headers: dict[str, str], method: str, params: dict | None = None) -> Response:
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return await c.post("/mcp", json=body, headers={**ACCEPT, **headers})


async def _connect(c: AsyncClient, headers: dict[str, str]) -> dict[str, str]:
    """Start a session with these headers and return them with the session's id added."""
    r = await _rpc(c, headers, "initialize", INIT)
    assert r.status_code == 200, r.text
    session = {**headers, "mcp-session-id": r.headers["mcp-session-id"], "mcp-protocol-version": "2025-06-18"}
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (await c.post("/mcp", json=note, headers={**ACCEPT, **session})).status_code == 202
    return session


def _result(r: Response) -> dict:
    assert r.status_code == 200, r.text
    data = [line[5:] for line in r.text.splitlines() if line.startswith("data:") and line[5:].strip()]
    return json.loads(data[-1])["result"]


async def _call(c: AsyncClient, session: dict[str, str], tool: str, args: dict) -> dict:
    out = _result(await _rpc(c, session, "tools/call", {"name": tool, "arguments": args}))
    return json.loads(out["content"][0]["text"])


@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "Bearer oryn_deadbeef_x"}])
async def test_no_request_is_answered_without_a_key(tenant, temporal_env, header) -> None:
    async with _client(temporal_env) as c:
        for method, params in (("initialize", INIT), ("tools/list", None)):
            assert (await _rpc(c, header, method, params)).status_code == 401


async def test_a_signed_in_person_is_not_a_key(tenant, temporal_env) -> None:
    owner = await make_member(tenant, Role.owner)
    async with _client(temporal_env) as c:
        assert (await _rpc(c, auth_headers(owner, tenant), "initialize", INIT)).status_code == 401


async def test_a_key_sees_its_own_workspace_and_no_other(tenant, temporal_env) -> None:
    other = await make_tenant("other-co")
    async with owner_session() as s:
        s.add(SbContact(tenant_id=tenant.id, name="Ours", email="ours@example.com"))
        s.add(SbContact(tenant_id=other.id, name="Theirs", email="theirs@example.com"))
    (_, mine), (_, theirs) = await make_api_key(tenant), await make_api_key(other)
    query = {"sql": "select name from sb_contacts"}
    async with _client(temporal_env) as c:
        a, b = await _connect(c, mine), await _connect(c, theirs)
        assert "crm__find_contact" in {t["name"] for t in _result(await _rpc(c, a, "tools/list"))["tools"]}
        ours, other_rows = await _call(c, a, "db__query", query), await _call(c, b, "db__query", query)
        assert "Ours" in str(ours) and "Theirs" not in str(ours)
        assert "Theirs" in str(other_rows) and "Ours" not in str(other_rows)
        # Knowing someone else's session id doesn't get you into it.
        stolen = {**theirs, "mcp-session-id": a["mcp-session-id"], "mcp-protocol-version": "2025-06-18"}
        assert (await _rpc(c, stolen, "tools/list")).status_code == 404


async def test_a_revoked_key_stops_working_in_an_open_session(tenant, temporal_env) -> None:
    key_id, key = await make_api_key(tenant)
    async with _client(temporal_env) as c:
        session = await _connect(c, key)
        assert (await _rpc(c, session, "tools/list")).status_code == 200
        async with owner_session() as s:
            (await s.get(ApiKey, key_id)).revoked_at = datetime.now(UTC)
        assert (await _rpc(c, session, "tools/list")).status_code == 401


async def test_what_a_key_does_is_on_the_record(tenant, temporal_env, acts, invoice) -> None:
    key_id, key = await make_api_key(tenant)
    async with worker(temporal_env.client, acts), _client(temporal_env) as c:
        session = await _connect(c, key)
        await _call(c, session, "docs__search", {"query": "refund policy"})
        asked = await _call(c, session, "billing__issue_refund", {"invoice_id": str(invoice), "amount_usd": 100})
    assert asked["status"] == "approval_requested"
    async with owner_session() as s:
        rows = (await s.execute(select(AuditLog).order_by(AuditLog.created_at))).scalars().all()
        run = (await s.execute(select(Run))).scalar_one()
    assert [(r.action, r.after["tool"], r.actor_api_key_id) for r in rows] == [
        ("mcp.tool_used", "docs.search", key_id),
        ("mcp.action_requested", "billing.issue_refund", key_id),
    ]
    assert run.started_by_api_key_id == key_id and rows[1].target_id == run.id


def test_it_listens_on_this_computer_unless_told_otherwise() -> None:
    assert (parse_args(["--http"]).host, parse_args(["--http"]).port) == ("127.0.0.1", 8765)
    assert parse_args(["--http", "--host", "0.0.0.0"]).host == "0.0.0.0"
