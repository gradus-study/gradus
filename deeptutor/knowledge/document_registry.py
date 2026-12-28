# Modified by the Gradus project, 2026.
"""Persistent service identities for one knowledge library."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from deeptutor.knowledge.metadata import read_library_metadata
from deeptutor.services.file_io import atomic_write_json, shared_path_lock

_LABEL_KEY = "library_search_label"
_DOCUMENTS_KEY = "library_search_documents"


def _relative_path(value: str) -> str:
    path = Path(value)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError("Document path must be relative to its library.")
    return path.as_posix()


def register_library_document(
    metadata_file: Path,
    relative_path: str,
    *,
    parse_artefacts: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Return the stored label and document id, creating missing identities atomically."""
    path = _relative_path(relative_path)
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        label = metadata.get(_LABEL_KEY)
        if not isinstance(label, str) or not label:
            label = str(uuid4())
            metadata[_LABEL_KEY] = label
        documents = metadata.setdefault(_DOCUMENTS_KEY, {})
        if not isinstance(documents, dict):
            raise ValueError("Library document registry is invalid.")
        entry = documents.get(path)
        if not isinstance(entry, dict):
            entry = {"document_id": str(uuid4()), "path": path, "parse_artefacts": {}}
            documents[path] = entry
        else:
            entry["path"] = path
            if parse_artefacts:
                entry.setdefault("parse_artefacts", {}).update(parse_artefacts)
        document_id = entry.get("document_id")
        if not isinstance(document_id, str):
            raise ValueError("Library document id is invalid.")
        atomic_write_json(metadata_file, metadata)
        return label, document_id


def ensure_library_label(metadata_file: Path) -> str:
    """Create a library label once and return the persisted value."""
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        label = metadata.get(_LABEL_KEY)
        if not isinstance(label, str) or not label:
            label = str(uuid4())
            metadata[_LABEL_KEY] = label
            atomic_write_json(metadata_file, metadata)
        return label


def document_registry(metadata_file: Path) -> dict[str, dict[str, Any]]:
    """Read entries keyed by their stored document id."""
    metadata = read_library_metadata(metadata_file)
    documents = metadata.get(_DOCUMENTS_KEY, {})
    if not isinstance(documents, dict):
        return {}
    return {
        entry["document_id"]: entry
        for entry in documents.values()
        if isinstance(entry, dict) and isinstance(entry.get("document_id"), str)
    }


def document_id_for_path(metadata_file: Path, relative_path: str) -> str | None:
    path = _relative_path(relative_path)
    return next(
        (
            document_id
            for document_id, entry in document_registry(metadata_file).items()
            if entry.get("path") == path
        ),
        None,
    )


def passage_id_for_position(
    metadata_file: Path, relative_path: str, source_digest: str, ordinal: int
) -> str | None:
    document_id = document_id_for_path(metadata_file, relative_path)
    if document_id is None:
        return None
    entry = document_registry(metadata_file).get(document_id, {})
    for passage in entry.get("parse_artefacts", {}).get("passages", []):
        if (
            passage.get("source_digest") == source_digest
            and passage.get("ordinal") == ordinal
        ):
            return passage.get("chunk_id")
    return None


def remove_library_document(metadata_file: Path, document_id: str) -> None:
    """Remove a document entry after its service record has been deleted."""
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        documents = metadata.get(_DOCUMENTS_KEY, {})
        if isinstance(documents, dict):
            metadata[_DOCUMENTS_KEY] = {
                path: entry
                for path, entry in documents.items()
                if not isinstance(entry, dict) or entry.get("document_id") != document_id
            }
            atomic_write_json(metadata_file, metadata)


def move_library_document(
    metadata_file: Path, document_id: str, new_relative_path: str
) -> None:
    """Update the stored path while retaining the document id."""
    new_path = _relative_path(new_relative_path)
    with shared_path_lock(metadata_file):
        metadata = read_library_metadata(metadata_file)
        documents = metadata.get(_DOCUMENTS_KEY, {})
        if not isinstance(documents, dict):
            raise ValueError("Library document registry is invalid.")
        entry = next(
            (
                value
                for value in documents.values()
                if isinstance(value, dict) and value.get("document_id") == document_id
            ),
            None,
        )
        if entry is None:
            raise KeyError("Document is missing from the library registry.")
        documents.pop(entry.get("path"), None)
        entry["path"] = new_path
        documents[new_path] = entry
        atomic_write_json(metadata_file, metadata)
