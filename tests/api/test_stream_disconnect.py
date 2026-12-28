"""Client disconnects and failures on the calendar and task-board event streams."""

import asyncio
import logging

from fastapi.testclient import TestClient
import pytest


@pytest.fixture
def stream_client(mu_isolated_root, make_user):
    from deeptutor.api.main import app
    from deeptutor.services.auth import issue_session

    user = make_user("stream-disconnect-user")
    token = issue_session(user.id)
    return TestClient(app, raise_server_exceptions=False), {
        "Authorization": f"Bearer {token}"
    }


@pytest.mark.parametrize("path", ["/api/calendar/stream", "/api/task-board/events"])
def test_stream_disconnect_does_not_log_an_error(stream_client, caplog, path):
    client, headers = stream_client

    with client.stream("GET", path, headers=headers) as response:
        assert response.status_code == 200
        assert next(response.iter_lines()).startswith("id:")

    assert not [record for record in caplog.records if record.levelname == "ERROR"]
    assert not any("No response returned" in record.getMessage() for record in caplog.records)
    assert not any(" 500" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/api/calendar/stream", "/api/task-board/events"])
@pytest.mark.parametrize("disconnect_at", ["immediate", "response_start", "first_body"])
async def test_raw_asgi_disconnect_does_not_log_an_error(stream_client, caplog, path, disconnect_at):
    from deeptutor.api.main import app

    _, headers = stream_client
    started = asyncio.Event()
    first_body = asyncio.Event()
    request_delivered = False
    messages = []

    async def receive():
        nonlocal request_delivered
        if not request_delivered:
            request_delivered = True
            return {"type": "http.request", "body": b"", "more_body": False}
        if disconnect_at == "immediate":
            return {"type": "http.disconnect"}
        await (started.wait() if disconnect_at == "response_start" else first_body.wait())
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.start":
            started.set()
        elif message["type"] == "http.response.body" and message.get("body"):
            first_body.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(name.lower().encode(), value.encode()) for name, value in headers.items()],
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    }
    with caplog.at_level(logging.DEBUG):
        await app(scope, receive, send)

    assert not any("No response returned" in record.getMessage() for record in caplog.records)
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
    assert not any(" 500" in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
async def test_stream_middlewares_pass_non_http_scopes_through():
    from deeptutor.api.main import (
        JsonErrorBoundaryMiddleware,
        RequestLanguageContextMiddleware,
        SelectiveAccessLogMiddleware,
    )

    observed = []

    async def downstream(scope, receive, send):
        observed.append(scope["type"])

    middleware = SelectiveAccessLogMiddleware(
        JsonErrorBoundaryMiddleware(RequestLanguageContextMiddleware(downstream))
    )
    scope = {"type": "lifespan"}

    await middleware(scope, None, None)

    assert observed == ["lifespan"]


@pytest.mark.parametrize(
    ("path", "router_name", "store_getter"),
    [
        ("/api/calendar/stream", "calendar", "get_calendar_store"),
        ("/api/task-board/events", "task_board", "get_task_board_store"),
    ],
)
def test_exception_raised_by_stream_is_logged_as_an_error(
    stream_client, monkeypatch, caplog, path, router_name, store_getter
):
    from deeptutor.api.routers import calendar, task_board

    class FailingStore:
        def revision(self):
            raise RuntimeError(f"synthetic {router_name} stream failure")

    router = calendar if router_name == "calendar" else task_board
    monkeypatch.setattr(router, store_getter, lambda: FailingStore())
    client, headers = stream_client

    with client.stream("GET", path, headers=headers) as response:
        assert response.status_code == 200
        assert list(response.iter_lines()) == []

    errors = [record for record in caplog.records if record.levelname == "ERROR"]
    assert any(f"synthetic {router_name} stream failure" in record.getMessage() for record in errors)


def test_error_before_stream_start_still_returns_json_500(stream_client, monkeypatch, caplog):
    from deeptutor.api.routers import calendar

    def fail_to_open_store():
        raise RuntimeError("synthetic calendar setup failure")

    monkeypatch.setattr(calendar, "get_calendar_store", fail_to_open_store)
    client, headers = stream_client

    response = client.get("/api/calendar/stream", headers=headers)

    assert response.status_code == 500
    assert response.json()["correlation_id"]
    assert any(
        record.levelname == "ERROR"
        and "synthetic calendar setup failure" in record.getMessage()
        for record in caplog.records
    )


@pytest.mark.asyncio
async def test_asgi_stream_disconnect_signal_is_not_logged(caplog):
    from starlette.responses import StreamingResponse

    from deeptutor.api.main import JsonErrorBoundaryMiddleware

    async def stream_app(scope, receive, send):
        async def content():
            yield "data: first\n\n"

        await StreamingResponse(content(), media_type="text/event-stream")(scope, receive, send)

    messages = []

    async def receive():
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body":
            raise OSError("client closed the stream")

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/stream",
        "raw_path": b"/stream",
        "query_string": b"",
        "headers": [],
        "server": ("testserver", 80),
        "client": ("testclient", 123),
    }

    await JsonErrorBoundaryMiddleware(stream_app)(scope, receive, send)

    assert [message["type"] for message in messages] == [
        "http.response.start",
        "http.response.body",
    ]
    assert not [record for record in caplog.records if record.levelname == "ERROR"]
