"""Exercise idle ASGI streams without loopback sockets or server lifespans."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time
from types import SimpleNamespace

from fastapi import Depends, FastAPI, WebSocket
from fastapi.responses import StreamingResponse
import pytest

from deeptutor.access import streams
from deeptutor.api.routers import auth as routes
from deeptutor.api.stream_guard import StreamGuardMiddleware
from deeptutor.multi_user import application_sessions as sessions
from deeptutor.multi_user import identity
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services import auth


@pytest.fixture
def account(make_user, monkeypatch):
    monkeypatch.setattr(streams, "RECHECK_SECONDS", 0.03)
    monkeypatch.setattr(streams, "CACHE_SECONDS", 0)

    async def inline_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr(
        streams, "asyncio", SimpleNamespace(**{**vars(asyncio), "to_thread": inline_thread})
    )
    return make_user("stream-user", username="alice")


class Connection:
    def __init__(self, app, token, *, kind="websocket", path="/socket"):
        self.incoming = asyncio.Queue()
        self.outgoing = asyncio.Queue()
        self.scope = {
            "type": kind,
            "asgi": {"version": "3.0", "spec_version": "2.4"},
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "http_version": "1.1",
            "headers": [(b"authorization", ("Bearer " + token).encode())],
            "client": ("test", 1),
            "server": ("app.example", 443),
            "method": "GET",
        }
        self.incoming.put_nowait(
            {"type": "websocket.connect"}
            if kind == "websocket"
            else {"type": "http.request", "body": b"", "more_body": False}
        )
        self.task = asyncio.create_task(app(self.scope, self.incoming.get, self.outgoing.put))

    async def next(self):
        return await asyncio.wait_for(self.outgoing.get(), 3)

    async def finish(self):
        await asyncio.wait_for(self.task, 3)


def app_with_streams(cleaned):
    app = FastAPI()
    app.add_middleware(StreamGuardMiddleware)

    @app.websocket("/socket")
    async def socket(ws: WebSocket):
        user_token = await routes.ws_require_auth(ws)
        if user_token is routes.ws_auth_failed:
            return
        subscription = asyncio.create_task(asyncio.Event().wait())
        try:
            await ws.accept()
            while True:
                await ws.send_text(await ws.receive_text())
        finally:
            subscription.cancel()
            await asyncio.gather(subscription, return_exceptions=True)
            routes.reset_current_user(user_token)
            cleaned.set()

    @app.get("/events", dependencies=[Depends(routes.require_auth)])
    async def events():
        async def producer():
            try:
                yield "data: ready\n\n"
                await asyncio.Event().wait()
            finally:
                cleaned.set()

        return StreamingResponse(producer(), media_type="text/event-stream")

    return app


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["websocket", "http"])
@pytest.mark.parametrize(
    "operation",
    ["logout", "oidc_logout", "disable", "delete", "remote_revoke", "db_failure", "generation"],
)
async def test_idle_stream_revocation(account, monkeypatch, kind, operation):
    cleaned = asyncio.Event()
    token = auth.issue_session(account.id)
    connection = Connection(
        app_with_streams(cleaned),
        token,
        kind=kind,
        path="/socket" if kind == "websocket" else "/events",
    )
    assert (await connection.next())["type"] == (
        "websocket.accept" if kind == "websocket" else "http.response.start"
    )
    if kind == "http":
        assert (await connection.next())["body"].startswith(b"data:")
    if operation == "logout":
        await asyncio.to_thread(sessions.revoke_session, token)
    elif operation == "oidc_logout":
        await asyncio.to_thread(sessions.revoke_and_take_id_token, token)
    elif operation == "disable":
        await asyncio.to_thread(identity.set_disabled, account.id, True)
    elif operation == "delete":
        await asyncio.to_thread(identity.delete_user, "alice")
    elif operation == "remote_revoke":
        # Another worker has no reference to this registry.
        await asyncio.to_thread(sessions._revoke, "token_digest", sessions.token_digest(token))
    elif operation == "db_failure":

        def fail(*_args, **_kwargs):
            raise sqlite3.OperationalError("synthetic database failure")

        monkeypatch.setattr(sessions.sqlite3, "connect", fail)
    else:
        users = identity.load_users()
        users["alice"]["session_generation"] = 1
        identity._write_users(users)
    closed = await connection.next()
    assert closed["type"] == ("websocket.close" if kind == "websocket" else "http.response.body")
    if kind == "websocket":
        assert closed["code"] == 4001
    else:
        assert closed["body"] == b"" and closed["more_body"] is False
    await connection.finish()
    assert cleaned.is_set()
    assert not streams.registry._leases


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["websocket", "http"])
@pytest.mark.wall_clock
async def test_independent_expiry_timer(account, monkeypatch, kind):
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", "1")
    monkeypatch.setattr(streams, "RECHECK_SECONDS", 3600)
    # Expiry is whole seconds (int(now) + TTL), so a session issued late in a second
    # expires before the handshake; start just after a boundary to leave it ~1 s.
    await asyncio.sleep(1 - time.time() % 1)  # noqa: TID251 -- verifies real JWT expiry at a second boundary
    token = auth.issue_session(account.id)
    cleaned = asyncio.Event()
    connection = Connection(
        app_with_streams(cleaned),
        token,
        kind=kind,
        path="/socket" if kind == "websocket" else "/events",
    )
    assert (await connection.next())["type"] == (
        "websocket.accept" if kind == "websocket" else "http.response.start"
    )
    if kind == "http":
        assert (await connection.next())["body"].startswith(b"data:")
    assert (await connection.next())["type"] == (
        "websocket.close" if kind == "websocket" else "http.response.body"
    )
    await connection.finish()
    assert cleaned.is_set()


@pytest.mark.asyncio
async def test_logout_targets_only_one_session(account, make_user):
    other = make_user("other-stream-user")
    tokens = [
        auth.issue_session(account.id),
        auth.issue_session(account.id),
        auth.issue_session(other.id),
    ]
    connections = [Connection(app_with_streams(asyncio.Event()), token) for token in tokens]
    for connection in connections:
        await connection.next()
    await asyncio.to_thread(sessions.revoke_session, tokens[0])
    assert (await connections[0].next())["type"] == "websocket.close"
    await connections[0].finish()
    for connection in connections[1:]:
        await connection.incoming.put({"type": "websocket.receive", "text": "still active"})
        assert (await connection.next())["text"] == "still active"
    await asyncio.to_thread(sessions.revoke_user_sessions, account.id)
    assert (await connections[1].next())["type"] == "websocket.close"
    await connections[1].finish()
    await asyncio.to_thread(sessions.revoke_user_sessions, other.id)
    await connections[2].next()
    await connections[2].finish()


@pytest.mark.asyncio
@pytest.mark.parametrize("direction", ["incoming", "outgoing"])
async def test_frame_check_without_idle_poll(account, monkeypatch, direction):
    monkeypatch.setattr(streams, "RECHECK_SECONDS", 3600)
    token = auth.issue_session(account.id)
    ready, proceed = asyncio.Event(), asyncio.Event()
    acted = []

    async def app(scope, receive, send):
        streams.bind_session(scope, token, account.id)
        await receive()
        await send({"type": "websocket.accept"})
        ready.set()
        if direction == "incoming":
            await receive()
            acted.append(True)
        else:
            await proceed.wait()
            await send({"type": "websocket.send", "text": "protected"})

    connection = Connection(StreamGuardMiddleware(app), token)
    await connection.next()
    await ready.wait()
    await asyncio.to_thread(sessions._revoke, "token_digest", sessions.token_digest(token))
    proceed.set()
    await connection.incoming.put({"type": "websocket.receive", "text": "action"})
    assert (await connection.next())["type"] == "websocket.close"
    await connection.finish()
    assert not acted


@pytest.mark.asyncio
async def test_casdoor_dependency_failure_closes_lease(account, monkeypatch):
    from deeptutor.access.casdoor_client import CasdoorClient, Denied

    async def unavailable(*args):
        raise Denied("synthetic_dependency_failure")

    monkeypatch.setattr(CasdoorClient, "acall", unavailable)
    token = auth.issue_session(account.id)
    session = sessions.active_session(sessions.token_digest(token))
    stopped = asyncio.Event()
    lease = streams.registry.register(
        streams.StreamIdentity(account.id, sessions.token_digest(token), session.expires_at),
        stopped,
    )
    try:
        assert not await lease.valid()
        assert stopped.is_set()
    finally:
        await streams.registry.unregister(lease)


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["calendar", "task_board"])
async def test_real_sse_entries_close_on_logout(account, monkeypatch, endpoint):
    from deeptutor.api.routers import calendar, task_board
    from deeptutor.services.task_board import TaskBoard

    store = SimpleNamespace(revision=lambda: 0, read=lambda: TaskBoard(cards=[]))
    module = calendar if endpoint == "calendar" else task_board
    monkeypatch.setattr(module, "get_" + endpoint + "_store", lambda: store)
    app = FastAPI()
    app.add_middleware(StreamGuardMiddleware)
    app.include_router(
        module.router, prefix="/api/" + endpoint, dependencies=[Depends(routes.require_auth)]
    )
    token = auth.issue_session(account.id)
    connection = Connection(
        app,
        token,
        kind="http",
        path="/api/" + endpoint + ("/stream" if endpoint == "calendar" else "/events"),
    )
    assert (await connection.next())["status"] == 200
    assert b"data:" in (await connection.next())["body"]
    sessions.revoke_session(token)
    assert (await connection.next())["more_body"] is False
    await connection.finish()
    assert not streams.registry._leases


@pytest.mark.asyncio
async def test_normal_ws_disconnect_unregisters(account):
    from starlette.websockets import WebSocketDisconnect

    cleaned = asyncio.Event()
    connection = Connection(app_with_streams(cleaned), auth.issue_session(account.id))
    await connection.next()
    await connection.incoming.put({"type": "websocket.disconnect", "code": 1000})
    with pytest.raises(WebSocketDisconnect):
        await connection.finish()
    assert cleaned.is_set()
    assert not streams.registry._leases


@pytest.mark.asyncio
async def test_completed_sse_unregisters(account):
    app = FastAPI()
    app.add_middleware(StreamGuardMiddleware)

    @app.get("/events", dependencies=[Depends(routes.require_auth)])
    async def events():
        async def producer():
            yield "data: complete\n\n"

        return StreamingResponse(producer(), media_type="text/event-stream")

    connection = Connection(app, auth.issue_session(account.id), kind="http", path="/events")
    await connection.next()
    await connection.next()
    assert (await connection.next())["more_body"] is False
    await connection.finish()
    assert not streams.registry._leases


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", [False, True])
async def test_idle_casdoor_account_recheck_closes_stream(account, monkeypatch, unavailable):
    from deeptutor.access import casdoor_client

    token = auth.issue_session(account.id)
    state = {"owner": "gradus", "id": account.id, "isForbidden": False}
    failed = False

    class Client:
        config = SimpleNamespace(organization="gradus")

        def __init__(self, config):
            pass

        async def acall(self, operation, user_id, deadline):
            if failed:
                raise casdoor_client.Denied("synthetic_dependency_failure")
            return state.copy()

        async def aclose(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(casdoor_client.Config, "from_env", lambda: None)
    monkeypatch.setattr(casdoor_client, "CasdoorClient", Client)
    connection = Connection(app_with_streams(asyncio.Event()), token)
    assert (await connection.next())["type"] == "websocket.accept"
    if unavailable:
        failed = True
    else:
        state["isForbidden"] = True
    assert (await connection.next())["code"] == 4001
    await connection.finish()
    assert not streams.registry._leases


def test_every_ws_entry_uses_shared_auth_and_guard():
    root = Path(__file__).parents[2]
    rows = [
        json.loads(line)
        for line in (root / "deeptutor/api/router_index.jsonl").read_text().splitlines()
    ]
    websocket_rows = [row for row in rows if row.get("kind") == "websocket"]
    assert len(websocket_rows) == 3
    for row in websocket_rows:
        source = root / (row["router"].split(":")[0].replace(".", "/") + ".py")
        assert "await ws_require_auth(" in source.read_text()
    assert (
        "app.add_middleware(StreamGuardMiddleware)" in (root / "deeptutor/api/main.py").read_text()
    )


def _failing_client(monkeypatch, state):
    from deeptutor.access import casdoor_client

    class Client:
        config = SimpleNamespace(organization="gradus")

        def __init__(self, config):
            pass

        async def acall(self, operation, user_id, deadline):
            if state["failure"]:
                raise casdoor_client.Denied(state["failure"])
            return {
                "owner": "gradus",
                "id": user_id,
                "isForbidden": state.get("forbidden", False),
            }

        async def aclose(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(casdoor_client.Config, "from_env", lambda: None)
    monkeypatch.setattr(casdoor_client, "CasdoorClient", Client)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["rpc_error", "deadline", "saturated", "http_error"])
async def test_an_undecided_upgrade_tells_the_browser_to_come_back(
    account, monkeypatch, caplog, failure
):
    state = {"failure": failure}
    _failing_client(monkeypatch, state)
    caplog.set_level("INFO")
    token = auth.issue_session(account.id)
    cleaned = asyncio.Event()
    connection = Connection(app_with_streams(cleaned), token)
    # A message that is already waiting must not be handled.
    connection.incoming.put_nowait({"type": "websocket.receive", "text": "too early"})
    assert (await connection.next())["type"] == "websocket.accept"
    closed = await connection.next()
    assert (closed["type"], closed["code"]) == ("websocket.close", 1013)
    await connection.finish()
    assert connection.outgoing.empty()
    assert cleaned.is_set()
    assert not streams.registry._leases
    assert f"reason={failure}" in caplog.text
    assert account.id not in caplog.text and token not in caplog.text

    state["failure"] = ""
    again = Connection(app_with_streams(asyncio.Event()), token)
    assert (await again.next())["type"] == "websocket.accept"
    await again.incoming.put({"type": "websocket.receive", "text": "hello"})
    assert (await again.next())["text"] == "hello"
    await asyncio.to_thread(sessions.revoke_session, token)
    assert (await again.next())["code"] == 4001
    await again.finish()


@pytest.mark.asyncio
async def test_a_refused_account_is_never_accepted(account, monkeypatch):
    _failing_client(monkeypatch, {"failure": "", "forbidden": True})
    connection = Connection(app_with_streams(asyncio.Event()), auth.issue_session(account.id))
    closed = await connection.next()
    assert (closed["type"], closed["code"]) == ("websocket.close", 4001)
    await connection.finish()


@pytest.mark.asyncio
async def test_an_undecided_event_stream_is_retryable_not_signed_out(account, monkeypatch):
    _failing_client(monkeypatch, {"failure": "rpc_error"})
    connection = Connection(
        app_with_streams(asyncio.Event()),
        auth.issue_session(account.id),
        kind="http",
        path="/events",
    )
    start = await connection.next()
    assert start["status"] == 503
    assert (b"retry-after", b"1") in start["headers"]
    await connection.next()
    await connection.finish()


@pytest.mark.asyncio
async def test_only_a_stream_that_never_opened_says_that_nothing_was_handled(account, monkeypatch):
    state = {"failure": ""}
    _failing_client(monkeypatch, state)
    connection = Connection(app_with_streams(asyncio.Event()), auth.issue_session(account.id))
    assert (await connection.next())["type"] == "websocket.accept"
    state["failure"] = "rpc_error"
    assert (await connection.next())["code"] == 4001
    await connection.finish()


@pytest.mark.asyncio
async def test_an_unreadable_account_store_is_accepted_only_to_say_so(
    account, monkeypatch, caplog
):
    caplog.set_level("INFO")

    def unreadable(token):
        raise identity.UserStoreUnavailable

    token = auth.issue_session(account.id)
    monkeypatch.setattr(routes, "decode_token", unreadable)
    connection = Connection(app_with_streams(asyncio.Event()), token)
    assert (await connection.next())["type"] == "websocket.accept"
    assert (await connection.next())["code"] == 1013
    await connection.finish()
    assert "reason=account_store" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "reason", "code"),
    [
        ([(b"authorization", b"Bearer wrong")], "unauthenticated", 4001),
        (None, "origin", 4003),
    ],
)
async def test_other_refusals_stay_before_accept_and_are_logged(
    account, caplog, headers, reason, code
):
    caplog.set_level("INFO")
    token = auth.issue_session(account.id)
    connection = Connection(app_with_streams(asyncio.Event()), token)
    connection.scope["headers"] = headers or [
        *connection.scope["headers"],
        (b"origin", b"https://attacker.example"),
    ]
    closed = await connection.next()
    assert (closed["type"], closed["code"]) == ("websocket.close", code)
    await connection.finish()
    assert f"reason={reason}" in caplog.text
    assert account.id not in caplog.text and token not in caplog.text
