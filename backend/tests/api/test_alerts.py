"""A person's own emails: which they get, and whether they arrive."""

import pytest
from sqlalchemy import select

from oryn.core.config import get_settings
from oryn.core.db import owner_session
from oryn.core.tenancy import Role
from oryn.models import Membership
from oryn.observability.bus import get_event_bus
from tests.factories import auth_headers, make_api_key, make_member, make_membership, make_tenant


@pytest.fixture(autouse=True)
async def _no_cooldown():
    await get_event_bus().redis.flushdb()


async def test_the_default_and_a_choice_of_your_own(client) -> None:
    acme = await make_tenant("acme")
    maria = await make_member(acme, Role.operator, "maria@acme.test")
    globex = await make_tenant("globex")
    await make_membership(globex, maria, Role.owner)
    h = auth_headers(maria, acme)
    shown = {"requests": "reaches_me", "email": "maria@acme.test", "email_on": False, "can_decide": True}
    assert (await client.get("/api/me/alerts", headers=h)).json() == shown
    r = await client.patch("/api/me/alerts", json={"requests": "every"}, headers=h)
    assert r.status_code == 200 and r.json() == {**shown, "requests": "every"}
    assert (await client.get("/api/me/alerts", headers=h)).json()["requests"] == "every"
    # Per workspace: someone may run one and only help out in another.
    assert (await client.get("/api/me/alerts", headers=auth_headers(maria, globex))).json()["requests"] == "reaches_me"
    async with owner_session() as s:
        rows = {m.tenant_id: m.alerts for m in (await s.execute(select(Membership))).scalars()}
    assert rows == {acme.id: {"requests": "every"}, globex.id: {}}


async def test_only_choices_that_exist_and_only_for_people(client) -> None:
    acme = await make_tenant("acme")
    h = auth_headers(await make_member(acme, Role.operator), acme)
    assert (await client.patch("/api/me/alerts", json={"requests": "sometimes"}, headers=h)).status_code == 422
    assert (await client.patch("/api/me/alerts", json={}, headers=h)).status_code == 422
    _, key = await make_api_key(acme)
    for r in (
        await client.get("/api/me/alerts", headers=key),
        await client.patch("/api/me/alerts", json={"requests": "never"}, headers=key),
        await client.post("/api/me/alerts/test", headers=key),
    ):
        assert r.status_code == 403 and r.json()["detail"] == "These are a person's own settings, so sign in as one."


async def test_a_viewer_is_told_there_is_nothing_to_decide(client) -> None:
    acme = await make_tenant("acme")
    h = auth_headers(await make_member(acme, Role.viewer), acme)
    assert (await client.get("/api/me/alerts", headers=h)).json()["can_decide"] is False


async def test_a_test_email_arrives(client, mail) -> None:
    acme = await make_tenant("acme")
    h = auth_headers(await make_member(acme, Role.operator, "maria@acme.test"), acme)
    assert (await client.get("/api/me/alerts", headers=h)).json()["email_on"] is True
    r = await client.post("/api/me/alerts/test", headers=h)
    assert r.json() == {"sent_to": "maria@acme.test", "problem": None}
    (m,) = mail.to("maria@acme.test")
    assert m["Subject"] == "Acme: your test email"
    again = await client.post("/api/me/alerts/test", headers=h)
    assert again.status_code == 429 and len(mail.mail) == 1


async def test_a_test_email_says_what_went_wrong(client, mail, monkeypatch) -> None:
    acme = await make_tenant("acme")
    h = auth_headers(await make_member(acme, Role.operator, "maria@acme.test"), acme)
    mail.password = "changed"
    r = await client.post("/api/me/alerts/test", headers=h)
    assert r.status_code == 200 and "didn't accept the username and password" in r.json()["problem"]
    await get_event_bus().redis.flushdb()
    monkeypatch.setattr(get_settings(), "smtp_url", None)
    r = await client.post("/api/me/alerts/test", headers=h)
    assert r.json()["problem"].startswith("Email isn't set up")
