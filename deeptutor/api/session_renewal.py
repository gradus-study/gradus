# MIT-licensed project file (not derived from DeepTutor sources).
"""Renew a browser's session with the answer to an ordinary request."""

import asyncio

from fastapi import Response
from starlette.datastructures import Headers
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deeptutor.services.auth import renew_session, session_seconds_left


class SessionRenewalMiddleware:
    """Renewal waits for the answer, so a session ended by the request stays ended."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def renewing_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                offered = scope.get("state", {}).get("renewable_session")
                if offered is not None:
                    await _renew(message, *offered)
            await send(message)

        await self.app(scope, receive, renewing_send)


async def _renew(message: Message, token: str, cookie: dict) -> None:
    headers = Headers(raw=message.get("headers", []))
    # A route that sets or clears the cookie itself has the last word, and a
    # cached answer must never hold someone's session.
    if any(value.startswith(f"{cookie['key']}=") for value in headers.getlist("set-cookie")):
        return
    cache_control = headers.get("cache-control", "").lower()
    if "public" in cache_control or "max-age" in cache_control:
        return
    # Another writer may hold the database; other requests go on meanwhile.
    renewed = await asyncio.to_thread(renew_session, token)
    if renewed is None:
        return
    carrier = Response()
    carrier.set_cookie(value=renewed, max_age=session_seconds_left(renewed), **cookie)
    message["headers"] = [
        *message.get("headers", []),
        (b"set-cookie", carrier.headers["set-cookie"].encode("latin-1")),
    ]
