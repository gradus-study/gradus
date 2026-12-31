# Modified by the Gradus project, 2026.
"""Unified WebSocket adapter for turn execution and replayable streaming.

All mutating operations are commands on :class:`TurnApplicationService`.
Subscriptions and active-turn checks are deliberately read-only, including
when the owner worker has disappeared and leader recovery is still pending.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from pydantic import TypeAdapter, ValidationError

from deeptutor.api.contracts.turn_protocol import (
    PROTOCOL_VERSION,
    ClientCommand,
    StartTurnCommand,
)
from deeptutor.services.i18n import t
from deeptutor.services.public_errors import new_reference, public_message
from deeptutor.services.session.message_files import AttachmentRefused
from deeptutor.services.session.protocol import ActiveTurnConflict, ConversationChanged
from deeptutor.services.session.workspace_models import WorkspaceError

router = APIRouter()
logger = logging.getLogger(__name__)
_CLIENT_COMMAND_ADAPTER = TypeAdapter(ClientCommand)


def _clean_answers(value: Any) -> list[dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    cleaned: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        question_id = str(entry.get("questionId") or entry.get("id") or "").strip()
        if question_id:
            cleaned.append({"questionId": question_id, "text": str(entry.get("text") or "")})
    return cleaned or None


@router.websocket("/ws")
async def unified_websocket(ws: WebSocket) -> None:
    from deeptutor.access.account import reset_current_user
    from deeptutor.api.routers.auth import ws_auth_failed, ws_require_auth
    from deeptutor.app.container import get_application_container

    user_token = await ws_require_auth(ws)
    if user_token is ws_auth_failed:
        return

    await ws.accept()
    closed = False
    subscription_tasks: dict[str, asyncio.Task[None]] = {}

    # Resolve once after authentication. Context variables are copied into
    # subscription tasks, so the socket remains in one stable StoreScope.
    container = getattr(ws.app.state, "application_container", None)
    if container is None:
        container = get_application_container()
        await container.start()
    turns = container.turns

    async def safe_send(data: dict[str, Any], *, protocol_version: str = PROTOCOL_VERSION) -> None:
        nonlocal closed
        if closed:
            return
        try:
            payload = {**data, "protocol_version": protocol_version}
            await ws.send_text(json.dumps(payload, ensure_ascii=False, default=str))
        except Exception:
            closed = True

    async def send_protocol_error(
        message: str,
        *,
        error_code: str,
        session_id: str = "",
        turn_id: str = "",
        retryable: bool = False,
        metadata: dict[str, Any] | None = None,
        protocol_version: str = PROTOCOL_VERSION,
    ) -> None:
        await safe_send(
            {
                "type": "protocol_error",
                "error_code": error_code,
                "message": message,
                "retryable": retryable,
                "session_id": session_id,
                "turn_id": turn_id,
                # Left out when empty: a page of an earlier version must still read its refusal.
                **({"metadata": metadata} if metadata else {}),
            },
            protocol_version=protocol_version,
        )

    async def send_error(
        content: str,
        *,
        error_code: str,
        session_id: str = "",
        turn_id: str = "",
        retryable: bool = False,
        terminal: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        await send_protocol_error(
            content,
            error_code=error_code,
            session_id=session_id,
            turn_id=turn_id,
            retryable=retryable or terminal,
            metadata=metadata,
        )

    async def send_turn_refusal(
        exc: Exception, *, error_code: str, busy_code: str, session_id: str
    ) -> None:
        """Say why a turn did not start, in words when another page is the reason."""
        message, metadata = str(exc), None
        if isinstance(exc, ActiveTurnConflict):
            error_code, message = busy_code, t("api.conversation_busy")
        elif isinstance(exc, ConversationChanged):
            error_code, message = "conversation_changed", t("api.conversation_changed")
        elif isinstance(exc, AttachmentRefused):
            error_code, metadata = exc.error_code, {"attachments": exc.items}
        await send_error(
            message,
            error_code=error_code,
            session_id=session_id,
            terminal=True,
            metadata=metadata,
        )

    async def send_command_ack(
        msg: dict[str, Any],
        *,
        accepted: bool,
        error_code: str = "",
        message: str = "",
    ) -> None:
        await safe_send(
            {
                "type": "command_ack",
                "command_id": str(msg["command_id"]),
                "command_type": str(msg["type"]),
                "accepted": accepted,
                "turn_id": str(msg.get("turn_id") or ""),
                "error_code": error_code,
                "message": message,
            }
        )

    async def stop_subscription(key: str) -> None:
        task = subscription_tasks.pop(key, None)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def subscribe_turn(turn_id: str, after_seq: int = 0) -> None:
        async def _forward() -> None:
            try:
                async for event in turns.subscribe_turn(turn_id, after_seq=after_seq):
                    await safe_send(event)
            except asyncio.CancelledError:
                raise
            except Exception:
                reference = new_reference()
                logger.exception("Turn subscription failed (%s): %s", reference, turn_id)
                await send_error(
                    public_message(reference),
                    error_code="subscription_failed",
                    turn_id=turn_id,
                    retryable=True,
                )

        await stop_subscription(turn_id)
        subscription_tasks[turn_id] = asyncio.create_task(_forward())

    async def subscribe_session(session_id: str, after_seq: int = 0) -> None:
        async def _forward() -> None:
            try:
                async for event in turns.subscribe_session(session_id, after_seq=after_seq):
                    await safe_send(event)
            except asyncio.CancelledError:
                raise
            except Exception:
                reference = new_reference()
                logger.exception("Session subscription failed (%s): %s", reference, session_id)
                await send_error(
                    public_message(reference),
                    error_code="subscription_failed",
                    session_id=session_id,
                    retryable=True,
                )

        key = f"session:{session_id}"
        await stop_subscription(key)
        subscription_tasks[key] = asyncio.create_task(_forward())

    try:
        while not closed:
            raw = await ws.receive_text()
            try:
                decoded = json.loads(raw)
            except json.JSONDecodeError:
                await send_protocol_error("Invalid JSON.", error_code="invalid_json")
                continue

            if not isinstance(decoded, dict):
                await send_protocol_error(
                    "WebSocket commands must be JSON objects.",
                    error_code="invalid_command",
                )
                continue
            requested_version = decoded.get("protocol_version")
            if requested_version != PROTOCOL_VERSION:
                # A page drops every frame that does not carry its own version,
                # so this refusal is stamped with the version the page speaks.
                # Otherwise a page loaded before an update would wait forever.
                readable = isinstance(requested_version, str) and re.fullmatch(
                    r"\d{1,3}\.\d{1,3}", requested_version
                )
                await send_protocol_error(
                    t("api.page_outdated"),
                    error_code="unsupported_protocol_version",
                    protocol_version=requested_version if readable else PROTOCOL_VERSION,
                )
                continue
            try:
                command = _CLIENT_COMMAND_ADAPTER.validate_python(decoded)
            except ValidationError:
                await send_protocol_error(
                    "Command does not match the turn protocol.",
                    error_code="invalid_command",
                )
                continue

            # A continuing turn omits workspace_id to inherit its binding.
            # Filling defaults here would turn that omission into an explicit
            # null (and also turn an omitted parent into a root-branch edit).
            msg = (
                command.to_payload()
                if isinstance(command, StartTurnCommand)
                else command.model_dump(mode="python")
            )

            msg_type = msg.get("type")

            if msg_type in {"message", "start_turn"}:
                try:
                    _, turn = await turns.start_turn(
                        {
                            key: value
                            for key, value in msg.items()
                            if key not in {"type", "protocol_version"}
                        }
                    )
                except (RuntimeError, WorkspaceError) as exc:
                    await send_turn_refusal(
                        exc,
                        error_code="start_turn_rejected",
                        busy_code="start_turn_rejected",
                        session_id=str(msg.get("session_id") or ""),
                    )
                    continue
                await subscribe_turn(turn["id"])
                continue

            if msg_type == "ping":
                await safe_send({"type": "pong"})
                continue

            if msg_type in {"subscribe_turn", "resume_from"}:
                turn_id = str(msg.get("turn_id") or "").strip()
                if not turn_id:
                    await send_error("Missing turn_id.", error_code="missing_turn_id")
                    continue
                after_seq = int(
                    (msg.get("seq") if msg_type == "resume_from" else msg.get("after_seq")) or 0
                )
                await subscribe_turn(turn_id, after_seq=after_seq)
                continue

            if msg_type == "subscribe_session":
                session_id = str(msg.get("session_id") or "").strip()
                if not session_id:
                    await send_error("Missing session_id.", error_code="missing_session_id")
                    continue
                await subscribe_session(session_id, after_seq=int(msg.get("after_seq") or 0))
                continue

            if msg_type == "check_active_turn":
                session_id = str(msg.get("session_id") or "").strip()
                if not session_id:
                    await send_error("Missing session_id.", error_code="missing_session_id")
                    continue
                active = await turns.check_active_turn(session_id)
                await safe_send(
                    {
                        "type": "active_turn_info",
                        "turn_id": str((active or {}).get("turn_id") or ""),
                        "status": str((active or {}).get("status") or "none"),
                        "owner_id": str((active or {}).get("owner_id") or ""),
                    }
                )
                continue

            if msg_type == "unsubscribe":
                turn_id = str(msg.get("turn_id") or "").strip()
                session_id = str(msg.get("session_id") or "").strip()
                if turn_id:
                    await stop_subscription(turn_id)
                if session_id:
                    await stop_subscription(f"session:{session_id}")
                continue

            if msg_type == "cancel_turn":
                turn_id = str(msg.get("turn_id") or "").strip()
                if not turn_id:
                    await send_error("Missing turn_id.", error_code="missing_turn_id")
                    continue
                accepted = await turns.cancel_turn(turn_id, command_id=str(msg["command_id"]))
                if not accepted:
                    await send_command_ack(
                        msg,
                        accepted=False,
                        error_code="turn_not_active",
                        message=f"Turn is not active or recoverable: {turn_id}",
                    )
                else:
                    await send_command_ack(msg, accepted=True)
                continue

            if msg_type == "submit_user_reply":
                turn_id = str(msg.get("turn_id") or "").strip()
                if not turn_id:
                    await send_error("Missing turn_id.", error_code="missing_turn_id")
                    continue
                text = msg.get("text")
                accepted = await turns.submit_user_reply(
                    turn_id,
                    text=str(text) if text is not None else None,
                    answers=_clean_answers(msg.get("answers")),
                    command_id=str(msg["command_id"]),
                )
                if not accepted:
                    await send_command_ack(
                        msg,
                        accepted=False,
                        error_code="turn_not_waiting_input",
                        message=f"Turn {turn_id} is not awaiting a user reply.",
                    )
                else:
                    await send_command_ack(msg, accepted=True)
                continue

            if msg_type == "regenerate":
                session_id = str(msg.get("session_id") or "").strip()
                if not session_id:
                    await send_error("Missing session_id.", error_code="missing_session_id")
                    continue
                overrides = msg.get("overrides") if isinstance(msg.get("overrides"), dict) else None
                try:
                    _, turn = await turns.regenerate_last_turn(
                        session_id,
                        overrides=overrides,
                        message_id=msg["message_id"],
                        newest_seen_message_id=msg["newest_seen_message_id"],
                    )
                except (RuntimeError, WorkspaceError) as exc:
                    await send_turn_refusal(
                        exc,
                        error_code="regenerate_rejected",
                        busy_code="regenerate_busy",
                        session_id=session_id,
                    )
                    continue
                await subscribe_turn(turn["id"])
                continue

            if msg_type == "user_input":
                turn_id = str(msg.get("turn_id") or "").strip()
                if not turn_id:
                    await send_error(
                        "Missing turn_id for user_input.", error_code="missing_turn_id"
                    )
                    continue
                accepted = await turns.submit_user_input(
                    turn_id,
                    str(msg.get("content") or ""),
                    command_id=str(msg["command_id"]),
                    withdraw=str(msg.get("withdraw") or "") or None,
                )
                if not accepted:
                    await send_command_ack(
                        msg,
                        accepted=False,
                        error_code="turn_not_active",
                        message=f"Turn is not active: {turn_id}",
                    )
                else:
                    await send_command_ack(msg, accepted=True)
                continue

            await send_protocol_error(
                f"Unknown type: {msg_type}", error_code="unknown_message_type"
            )

    except WebSocketDisconnect:
        logger.debug("Client disconnected from /ws")
    except Exception as exc:
        reference = new_reference()
        logger.error("Unified WS error (%s): %s", reference, exc, exc_info=True)
        await send_error(public_message(reference), error_code="internal_error", retryable=True)
    finally:
        closed = True
        for key in list(subscription_tasks):
            await stop_subscription(key)
        if user_token is not None:
            reset_current_user(user_token)
