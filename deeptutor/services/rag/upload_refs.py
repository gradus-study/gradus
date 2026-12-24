# MIT-licensed project file (not derived from DeepTutor sources).
"""The ``upload_refs`` record field: one place for reads, writes and merging.

``upload_refs`` lists, per book, the uploaded files that produced it and the knowledge bases they
went into; each item carries ``kb``, ``file_id`` and ``filename``.  Records written before the
rename call it ``owui_refs`` (the first data was imported from Open WebUI).  Reads go through
``UploadRefs.read``, which prefers the new key and falls back to the old one; writes always use the
new key.  Nothing else may spell the old key.
"""

from __future__ import annotations

import logging
from typing import Any, Mapping, MutableMapping

logger = logging.getLogger(__name__)


class UploadRefs:
    KEY = "upload_refs"
    #: Pre-rename spelling; read-only compatibility, never written.  It is also the key the KB
    #: fingerprint of ``scripts/migrate/build_kbs.py`` hashes the refs under, so KBs built before the
    #: rename keep their fingerprint: never remove or change it.
    LEGACY_KEY = "owui_refs"

    @staticmethod
    def merge(existing: list[dict], new: list[dict]) -> list[dict]:
        """``existing`` followed by the refs of ``new`` not already there.

        Two refs are the same when ``(file_id, filename)`` match (as in
        ``runner._merge_duplicate_refs``).  A ref without a ``file_id`` is never collapsed."""
        out = [dict(r) for r in existing if isinstance(r, dict)]
        seen = {(r.get("file_id"), r.get("filename")) for r in out if r.get("file_id")}
        for ref in new:
            if not isinstance(ref, dict):
                continue
            if not ref.get("file_id"):
                out.append(dict(ref))
                continue
            key = (ref.get("file_id"), ref.get("filename"))
            if key not in seen:
                out.append(dict(ref))
                seen.add(key)
        return out

    @classmethod
    def read(cls, record: Mapping[str, Any] | None, *, where: str = "") -> list[dict]:
        """The record's refs (copies): ``upload_refs``, else ``owui_refs``, else ``[]``.

        When both keys are present they are merged and deduplicated by ``(file_id, filename)`` (the new key's
        items first) and one warning is logged; ``where`` names the record in that warning."""
        if not isinstance(record, Mapping):
            return []
        has_new = cls.KEY in record
        has_old = cls.LEGACY_KEY in record
        new = cls._items(record.get(cls.KEY))
        old = cls._items(record.get(cls.LEGACY_KEY))
        if has_new and has_old:
            logger.warning(
                "%s holds both %s and %s; merged by (file_id, filename)",
                where or "record", cls.KEY, cls.LEGACY_KEY,
            )
            return cls.merge(new, old)
        return new if has_new else old

    @classmethod
    def write(cls, record: MutableMapping[str, Any], refs: list[dict]) -> None:
        """Store ``refs`` under ``upload_refs`` and drop the legacy key from ``record``."""
        record[cls.KEY] = [dict(r) for r in refs if isinstance(r, dict)]
        record.pop(cls.LEGACY_KEY, None)

    @staticmethod
    def _items(value: Any) -> list[dict]:
        return [dict(r) for r in value if isinstance(r, dict)] if isinstance(value, list) else []
