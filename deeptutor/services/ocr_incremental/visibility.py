"""What a reader may see of OCR queue and review records.

Library access is decided elsewhere (``multi_user.knowledge_access`` via
``resolve_queue_scope``); this only trims the records of a library the reader
may already open.  Admins, and anyone reading their own library, see every
field.  A non-admin reading a shared (admin) library gets an allowlist of
fields: no failure text, retry counts or upload references (which name other
users' uploaded files), and no excluded entries.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .intake import record_to_json
from .queue import QueuedFile


class OcrRecordView:
    """Serialises queue rows and review entries for one reader of one library."""

    #: queue fields a non-admin reader of a shared library receives
    SHARED_QUEUE_FIELDS: tuple[str, ...] = (
        "file_id",
        "kb_name",
        "sha256",
        "name",
        "state",
        "batch_id",
        "enqueued_at",
        "updated_at",
        "dispatched_at",
        "has_gaps",
        "gap_pages",
        "replaces",
        "duplicate_of",
    )
    #: review fields (file level and page level) a non-admin reader of a shared library receives
    SHARED_REVIEW_FIELDS: tuple[str, ...] = ("file_id", "name", "sha256", "pages")
    SHARED_PAGE_FIELDS: tuple[str, ...] = ("page", "state")
    #: queue states hidden from a non-admin reader of a shared library
    HIDDEN_STATES: frozenset[str] = frozenset({"excluded"})

    def __init__(self, *, redact: bool) -> None:
        self.redact = bool(redact)

    @classmethod
    def for_scope(cls, scope: Any) -> OcrRecordView:
        """``scope`` is the request's ``QueueScope``; its ``shared`` flag marks an admin library."""
        from deeptutor.access.account import get_current_user

        # Fail closed: a user object without the flag is treated as a non-admin.
        is_admin = getattr(get_current_user(), "is_admin", False) is True
        return cls(redact=bool(getattr(scope, "shared", False)) and not is_admin)

    def shows(self, row: QueuedFile) -> bool:
        return not self.redact or row.state not in self.HIDDEN_STATES

    def queue_record(self, row: QueuedFile) -> dict[str, Any]:
        item = record_to_json(row)
        return self._pick(item, self.SHARED_QUEUE_FIELDS) if self.redact else item

    def queue_records(self, rows: Iterable[QueuedFile]) -> list[dict[str, Any]]:
        return [self.queue_record(row) for row in rows if self.shows(row)]

    def review_page(self, page: dict[str, Any]) -> dict[str, Any]:
        return self._pick(page, self.SHARED_PAGE_FIELDS) if self.redact else page

    def review_files(self, files: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        if not self.redact:
            return list(files)
        out = []
        for entry in files:
            item = self._pick(entry, self.SHARED_REVIEW_FIELDS)
            if isinstance(item.get("pages"), list):
                item["pages"] = [
                    self.review_page(p) for p in item["pages"] if isinstance(p, dict)
                ]
            out.append(item)
        return out

    @staticmethod
    def _pick(item: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
        return {k: item[k] for k in fields if k in item}
