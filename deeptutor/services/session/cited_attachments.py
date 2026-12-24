"""Citations of files the student sent, told apart from citations of library books.

The tutor returns such a citation in the shape of a textbook one, with the textbook library's
name on it. Only this conversation's own messages say whether the file was sent here and still
exists, so rows are marked from them when emitted and again at every read; storage keeps what
was written.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
import json
import logging
import re
import sqlite3
from typing import Any

from .ports import ATTACHMENT_KEY_PREFIX
from .quote_attachments import is_quote

logger = logging.getLogger(__name__)

_KEY = re.compile(re.escape(ATTACHMENT_KEY_PREFIX) + r"([A-Za-z0-9][A-Za-z0-9._-]{0,127})")
#: The row field the web reader opens a sent file by.
MARKER_FIELD = "attachment"


def cited_attachment_id(row: Any) -> str | None:
    key = row.get("document_key") if isinstance(row, dict) else None
    match = _KEY.fullmatch(key) if isinstance(key, str) else None
    return match[1] if match else None


def cites_attachment(rows: Any) -> bool:
    return isinstance(rows, list) and any(cited_attachment_id(row) for row in rows)


def without_library(row: dict[str, Any]) -> dict[str, Any]:
    """The row with nothing on it that could open a book."""
    return {k: v for k, v in row.items() if k not in ("kb_name", MARKER_FIELD)}


def sent_files(records: Iterable[str | None]) -> dict[str, dict[str, str]]:
    """Files by ID from messages' stored attachment records; quoted passages are not files."""
    files: dict[str, dict[str, str]] = {}
    for text in records:
        try:
            items = json.loads(text or "[]")
        except ValueError:
            logger.warning("Unreadable attachment records on a message")
            continue
        for item in items if isinstance(items, list) else ():
            if not isinstance(item, dict) or is_quote(item):
                continue
            if attachment_id := str(item.get("id") or ""):
                files[attachment_id] = {
                    "attachment_id": attachment_id,
                    "filename": str(item.get("filename") or ""),
                    "mime_type": str(item.get("mime_type") or ""),
                }
    return files


class SentFiles:
    """The files of one conversation on all its branches, read at most once and only if cited."""

    def __init__(self, session_id: str, records: Callable[[], Iterable[str | None]]) -> None:
        self._session_id = session_id
        self._records = records
        self._files: dict[str, dict[str, str]] | None = None

    @classmethod
    def of_session(cls, conn: sqlite3.Connection, session_id: str) -> SentFiles:
        def records() -> list[str | None]:
            return [
                row[0]
                for row in conn.execute(
                    "SELECT attachments_json FROM messages "
                    "WHERE session_id=? AND role='user' ORDER BY id",
                    (session_id,),
                )
            ]

        return cls(session_id, records)

    def mark(self, rows: Sequence[Any]) -> list[Any]:
        return [self._marked(row) for row in rows]

    def _marked(self, row: Any) -> Any:
        attachment_id = cited_attachment_id(row)
        if attachment_id is None:
            return row
        if self._files is None:
            self._files = sent_files(self._records())
        file = self._files.get(attachment_id)
        if file is None:
            return {**without_library(row), MARKER_FIELD: {"missing": True}}
        return {
            **without_library(row),
            "title": file["filename"] or row.get("title") or "",
            MARKER_FIELD: {"session_id": self._session_id, **file},
        }

    def mark_events(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """The same events, the ``sources`` ones that cite a sent file replaced by marked copies."""
        return [self._marked_event(event) for event in events]

    def _marked_event(self, event: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(event, dict) or event.get("type") != "sources":
            return event
        metadata = event.get("metadata")
        rows = metadata.get("sources") if isinstance(metadata, dict) else None
        if not cites_attachment(rows):
            return event
        return {**event, "metadata": {**metadata, "sources": self.mark(rows)}}
