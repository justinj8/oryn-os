"""Bodies that are too big, errors nobody planned for, and the address a request really came from."""

import json

import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from oryn.api import app as app_module
from oryn.api.app import create_app
from oryn.api.limits import MAX_BODY_BYTES
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Event
from tests.factories import auth_headers, make_api_key, make_member


async def test_a_3_mb_event_is_refused_with_a_reason_and_stores_nothing(api, tenant) -> None:
    key = (await make_api_key(tenant))[1] | {"Idempotency-Key": "k1"}
    url = f"/api/webhooks/{tenant.slug}/events/lead.created"
    r = await api.post(url, headers=key, json={"note": "x" * 3_000_000})
    assert r.status_code == 413 and "1 MB" in r.json()["detail"]
    async with owner_session() as s:
        assert (await s.execute(select(func.count()).select_from(Event))).scalar_one() == 0
    r = await api.post(url, headers=key, json={"note": "x" * (MAX_BODY_BYTES - 100)})
    assert r.status_code == 202, r.text


async def test_a_big_body_that_hides_its_size_is_refused_too(api, tenant) -> None:
    _, key = await make_api_key(tenant)

    async def chunks():
        yield b'{"note": "'
        for _ in range(30):
            yield b"x" * 100_000
        yield b'"}'

    url = f"/api/webhooks/{tenant.slug}/events/lead.created"
    r = await api.post(url, headers={**key, "Content-Type": "application/json"}, content=chunks())
    assert "content-length" not in r.request.headers
    assert r.status_code == 413 and "1 MB" in r.json()["detail"]


async def test_an_unplanned_error_is_json_with_a_reference_and_no_details(tenant, monkeypatch) -> None:
    said: list[dict] = []
    monkeypatch.setattr(app_module.log, "error", lambda event, **kw: said.append({"event": event, **kw}))

    async def broken():
        raise RuntimeError("password=hunter2")

    app = create_app()
    app.add_api_route("/api/broken", broken)
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        r = await c.get("/api/broken?token=secret")
    assert r.status_code == 500 and r.headers["content-type"] == "application/json"
    assert "hunter2" not in r.text and "Try again" in r.json()["detail"]
    assert said[0]["path"] == "/api/broken" and said[0]["reference"] in r.json()["detail"]


async def test_normal_errors_and_validation_are_unchanged(client, tenant) -> None:
    owner = await make_member(tenant, Role.owner)
    assert (await client.get("/api/members")).json() == {"detail": "not authenticated"}
    r = await client.post("/api/invites", headers=auth_headers(owner, tenant), json={"email": "nope"})
    assert r.status_code == 422 and isinstance(r.json()["detail"], list)


@pytest.mark.parametrize(
    ("trusted", "peer", "forwarded", "expected"),
    [
        ("172.16.0.0/12", "172.18.0.5", "203.0.113.9", "203.0.113.9"),  # through our own proxy
        ("172.16.0.0/12", "203.0.113.9", "10.1.1.1", "203.0.113.9"),  # a caller making an address up
        ("127.0.0.1", "172.18.0.5", "203.0.113.9", "172.18.0.5"),  # a proxy nobody said to trust
    ],
)
async def test_only_our_own_proxy_is_believed_about_addresses(trusted, peer, forwarded, expected) -> None:
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": json.dumps(scope["client"][0]).encode()})

    transport = ASGITransport(app=ProxyHeadersMiddleware(app, trusted_hosts=trusted), client=(peer, 1))
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        assert (await c.get("/", headers={"X-Forwarded-For": forwarded})).json() == expected


def test_the_server_reads_whom_to_trust_from_the_environment(monkeypatch) -> None:
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "172.16.0.0/12")
    assert uvicorn.Config("x:y", proxy_headers=True).forwarded_allow_ips == "172.16.0.0/12"
