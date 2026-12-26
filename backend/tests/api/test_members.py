"""Removing people, changing roles and passwords."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from oryn.core.db import owner_session
from oryn.core.security import create_access_token
from oryn.core.tenancy import Role
from oryn.models import AuditLog, Invite, Membership, User
from oryn.observability.bus import get_event_bus
from tests.factories import auth_headers, make_member, make_membership, make_tenant, make_user


@pytest.fixture(autouse=True)
async def _no_leftover_counts():
    await get_event_bus().redis.flushdb()


async def _roles(tenant) -> dict[str, Role]:
    async with owner_session() as s:
        q = select(User.id, Membership.role).join(Membership, Membership.user_id == User.id)
        return {str(u): r for u, r in (await s.execute(q.where(Membership.tenant_id == tenant.id))).all()}


async def test_a_removed_person_loses_this_workspace_at_once_and_only_this_one(client) -> None:
    a, b = await make_tenant("alpha"), await make_tenant("beta")
    admin, pat = await make_member(a, Role.admin), await make_member(a, Role.operator)
    await make_membership(b, pat, Role.viewer)
    assert (await client.get("/api/members", headers=auth_headers(pat, a))).status_code == 200
    r = await client.delete(f"/api/members/{pat.id}", headers=auth_headers(admin, a))
    assert r.status_code == 204
    assert (await client.get("/api/members", headers=auth_headers(pat, a))).status_code == 403
    assert (await client.get("/api/members", headers=auth_headers(pat, b))).status_code == 200
    async with owner_session() as s:
        row = (await s.execute(select(AuditLog))).scalar_one()
    assert (row.action, row.target_id, row.actor_user_id) == ("member.removed", pat.id, admin.id)
    assert (await client.delete(f"/api/members/{pat.id}", headers=auth_headers(admin, a))).status_code == 404


async def test_who_can_remove_whom(client) -> None:
    allowed: dict[str, list[str]] = {}
    for by in Role:
        t = await make_tenant(f"t-{by}")
        actor = await make_member(t, by)
        allowed[by] = []
        for target in Role:
            m = await make_member(t, target)
            r = await client.delete(f"/api/members/{m.id}", headers=auth_headers(actor, t))
            assert r.status_code in (204, 403)
            if r.status_code == 204:
                allowed[by].append(target.value)
    assert allowed == {
        "viewer": [],
        "operator": [],
        "admin": ["viewer", "operator", "admin"],
        "owner": ["viewer", "operator", "admin", "owner"],
    }


async def test_nobody_can_remove_or_change_themselves(client) -> None:
    t = await make_tenant("alpha")
    owner, _other = await make_member(t, Role.owner), await make_member(t, Role.owner)
    h = auth_headers(owner, t)
    assert (await client.delete(f"/api/members/{owner.id}", headers=h)).status_code == 400
    assert (await client.patch(f"/api/members/{owner.id}", headers=h, json={"role": "admin"})).status_code == 400
    assert (await _roles(t))[str(owner.id)] == Role.owner


async def test_two_owners_removing_each_other_leave_one(client) -> None:
    t = await make_tenant("alpha")
    a, b = await make_member(t, Role.owner), await make_member(t, Role.owner)
    for _ in range(5):
        rs = await asyncio.gather(
            client.delete(f"/api/members/{b.id}", headers=auth_headers(a, t)),
            client.delete(f"/api/members/{a.id}", headers=auth_headers(b, t)),
        )
        assert sorted(r.status_code for r in rs) == [204, 403]
        left = await _roles(t)
        assert list(left.values()) == [Role.owner]
        await make_membership(t, b if str(a.id) in left else a, Role.owner)


async def test_roles_change_only_within_your_own(client) -> None:
    t = await make_tenant("alpha")
    owner, admin, op = [await make_member(t, r) for r in (Role.owner, Role.admin, Role.operator)]

    async def change(by, who, role: str) -> int:
        return (
            await client.patch(f"/api/members/{who.id}", headers=auth_headers(by, t), json={"role": role})
        ).status_code

    assert await change(op, admin, "viewer") == 403
    assert await change(admin, op, "owner") == 403  # nobody can hand out more than they have
    assert await change(admin, owner, "viewer") == 403  # or act on someone above them
    assert await change(admin, op, "admin") == 200
    assert await change(owner, admin, "owner") == 200
    assert [(await _roles(t))[str(u.id)] for u in (owner, admin, op)] == [Role.owner, Role.owner, Role.admin]
    async with owner_session() as s:
        rows = (await s.execute(select(AuditLog).order_by(AuditLog.created_at))).scalars().all()
    assert [(r.action, r.before["role"], r.after["role"]) for r in rows] == [
        ("member.role_changed", "operator", "admin"),
        ("member.role_changed", "admin", "owner"),
    ]


@pytest.mark.parametrize("change", ["removed", "demoted"])
async def test_links_someone_made_stop_working_when_they_lose_the_right_to_make_them(client, change) -> None:
    """Otherwise an admin could keep a link for themselves and walk back in after being removed."""
    t = await make_tenant("alpha")
    owner, admin = await make_member(t, Role.owner), await make_member(t, Role.admin)
    paths = []
    for by, email in ((admin, "alt@x.test"), (owner, "fine@x.test")):
        r = await client.post("/api/invites", headers=auth_headers(by, t), json={"email": email, "role": "admin"})
        paths.append(r.json()["path"].removeprefix("/invite/"))
    url, h = f"/api/members/{admin.id}", auth_headers(owner, t)
    r = await (
        client.delete(url, headers=h)
        if change == "removed"
        else client.patch(url, headers=h, json={"role": "operator"})
    )
    assert r.status_code < 300
    codes = [(await client.post("/api/auth/invites/open", json={"token": p})).status_code for p in paths]
    assert codes == [410, 200]
    async with owner_session() as s:
        assert (await s.execute(select(Invite.revoked_at).where(Invite.email == "alt@x.test"))).scalar_one()


OLD, NEW = "old-password-1", "new-password-2"


async def _change(client, headers, current=OLD, new=NEW):
    body = {"current_password": current, "new_password": new}
    return await client.post("/api/auth/password", headers=headers, json=body)


async def test_changing_a_password_ends_other_sign_ins_but_not_this_one(client) -> None:
    t = await make_tenant("alpha")
    pat = await make_user("pat@x.test", OLD)
    await make_membership(t, pat, Role.operator)

    async def sign_in(password: str):
        return await client.post("/api/auth/login", json={"email": "pat@x.test", "password": password})

    laptop, phone = [
        {"Authorization": f"Bearer {(await sign_in(OLD)).json()['access_token']}", "X-Tenant-Id": str(t.id)}
        for _ in "ab"
    ]
    r = await _change(client, laptop)
    assert r.status_code == 200, r.text
    here = {**laptop, "Authorization": f"Bearer {r.json()['access_token']}"}
    assert (await client.get("/api/members", headers=here)).status_code == 200
    for old in (laptop, phone):
        assert (await client.get("/api/members", headers=old)).status_code == 401
        assert (await client.get("/api/auth/me", headers=old)).status_code == 401
    assert ((await sign_in(OLD)).status_code, (await sign_in(NEW)).status_code) == (401, 200)
    async with owner_session() as s:
        row = (await s.execute(select(AuditLog))).scalar_one()
    assert (row.action, row.actor_user_id) == ("password.changed", pat.id)
    assert NEW not in str(row.after) and OLD not in str(row.before)


async def test_changing_a_password_takes_the_current_one_and_a_better_new_one(client) -> None:
    pat = await make_user("pat@x.test", OLD)
    h = auth_headers(pat)
    wrong = await _change(client, h, current="nope")
    assert wrong.status_code == 400 and "current password" in wrong.json()["detail"]  # a 401 would sign them out
    assert (await _change(client, h, new="short")).status_code == 422
    assert (await _change(client, h, new=OLD)).status_code == 422
    assert (await _change(client, {})).status_code == 401
    assert (await client.get("/api/auth/me", headers=h)).status_code == 200  # none of that ended the session


async def test_a_sign_in_from_before_the_change_is_refused_and_a_later_one_is_not(client) -> None:
    pat = await make_user("pat@x.test", OLD)
    changed = datetime.now(UTC) - timedelta(minutes=5)
    async with owner_session() as s:
        (await s.get(User, pat.id)).password_changed_at = changed
    for issued, expected in ((changed - timedelta(microseconds=1), 401), (changed, 200), (datetime.now(UTC), 200)):
        token = create_access_token(pat.id, issued)
        r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == expected
