# MIT-licensed project file (not derived from DeepTutor sources).
"""Keep process log lines stored by older turns inside the session store.

Older turns saved server log lines as trace events. Those lines can name
internal addresses and other accounts' activity, so every way out drops them.
Event replay alone keeps an empty event in their place.
"""

from __future__ import annotations

from typing import Any

_TRACE_LAYER = "raw"
_ENVELOPE = ("type", "source", "stage", "session_id", "turn_id", "seq", "timestamp")

#: The same rule for ``turn_events`` rows. CASE keeps SQLite from parsing a
#: metadata value it cannot read, which would fail the whole query.
NOT_RAW_LOG_SQL = (
    "CASE WHEN json_valid(metadata_json) "
    "THEN COALESCE(json_extract(metadata_json, '$.trace_layer'), '') "
    f"ELSE '' END != '{_TRACE_LAYER}'"
)


def is_raw_log(event: Any) -> bool:
    metadata = event.get("metadata") if isinstance(event, dict) else None
    return isinstance(metadata, dict) and metadata.get("trace_layer") == _TRACE_LAYER


def blank_raw_log(event: dict[str, Any]) -> dict[str, Any]:
    """``event``, emptied when it is a log line.

    The browser takes events strictly by ``seq`` and asks for a replay whenever
    one is missing, so a dropped line would keep it asking forever.
    """
    if not is_raw_log(event):
        return event
    kept = {key: event[key] for key in _ENVELOPE if key in event}
    return {**kept, "content": "", "metadata": {"trace_layer": _TRACE_LAYER}}


def without_raw_logs(events: Any) -> Any:
    """``events`` without log lines; a value that is not a list passes through."""
    if not isinstance(events, list):
        return events
    return [event for event in events if not is_raw_log(event)]
