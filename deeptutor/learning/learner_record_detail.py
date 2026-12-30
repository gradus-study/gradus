"""On-demand learner records: issued pointers, scoped reads, live source checks."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import sqlite3
from typing import TYPE_CHECKING, Any

from deeptutor.learning.condition_store import ConditionRecordStore
from deeptutor.learning.objective_conditions import ObjectiveConditions
from deeptutor.services.session.ports import session_reader

if TYPE_CHECKING:
    from deeptutor.learning.service import LearningService


class _SessionReadUnavailable(Exception):
    """A source's live state or timestamp is unavailable; do not emit any detail."""


class LearnerRecordDetailReader:
    """Read only in the caller's installed student/workspace scope, without writes."""

    def __init__(self, learning: LearningService) -> None:
        self.learning = learning
        self.sources: dict[str, tuple[dict, list[dict]] | None] = {}

    @staticmethod
    def _date(timestamp: float) -> str:
        return datetime.fromtimestamp(timestamp, UTC).date().isoformat()

    async def read(
        self, *, session_id: str, turn_id: str, ref: str, page: int, now: float
    ) -> dict[str, Any] | None:
        try:
            return await self._read(
                session_id=session_id, turn_id=turn_id, ref=ref, page=page, now=now
            )
        except _SessionReadUnavailable:
            return None

    async def _live_session(self, session_id: str):
        try:
            summaries = await self.reader.get_session_summaries([session_id])
        except Exception:
            raise _SessionReadUnavailable from None
        session = next((row for row in summaries if row["id"] == session_id), None)
        if session is not None and "deleted_at" not in session:
            raise _SessionReadUnavailable
        return session if session is not None and session["deleted_at"] is None else None

    async def _read(
        self, *, session_id: str, turn_id: str, ref: str, page: int, now: float
    ) -> dict[str, Any] | None:
        if not ObjectiveConditions.enabled():
            return None
        if page < 1 or (page != 1 and not ref.startswith("c")):
            return None
        self.reader = await asyncio.to_thread(session_reader)
        session = await self._live_session(session_id)
        turn = await self.reader.get_turn(turn_id)
        if (
            session is None
            or session.get("deleted_at") is not None
            or turn is None
            or turn.get("session_id") != session_id
            or turn.get("status") not in {"queued", "running", "waiting_input"}
        ):
            return None
        try:
            pointer, issued = await asyncio.to_thread(
                self.learning.resolve_record_detail_ref, session_id, turn_id, ref, now=now
            )
            if pointer is None:
                return None
            self.links = {
                entry.source_session_id: entry.ref
                for entry in reversed(issued)
                if entry.kind == "conversation"
            }
            if pointer.kind == "conversation":
                return await self._conversation(pointer, page)
            if pointer.kind == "mastery":
                return await self._mastery(pointer)
            return await self._trait(pointer)
        except (FileNotFoundError, sqlite3.OperationalError):
            # An uninitialized/missing academic library has no accessible records.
            return None

    async def _source(self, session_id: str):
        if session_id in self.sources:
            return self.sources[session_id]
        session = await self._live_session(session_id)
        if session is None or session.get("deleted_at") is not None:
            self.sources[session_id] = None
            return None
        messages = await self.reader.get_messages_for_context(session_id)
        owner_messages = {
            str(message["id"]): message for message in await self.reader.get_messages(session_id)
        }
        rows = []
        ordinal = 0
        for message in messages:
            if message["role"] == "user":
                ordinal += 1
                owner_message = owner_messages.get(str(message["id"]))
                if owner_message is None or owner_message.get("created_at") is None:
                    raise _SessionReadUnavailable
                rows.append(
                    {
                        "turn": ordinal,
                        "date": self._date(float(owner_message["created_at"])),
                        "learner_quote": str(message.get("content") or ""),
                        "turn_ids": set(),
                        "has_turn_identity": False,
                        "messages": [],
                    }
                )
            if rows:
                rows[-1]["messages"].append(message)
        for row in rows:
            group = row.pop("messages")
            # A regenerated answer reuses the user message's old turn ID.
            answers = [
                message
                for message in group
                if message["role"] == "assistant" and (message.get("metadata") or {}).get("turn_id")
            ]
            identities = answers or group
            messages_by_turn = {}
            row["has_turn_identity"] = any(
                (message.get("metadata") or {}).get("turn_id") for message in group
            )
            for message in identities:
                tid = str((message.get("metadata") or {}).get("turn_id") or "")
                if tid and not message.get("_metadata_error"):
                    turn = await self.reader.get_turn(tid)
                    if (
                        turn is not None
                        and turn.get("session_id") == session_id
                        and turn.get("status") not in {"failed", "cancelled"}
                    ):
                        messages_by_turn.setdefault(tid, [str(group[0]["id"])]).append(
                            str(message["id"])
                        )
            row["turn_ids"] = await asyncio.to_thread(
                self.learning.record_detail_live_turns, session_id, messages_by_turn
            )
        result = (
            session,
            [
                row
                for row in rows
                if (row["turn_ids"] or not row["has_turn_identity"]) and row["turn"] <= 10000
            ],
        )
        self.sources[session_id] = result
        return result

    async def _evidence(self, session_id: str, turn_id: str, quote: str):
        source = await self._source(session_id)
        if source is None:
            return None
        session, turns = source
        row = next((row for row in turns if turn_id in row["turn_ids"]), None)
        if row is None or not quote or quote not in row["learner_quote"]:
            return None
        return {
            "conversation_ref": self.links.get(session_id),
            "conversation_title": (session.get("title") or "Untitled")[:200],
            "turn": row["turn"],
            "learner_quote": quote[:4000],
        }

    async def _mastery(self, pointer):
        point = await asyncio.to_thread(
            self.learning.record_detail_point, pointer.path_id, pointer.kp_id
        )
        if (
            point is None
            or point.objective_conditions_version != pointer.conditions_version
            or not point.objective_conditions
        ):
            return None
        records = await asyncio.to_thread(
            self.learning.condition_records.records, pointer.kp_id, pointer.conditions_version
        )
        live = []
        evidence: dict[str, list[dict]] = {}
        for record in records:
            item = await self._evidence(record.session_id, record.turn_id, record.learner_quote)
            if item is None:
                continue
            live.append(record)
            if item["conversation_ref"] is not None:
                evidence.setdefault(record.condition_number, []).append(
                    {
                        **item,
                        "judged_at": self._date(record.assessed_at),
                    }
                )
        attainments = ConditionRecordStore.condition_attainments(live)
        conditions = [
            {
                "condition_id": str(index),
                "text": text[:4000],
                "attainment": attainments.get(str(index), "no_evidence"),
                "evidence": evidence.get(str(index), [])[-100:],
            }
            for index, text in enumerate(point.objective_conditions, 1)
            if pointer.condition_id is None or pointer.condition_id == str(index)
        ]
        if not conditions:
            return None
        return {"kind": "mastery", "ref": pointer.ref, "conditions": conditions[:30]}

    async def _trait(self, pointer):
        trait = await asyncio.to_thread(self.learning.record_detail_trait, pointer.trait_id)
        if trait is None:
            return None
        evidence = []
        has_live_support = False
        for item in trait["evidence"]:
            if item.get("excluded"):
                continue
            # All named support turns must survive, not just the quoted turn.
            transcript = await self._source(item["session_id"])
            live_ids = (
                set().union(*(row["turn_ids"] for row in transcript[1])) if transcript else set()
            )
            if not item["turn_ids"] or not set(item["turn_ids"]) <= live_ids:
                continue
            source = None
            if item["learner_quote"]:
                source = await self._evidence(
                    item["session_id"], item["quote_turn_id"], item["learner_quote"]
                )
                if source is None:
                    continue
            has_live_support = has_live_support or item["role"] != "counterexample"
            if source is not None and source["conversation_ref"] is not None:
                evidence.append({**source, "date": self._date(item["occurred_at"])})
        if not has_live_support:
            return None
        return {
            "kind": "trait",
            "ref": pointer.ref,
            "situation": trait["situation"][:4000],
            "ineffective_boundary": trait["failure_boundary"][:4000],
            "effective_approach": trait["approach"][:4000],
            "how_to_use": trait["tutor_use"][:4000],
            "alternative_explanations": [text[:4000] for text in trait["alternatives"][:10]],
            "future_check": trait["next_check"][:4000],
            "evidence": evidence[-100:],
        }

    async def _conversation(self, pointer, page: int):
        source = await self._source(pointer.source_session_id)
        if source is None:
            return None
        summaries = await asyncio.to_thread(
            self.learning.conversation_record_summaries, pointer.source_session_id
        )
        rows = source[1]
        start = (page - 1) * 20
        return {
            "kind": "conversation",
            "ref": pointer.ref,
            "page": page,
            "has_more": start + 20 < len(rows),
            "turns": [
                {
                    "turn": row["turn"],
                    "date": row["date"],
                    "learner_quote": row["learner_quote"][:4000] or "（本轮无文字）",
                    "tutor_reply_summary": "；".join(
                        dict.fromkeys(
                            summaries[tid] for tid in sorted(row["turn_ids"]) if tid in summaries
                        )
                    )[:1000]
                    or "（未记录讲解摘要）",
                }
                for row in rows[start : start + 20]
            ],
        }
