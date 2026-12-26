"""Guessing passwords is slow, unknown emails look like known ones, and nobody can lock a colleague out for long."""

import time
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis

from oryn.api.app import create_app
from oryn.core import throttle
from oryn.core.tenancy import Role
from oryn.observability.bus import get_event_bus
from tests.factories import make_membership, make_tenant, make_user

EMAIL, PASSWORD = "pat@x.test", "s3cret-s3cret"


@pytest.fixture(autouse=True)
async def _pat(monkeypatch):
    now = time.time()
    monkeypatch.setattr(throttle, "_clock", lambda: now)  # a real window could end in the middle of a test
    await get_event_bus().redis.flushdb()
    await make_membership(await make_tenant("alpha"), await make_user(EMAIL, PASSWORD), Role.owner)
    yield
    await get_event_bus().redis.flushdb()


@asynccontextmanager
async def _from(address: str):
    """A browser at this address, which keeps its cookies."""
    transport = ASGITransport(app=create_app(), client=(address, 5000))
    async with AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


async def _try(c: AsyncClient, password: str, email: str = EMAIL) -> int:
    return (await c.post("/api/auth/login", json={"email": email, "password": password})).status_code


async def test_a_person_can_mistype_a_few_times_and_still_get_in() -> None:
    async with _from("10.0.0.1") as c:
        for _ in range(3):  # the count starts again after each success
            assert [await _try(c, "nope") for _ in range(6)] == [401] * 6
            assert await _try(c, PASSWORD) == 200


async def test_a_script_is_stopped_and_told_when_to_come_back() -> None:
    async with _from("10.0.0.1") as c:
        codes = [await _try(c, f"guess-{i}") for i in range(20)]
        assert codes == [401] * throttle.TRIES + [429] * (20 - throttle.TRIES)
        r = await c.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
        assert r.status_code == 429  # even the right password waits, or guessing would still work
        assert 0 < int(r.headers["retry-after"]) <= throttle.WINDOW_S
        assert "minute" in r.json()["detail"]


async def test_trying_many_emails_from_one_address_is_stopped_too() -> None:
    async with _from("10.0.0.1") as c:
        codes = [await _try(c, "Password1", f"someone{i}@x.test") for i in range(throttle.TRIES_WIDE + 5)]
        assert codes[: throttle.TRIES_WIDE] == [401] * throttle.TRIES_WIDE
        assert codes[throttle.TRIES_WIDE :] == [429] * 5
    async with _from("10.0.0.2") as c:
        assert await _try(c, PASSWORD) == 200


async def test_guessing_from_many_addresses_is_stopped_too() -> None:
    codes = []
    for i in range(throttle.TRIES_WIDE // throttle.TRIES + 1):
        async with _from(f"10.0.1.{i}") as c:
            codes += [await _try(c, "nope") for _ in range(throttle.TRIES)]
    assert codes.count(401) == throttle.TRIES_WIDE and codes[-1] == 429


async def test_an_attacker_elsewhere_does_not_lock_the_person_out() -> None:
    async with _from("66.6.6.6") as attacker:
        assert 429 in [await _try(attacker, "nope") for _ in range(30)]
    async with _from("10.0.0.1") as c:
        assert await _try(c, PASSWORD) == 200


async def test_a_browser_that_signed_in_before_is_never_locked_out_by_others() -> None:
    async with _from("10.0.0.1") as known:
        assert await _try(known, PASSWORD) == 200
        for i in range(8):  # someone in the same office and many others, all guessing
            async with _from("10.0.0.1" if i == 0 else f"10.0.2.{i}") as attacker:
                [await _try(attacker, "nope") for _ in range(throttle.TRIES + 1)]
        async with _from("10.0.0.1") as new_browser:
            assert await _try(new_browser, PASSWORD) == 429
        assert await _try(known, PASSWORD) == 200


async def test_a_known_browser_cannot_be_used_to_guess_without_limit_or_for_someone_else() -> None:
    await make_user("sam@x.test", PASSWORD)
    async with _from("10.0.0.1") as c:
        assert await _try(c, PASSWORD) == 200
        assert [await _try(c, "nope", "sam@x.test") for _ in range(throttle.TRIES + 1)][-1] == 429
        assert [await _try(c, "nope") for _ in range(throttle.TRIES + 1)][-1] == 429


async def test_the_lock_ends_on_its_own(monkeypatch) -> None:
    async with _from("10.0.0.1") as c:
        assert [await _try(c, "nope") for _ in range(throttle.TRIES + 1)][-1] == 429
        later = throttle._clock() + throttle.WINDOW_S
        monkeypatch.setattr(throttle, "_clock", lambda: later)
        assert await _try(c, PASSWORD) == 200


async def test_an_unknown_email_gets_the_same_answer_in_the_same_time() -> None:
    async def timed(email: str) -> tuple[float, dict]:
        async with _from("10.0.0.1") as c:
            start = time.perf_counter()
            r = await c.post("/api/auth/login", json={"email": email, "password": "nope"})
            assert r.status_code == 401
            return time.perf_counter() - start, r.json()

    known = [await timed(EMAIL) for _ in range(5)]
    unknown = [await timed("nobody@x.test") for _ in range(5)]
    assert known[0][1] == unknown[0][1]
    # Without the stand-in check an unknown email is answered some 25 times faster.
    assert min(t for t, _ in unknown) > min(t for t, _ in known) / 3


async def test_sign_in_works_while_redis_is_down_and_says_so(monkeypatch) -> None:
    said: list[str] = []
    monkeypatch.setattr(throttle, "_redis", lambda: Redis.from_url("redis://localhost:1/0"))
    monkeypatch.setattr(throttle.log, "warning", lambda event, **kw: said.append(event))
    async with _from("10.0.0.1") as c:
        assert await _try(c, "nope") == 401
        assert await _try(c, PASSWORD) == 200
    assert "sign_in.throttle_off" in said


async def test_the_browser_cookie_does_not_sign_anyone_in() -> None:
    async with _from("10.0.0.1") as c:
        r = await c.post("/api/auth/login", json={"email": EMAIL, "password": PASSWORD})
        cookie = r.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie.replace("samesite", "SameSite")
        device = c.cookies["oryn_device"]
        assert (await c.get("/api/auth/me", headers={"Authorization": f"Bearer {device}"})).status_code == 401


async def test_a_very_long_password_is_refused_before_it_is_hashed() -> None:
    async with _from("10.0.0.1") as c:
        assert await _try(c, "x" * 5000) == 422
