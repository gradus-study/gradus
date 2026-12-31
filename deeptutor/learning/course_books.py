"""Course material references identified by stable evidence document ids."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class CourseMaterialMigrationRequired(ValueError):
    """Stored path references cannot be read as stable document identities."""


class CourseBook(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kb_name: str | None = None
    document_id: str = Field(min_length=1)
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

        libraries = {kb for kb, _identity in references if kb}
        self.documents = {
            kb: frozenset(keys)
            for kb in libraries
            if (keys := catalog.library_document_ids(kb)) is not None
        }
        self.locations = {
            identity: book.knowledge_base
            for identity, book in CourseBooks.unique_readable(catalog.list_books()).items()
        }

    def status(self, kb: str | None, key: str | None) -> dict[str, Any]:
        """Return current availability; a null key checks the library itself."""
        reason = None
        if key is not None:
            if key in self.locations:
                pass
            elif kb not in self.documents:
                reason = "revoked" if kb else "unresolved"
            else:
                reason = "unresolved" if key in self.documents[kb] else "deleted"
        elif not kb:
            reason = "unresolved"
        elif kb not in self.documents:
            reason = "revoked"
        return {"available": reason is None, "unavailable_reason": reason}

    def books(self, entries: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Annotate each reference without dropping unavailable entries."""
        return [
            {
                **entry,
                "kb_name": self.locations.get(entry["document_id"], entry["kb_name"]),
                **self.status(entry["kb_name"], entry["document_id"]),
            }
            for entry in entries
        ]


class CourseBooks:
    @staticmethod
    def unique_readable(books: Iterable[Any]) -> dict[str, Any]:
        """Keep only identities with exactly one entry in the visible catalog."""
        unique: dict[str, Any] = {}
        ambiguous: set[str] = set()
        for book in books:
            identity = book.document_id
            if not identity or identity in ambiguous:
                continue
            if identity in unique:
                del unique[identity]
                ambiguous.add(identity)
            else:
                unique[identity] = book
        return unique

    @staticmethod
    def entries(values: Iterable[Any], *, limit: int = 64) -> list[dict[str, Any]]:
        """Normalize stable references; legacy paths require an explicit migration."""
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for value in values:
            if isinstance(value, CourseBook):
                value = value.model_dump()
            if isinstance(value, Mapping):
                if "document_key" in value or not value.get("document_id"):
                    raise CourseMaterialMigrationRequired(
                        "Course material references require document_id migration"
                    )
                key = str(value["document_id"]).strip()
                kb = str(value.get("kb_name") or "").strip() or None
            else:
                raise CourseMaterialMigrationRequired(
                    "Course material references require document_id migration"
                )
            if not key or key in seen:
                continue
            seen.add(key)
            entries.append({"kb_name": kb, "document_id": key, "unresolved": kb is None})
            if len(entries) >= limit:
                break
        return entries

    @classmethod
    def resolve(cls, values: Iterable[Any], *, owner_id: str = "") -> list[dict[str, Any]]:
        """Read stored identities without resolving paths or rewriting persisted rows."""
        return cls.entries(values)
