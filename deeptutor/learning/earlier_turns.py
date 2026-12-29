# MIT-licensed project file (not derived from DeepTutor sources).
"""Read a student's own, still-existing conversation turn."""

from __future__ import annotations

from dataclasses import dataclass

from deeptutor.services.session.ports import SessionMessage, session_reader


@dataclass(frozen=True, slots=True)
class EarlierTurn:
    session_id: str
    turn_id: str
    messages: tuple[SessionMessage, ...]


class EarlierTurnReader:
    """Reads earlier turns through the session owner's public reader."""

    @staticmethod
    async def read(session_id: str, turn_id: str) -> EarlierTurn | None:
        """Return the user/assistant rows for a live turn in the current student's scope."""
        if not session_id or not turn_id:
            return None
        reader = session_reader()
        session = await reader.get_session(session_id)
        if session is None or session.get("deleted_at") is not None:
            return None
        turn = await reader.get_turn(turn_id)
        if turn is None or turn.get("session_id") != session_id:
            return None
        messages = await reader.get_messages(session_id)
        answers = tuple(
            message
            for message in messages
            if str((message.get("metadata") or {}).get("turn_id") or "") == turn_id
            and message.get("role") == "assistant"
        )
        if not answers:
            return None
        selected: list[SessionMessage] = []
        for answer in answers:
            chain = await reader.get_messages_for_context(session_id, leaf_message_id=answer["id"])
            question = next(
                (message for message in reversed(chain) if message.get("role") == "user"), None
            )
            if question is None:
                return None
            # Regeneration keeps the original question and its old turn_id on this branch.
            if question not in selected:
                selected.append(question)
            selected.append(answer)
        return EarlierTurn(session_id=session_id, turn_id=turn_id, messages=tuple(selected))
