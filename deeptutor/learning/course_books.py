"""Course material references, identified by a KB and its raw-relative document key."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel


class CourseBook(BaseModel):
    kb_name: str | None = None
    document_key: str
    unresolved: bool = False
    available: bool | None = None
    unavailable_reason: Literal["revoked", "deleted", "unresolved"] | None = None


class CourseBookAvailability:
    """One access-checked snapshot of the libraries referenced by a response.

    Permission or inventory failures propagate rather than masquerading as a
    revoked grant. This projection never changes persisted book references.
    """

    def __init__(self, references: Iterable[tuple[str | None, str | None]]) -> None:
        from deeptutor.evidence import catalog

        libraries = {kb for kb, _key in references if kb}
        self.documents = {
            kb: frozenset(keys)
            for kb in libraries
            if (keys := catalog.library_documents(kb)) is not None
        }

    def status(self, kb: str | None, key: str | None) -> dict[str, Any]:
        """Return current availability; a null key checks the library itself."""
        reason = None
        if not kb:
            reason = "unresolved"
        elif kb not in self.documents:
            reason = "revoked"
        elif key is not None and key not in self.documents[kb]:
            reason = "deleted"
        return {"available": reason is None, "unavailable_reason": reason}

    def books(self, entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Annotate each reference without dropping unavailable entries."""
        return [
            {**entry, **self.status(entry["kb_name"], entry["document_key"])}
            for entry in entries
        ]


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
