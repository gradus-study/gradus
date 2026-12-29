# MIT-licensed project file (not derived from DeepTutor sources).
"""Relay of the answer's citation rows as one ``sources`` stream event.

The pipe emits one internal ``sources`` event after the answer text (``tm.services.citation_sources``). It is
forwarded only when the request declared the receiver (``metadata.deeptutor.citation_sources is True``): an app
without the declaration rejects unknown event types, so it never sees one. The event is buffered and flushed once,
right before ``done`` of a successful turn. A malformed event is logged and dropped; it never fails the turn.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any, List, Optional

from pydantic import ValidationError

from .schemas import SourcesEventData, StreamEvent, TurnMetadata, TurnRequest

log = logging.getLogger("tm_service.sources")


class CitationSourcesRelay:
    """Per-turn validator and one-slot buffer for the pipe's ``sources`` event."""

    EVENT_TYPE = "sources"
    #: ``metadata.deeptutor`` key by which the app declares that it accepts the event.
    DECLARATION_KEY = "citation_sources"

    def __init__(self, turn: TurnRequest) -> None:
        raw = getattr(turn, "metadata", None)
        metadata = raw.model_dump(exclude_unset=True) if isinstance(raw, TurnMetadata) else raw
        deeptutor = metadata.get("deeptutor") if isinstance(metadata, Mapping) else None
        deeptutor = deeptutor if isinstance(deeptutor, Mapping) else {}
        self.enabled = deeptutor.get(self.DECLARATION_KEY) is True
        self._data: Optional[dict[str, Any]] = None

    def handles(self, event: Mapping[str, Any]) -> bool:
        return event.get("type") == self.EVENT_TYPE

    def add(self, event: Mapping[str, Any]) -> bool:
        """Validate and keep the first event; ``False`` (logged) when it was dropped."""
        if not self.enabled:
            return False
        if self._data is not None:
            log.warning("sources dropped: more than one sources event in a turn")
            return False
        try:
            model = SourcesEventData.model_validate(event.get("data"))
        except ValidationError as exc:
            log.warning("sources dropped: %d validation error(s)", exc.error_count())
            return False
        self._data = model.model_dump(exclude_none=True)
        return True

    def flush(self) -> List[StreamEvent]:
        """The one ``sources`` event (empty when disabled or when the answer cited nothing)."""
        if not self.enabled or self._data is None:
            return []
        data, self._data = self._data, None
        return [StreamEvent(type=self.EVENT_TYPE, data=data)]
