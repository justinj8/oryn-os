"""Slows down password guessing without letting anyone lock a colleague out.

Tries are counted in Redis over short fixed windows, so any lock ends by itself within WINDOW_S. A person at a new
browser is counted by email and address together; one address trying many emails, and one email tried from many
addresses, have wider limits of their own. A browser that has signed in before carries a signed cookie and is counted
on its own, so other people's wrong guesses never lock it out.

If Redis can't be reached, sign-in keeps working without limits and the log says so."""

import asyncio
import hashlib
import ipaddress
import math
import time

from oryn.core.logging import log

WINDOW_S = 300
TRIES = 10
TRIES_WIDE = 50


class TooManyTries(Exception):
    def __init__(self, retry_after_s: int) -> None:
        super().__init__("too many tries")
        self.retry_after_s = retry_after_s


def _redis():
    from oryn.observability.bus import get_event_bus

    return get_event_bus().redis


def _clock() -> float:
    return time.time()


def _place(address: str) -> str:
    """One household or office. An IPv6 customer gets a whole /64, so that counts as one address."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return address
    return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)


async def begin(email: str, address: str, device: str | None) -> list[str]:
    """Count a try before its password is checked, so a burst can't outrun the count. Returns what was counted, for
    ``succeeded``. Tries turned away here don't add to the wider counts."""
    who, place = hashlib.sha256(email.encode()).hexdigest()[:32], _place(address)
    if device:
        limits = [("browser", device, TRIES)]
    else:
        limits = [
            ("person", f"{who}:{place}", TRIES),
            ("address", place, TRIES_WIDE),
            ("email", who, TRIES_WIDE),
        ]
    now = _clock()
    window = int(now // WINDOW_S)
    counted = []
    try:
        async with asyncio.timeout(2):
            for kind, value, limit in limits:
                key = f"oryn:signin:{kind}:{value}:{window}"
                async with _redis().pipeline(transaction=True) as p:
                    n, _ = await p.incr(key).expire(key, WINDOW_S * 2).execute()
                counted.append(key)
                if n > limit:
                    log.warning("sign_in.throttled", by=kind)
                    raise TooManyTries(math.ceil((window + 1) * WINDOW_S - now))
    except TooManyTries:
        raise
    except Exception as e:
        log.warning("sign_in.throttle_off", reason="Redis can't be reached", error=type(e).__name__)
    return counted


async def succeeded(counted: list[str]) -> None:
    """The person got in: their own count starts again, and the wider ones forget this try."""
    if not counted:
        return
    try:
        async with asyncio.timeout(2), _redis().pipeline(transaction=True) as p:
            p.delete(counted[0])
            for key in counted[1:]:
                p.decr(key).expire(key, WINDOW_S * 2)
            await p.execute()
    except Exception as e:
        log.warning("sign_in.throttle_off", reason="Redis can't be reached", error=type(e).__name__)
