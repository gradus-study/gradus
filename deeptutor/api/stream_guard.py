"""ASGI stream boundary; cancellation unwinds handler and generator subscriptions."""

import asyncio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deeptutor.access.streams import TRY_AGAIN_LATER, registry


class StreamGuardMiddleware:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})["stream_guard"] = True
        stopped = asyncio.Event()
        lease = None
        opened = False
        wire_closed = False
        send_lock = asyncio.Lock()

        async def close_socket(code: int) -> None:
            """Close with a code that the browser can see when it is to come back.

            A close before the accept reaches the browser as a bare 403. Only
            "try again later" is therefore accepted first; nothing is received
            in between, so no message is handled.
            """
            if code == TRY_AGAIN_LATER and not opened:
                await send({"type": "websocket.accept"})
            await send({"type": "websocket.close", "code": code})

        async def guarded_send(message: Message) -> None:
            nonlocal lease, opened, wire_closed
            kind = message["type"]
            streaming = kind == "websocket.accept"
            if kind == "http.response.start":
                media_type = dict(message.get("headers", [])).get(b"content-type", b"")
                streaming = media_type.split(b";", 1)[0] in {
                    b"text/event-stream",
                    b"application/x-ndjson",
                }
            if streaming and lease is None:
                identity = scope.get("state", {}).get("stream_identity")
                if identity is None:
                    stopped.set()
                    await asyncio.Future()
                lease = registry.register(identity, stopped)
            if lease is not None and kind in {
                "websocket.accept",
                "websocket.send",
                "http.response.start",
                "http.response.body",
            }:
                if not await lease.valid():
                    await asyncio.Future()
            async with send_lock:
                if wire_closed or stopped.is_set():
                    return
                if kind == "websocket.close" and message.get("code") == TRY_AGAIN_LATER:
                    await close_socket(TRY_AGAIN_LATER)
                else:
                    await send(message)
                if streaming:
                    opened = True
                if kind == "websocket.close" or (
                    kind == "http.response.body" and not message.get("more_body", False)
                ):
                    wire_closed = True

        async def guarded_receive() -> Message:
            message = await receive()
            if lease is not None and message["type"] == "websocket.receive":
                if not await lease.valid():
                    # Do not return a revoked command to the handler.
                    await asyncio.Future()
            return message

        app_task = asyncio.create_task(self.app(scope, guarded_receive, guarded_send))
        stop_task = asyncio.create_task(stopped.wait())
        try:
            done, _ = await asyncio.wait({app_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
            if stop_task in done and stopped.is_set():
                app_task.cancel()
                await asyncio.gather(app_task, return_exceptions=True)
                async with send_lock:
                    undecided = lease is not None and lease.undecided
                    if not wire_closed:
                        if scope["type"] == "websocket":
                            # On an open socket something may have been handled already.
                            is_untouched = undecided and not opened
                            await close_socket(TRY_AGAIN_LATER if is_untouched else 4001)
                        elif opened:
                            await send(
                                {"type": "http.response.body", "body": b"", "more_body": False}
                            )
                        else:
                            await send(
                                {
                                    "type": "http.response.start",
                                    "status": 503 if undecided else 401,
                                    "headers": [(b"retry-after", b"1")] if undecided else [],
                                }
                            )
                            await send({"type": "http.response.body", "body": b""})
            else:
                await app_task
        finally:
            app_task.cancel()
            stop_task.cancel()
            await asyncio.gather(app_task, stop_task, return_exceptions=True)
            if lease is not None:
                await registry.unregister(lease)
