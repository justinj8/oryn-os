"""Oryn OS as an MCP server: expose a tenant's tool registry to any MCP client (e.g. Claude).

    ORYN_API_KEY=oryn_xxx python -m oryn.mcp_server    # stdio: one client, one key
    python -m oryn.mcp_server --http                   # streamable HTTP on 127.0.0.1:8765/mcp

Over HTTP every request must carry ``Authorization: Bearer oryn_…``. The key decides which workspace the
request sees, and is looked up each time, so revoking it takes effect at once.

Read-only tools run immediately. Side-effecting tools are never executed directly: they start a
``McpActionWorkflow`` that waits for a human approval in the Oryn dashboard, exactly like an agent's
risky action would.
"""

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import mcp_types as types
from fastapi import HTTPException
from mcp.server.auth.provider import AccessToken
from sqlalchemy import select
from starlette.applications import Starlette
from temporalio.client import Client

from oryn.api.deps import TenantContext, api_key_context
from oryn.connectors.registry import build_connector_set
from oryn.core.audit import record_audit
from oryn.core.config import get_settings
from oryn.core.db import tenant_session
from oryn.core.tenancy import Role
from oryn.models import Approval, Autonomy, Run, RunStatus
from oryn.orchestration.client import get_task_queue
from oryn.policies.approval import ProposedAction, WorkflowPolicies, evaluate_approval
from oryn.tools.registry import ToolArgsError, ToolContext, default_registry, from_wire

APPROVAL_WAIT_S = 10.0


class OrynMcpTools:
    """Transport-independent core of the MCP server (unit-tested directly)."""

    def __init__(self, tenant_id: uuid.UUID, client: Client, api_key_id: uuid.UUID | None = None) -> None:
        self.tenant_id, self.client = tenant_id, client
        self.who = TenantContext(tenant_id, user_id=None, role=Role.operator, via="api_key", api_key_id=api_key_id)
        self.registry = default_registry()

    def list_tools(self) -> list[dict[str, Any]]:
        out = []
        for spec in self.registry.all_specs():
            if spec.is_control:
                continue
            schema = self.registry.json_schema(spec)
            if spec.side_effect:
                schema["description"] += " (Side effect: requires human approval in Oryn OS before it runs.)"
            out.append(schema)
        return out

    async def call_tool(self, wire_name: str, args: dict[str, Any]) -> dict[str, Any]:
        name = from_wire(wire_name)
        try:
            spec = self.registry.get(name).spec
            self.registry.validate_args(name, args)
        except ToolArgsError as e:
            return {"status": "error", "error": str(e)}
        if spec.is_control:
            return {"status": "error", "error": "control tools are internal"}
        if not spec.side_effect:
            return await self._run_now(name, args)
        req = evaluate_approval(ProposedAction.from_spec(spec, args), Autonomy.act_with_approval, WorkflowPolicies())
        return await self._request_approval(name, args, list(req.reasons), req.min_role)

    async def _run_now(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        settings = get_settings()
        async with tenant_session(self.tenant_id) as s:
            await record_audit(s, self.who, "mcp.tool_used", "tool", after={"tool": name})
        try:
            async with tenant_session(self.tenant_id) as s:
                cs = await build_connector_set(s, self.tenant_id, settings)
                ctx = ToolContext(
                    tenant_id=self.tenant_id,
                    run_id=uuid.uuid4(),
                    agent_id=None,
                    session=s,
                    connectors=cs,
                    idempotency_key=f"mcp:{uuid.uuid4()}",
                )
                return {"status": "ok", "result": await self.registry.invoke(name, ctx, args)}
        except Exception as e:  # report, don't crash the MCP session
            return {"status": "error", "error": str(e)}

    async def _request_approval(self, name, args, reasons, min_role) -> dict[str, Any]:
        from oryn.orchestration.mcp_action_workflow import McpActionInput, McpActionWorkflow

        run_id = uuid.uuid4()
        wf_id = f"{self.tenant_id}:mcp:{run_id}"
        key = f"mcp:{run_id}"
        async with tenant_session(self.tenant_id) as s:
            s.add(
                Run(
                    id=run_id,
                    tenant_id=self.tenant_id,
                    kind="mcp_action",
                    title=f"MCP · {name}",
                    temporal_workflow_id=wf_id,
                    status=RunStatus.running,
                    started_by_api_key_id=self.who.api_key_id,
                    started_at=datetime.now(UTC),
                )
            )
            await record_audit(s, self.who, "mcp.action_requested", "run", run_id, after={"tool": name})
        await self.client.start_workflow(
            McpActionWorkflow.run,
            McpActionInput(
                tenant_id=self.tenant_id,
                run_id=run_id,
                tool=name,
                args=args,
                idempotency_key=key,
                description=f"MCP client requests {name}",
                reasons=["requested by an external MCP client", *reasons],
                min_role=min_role or "operator",
            ),
            id=wf_id,
            task_queue=get_task_queue(),
        )
        deadline = asyncio.get_running_loop().time() + APPROVAL_WAIT_S
        while asyncio.get_running_loop().time() < deadline:
            async with tenant_session(self.tenant_id) as s:
                a = (await s.execute(select(Approval.id).where(Approval.idempotency_key == key))).scalar_one_or_none()
            if a:
                return {
                    "status": "approval_requested",
                    "approval_id": str(a),
                    "run_id": str(run_id),
                    "message": "A human must approve this in the Oryn OS dashboard before it runs.",
                }
            await asyncio.sleep(0.2)
        return {"status": "approval_requested", "run_id": str(run_id)}


ToolsFor = Callable[[Any], Awaitable[OrynMcpTools]]


def build_mcp_server(tools_for: ToolsFor):
    """``tools_for`` works out, for each request, whose tools it may use."""
    from mcp.server.lowlevel import Server

    async def on_list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(
            tools=[
                types.Tool(name=t["name"], description=t["description"], inputSchema=t["input_schema"])
                for t in (await tools_for(ctx)).list_tools()
            ]
        )

    async def on_call_tool(ctx, params) -> types.CallToolResult:
        out = await (await tools_for(ctx)).call_tool(params.name, dict(params.arguments or {}))
        return types.CallToolResult(
            content=[types.TextContent(text=json.dumps(out, default=str))], isError=out.get("status") == "error"
        )

    return Server("oryn-os", on_list_tools=on_list_tools, on_call_tool=on_call_tool)


class ApiKeyVerifier:
    """Looks the bearer key up on every HTTP request."""

    async def verify_token(self, token: str) -> AccessToken | None:
        try:
            ctx = await api_key_context(token)
        except HTTPException:
            return None
        # The key and workspace together also own the session: another key can't join it.
        return AccessToken(token="", client_id=str(ctx.api_key_id), subject=str(ctx.tenant_id), scopes=[])


def http_app(client: Client, host: str) -> Starlette:
    from mcp.server.auth.settings import AuthSettings

    async def tools_for(ctx: Any) -> OrynMcpTools:
        key: AccessToken = ctx.request.user.access_token
        assert key.subject
        return OrynMcpTools(uuid.UUID(key.subject), client, uuid.UUID(key.client_id))

    # The issuer is only advertised by OAuth servers; ours are plain keys, so it is never shown or used.
    auth = AuthSettings.model_validate({"issuer_url": get_settings().public_base_url, "resource_server_url": None})
    return build_mcp_server(tools_for).streamable_http_app(host=host, auth=auth, token_verifier=ApiKeyVerifier())


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="python -m oryn.mcp_server", description="Oryn OS as an MCP server")
    p.add_argument("--http", action="store_true", help="serve over HTTP instead of stdio")
    p.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    p.add_argument("--port", type=int, default=8765)
    return p.parse_args(argv)


async def _main() -> None:
    from mcp.server.stdio import stdio_server

    from oryn.orchestration.client import get_temporal_client

    args = parse_args(sys.argv[1:])
    if args.http:
        import uvicorn

        app = http_app(await get_temporal_client(), args.host)
        await uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port)).serve()
        return
    key = os.environ.get("ORYN_API_KEY")
    if not key:
        sys.exit("Set ORYN_API_KEY to an API key for your workspace (Settings, API keys).")
    try:
        await api_key_context(key)
    except HTTPException:
        sys.exit("ORYN_API_KEY isn't a working API key. It may have been revoked: create one in Settings, API keys.")
    client = await get_temporal_client()

    async def tools_for(_: Any) -> OrynMcpTools:
        ctx = await api_key_context(key)
        return OrynMcpTools(ctx.tenant_id, client, ctx.api_key_id)

    server = build_mcp_server(tools_for)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(_main())
