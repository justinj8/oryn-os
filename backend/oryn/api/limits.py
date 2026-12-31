"""Turns away requests nobody should be sending, once, before any route sees them: bodies that are too big,
and text or numbers the database can't store, which would otherwise fail halfway through."""

import json
import math
from typing import Any
from urllib.parse import unquote_to_bytes

from fastapi import status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 1_000_000
_TOO_BIG = "That request is over 1 MB. Send less at a time, or a link to the file instead of the file itself."
_UNSTORABLE = "That contains something that can't be saved: a null character, half an emoji or a number like NaN."


def _storable(value: Any) -> bool:
    """False for a null character, half of a surrogate pair, NaN or infinity anywhere in parsed JSON."""
    left = [value]
    while left:
        v = left.pop()
        if isinstance(v, str) and ("\x00" in v or any("\ud800" <= c <= "\udfff" for c in v)):
            return False
        if isinstance(v, float) and not math.isfinite(v):
            return False
        if isinstance(v, dict):
            left += [*v, *v.values()]
        elif isinstance(v, list):
            left += v
    return True


def _body_ok(body: bytes) -> bool:
    if not body:
        return True
    try:
        return _storable(json.loads(body))
    except (ValueError, RecursionError):  # a form, or JSON the route will turn away itself
        return b"\x00" not in unquote_to_bytes(body)


class RequestLimits:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def refuse(code: int, why: str) -> None:
            await JSONResponse({"detail": why}, code)(scope, receive, send)

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            return await refuse(status.HTTP_413_CONTENT_TOO_LARGE, _TOO_BIG)
        body, more = bytearray(), True
        while more:  # a body can also arrive in chunks, without saying how long it is
            message = await receive()
            if message["type"] == "http.disconnect":
                return None
            body += message.get("body", b"")
            more = message.get("more_body", False)
            if len(body) > MAX_BODY_BYTES:
                return await refuse(status.HTTP_413_CONTENT_TOO_LARGE, _TOO_BIG)
        if "\x00" in scope["path"] or b"%00" in scope["query_string"] or not _body_ok(bytes(body)):
            return await refuse(status.HTTP_422_UNPROCESSABLE_CONTENT, _UNSTORABLE)
        handed_on = False

        async def again() -> Message:
            nonlocal handed_on
            if handed_on:
                return await receive()
            handed_on = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, again, send)
