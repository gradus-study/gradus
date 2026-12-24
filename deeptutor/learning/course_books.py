"""Course material references, identified by a KB and its raw-relative document key."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import BaseModel


class CourseBook(BaseModel):
    kb_name: str | None = None
    document_key: str
    unresolved: bool = False


class CourseBooks:
    @staticmethod
    def entries(values: Iterable[Any], *, limit: int = 64) -> list[dict[str, Any]]:
        """Preserve legacy keys as unresolved references; never stringify mappings."""
        entries: list[dict[str, Any]] = []
        seen: set[tuple[str | None, str]] = set()
        for value in values:
            if isinstance(value, CourseBook):
                value = value.model_dump()
            if isinstance(value, Mapping):
                key = str(value.get("document_key") or "").strip()
                kb = str(value.get("kb_name") or "").strip() or None
            elif isinstance(value, str):
                key, kb = value.strip(), None
            else:
                continue
            if not key or (kb is not None and (kb, key) in seen):
                continue
            seen.add((kb, key))
            entries.append({"kb_name": kb, "document_key": key, "unresolved": kb is None})
            if len(entries) >= limit:
                break
        return entries

    @classmethod
    def resolve(cls, values: Iterable[Any], *, owner_id: str = "") -> list[dict[str, Any]]:
        """Resolve legacy keys in the owner's access scope without writing stored rows."""
        entries = cls.entries(values)
        missing = {entry["document_key"] for entry in entries if entry["unresolved"]}
        if not missing:
            return entries
        try:
            from deeptutor.access.account import get_current_user
            from deeptutor.evidence import catalog

            user = get_current_user()
            if owner_id and owner_id != user.id:
                return entries
            matches: dict[str, list[str]] = {}
            for book in catalog.list_books():
                if book.document_key in missing:
                    matches.setdefault(book.document_key, []).append(book.knowledge_base)
        except Exception:
            # An incomplete access/inventory read cannot establish uniqueness.
            return entries
        for entry in entries:
            locations = matches.get(entry["document_key"], [])
            if entry["unresolved"] and len(locations) == 1:
                entry.update(kb_name=locations[0], unresolved=False)
        return entries
