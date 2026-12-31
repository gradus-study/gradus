# Modified by the Gradus project, 2026.
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from deeptutor.api.contracts.turn_protocol import PROTOCOL_VERSION
from deeptutor.api.routers import auth, unified_ws
from deeptutor.app.service import TurnApplicationService
from deeptutor.services import i18n
from deeptutor.services.session.message_files import AttachmentUnavailable
from deeptutor.services.session.protocol import ActiveTurnConflict, ConversationChanged


class _Turns:
    def __init__(self) -> None:
        self.cancelled: list[tuple[str, str]] = []

    async def cancel_turn(self, turn_id: str, *, command_id: str) -> bool:
        self.cancelled.append((turn_id, command_id))
        return turn_id == "turn-1"

    async def check_active_turn(self, _session_id: str) -> dict[str, str]:
        return {"turn_id": "turn-1", "status": "recovering", "owner_id": "worker-b"}

    async def submit_user_reply(self, *_args, **_kwargs) -> bool:
        return False

    async def submit_user_input(self, *_args, **_kwargs) -> bool:
        return False


@pytest.fixture
def protocol_client(monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, _Turns]:
    turns = _Turns()

    async def allow(_ws):
        return None

    monkeypatch.setattr(auth, "ws_require_auth", allow)
    app = FastAPI()
    app.state.application_container = SimpleNamespace(turns=turns)
    app.include_router(unified_ws.router)
    return TestClient(app), turns


def test_ws_asks_an_outdated_page_to_refresh_in_a_frame_it_can_read(protocol_client) -> None:
    client, _turns = protocol_client
    refused = {
        "type": "protocol_error",
        "error_code": "unsupported_protocol_version",
        "message": "This page has been updated. Please refresh.",
        "retryable": False,
        "session_id": "",
        "turn_id": "",
    }
    with client.websocket_connect("/ws") as socket:
        # A page drops frames of any version but its own, so it gets its own back.
        for version in ("6.0", "7.0", "8.0"):
            socket.send_json({"type": "ping", "protocol_version": version})
            assert socket.receive_json() == {**refused, "protocol_version": version}
        # Nothing but a plain version number is repeated.
        for command in ({}, {"protocol_version": 6}, {"protocol_version": "<b>"}):
            socket.send_json({"type": "ping", **command})
            assert socket.receive_json() == {**refused, "protocol_version": PROTOCOL_VERSION}


@pytest.mark.parametrize(
    ("language", "message"),
    [("zh", "页面已更新，请刷新"), ("ja", "ページが更新されました。再読み込みしてください。")],
)
def test_ws_refresh_notice_uses_the_interface_language(
    protocol_client, monkeypatch, language, message
) -> None:
    client, _turns = protocol_client
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_ui_language",
        lambda default="en": language,
    )
    with client.websocket_connect("/ws") as socket:
        socket.send_json({"type": "ping", "protocol_version": "6.0"})
        assert socket.receive_json()["message"] == message


def test_ws_versions_heartbeats_active_state_and_command_ack(protocol_client) -> None:
    client, turns = protocol_client
    with client.websocket_connect("/ws") as socket:
        socket.send_json({"type": "ping", "protocol_version": "9.0"})
        assert socket.receive_json() == {"type": "pong", "protocol_version": "9.0"}

        socket.send_json(
            {
                "type": "check_active_turn",
                "session_id": "session-1",
                "protocol_version": "9.0",
            }
        )
        assert socket.receive_json() == {
            "type": "active_turn_info",
            "turn_id": "turn-1",
            "status": "recovering",
            "owner_id": "worker-b",
            "protocol_version": "9.0",
        }

        socket.send_json(
            {
                "type": "cancel_turn",
                "turn_id": "turn-1",
                "command_id": "cancel-1",
                "protocol_version": "9.0",
            }
        )
        assert socket.receive_json() == {
            "type": "command_ack",
            "command_id": "cancel-1",
            "command_type": "cancel_turn",
            "accepted": True,
            "turn_id": "turn-1",
            "error_code": "",
            "message": "",
            "protocol_version": "9.0",
        }

    assert turns.cancelled == [("turn-1", "cancel-1")]


def test_ws_requires_command_ids_for_retryable_mutations(protocol_client) -> None:
    client, turns = protocol_client
    with client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "type": "cancel_turn",
                "turn_id": "turn-1",
                "protocol_version": "9.0",
            }
        )
        frame = socket.receive_json()

    assert frame["type"] == "protocol_error"
    assert frame["error_code"] == "invalid_command"
    assert frame["protocol_version"] == "9.0"
    assert turns.cancelled == []


@pytest.fixture
def authenticated_ws_app(mu_isolated_root, make_user):
    from deeptutor.services.auth import issue_session

    make_user("ws-user", username="ws-user")
    app = FastAPI()
    turns = _Turns()
    app.state.application_container = SimpleNamespace(turns=turns)
    app.include_router(unified_ws.router)
    valid = issue_session("ws-user")
    expired = issue_session("ws-user", latest_expiry=0)
    return app, turns, valid, expired


@pytest.mark.parametrize("credential", ["missing", "bad", "expired"])
def test_ws_real_auth_rejects_missing_bad_and_expired_credentials(
    authenticated_ws_app, credential
) -> None:
    app, turns, valid, expired = authenticated_ws_app
    headers = {}
    if credential == "bad":
        headers["Authorization"] = "Bearer definitely-not-a-token"
    elif credential == "expired":
        headers["Authorization"] = f"Bearer {expired}"

    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws", headers=headers):
                pass
    assert getattr(exc.value, "code", None) == 4001


def test_ws_real_auth_rejects_a_token_after_its_session_expiry(
    authenticated_ws_app, monkeypatch
) -> None:
    app, _turns, _valid, _expired = authenticated_ws_app
    from deeptutor.services import auth as auth_service

    issued_at = int(auth_service.time.time())
    token = auth_service.issue_session("ws-user", latest_expiry=issued_at + 1)
    monkeypatch.setattr(auth_service.time, "time", lambda: issued_at + 2)

    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws", headers={"Authorization": f"Bearer {token}"}):
                pass
    assert getattr(exc.value, "code", None) == 4001


def test_ws_real_auth_accepts_valid_credential_and_rejects_bad_origin_without_turn(
    authenticated_ws_app,
) -> None:
    app, turns, valid, _expired = authenticated_ws_app
    with TestClient(app) as client:
        with client.websocket_connect(
            "/ws", headers={"Authorization": f"Bearer {valid}"}
        ) as socket:
            socket.send_json({"type": "ping", "protocol_version": PROTOCOL_VERSION})
            assert socket.receive_json()["type"] == "pong"

        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(
                "/ws",
                headers={
                    "Authorization": f"Bearer {valid}",
                    "Origin": "https://evil.example",
                },
            ):
                pass
    assert getattr(exc.value, "code", None) == 4003


@pytest.mark.parametrize(
    ("command", "error_code"),
    [
        (
            {
                "type": "cancel_turn",
                "turn_id": "finished-turn",
                "command_id": "stop-1",
            },
            "turn_not_active",
        ),
        (
            {
                "type": "submit_user_reply",
                "turn_id": "finished-turn",
                "command_id": "reply-1",
                "text": "answer",
            },
            "turn_not_waiting_input",
        ),
        (
            {
                "type": "user_input",
                "turn_id": "finished-turn",
                "command_id": "input-1",
                "content": "additional context",
            },
            "turn_not_active",
        ),
    ],
)
def test_ws_refuses_commands_for_a_turn_that_is_no_longer_available(
    protocol_client, command, error_code
) -> None:
    client, _turns = protocol_client

    with client.websocket_connect("/ws") as socket:
        socket.send_json({**command, "protocol_version": PROTOCOL_VERSION})
        frame = socket.receive_json()

    assert frame["type"] == "command_ack"
    assert frame["accepted"] is False
    assert frame["error_code"] == error_code
    assert frame["turn_id"] == "finished-turn"


def test_ws_invalid_json_is_rejected_and_next_valid_command_still_works(protocol_client):
    client, _turns = protocol_client

    with client.websocket_connect("/ws") as socket:
        socket.send_text("{")
        refused = socket.receive_json()
        assert refused["type"] == "protocol_error"
        assert refused["error_code"] == "invalid_json"
        assert refused["protocol_version"] == PROTOCOL_VERSION

        socket.send_json({"type": "ping", "protocol_version": PROTOCOL_VERSION})
        assert socket.receive_json() == {
            "type": "pong",
            "protocol_version": PROTOCOL_VERSION,
        }


@pytest.mark.parametrize("raw", ["[]", '"x"'])
def test_ws_non_object_json_is_rejected_and_next_valid_command_still_works(protocol_client, raw):
    client, _turns = protocol_client

    with client.websocket_connect("/ws") as socket:
        socket.send_text(raw)
        refused = socket.receive_json()
        assert refused["type"] == "protocol_error"
        assert refused["error_code"] == "invalid_command"
        assert refused["message"] == "WebSocket commands must be JSON objects."

        socket.send_json({"type": "ping", "protocol_version": PROTOCOL_VERSION})
        assert socket.receive_json() == {
            "type": "pong",
            "protocol_version": PROTOCOL_VERSION,
        }


@pytest.mark.parametrize(
    "overrides",
    [
        {"config": "bad"},
        {"config": []},
        {"config": False},
        {"history_references": "partner:p1:s1"},
        {"config": {"history_references": "partner:p1:s1"}},
        {"answer_by": "  partner:p1  "},
        {"config": {"answer_by": "  partner:p1  "}},
    ],
)
def test_ws_regenerate_rejects_malformed_or_retired_overrides(protocol_client, overrides) -> None:
    client, _turns = protocol_client
    turns = object.__new__(TurnApplicationService)
    turns._resolve = Mock(side_effect=AssertionError("must reject before admission"))
    client.app.state.application_container.turns = turns

    with client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "type": "regenerate",
                "protocol_version": "9.0",
                "session_id": "sess-1",
                "message_id": 2,
                "newest_seen_message_id": 2,
                "overrides": overrides,
            }
        )
        frame = socket.receive_json()
        assert frame["type"] == "protocol_error"
        assert frame["error_code"] == "regenerate_rejected"
        assert frame["message"].startswith("Unsupported option:")
        assert frame["session_id"] == "sess-1"
        socket.send_json({"type": "ping", "protocol_version": "9.0"})
        assert socket.receive_json()["type"] == "pong"

    turns._resolve.assert_not_called()


def test_ws_regenerate_must_name_the_message_it_replaces(protocol_client) -> None:
    client, _turns = protocol_client
    with client.websocket_connect("/ws") as socket:
        for named in ({}, {"message_id": 2}, {"newest_seen_message_id": 2}):
            socket.send_json(
                {"type": "regenerate", "protocol_version": "9.0", "session_id": "s", **named}
            )
            assert socket.receive_json()["error_code"] == "invalid_command"


def test_ws_edit_must_say_how_far_the_page_has_seen(protocol_client) -> None:
    client, _turns = protocol_client
    with client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "type": "start_turn",
                "protocol_version": "9.0",
                "content": "hi",
                "session_id": "s",
                "edited_message_id": 1,
            }
        )
        assert socket.receive_json()["error_code"] == "invalid_command"


def test_ws_names_the_files_a_message_cannot_have(protocol_client) -> None:
    client, turns = protocol_client
    item = {"type": "upload", "upload_id": "0" * 32}

    async def start_turn(payload):
        raise AttachmentUnavailable(payload["attachments"])

    turns.start_turn = start_turn
    command = {"type": "start_turn", "protocol_version": "9.0", "content": "hi"}
    with client.websocket_connect("/ws") as socket:
        socket.send_json({**command, "attachments": [item]})
        frame = socket.receive_json()
        assert frame["type"] == "protocol_error"
        assert frame["error_code"] == "attachment_unavailable"
        assert frame["metadata"] == {"attachments": [item]}
        # Contents and addresses belong to earlier versions.
        for old in ({"type": "image", "base64": "eA=="}, {**item, "url": "/x"}, {"type": "upload"}):
            socket.send_json({**command, "attachments": [old]})
            assert socket.receive_json()["error_code"] == "invalid_command"


@pytest.mark.parametrize("language", ["en", "zh", "ja"])
def test_ws_says_in_the_learners_language_why_a_turn_was_refused(
    protocol_client, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    client, turns = protocol_client
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_ui_language",
        lambda default="en": language,
    )
    busy, changed = (
        i18n._MESSAGES[language][f"api.conversation_{reason}"] for reason in ("busy", "changed")
    )
    named: list[tuple[int, int]] = []
    refusal: list[RuntimeError] = []

    async def start_turn(payload):
        if payload.get("edited_message_id"):
            raise ConversationChanged("The page has not seen every turn.")
        raise ActiveTurnConflict("Session already has an active turn: turn-1")

    async def regenerate_last_turn(_session_id, *, overrides, message_id, newest_seen_message_id):
        named.append((message_id, newest_seen_message_id))
        raise refusal.pop()

    turns.start_turn = start_turn
    turns.regenerate_last_turn = regenerate_last_turn
    regenerate = {
        "type": "regenerate",
        "protocol_version": "9.0",
        "session_id": "sess-1",
        "message_id": 2,
        "newest_seen_message_id": 3,
    }
    with client.websocket_connect("/ws") as socket:
        socket.send_json(
            {
                "type": "start_turn",
                "protocol_version": "9.0",
                "content": "hi",
                "session_id": "sess-1",
            }
        )
        frame = socket.receive_json()
        assert (frame["error_code"], frame["message"]) == ("start_turn_rejected", busy)

        socket.send_json(
            {
                "type": "start_turn",
                "protocol_version": "9.0",
                "content": "hi",
                "session_id": "sess-1",
                "edited_message_id": 1,
                "newest_seen_message_id": 2,
            }
        )
        frame = socket.receive_json()
        assert (frame["error_code"], frame["message"]) == ("conversation_changed", changed)

        refusal.append(ActiveTurnConflict("regenerate_busy"))
        socket.send_json(regenerate)
        frame = socket.receive_json()
        assert (frame["error_code"], frame["message"]) == ("regenerate_busy", busy)

        refusal.append(ConversationChanged("The message to regenerate is no longer the newest."))
        socket.send_json(regenerate)
        frame = socket.receive_json()
        assert (frame["error_code"], frame["message"]) == ("conversation_changed", changed)
        assert frame["session_id"] == "sess-1"
    assert named == [(2, 3), (2, 3)]


@pytest.mark.parametrize(
    "command, error_code",
    [
        ({"type": "subscribe_turn", "turn_id": "turn-1"}, "subscription_failed"),
        ({"type": "subscribe_session", "session_id": "sess-1"}, "subscription_failed"),
        ({"type": "check_active_turn", "session_id": "sess-1"}, "internal_error"),
    ],
)
def test_ws_failures_carry_a_reference_instead_of_the_exception_text(
    protocol_client, monkeypatch, caplog, command, error_code
) -> None:
    client, turns = protocol_client
    cause = "unable to open database file: /app/data/admin/chat.db"

    async def broken_stream(_id, after_seq=0):
        raise OSError(cause)
        yield

    async def broken(_id):
        raise OSError(cause)

    turns.subscribe_turn = turns.subscribe_session = broken_stream
    turns.check_active_turn = broken
    monkeypatch.setattr(i18n, "current_language", lambda default="en": "en")

    with caplog.at_level(logging.ERROR, logger=unified_ws.__name__):
        with client.websocket_connect("/ws") as socket:
            socket.send_json({**command, "protocol_version": "9.0"})
            frame = socket.receive_json()

    assert (frame["error_code"], frame["retryable"]) == (error_code, True)
    assert frame["message"].startswith("Something went wrong on the server.")
    reference = frame["message"].rsplit(" ", 1)[1].rstrip(")")
    logged = "".join(logging.Formatter().format(record) for record in caplog.records)
    assert cause in logged and reference in logged
