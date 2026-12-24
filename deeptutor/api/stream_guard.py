"""ASGI stream boundary; cancellation unwinds handler and generator subscriptions."""

import asyncio

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from deeptutor.access.streams import registry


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
                    if not wire_closed:
                        if scope["type"] == "websocket":
                            await send({"type": "websocket.close", "code": 4001})
                        elif opened:
                            await send(
                                {"type": "http.response.body", "body": b"", "more_body": False}
                            )
                        else:
                            await send(
                                {"type": "http.response.start", "status": 401, "headers": []}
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
