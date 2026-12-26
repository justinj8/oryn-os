"""Refuses request bodies nobody should be sending, before they are read into memory."""

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 1_000_000
_TOO_BIG = "That request is over 1 MB. Send less at a time, or a link to the file instead of the file itself."


class BodyLimit:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > MAX_BODY_BYTES:
            refusal = JSONResponse({"detail": _TOO_BIG}, status.HTTP_413_CONTENT_TOO_LARGE)
            return await refusal(scope, receive, send)
        taken = 0

        async def counted() -> Message:  # a body can also arrive in chunks, without saying how long it is
            nonlocal taken
            message = await receive()
            taken += len(message.get("body", b""))
            if taken > MAX_BODY_BYTES:
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, _TOO_BIG)
            return message

        await self.app(scope, counted, send)
