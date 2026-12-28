"""Decode the app's session summary and long-history pointer for dialogue memory."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
import re
from typing import Any

from .attachment_notes import without_notes
from .turn_model import TurnMessage


def _is_tutoring_memory(text: str) -> bool:
    """The app's learning-mode summary is a versioned object with archive ids."""
    if not text.lstrip().startswith("{"):
        return False
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return (isinstance(value, dict) and value.get("version") == 1
            and isinstance(value.get("covered_archive_ids"), list))


# The app sends this pointer in place of an oversized latest exchange.
_RECALL_POINTER = re.compile(
    r"\[Tutoring history retained in exact recall\]\n"
    r"The latest prior exchange exceeds the inline history budget\. "
    r"Use read_source with source_id=(?P<archive_id>hs-tutor-[A-Za-z0-9_-]+)? for its original details\. "
    r"Do not infer missing answers, understanding, or preferences\.")


def _recall_pointer(rows: Sequence[Mapping[str, Any]]) -> re.Match[str] | None:
    """Recognize only the app's pointer in the expected position."""
    turns = [row for row in rows if row.get("role") != "system"]
    if len(turns) != 2 or rows[-2:] != turns or any(row.get("role") != "user" for row in turns):
        return None
    content = turns[0].get("content")
    return _RECALL_POINTER.fullmatch(content) if isinstance(content, str) else None


def _message_rows(messages: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    return [message for message in (messages or ())
            if isinstance(message, Mapping) and isinstance(message.get("role"), str)]


def oversized_exchange_id(messages: Sequence[Mapping[str, Any]]) -> str:
    """Return the archive id when the app replaced the latest exchange with a pointer."""
    match = _recall_pointer(_message_rows(messages))
    return (match["archive_id"] or "") if match else ""


def split_session_summary(
    messages: Sequence[Mapping[str, Any]],
) -> tuple[str, tuple[TurnMessage, ...]]:
    """Separate the app's leading learning summary from the remaining conversation.

    A leading system message is a summary only when it has the versioned tutoring-memory
    shape. The exact-recall pointer is removed from the history; attachment notes at the end
    of assistant messages are removed before the remaining rows are returned.
    """
    rows = _message_rows(messages)
    if _recall_pointer(rows):
        del rows[-2]
    summary = ""
    for i, row in enumerate(rows):
        if row["role"] != "system":
            break
        content = row.get("content")
        content = tuple(content) if isinstance(content, list) else content
        text = TurnMessage("system", content if content is not None else "").text
        if _is_tutoring_memory(text):
            summary = text
            del rows[i]
            break
    rows = [{**row, "content": without_notes(row["content"])}
            if row["role"] == "assistant" and isinstance(row.get("content"), str) else row
            for row in rows]
    rest = tuple(
        TurnMessage(
            message["role"],
            tuple(message["content"]) if isinstance(message.get("content"), list)
            else (message.get("content") if message.get("content") is not None else ""),
        )
        for message in rows
    )
    return summary, rest
