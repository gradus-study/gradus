"""Pipe ``learning_event`` callbacks mapped to wire events.

The Pipe hands over raw move data (``event_type``, ``phase``, ``move``, optional ``move_subtype``, ``kp_id`` and a
``payload``). This relay is the service boundary: it adds the envelope (schema, identity, ``seq``,
``move_vocab_version``, ``created_at``), validates it with the ``LearningEvent`` contract model, keeps the payload
to code-only keys (``kind``, ``source`` and, for a production move, ``difficulty``), caps a turn at 64 events and
buffers them so the caller can flush them once, right before ``done``, and only after a successful turn.

Events are produced only when the request declared the receiver
(``metadata.deeptutor.learning_ingest == {"schema": "tm.learning_event.v5"}``). A bad event is logged and dropped;
it never fails the turn. The turn's ``turn_focus`` is the last buffered event, flushed right before
``done`` on a normally delivered turn only.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import time
from typing import Any, Dict, List

from pydantic import ValidationError

from .contracts import (
    LEARNING_EVENT_SCHEMA,
    MAX_EVENTS_PER_TURN,
    learning_event_wire,
)
from .contracts import (
    MOVE_VOCAB_VERSION as MOVE_VOCAB_VERSION,
)
from .contracts import (
    PAYLOAD_KEYS_BY_TYPE as PAYLOAD_KEYS_BY_TYPE,
)
from .contracts import (
    PIPE_KEYS as PIPE_KEYS,
)
from .contracts import (
    LearningEvent as LearningEvent,
)
from .schemas import StreamEvent, TurnMetadata, TurnRequest

log = logging.getLogger("tm_service.learning")

class LearningEventRelay:
    """Per-turn validator and buffer for ``learning_event`` emitter events."""

    EVENT_TYPE = "learning_event"

    def __init__(self, turn: TurnRequest) -> None:
        self.session_id = str(getattr(turn, "session_id", ""))
        self.turn_id = str(getattr(turn, "turn_id", ""))
        raw = getattr(turn, "metadata", None)
        metadata = raw.model_dump(exclude_unset=True) if isinstance(raw, TurnMetadata) else raw
        deeptutor = metadata.get("deeptutor") if isinstance(metadata, Mapping) else None
        deeptutor = deeptutor if isinstance(deeptutor, Mapping) else {}
        declaration = deeptutor.get("learning_ingest")
        self.enabled = isinstance(declaration, Mapping) and dict(declaration) == {"schema": LEARNING_EVENT_SCHEMA}
        course_id = deeptutor.get("course_id")
        self.course_id = course_id if isinstance(course_id, str) and course_id else None
        self._buffer: List[Dict[str, Any]] = []
        self._seq = 0                    # buffered and immediate events share one sequence
        self._immediate = 0
        self._focus_seen = False

    def handles(self, event: Mapping[str, Any]) -> bool:
        return event.get("type") == self.EVENT_TYPE

    def add(self, event: Mapping[str, Any]) -> bool:
        """Validate one pipe event and buffer it; ``False`` (logged) when it was dropped."""
        if not self.enabled:
            log.debug("learning_event dropped: request did not declare learning_ingest for %s", LEARNING_EVENT_SCHEMA)
            return False
        if (isinstance(event.get("data"), Mapping)
                and event["data"].get("event_type") == "turn_focus" and self._focus_seen):
            log.warning("learning_event dropped: duplicate_focus")
            return False
        if len(self._buffer) + self._immediate >= MAX_EVENTS_PER_TURN:
            log.warning("learning_event dropped: more than %d events in a turn", MAX_EVENTS_PER_TURN)
            return False
        try:
            wire = self._wire(event.get("data"))
        except (ValueError, ValidationError):
            log.warning("learning_event dropped: invalid_event")
            return False
        self._buffer.append(wire)
        if wire["event_type"] == "turn_focus":
            self._focus_seen = True
        self._seq += 1
        return True

    def add_now(self, event: Mapping[str, Any]) -> StreamEvent | None:
        """Validate one event and return it for streaming right away (not buffered), or None (logged) when it was
        dropped. Used for answer-exposure facts: they must reach the receiver even when the turn
        is later stopped, fails or is superseded, so they cannot wait for the end-of-turn flush."""
        if not self.enabled:
            return None
        if isinstance(event.get("data"), Mapping) and event["data"].get("event_type") == "turn_focus":
            log.warning("learning_event dropped: immediate_focus")
            return None
        if len(self._buffer) + self._immediate >= MAX_EVENTS_PER_TURN:
            log.warning("learning_event dropped: more than %d events in a turn", MAX_EVENTS_PER_TURN)
            return None
        try:
            wire = self._wire(event.get("data"))
        except (ValueError, ValidationError):
            log.warning("learning_event dropped: invalid_event")
            return None
        self._seq += 1
        self._immediate += 1
        return StreamEvent(type=self.EVENT_TYPE, data=wire)

    def _wire(self, data: Any) -> Dict[str, Any]:
        return learning_event_wire(
            data, session_id=self.session_id, turn_id=self.turn_id,
            course_id=self.course_id, seq=self._seq, created_at=time.time(),
        )

    def flush(self) -> List[StreamEvent]:
        """The buffered events as stream events (once; the buffer is emptied)."""
        ordered = sorted(self._buffer, key=lambda wire: wire["event_type"] == "turn_focus")
        # Preserve monotonic wire sequence if a late non-focus event arrived after focus.
        for seq, wire in zip(sorted(w["seq"] for w in ordered), ordered):
            wire["seq"] = seq
        events = [StreamEvent(type=self.EVENT_TYPE, data=wire) for wire in ordered]
        self._buffer = []
        return events
