"""Live conversation sources shared by learner details and trait summaries."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from deeptutor.learning.earlier_turns import EarlierTurn
from deeptutor.services.session.ports import SessionReadPort


class RecordSourceUnavailable(Exception):
    """The owner's source state cannot be established; never return cached text."""


class LearnerRecordSources:
    """Request-local source cache; callers separately authorize refs or summary indexes."""

    def __init__(
        self,
        reader: SessionReadPort,
        live_turns: Callable[[str, dict[str, list[str]]], set[str]],
        *,
        target_turn_ids: dict[str, set[str]] | None = None,
    ) -> None:
        """Optionally restrict this request's source checks to named turns per session.

        Targets are copied for the lifetime of the session cache. None keeps full
        conversation and legacy-group checks; an empty mapping selects no turns.
        Ownership, current branch, timestamps and revocation checks still apply.
        """
        self.reader = reader
        self._live_turns = live_turns
        self._target_turn_ids = (
            None
            if target_turn_ids is None
            else {session: frozenset(turns) for session, turns in target_turn_ids.items()}
        )
        self._sources: dict[str, tuple[dict, list[dict]] | None] = {}
        self._turn_rows: dict[tuple[str, str], dict] = {}

    async def live_session(self, session_id: str) -> dict[str, Any] | None:
        """Read explicit deletion state, never the single-session fallback."""
        try:
            summaries = await self.reader.get_session_summaries([session_id])
            session = next((row for row in summaries if row["id"] == session_id), None)
            if session is not None and "deleted_at" not in session:
                raise RecordSourceUnavailable
            return session if session is not None and session["deleted_at"] is None else None
        except Exception:
            raise RecordSourceUnavailable from None

    async def session(self, session_id: str) -> tuple[dict, list[dict]] | None:
        """Return current-branch groups with owner timestamps and unrevoked identities."""
        if session_id in self._sources:
            return self._sources[session_id]
        session = await self.live_session(session_id)
        if session is None:
            self._sources[session_id] = None
            return None
        messages = await self.reader.get_messages_for_context(session_id)
        owner_messages = {
            str(message["id"]): message for message in await self.reader.get_messages(session_id)
        }
        targets = (
            None
            if self._target_turn_ids is None
            else self._target_turn_ids.get(session_id, frozenset())
        )
        rows = []
        for message in messages:
            if message["role"] == "user":
                owner_message = owner_messages.get(str(message["id"]))
                if owner_message is None or owner_message.get("created_at") is None:
                    raise RecordSourceUnavailable
                timestamp = float(owner_message["created_at"])
                rows.append(
                    {
                        "turn": len(rows) + 1,
                        "date": datetime.fromtimestamp(timestamp, UTC).date().isoformat(),
                        "created_at": timestamp,
                        "learner_quote": str(message.get("content") or ""),
                        "turn_ids": set(),
                        "legacy_live": False,
                        "messages": [],
                    }
                )
            if rows:
                rows[-1]["messages"].append(message)
        for row in rows:
            group = row["messages"]
            answers = [
                message
                for message in group
                if message["role"] == "assistant" and (message.get("metadata") or {}).get("turn_id")
            ]
            has_identity = any((message.get("metadata") or {}).get("turn_id") for message in group)
            messages_by_turn = {}
            # Until the new answer is saved, a reused user row still names the revoked old turn.
            for message in answers:
                tid = str(message["metadata"]["turn_id"])
                if targets is not None and tid not in targets:
                    continue
                if not message.get("_metadata_error"):
                    turn = await self.reader.get_turn(tid)
                    if (
                        turn is not None
                        and turn.get("session_id") == session_id
                        and turn.get("status") not in {"failed", "cancelled"}
                    ):
                        messages_by_turn.setdefault(tid, [str(group[0]["id"])]).append(
                            str(message["id"])
                        )
            if targets is None and not has_identity:
                # No turn ID exists in legacy transcripts; check every message's receipt instead.
                messages_by_turn[""] = [str(message["id"]) for message in group]
            if targets is not None and not messages_by_turn:
                continue
            live = await asyncio.to_thread(self._live_turns, session_id, messages_by_turn)
            row["turn_ids"] = live - {""}
            row["legacy_live"] = "" in live
        result = (
            session,
            [
                row
                for row in rows
                if (row["turn_ids"] or row["legacy_live"]) and row["turn"] <= 10000
            ],
        )
        self._sources[session_id] = result
        self._turn_rows.update(
            ((session_id, turn_id), row) for row in result[1] for turn_id in row["turn_ids"]
        )
        return result

    async def turn(self, session_id: str, turn_id: str) -> EarlierTurn | None:
        """Open one real answer and its question; never infer an answer from a user row."""
        if not session_id or not turn_id:
            return None
        source = await self.session(session_id)
        if source is None:
            return None
        row = self._turn_rows.get((session_id, turn_id))
        if row is None:
            return None
        messages = tuple(
            message
            for message in row["messages"]
            if message["role"] == "user"
            or (
                message["role"] == "assistant"
                and str((message.get("metadata") or {}).get("turn_id") or "") == turn_id
            )
        )
        return EarlierTurn(
            session_id=session_id,
            turn_id=turn_id,
            messages=messages,
            student_message=row["learner_quote"],
            tutor_reply="\n".join(
                str(message.get("content") or "")
                for message in messages
                if message["role"] == "assistant"
            ),
            turn_at=row["created_at"],
        )
