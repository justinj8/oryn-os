"""Joining a workspace takes a one-time link and the invited person's own password."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select, text

from oryn.core.db import owner_session, tenant_session
from oryn.core.security import verify_password
from oryn.core.tenancy import Role
from oryn.models import AuditLog, Invite, Membership, User
from oryn.observability.bus import get_event_bus
from tests.factories import auth_headers, make_api_key, make_member, make_membership, make_tenant, make_user

NEW = {"name": "Nia New", "password": "correct-horse-battery"}


@pytest.fixture(autouse=True)
async def _no_leftover_counts():
    await get_event_bus().redis.flushdb()


async def _invite(client, tenant, by, email="nia@x.test", role="operator"):
    return await client.post("/api/invites", headers=auth_headers(by, tenant), json={"email": email, "role": role})


async def _token(client, tenant, by, **kw) -> str:
    r = await _invite(client, tenant, by, **kw)
    assert r.status_code == 201, r.text
    assert r.json()["path"].startswith("/invite/")
    return r.json()["path"].removeprefix("/invite/")


async def _accept(client, token: str, headers=None, **body):
    return await client.post("/api/auth/invites/accept", json={"token": token, **body}, headers=headers or {})


async def _role(tenant, email: str) -> Role | None:
    async with owner_session() as s:
        q = select(Membership.role).join(User, User.id == Membership.user_id)
        return (await s.execute(q.where(User.email == email, Membership.tenant_id == tenant.id))).scalar_one_or_none()


async def test_a_new_person_makes_their_own_password_and_only_then_belongs(client) -> None:
    t = await make_tenant("alpha")
    admin = await make_member(t, Role.admin)
    token = await _token(client, t, admin, email="Nia@X.test")
    assert await _role(t, "nia@x.test") is None

    seen = (await client.post("/api/auth/invites/open", json={"token": token})).json()
    assert (seen["workspace"], seen["email"], seen["role"], seen["has_account"]) == (
        "Alpha",
        "nia@x.test",
        "operator",
        False,
    )
    r = await _accept(client, token, **NEW)
    assert r.status_code == 200, r.text
    assert r.json()["tenant_id"] == str(t.id) and r.json()["user"]["name"] == "Nia New"
    assert await _role(t, "nia@x.test") == Role.operator
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    assert [m["slug"] for m in me.json()["memberships"]] == ["alpha"]
    login = await client.post("/api/auth/login", json={"email": "nia@x.test", "password": NEW["password"]})
    assert login.status_code == 200
    async with owner_session() as s:
        log = (await s.execute(select(AuditLog.action, AuditLog.actor_user_id).order_by(AuditLog.created_at))).all()
    assert [a for a, _ in log] == ["invite.created", "member.joined"]
    assert [str(u) for _, u in log] == [str(admin.id), r.json()["user"]["id"]]


async def test_an_existing_account_keeps_its_password_and_must_prove_it(client) -> None:
    """The takeover from the review: whoever owns the account joins with their own password, nobody else's."""
    ours, theirs = await make_tenant("alpha"), await make_tenant("beta")
    owner = await make_member(ours, Role.owner)
    pat = await make_user("pat@x.test", "pats-own-password")
    await make_membership(theirs, pat, Role.viewer)
    token = await _token(client, ours, owner, email="pat@x.test", role="admin")
    assert await _role(ours, "pat@x.test") is None  # nothing happens until the link is opened

    assert (await client.post("/api/auth/invites/open", json={"token": token})).json()["has_account"] is True
    wrong = await _accept(client, token, name="Pat", password="chosen-by-the-inviter")
    assert wrong.status_code == 401 and await _role(ours, "pat@x.test") is None
    right = await _accept(client, token, password="pats-own-password")
    assert right.status_code == 200 and await _role(ours, "pat@x.test") == Role.admin
    async with owner_session() as s:
        assert verify_password("pats-own-password", (await s.get(User, pat.id)).password_hash)
    assert await _role(theirs, "pat@x.test") == Role.viewer


async def test_someone_signed_in_joins_without_typing_a_password_again(client) -> None:
    t = await make_tenant("alpha")
    owner, pat, sam = await make_member(t, Role.owner), await make_user("pat@x.test"), await make_user("sam@x.test")
    token = await _token(client, t, owner, email="pat@x.test")
    other = await _accept(client, token, headers=auth_headers(sam))
    assert other.status_code == 403 and "pat@x.test" in other.json()["detail"]
    assert (await _accept(client, token)).status_code == 401
    assert (await _accept(client, token, headers=auth_headers(pat))).status_code == 200
    assert (await _role(t, "pat@x.test"), await _role(t, "sam@x.test")) == (Role.operator, None)


async def test_a_link_works_once(client) -> None:
    t = await make_tenant("alpha")
    token = await _token(client, t, await make_member(t, Role.owner))
    results = await asyncio.gather(*(_accept(client, token, **NEW) for _ in range(4)))
    assert sorted(r.status_code for r in results)[0] == 200
    assert [r.status_code for r in results].count(200) == 1
    again = await _accept(client, token, **NEW)
    assert again.status_code == 410 and "already been used" in again.json()["detail"]
    async with owner_session() as s:
        assert len((await s.execute(select(User).where(User.email == "nia@x.test"))).all()) == 1


async def test_a_link_stops_working_after_seven_days(client) -> None:
    t = await make_tenant("alpha")
    token = await _token(client, t, await make_member(t, Role.owner))
    async with owner_session() as s:
        inv = (await s.execute(select(Invite))).scalar_one()
        assert timedelta(days=6, hours=23) < inv.expires_at - datetime.now(UTC) <= timedelta(days=7)
        inv.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    for r in (await client.post("/api/auth/invites/open", json={"token": token}), await _accept(client, token, **NEW)):
        assert r.status_code == 410 and "expired" in r.json()["detail"]
    assert await _role(t, "nia@x.test") is None


async def test_a_revoked_link_stops_working_and_an_unknown_one_never_did(client) -> None:
    t = await make_tenant("alpha")
    admin = await make_member(t, Role.admin)
    token = await _token(client, t, admin)
    h = auth_headers(admin, t)
    (listed,) = (await client.get("/api/invites", headers=h)).json()
    assert listed["email"] == "nia@x.test" and "path" not in listed and token not in str(listed)
    assert (await client.delete(f"/api/invites/{listed['id']}", headers=h)).status_code == 204
    assert (await client.get("/api/invites", headers=h)).json() == []
    assert (await _accept(client, token, **NEW)).status_code == 410
    assert (await _accept(client, "made-up", **NEW)).status_code == 404
    assert await _role(t, "nia@x.test") is None


async def test_nobody_can_invite_or_revoke_above_their_own_role(client) -> None:
    t = await make_tenant("alpha")
    people = {r: await make_member(t, r) for r in Role}
    allowed = {
        by: [r.value for r in Role if (await _invite(client, t, u, f"{by}-{r}@x.test", r.value)).status_code == 201]
        for by, u in people.items()
    }
    assert allowed == {
        Role.viewer: [],
        Role.operator: [],
        Role.admin: ["viewer", "operator", "admin"],
        Role.owner: ["viewer", "operator", "admin", "owner"],
    }
    for by in (Role.viewer, Role.operator):
        assert (await client.get("/api/invites", headers=auth_headers(people[by], t))).status_code == 403
    listing = (await client.get("/api/invites", headers=auth_headers(people[Role.admin], t))).json()
    for_an_owner = next(i for i in listing if i["role"] == "owner")
    r = await client.delete(f"/api/invites/{for_an_owner['id']}", headers=auth_headers(people[Role.admin], t))
    assert r.status_code == 403
    _, key = await make_api_key(t)
    assert (
        await client.post("/api/invites", headers=key, json={"email": "k@x.test", "role": "viewer"})
    ).status_code == 403


async def test_inviting_again_replaces_the_old_link_and_members_are_not_invited(client) -> None:
    t = await make_tenant("alpha")
    owner = await make_member(t, Role.owner)
    first, second = await _token(client, t, owner), await _token(client, t, owner, role="viewer")
    assert (await _accept(client, first, **NEW)).status_code == 410
    assert (await _accept(client, second, **NEW)).status_code == 200
    assert await _role(t, "nia@x.test") == Role.viewer
    r = await _invite(client, t, owner)
    assert r.status_code == 409 and "already" in r.json()["detail"]


async def test_the_link_itself_is_never_stored(client) -> None:
    t = await make_tenant("alpha")
    token = await _token(client, t, await make_member(t, Role.owner))
    async with owner_session() as s:
        for table in ("invites", "audit_log"):
            rows = (await s.execute(text(f"select row_to_json(x)::text from {table} x"))).scalars().all()
            assert rows and not any(token in r for r in rows)


async def test_another_workspace_cannot_see_or_revoke_an_invite(client) -> None:
    ours, theirs = await make_tenant("alpha"), await make_tenant("beta")
    await _token(client, ours, await make_member(ours, Role.owner))
    h = auth_headers(await make_member(theirs, Role.owner), theirs)
    assert (await client.get("/api/invites", headers=h)).json() == []
    async with tenant_session(ours.id) as s:
        inv = (await s.execute(select(Invite.id))).scalar_one()
    assert (await client.delete(f"/api/invites/{inv}", headers=h)).status_code == 404


@pytest.mark.parametrize("body", [{"name": "Nia", "password": "short"}, {"name": " ", "password": NEW["password"]}])
async def test_a_new_account_needs_a_name_and_a_real_password(client, body) -> None:
    t = await make_tenant("alpha")
    token = await _token(client, t, await make_member(t, Role.owner))
    assert (await _accept(client, token, **body)).status_code == 422
    assert (await _accept(client, token, **NEW)).status_code == 200  # a refused try doesn't use the link up


async def test_guessing_the_password_on_an_invite_is_throttled_like_sign_in(client) -> None:
    from oryn.core.throttle import TRIES

    t = await make_tenant("alpha")
    await make_user("pat@x.test", "pats-own-password")
    token = await _token(client, t, await make_member(t, Role.owner), email="pat@x.test")
    codes = [(await _accept(client, token, password="nope")).status_code for _ in range(TRIES + 1)]
    assert codes == [401] * TRIES + [429]


@pytest.mark.parametrize(
    "email", ["maria@acme..test", "maria@acme.test.", "maria;ann@acme.test", "Maria <m@acme.test>"]
)
async def test_an_address_no_email_could_reach_is_refused(client, email) -> None:
    t = await make_tenant("alpha")
    assert (await _invite(client, t, await make_member(t, Role.owner), email=email)).status_code == 422
