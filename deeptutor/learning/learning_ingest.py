"""Buffer and validate v4 ``learning_event`` facts before atomic academic ingest.

The tm-service capability declares ``tm.learning_event.v5`` and buffers events
until stream completion. The receiver compares wire identities with the admitted
turn and derives account, workspace, course and path from host-owned context.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
import json
import logging
import math
import re
import time
from typing import Any, ClassVar

from deeptutor.learning.learning_data_vocabulary import LearningDataVocabulary
from deeptutor.learning.move_vocab import MoveVocabulary
from deeptutor.learning.notation import NotationDefinition, NotationPayload

logger = logging.getLogger(__name__)


class LearningIngestLimits:
    """Fixed limits; not configurable."""

    MAX_EVENTS_PER_TURN = 64
    MAX_PAYLOAD_BYTES = 8 * 1024
    MAX_STRING_CHARS = 2000
    MAX_MOVE_CHARS = 64
    #: TM sequence numbers live below this value; DT-produced events of a turn are numbered from it upwards.
    DT_SEQ_BASE = 1_000_000
    #: Raw lines buffered per turn before validation (the 64-event cap applies after validation).
    MAX_BUFFERED_LINES = 4 * MAX_EVENTS_PER_TURN
    #: Integers stored in INTEGER columns or payloads must fit SQLite's 64-bit range with room to spare.
    MIN_INT = -(2**31)
    MAX_INT = 2**31 - 1
    #: Code-like strings: ids, codes, vocabulary versions.
    CODE_PATTERN = re.compile(r"^[A-Za-z0-9_:.\-/]{1,128}$")
    MAX_CODE_CHARS = 64
    MAX_ID_CHARS = 128
    #: ``payload.document_key``: looser than an id, as document keys are file-like names.
    MAX_DOCUMENT_KEY_CHARS = 256


@dataclass(slots=True)
class IngestRequest:
    """One turn's buffered stream events plus everything the turn context knows about the turn."""

    session_id: str
    turn_id: str
    #: The ``course_id`` the request sent to tm-service (``""`` while unbound); envelopes must echo it.
    course_id: str
    learner_message: str
    user_id: str
    workspace_id: str
    #: Keys from the context's course block, used only when the turn has no ``tm_turn_records`` row.
    fallback_binding_id: str = ""
    fallback_path_id: str = ""
    events: list[Any] = field(default_factory=list)
    overflow: int = 0
    late: int = 0
    #: ``done`` (the turn completed), ``failed`` or ``cancelled``.
    outcome: str = "done"
    #: The regenerated turn and the abandoned edit branch, re-applied at write time in case the turn-start
    #: cascade was lost (``commit_turn`` or ``supersede_branch`` rolled back).
    superseded_turn_id: str = ""
    abandoned_message_ids: list[str] = field(default_factory=list)
    abandoned_turn_ids: list[str] = field(default_factory=list)
    candidate_kp_ids: frozenset[str] = frozenset()
    occurred_at: float | None = None
    delivered_at: float | None = None
    delivery_ref: dict[str, Any] | None = None
    message_id: str = ""


@dataclass(slots=True)
class NotationWrite:
    """One accepted notation item of the batch; ``seq`` names the event that introduced it."""

    seq: int
    definition: NotationDefinition


@dataclass(slots=True)
class ValidatedBatch:
    rows: list[dict[str, Any]]
    rejected: int
    error: str = ""
    #: Validated ``notation_introduced`` items of this batch, in ingest order.
    notation: list[NotationWrite] = field(default_factory=list)


class LearningPayloadFilter:
    """The payload whitelist copied from the published ``tm.learning_event.v5`` schema."""

    #: The payload schema. Every key has a fixed value kind; anything else is dropped and counted.
    #:   ``id``    code-like string, at most 128 characters (question/interaction/attempt ids)
    #:   ``code``  code-like string, at most 64 characters
    #:   ``notation_text`` / ``notation_key`` / ``notation_kind``  the notation fields of a
    #:                   ``notation_introduced`` event, judged by
    #:                   :class:`deeptutor.learning.notation.NotationPayload` (200 / 210 code points, kind enum)
    #:   ``int`` / ``number`` / ``bool``
    #:   ``codes``       list of at most 16 codes
    #:   ``document`` a document key: at most 256 characters, no whitespace or control characters
    #:   ``ids``         list of at most 32 ids (``exercise_ids``: the question-bank item ids of a
    #:                   ``hint_given`` / ``answer_shown`` event)
    #:   ``relation`` / ``navigation``  the ``turn_focus`` closed sets; the event-level rule strips
    #:                   them from every other event type
    KEY_KINDS: ClassVar[dict[str, str]] = {
        "question_id": "id",
        "reason": "code",
        "source": "code",
        "kind": "code",
        "norm_key": "notation_key",
        "validator": "code",
        "outcome": "code",
        "notation_kind": "notation_kind",
        "symbol": "notation_text",
        "meaning": "notation_text",
        "term_zh": "notation_text",
        "term_en": "notation_text",
        "passed": "bool",
        "hint_level": "int",
        "attempt_index": "int",
        "failure_codes": "codes",
        "candidate_moves": "codes",
        "signal_source": "code",
        # ``validator_result``: the production move set by the mastery tier.
        "final_move": "code",
        "exercise_ids": "ids",
        # The chapter of a ``hint_given`` / ``chapter_answers_seen`` event (``kind``).
        "document_key": "document",
        "chapter_key": "id",
        # This turn's focus, accepted only on ``turn_focus``.
        "points": "points",
        "navigation": "navigation",
    }
    ALLOWED_KEYS: ClassVar[frozenset[str]] = frozenset(KEY_KINDS)
    MAX_CODES = 16
    MAX_IDS = 32
    #: Answer-bearing or assistant-text keys are dropped wherever they occur.
    DENIED_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "content",
            "reply",
            "assistant",
            "answer",
            "answers",
            "accepted_answers",
            "explanation",
            "expected_answer",
            "correct",
        }
    )

    def __init__(self) -> None:
        self.dropped = 0

    @classmethod
    def denied(cls, key: Any) -> bool:
        name = str(key).strip().lower()
        return name in cls.DENIED_KEYS or name.startswith("correct_")

    def apply(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        kept: dict[str, Any] = {}
        for key, value in payload.items():
            kind = self.KEY_KINDS.get(key) if isinstance(key, str) else None
            if kind is None or self.denied(key):
                self.dropped += 1
                continue
            cleaned = self._value(kind, value)
            if cleaned is None:
                self.dropped += 1
                continue
            kept[key] = cleaned
        return kept

    def _value(self, kind: str, value: Any) -> Any:
        """The cleaned value, or ``None`` to drop it (counted by the caller; nested drops count here)."""
        limits = LearningIngestLimits
        if kind == "id":
            return self.code(value, limits.MAX_ID_CHARS)
        if kind == "points":
            return value
        if kind == "document":
            if (
                isinstance(value, str)
                and 0 < len(value) <= limits.MAX_DOCUMENT_KEY_CHARS
                and not any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value)
            ):
                return value
            return None
        if kind == "code":
            return self.code(value, limits.MAX_CODE_CHARS)
        if kind == "notation_text":
            return NotationPayload.text(value)
        if kind == "notation_key":
            return NotationPayload.norm_key_text(value)
        if kind == "notation_kind":
            return NotationPayload.kind(value)
        if kind == "bool":
            return value if isinstance(value, bool) else None
        if kind == "int":
            return self.integer(value)
        if kind == "number":
            return self.number(value)
        if kind == "relation":
            return value if value in LearningDataVocabulary.TURN_FOCUS_RELATIONS else None
        if kind == "navigation":
            return value if value in LearningDataVocabulary.TURN_FOCUS_NAVIGATIONS else None
        if kind == "codes":
            if not isinstance(value, (list, tuple)):
                return None
            codes: list[str] = []
            for item in value:
                code = self.code(item, limits.MAX_CODE_CHARS)
                if code is None or len(codes) >= self.MAX_CODES:
                    self.dropped += 1
                    continue
                codes.append(code)
            return codes
        if kind == "ids":
            if not isinstance(value, (list, tuple)):
                return None
            ids: list[str] = []
            for item in value:
                cleaned = self.code(item, limits.MAX_ID_CHARS)
                if cleaned is None or len(ids) >= self.MAX_IDS:
                    self.dropped += 1
                    continue
                ids.append(cleaned)
            return ids
        return None

    @staticmethod
    def code(value: Any, max_chars: int) -> str | None:
        if (
            isinstance(value, str)
            and len(value) <= max_chars
            and LearningIngestLimits.CODE_PATTERN.fullmatch(value) is not None
        ):
            return value
        return None

    @staticmethod
    def integer(value: Any) -> int | None:
        limits = LearningIngestLimits
        if (
            isinstance(value, int)
            and not isinstance(value, bool)
            and limits.MIN_INT <= value <= limits.MAX_INT
        ):
            return value
        return None

    @staticmethod
    def number(value: Any) -> float | None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        try:
            converted = float(value)
        except (OverflowError, ValueError):
            return None
        return converted if math.isfinite(converted) else None


class LearningEventValidator:
    """Checks one turn's envelopes and returns the rows to insert and the rejection count."""

    ENVELOPE_KEYS: ClassVar[frozenset[str]] = frozenset(
        {
            "schema",
            "session_id",
            "turn_id",
            "course_id",
            "seq",
            "event_type",
            "phase",
            "move",
            "move_subtype",
            "move_vocab_version",
            "kp_id",
            "payload",
            "created_at",
        }
    )
    _SCHEMA = re.compile(r"^tm\.learning_event\.v(\d+)(?:\.\d+)*$")
    _MOVE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_:.\-/]*$")

    def __init__(self, request: IngestRequest, outline_kp_ids: frozenset[str] | None) -> None:
        self._request = request
        self._outline = outline_kp_ids

    def validate(self) -> ValidatedBatch:
        request = self._request
        rejected = request.overflow + request.late
        envelopes = list(request.events)
        batch_error = self._batch_error(envelopes)
        if batch_error:
            return ValidatedBatch(rows=[], rejected=rejected + len(envelopes), error=batch_error)
        rows: list[dict[str, Any]] = []
        notation: list[NotationWrite] = []
        seen: set[int] = set()
        seen_focus = False
        for envelope in envelopes:
            row, dropped, definition = self._row(envelope)
            rejected += dropped
            if row is None:
                rejected += 1
                continue
            if row["seq"] in seen:
                rejected += 1  # same seq twice in one turn: the first one stands
                continue
            seen.add(row["seq"])
            if row["event_type"] == "turn_focus":
                # x-turn-focus: at most one focus per turn; the first valid one stands.
                if seen_focus:
                    rejected += 1
                    continue
                seen_focus = True
            if len(rows) >= LearningIngestLimits.MAX_EVENTS_PER_TURN:
                rejected += 1  # The 64-event cap counts valid, distinct events only
                continue
            rows.append(row)
            if definition is not None:
                notation.append(NotationWrite(seq=row["seq"], definition=definition))
        return ValidatedBatch(rows=rows, rejected=rejected, notation=notation)

    # ---- batch level ----------------------------------------------------------------------------

    def _batch_error(self, envelopes: list[Any]) -> str:
        request = self._request
        for envelope in envelopes:
            if not isinstance(envelope, Mapping):
                continue  # malformed lines are dropped one by one
            if envelope.get("schema") != LearningDataVocabulary.ENVELOPE_SCHEMA:
                return "unknown_schema"
        for envelope in envelopes:
            if not isinstance(envelope, Mapping):
                continue
            no_course_focus = (
                not request.course_id
                and "course_id" in envelope
                and envelope["course_id"] is None
                and envelope.get("event_type") == "turn_focus"
                and envelope.get("kp_id") is None
                and envelope.get("payload") == {"points": [], "navigation": "none"}
                and self._focus_valid(envelope, envelope["payload"])
            )
            if (
                envelope.get("session_id") != request.session_id
                or envelope.get("turn_id") != request.turn_id
                or (
                    not request.course_id
                    and envelope.get("event_type") == "turn_focus"
                    and not no_course_focus
                )
                or (
                    not no_course_focus
                    and (
                        envelope.get("course_id") is None
                        or envelope.get("course_id") != request.course_id
                    )
                )
            ):
                return "identity_mismatch"
        return ""

    # ---- event level ----------------------------------------------------------------------------

    def _row(self, envelope: Any) -> tuple[dict[str, Any] | None, int, NotationDefinition | None]:
        """The row for one envelope, the fields dropped from it and its notation item (``None`` rejects)."""
        if not isinstance(envelope, Mapping):
            return None, 0, None
        limits = LearningIngestLimits
        vocab = LearningDataVocabulary
        dropped = sum(1 for key in envelope if key not in self.ENVELOPE_KEYS)

        seq = envelope.get("seq")
        if not isinstance(seq, int) or isinstance(seq, bool) or not 0 <= seq < limits.DT_SEQ_BASE:
            return None, dropped, None
        event_type = envelope.get("event_type")
        # DT-produced types are DT's to write; tm-service may not send them.
        if event_type not in vocab.TM_EVENT_TYPES:
            return None, dropped, None
        if self._too_long(envelope):
            return None, dropped, None

        move = envelope.get("move", "")
        if move is None:
            move = ""
        if not isinstance(move, str) or len(move) > limits.MAX_MOVE_CHARS:
            return None, dropped, None
        if move and self._MOVE.fullmatch(move) is None:
            return None, dropped, None
        if not move and event_type == "move_executed":
            return None, dropped, None
        raw_version = envelope.get("move_vocab_version", "")
        if move and not MoveVocabulary.move_is_legal(
            raw_version if isinstance(raw_version, str) else "", move
        ):
            return None, dropped, None  # outside the published x-move-vocab, or an unknown version

        payload = envelope.get("payload", {})
        if payload is None:
            payload = {}
        if not isinstance(payload, Mapping):
            payload = {}
            dropped += 1
        try:
            raw_size = len(json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        except (TypeError, ValueError, RecursionError):
            return None, dropped, None
        if raw_size > limits.MAX_PAYLOAD_BYTES:
            return None, dropped, None
        # ``turn_focus`` carries required closed-set facts; a shape outside the contract rejects
        # the event. ``kp_id`` is required: its ``null`` is the explicit off-syllabus fact, not a drop.
        if event_type == "turn_focus":
            if not self._focus_valid(envelope, payload):
                return None, dropped, None
        # A notation item is valid only as the payload of its own event type.
        definition: NotationDefinition | None = None
        if event_type == NotationPayload.EVENT_TYPE:
            definition = NotationPayload.validate(payload)
            if definition is None:
                return None, dropped, None  # an invalid notation item is a dropped event
        else:
            # The notation fields belong to ``notation_introduced``; elsewhere they are stripped.
            payload, stripped = NotationPayload.strip(payload)
            dropped += stripped
            if event_type != "turn_focus":
                # Relation and navigation belong to ``turn_focus``; elsewhere they are stripped.
                for key in ("points", "relation", "navigation"):
                    if key in payload:
                        del payload[key]
                        dropped += 1
        payload_filter = LearningPayloadFilter()
        kept_payload = payload_filter.apply(payload)
        dropped += payload_filter.dropped
        payload_json = json.dumps(kept_payload, ensure_ascii=False, sort_keys=True)
        validator_failures_json: str | None = None
        template_fallback: int | None = None
        if event_type == "validator_result":
            if (
                "failure_codes" in kept_payload
            ):  # a dropped list stays NULL: "[]" would read as a pass
                validator_failures_json = json.dumps(
                    kept_payload["failure_codes"], ensure_ascii=False
                )
            template_fallback = int(kept_payload.get("outcome") == "template_fallback")

        phase, bad = self._choice(envelope.get("phase", ""), vocab.PHASES)
        dropped += bad
        move_subtype, bad = self._code_text(envelope.get("move_subtype", ""), limits.MAX_CODE_CHARS)
        dropped += bad
        move_vocab_version, bad = self._code_text(
            envelope.get("move_vocab_version", ""), limits.MAX_CODE_CHARS
        )
        dropped += bad
        if move and not MoveVocabulary.subtype_is_legal(move_vocab_version, move, move_subtype):
            move_subtype = (
                ""  # the subtype does not belong to this move: drop the field, keep the event
            )
            dropped += 1
        if event_type == "turn_focus":
            kp_id, bad = envelope["kp_id"], 0
        else:
            # A teach/qa focus whose kp is outside the outline keeps the event with a NULL kp; the
            # projection skips it and logs.
            kp_id, bad = self._kp(envelope.get("kp_id", ""))
        dropped += bad
        raw_created = envelope.get("created_at")
        created_at = LearningPayloadFilter.number(raw_created)
        if created_at is None and raw_created is not None:
            dropped += 1

        return (
            {
                "seq": seq,
                "schema": str(envelope.get("schema")),
                "event_type": event_type,
                "phase": phase,
                "move": move,
                "move_subtype": move_subtype,
                "move_vocab_version": move_vocab_version,
                "kp_id": kp_id,
                "payload_json": payload_json,
                "validator_failures_json": validator_failures_json,
                "template_fallback": template_fallback,
                "created_at": float(created_at) if created_at is not None else None,
            },
            dropped,
            definition,
        )

    def _focus_valid(self, envelope: Mapping[str, Any], payload: Mapping[str, Any]) -> bool:
        if "kp_id" not in envelope or set(payload) != {"points", "navigation"}:
            return False
        points = payload["points"]
        if not isinstance(points, list) or len(points) > 4:
            return False
        ids = []
        for point in points:
            if not isinstance(point, dict) or set(point) != {
                "kp_id",
                "relation",
                "coverage",
                "learner_said",
                "taught",
            }:
                return False
            kp = point["kp_id"]
            if (
                not isinstance(kp, str)
                or not LearningIngestLimits.CODE_PATTERN.fullmatch(kp)
                or kp not in self._request.candidate_kp_ids
                or kp in ids
            ):
                return False
            if point["relation"] not in ("teach", "qa") or point["coverage"] not in (
                "partial",
                "complete",
            ):
                return False
            for key, maximum in (("learner_said", 120), ("taught", 200)):
                text = point[key]
                if (
                    not isinstance(text, str)
                    or not 1 <= len(text) <= maximum
                    or not text.strip()
                    or any(ord(ch) < 32 or ch in "\u2028\u2029" for ch in text)
                    or re.search(r"[<>`]|\*\*|__|!?\[[^\]]*\]\(", text)
                ):
                    return False
            ids.append(kp)
        selected = next(
            (p["kp_id"] for p in points if p["relation"] == "teach"),
            points[0]["kp_id"] if points else None,
        )
        return envelope["kp_id"] == selected and (
            payload["navigation"] in ("continue", "next", "return", "new_topic")
            if points
            else payload["navigation"] == "none"
        )

    @classmethod
    def _too_long(cls, value: Any) -> bool:
        """Any string anywhere in the envelope above the 2000-character limit rejects the event."""
        stack = [value]
        while stack:
            item = stack.pop()
            if isinstance(item, str):
                if len(item) > LearningIngestLimits.MAX_STRING_CHARS:
                    return True
            elif isinstance(item, Mapping):
                stack.extend(item.keys())
                stack.extend(item.values())
            elif isinstance(item, (list, tuple)):
                stack.extend(item)
        return False

    @staticmethod
    def _choice(value: Any, allowed: tuple[str, ...]) -> tuple[str, int]:
        if value is None:
            return "", 0
        if isinstance(value, str) and value in allowed:
            return value, 0
        return "", 1

    @staticmethod
    def _code_text(value: Any, max_chars: int) -> tuple[str, int]:
        """``move_subtype`` and ``move_vocab_version`` are code-like or empty."""
        if value is None or value == "":
            return "", 0
        code = LearningPayloadFilter.code(value, max_chars)
        return (code, 0) if code is not None else ("", 1)

    def _kp(self, value: Any) -> tuple[str | None, int]:
        """A knowledge point must belong to the turn's path outline."""
        if value is None or value == "":
            return None, 0
        if not isinstance(value, str):
            return None, 1
        if self._outline is None or value not in self._outline:
            return None, 1
        return value, 0


class LateLearningEvents:
    """Wraps the post-done stream so the drain can count late ``learning_event`` lines."""

    def __init__(self, events: AsyncIterator[dict[str, Any]], buffer: LearningIngestBuffer) -> None:
        self._events = events
        self._buffer = buffer

    def __aiter__(self) -> LateLearningEvents:
        return self

    async def __anext__(self) -> dict[str, Any]:
        event = await self._events.__anext__()
        if isinstance(event, Mapping) and event.get("type") == LearningIngestBuffer.EVENT_TYPE:
            self._buffer.late += 1
        return event


class LearningIngestBuffer:
    """Per-turn buffer of ``learning_event`` lines, flushed once when the stream ends."""

    EVENT_TYPE = "learning_event"
    CAPABILITY_KEY = "learning_ingest"

    def __init__(
        self,
        *,
        declared: bool,
        session_id: str,
        turn_id: str,
        course_id: str,
        learner_message: str,
        course_block: Mapping[str, Any] | None,
        superseded_turn_id: str = "",
        abandoned: Mapping[str, Any] | None = None,
    ) -> None:
        self.declared = declared
        self.superseded_turn_id = str(superseded_turn_id or "")
        refs = abandoned if isinstance(abandoned, Mapping) else {}
        self.abandoned_message_ids = [str(v) for v in refs.get("message_ids") or [] if str(v)]
        self.abandoned_turn_ids = [str(v) for v in refs.get("turn_ids") or [] if str(v)]
        self._session_id = session_id
        self._turn_id = turn_id
        self._course_id = course_id
        self._learner_message = learner_message
        self._course_block = dict(course_block) if isinstance(course_block, Mapping) else None
        self.events: list[Any] = []
        self.overflow = 0
        self.late = 0
        self._flushed = False
        self.occurred_at = time.time()
        self.delivered_at: float | None = None
        self.delivery_ref: dict[str, Any] | None = None
        self.candidate_kp_ids: frozenset[str] = frozenset()

    @classmethod
    def declaration(cls) -> dict[str, str]:
        return {"schema": LearningDataVocabulary.ENVELOPE_SCHEMA}

    @classmethod
    def for_request(
        cls, payload: Mapping[str, Any], metadata: Mapping[str, Any], user_message: str
    ) -> LearningIngestBuffer:
        deeptutor = ((payload.get("metadata") or {}).get("deeptutor") or {}) if payload else {}
        learner = metadata.get("learner_message")
        buffer = cls(
            declared=deeptutor.get(cls.CAPABILITY_KEY) == cls.declaration(),
            session_id=str(payload.get("session_id") or ""),
            turn_id=str(payload.get("turn_id") or ""),
            course_id=str(deeptutor.get("course_id") or ""),
            learner_message=str(learner if isinstance(learner, str) else user_message or ""),
            course_block=metadata.get("course")
            if isinstance(metadata.get("course"), Mapping)
            else None,
            superseded_turn_id=str(metadata.get("superseded_turn_id") or ""),
            abandoned=metadata.get("tm_abandoned_refs"),
        )
        # The tutor can only name points this turn's snapshot (v3) showed it: the current point, its
        # prerequisites and the previous point.
        snapshot = deeptutor.get("mastery_snapshot") or {}
        points = [
            snapshot.get("current"),
            snapshot.get("previous"),
            *(snapshot.get("prerequisites") or []),
        ]
        buffer.candidate_kp_ids = frozenset(
            p["kp_id"] for p in points if isinstance(p, Mapping) and isinstance(p.get("kp_id"), str)
        )
        return buffer

    @property
    def event_types(self) -> frozenset[str]:
        return frozenset({self.EVENT_TYPE}) if self.declared else frozenset()

    def accept(self, data: Any) -> None:
        # The buffer holds at most 4 x 64 raw lines; the 64-event cap applies after validation.
        if len(self.events) >= LearningIngestLimits.MAX_BUFFERED_LINES:
            self.overflow += 1
            return
        self.events.append(data)

    def turn_focus_facts(self) -> dict[str, Any] | None:
        """The turn's last ``turn_focus`` as plain facts (kp_id, relation, navigation), for the session log.

        Read from the buffered lines, so it is available whether or not the write succeeds; it never
        decides anything (the projection owns the course cursor).
        """
        for event in reversed(self.events):
            if not isinstance(event, Mapping) or event.get("event_type") != "turn_focus":
                continue
            payload = event.get("payload")
            payload = payload if isinstance(payload, Mapping) else {}
            request = self.request("done")
            if not LearningEventValidator(request, None)._focus_valid(event, payload):
                return None
            kp_id = event.get("kp_id")
            return {
                "kp_id": kp_id if isinstance(kp_id, str) and kp_id else None,
                "points": [dict(p) for p in payload["points"]],
                "navigation": payload["navigation"],
            }
        return None

    @property
    def supersedes(self) -> bool:
        return bool(
            self.superseded_turn_id or self.abandoned_message_ids or self.abandoned_turn_ids
        )

    def late_counter(self, events: AsyncIterator[dict[str, Any]]) -> LateLearningEvents:
        return LateLearningEvents(events, self)

    def request(self, outcome: str) -> IngestRequest:
        from deeptutor.access.account import get_current_user
        from deeptutor.services.workspace.context import current_workspace_id

        block = self._course_block or {}
        return IngestRequest(
            session_id=self._session_id,
            turn_id=self._turn_id,
            course_id=self._course_id,
            learner_message=self._learner_message,
            user_id=str(getattr(get_current_user(), "id", "") or ""),
            workspace_id=current_workspace_id(),
            fallback_binding_id=str(block.get("binding_id") or ""),
            fallback_path_id=str(block.get("path_id") or ""),
            events=list(self.events),
            overflow=self.overflow,
            late=self.late,
            outcome=outcome,
            superseded_turn_id=self.superseded_turn_id,
            abandoned_message_ids=list(self.abandoned_message_ids),
            abandoned_turn_ids=list(self.abandoned_turn_ids),
            candidate_kp_ids=self.candidate_kp_ids,
            occurred_at=self.occurred_at,
            delivered_at=self.delivered_at,
            delivery_ref=self.delivery_ref,
        )

    async def flush(self, outcome: str) -> None:
        """Write the batch once. Never raises an ordinary exception: ingest never fails a turn.

        The write runs shielded in a worker thread, so a second cancellation cannot interrupt it, and the
        buffer counts as flushed only once that write (or its failure mark) has returned.
        """
        if self._flushed:
            return
        if not self.declared or not self._turn_id:
            self._flushed = True
            return
        if outcome == "done" and not (self.events or self.overflow or self.late or self.supersedes):
            self._flushed = True
            return
        try:
            request = self.request(outcome)
            from deeptutor.learning.learning_data import LearningDataStore

            started = time.monotonic()
            await asyncio.shield(asyncio.to_thread(LearningDataStore.ingest_default, request))
            self._flushed = True
            logger.debug(
                "learning ingest for %s took %.1f ms",
                self._turn_id,
                (time.monotonic() - started) * 1000,
            )
        except Exception:  # noqa: BLE001 - ingest must never fail the turn
            self._flushed = True
            logger.warning("learning ingest for turn %s failed", self._turn_id, exc_info=True)


__all__ = [
    "IngestRequest",
    "LateLearningEvents",
    "LearningEventValidator",
    "LearningIngestBuffer",
    "LearningIngestLimits",
    "LearningPayloadFilter",
    "NotationWrite",
    "ValidatedBatch",
]
