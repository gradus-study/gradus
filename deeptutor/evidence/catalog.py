# MIT-licensed project file (not derived from DeepTutor sources).
"""Public catalog and retrieval interface for evidence consumers."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from typing import Any

from deeptutor.access.knowledge import (
    list_visible_knowledge_bases,
    manager_for_resource,
    resolve_kb,
    resolve_kb_document_path,
    resolve_kb_manifest,
)
from deeptutor.core.errors import AccessError
from deeptutor.tools.rag_tool import rag_search


@dataclass(frozen=True, slots=True)
class TocEntry:
    """One persisted table-of-contents entry."""

    title: str
    level: int
    page: int | None


@dataclass(frozen=True, slots=True)
class BookEntry:
    """One visible document, identified by its knowledge base and stable document id."""

    knowledge_base: str
    document_key: str
    title: str
    kind: str | None = None
    discipline: str | None = None
    authors: tuple[str, ...] = ()
    authors_et_al: bool = False
    document_id: str = ""


@dataclass(frozen=True, slots=True)
class LibraryEntry:
    """Registration data for one library visible to the current account."""

    knowledge_base: str
    name: str
    source: str
    purpose: str | None
    discipline: str | None
    kind: str | None


@dataclass(frozen=True, slots=True)
class BookInfo:
    """A visible document's title and persisted table of contents."""

    knowledge_base: str
    document_id: str
    document_key: str
    title: str
    toc: tuple[TocEntry, ...]


@dataclass(frozen=True, slots=True)
class SourcePage:
    """One access-checked page reference from a visible source document."""

    knowledge_base: str
    document_key: str
    page: int
    title: str
    preview_url: str
    source_ref: dict[str, Any]


@dataclass(frozen=True, slots=True)
class VisualSource:
    """One access-checked visual and its source-document identity.

    ``source_text`` joins the record's caption, context, text, page context,
    table HTML and notes. ``model_content`` is the evidence-owned multimodal
    message content for every image the exact selection returned.
    """

    asset_id: str
    source_path: str
    page_number: int | None
    source_document_id: str
    region: list[float] | None
    text: str
    image_url: str
    url: str
    image: bytes
    mime_type: str
    input_sha256: str | None = None
    source_text: str = ""
    model_content: tuple[dict[str, Any], ...] = ()


class DocumentUnavailable(Exception):
    """A document is invisible, unreadable, or has no extractable text."""


class SourceUnavailable(DocumentUnavailable):
    """A source is invisible, changed, missing, or otherwise unavailable."""


class MalformedSourceReference(SourceUnavailable):
    """A source reference is not an exact source-page reference."""


def resolve_source_page(ref: Mapping[str, Any]) -> SourcePage:
    """Resolve and validate one public source-page reference.

    Args:
        ref: Public source mapping containing an exact ``source_ref``.

    Returns:
        The verified page identity and preview projection. The full-document
        URL is intentionally omitted from the returned value.

    Raises:
        MalformedSourceReference: ``source_ref`` is missing or not an exact
            page reference; nothing has been resolved.
        SourceUnavailable: The source is inaccessible or its document digest
            no longer matches. The resolver's learner-facing message is kept.
    """
    from deeptutor.services.rag import source_pages

    try:
        source_ref = source_pages.SourceRef.model_validate(ref.get("source_ref"))
    except ValueError as exc:
        raise MalformedSourceReference("The source reference is not an exact page") from exc
    try:
        source_pages.resolve_source(source_ref)
        public = source_pages.public_source(source_ref)
        return SourcePage(
            knowledge_base=str(public["kb_name"]),
            document_key=str(public["source"]),
            page=int(public["page"]),
            title=str(public["title"]),
            preview_url=str(public["preview_url"]),
            source_ref=dict(public["source_ref"]),
        )
    except source_pages.SourcePageError as exc:
        # Source-page errors are written to be shown to the learner.
        raise SourceUnavailable(str(exc)) from exc
    except Exception as exc:
        raise SourceUnavailable("The source page is unavailable or has changed") from exc


def visual_source(
    kb: str,
    *,
    asset_id: str | None = None,
    source_path: str | None = None,
    page: int | None = None,
    region: list[float] | None = None,
    source_hash: str | None = None,
    figure: str | None = None,
) -> VisualSource:
    """Resolve one exact visual from a knowledge base visible to the account.

    Args:
        kb: Knowledge-base name, authorized for the current account before
            resolving its storage directory internally.
        asset_id: Exact indexed visual asset identifier, if known.
        source_path: Relative source-document path, if known.
        page: One-based source page, if known.
        region: Optional normalized crop coordinates.
        source_hash: Expected source-document digest, if known.
        figure: Exact printed figure or table reference, if known.

    Returns:
        The selected visual record, source URLs, verified image bytes, and MIME type.

    Raises:
        SourceUnavailable: The knowledge base or visual is invisible, missing,
            or its source document changed. When retrieval reports why, the
            message is retrieval's explanation.
    """
    try:
        knowledge_base = str(kb or "").strip()
        resource = resolve_kb(knowledge_base, require_write=False)
        from deeptutor.services.rag.kb_paths import resolve_kb_dir
        from deeptutor.services.rag.source_visuals import retrieve_visual

        selectors = {
            key: value
            for key, value in {
                "asset_id": asset_id,
                "source_path": source_path,
                "page": page,
                "region": region,
                "source_hash": source_hash,
                "figure": figure,
            }.items()
            if value is not None
        }
        evidence = retrieve_visual(
            resolve_kb_dir(resource.base_dir, resource.name), knowledge_base, **selectors
        )
        if evidence.error or not evidence.images or not evidence.sources:
            raise SourceUnavailable(
                str(evidence.content or "") or "The visual source is unavailable or has changed"
            )
        record, image = evidence.images[0]
        source = evidence.sources[0]
        message = evidence.model_message() or {}
        return VisualSource(
            asset_id=str(record.get("asset_id") or ""),
            source_path=str(record.get("source_path") or ""),
            page_number=record.get("page_number"),
            source_document_id=str(record.get("source_document_id") or ""),
            region=record.get("region"),
            text=str(record.get("text") or ""),
            image_url=str(source.get("visual_asset_url") or ""),
            url=str(source.get("url") or ""),
            image=bytes(image),
            mime_type=str(record.get("mime_type") or ""),
            input_sha256=_optional_text(record.get("input_sha256")),
            source_text="\n".join(
                str(record.get(key) or "")
                for key in ("caption", "context", "text", "page_context", "table_html", "notes")
            ),
            model_content=tuple(message.get("content") or ()),
        )
    except SourceUnavailable:
        raise
    except Exception as exc:
        raise SourceUnavailable("The visual source is unavailable or has changed") from exc


def storage_identity(kb: str) -> str:
    """Return the resolved storage directory of a visible knowledge base, as text.

    The value identifies where the knowledge base's sources are read from: a
    linked library resolves to its external folder, so reconnecting the same
    name to another folder yields a different identity. Callers use it only as
    a cache key; it is not a path to read from.

    Args:
        kb: Knowledge-base reference, authorized for the current account.

    Raises:
        SourceUnavailable: The knowledge base is invisible or cannot be resolved.
    """
    try:
        resource = resolve_kb(str(kb or "").strip(), require_write=False)
        from deeptutor.services.rag.kb_paths import resolve_kb_dir

        return str(resolve_kb_dir(resource.base_dir, resource.name))
    except Exception as exc:
        raise SourceUnavailable("The knowledge base is unavailable") from exc


def list_libraries() -> list[LibraryEntry]:
    """List registered libraries visible to the current account, including empty ones.

    Returns:
        Access-checked library registrations.
        Purpose and discipline are bibliographic values; kind is the registered type.
        Source is the registered source, falling back to the resource's owner scope.
    """
    libraries: list[LibraryEntry] = []
    for row in list_visible_knowledge_bases():
        knowledge_base = str(row.get("id") or "").strip()
        if not knowledge_base:
            continue
        resource = _visible_resource(knowledge_base)
        if resource is None:
            continue
        entry = manager_for_resource(resource).get_kb_entry(resource.name)
        if entry is None:
            continue
        libraries.append(
            LibraryEntry(
                knowledge_base=knowledge_base,
                name=resource.name,
                source=_optional_text(entry.get("source")) or resource.source,
                purpose=_optional_text(entry.get("purpose")),
                discipline=_optional_text(entry.get("discipline")),
                kind=_optional_text(entry.get("type")),
            )
        )
    return libraries


def list_books() -> list[BookEntry]:
    """List documents in the knowledge bases visible to the current account.

    The access facade supplies the ambient visibility set. Each inventory is
    then read through its access-checked manifest projection.

    Returns:
        Visible documents with bibliographic metadata. Empty libraries are skipped.
    """
    from deeptutor.knowledge.document_registry import registered_document_ids
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    books: list[BookEntry] = []
    for row in list_visible_knowledge_bases():
        knowledge_base = str(row.get("id") or "").strip()
        if not knowledge_base:
            continue
        resource = _visible_resource(knowledge_base)
        if resource is None:
            continue
        document_keys = _document_keys(knowledge_base)
        if not document_keys:
            continue
        title_index = _title_index(resource)
        metadata_file = resolve_kb_dir(resource.base_dir, resource.name) / "metadata.json"
        ids = registered_document_ids(metadata_file, list(document_keys))
        for document_key in document_keys:
            bib = title_index.get(resource.name, document_key) or {}
            books.append(
                BookEntry(
                    knowledge_base=knowledge_base,
                    document_id=ids[document_key],
                    document_key=document_key,
                    title=title_index.title(resource.name, document_key),
                    kind=_optional_text(bib.get("kind")),
                    discipline=_optional_text(bib.get("discipline")),
                    authors=_authors(bib.get("authors")),
                    authors_et_al=bool(bib.get("authors_et_al")),
                )
            )
    return books


def book_info(kb: str, document_key: str) -> BookInfo | None:
    """Return title and persisted TOC for a visible document, or ``None``.

    ``kb`` is the knowledge-base identifier returned by :func:`list_books`.
    """
    knowledge_base = str(kb or "").strip()
    key = str(document_key or "").strip()
    if not knowledge_base or not key:
        return None
    if knowledge_base not in _visible_knowledge_base_ids():
        return None

    resource = _visible_resource(knowledge_base)
    if resource is None or key not in _document_keys(knowledge_base):
        return None

    title = _title_index(resource).title(resource.name, key)
    from deeptutor.knowledge.document_registry import document_id_for_path
    from deeptutor.services.rag.kb_paths import resolve_kb_dir
    from deeptutor.services.rag.pipelines.library_search.book_catalog import (
        TreeCatalogBuilder,
    )

    metadata_file = resolve_kb_dir(resource.base_dir, resource.name) / "metadata.json"
    try:
        document_id = document_id_for_path(metadata_file, key)
    except (KeyError, OSError, ValueError):
        document_id = ""
        catalog = None
    else:
        catalog = TreeCatalogBuilder.cached_document_sections(resource, document_id)
    return BookInfo(
        knowledge_base=knowledge_base,
        document_id=document_id,
        document_key=key,
        title=title,
        toc=_toc_entries(catalog),
    )


def book_by_id(kb: str, document_id: str) -> BookInfo | None:
    """Return a visible book by its stable document id, never by its current path."""
    knowledge_base = str(kb or "").strip()
    identity = str(document_id or "").strip()
    if not knowledge_base or not identity:
        return None
    if knowledge_base not in _visible_knowledge_base_ids():
        return None
    resource = _visible_resource(knowledge_base)
    if resource is None:
        return None
    from deeptutor.knowledge.document_registry import document_path_for_id
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    metadata_file = resolve_kb_dir(resource.base_dir, resource.name) / "metadata.json"
    try:
        key = document_path_for_id(metadata_file, identity)
    except (KeyError, OSError, ValueError):
        return None
    if key not in _document_keys(knowledge_base):
        return None
    book = book_info(knowledge_base, key)
    # The registry can change between the reverse lookup and the path-based
    # projection. Never return a different document that now occupies the path.
    return book if book is not None and book.document_id == identity else None


def library_documents(kb: str) -> tuple[str, ...] | None:
    """Return current document keys for a visible library.

    Args:
        kb: Knowledge-base identifier returned by the catalog.

    Returns:
        Document keys when the current account can read the library, including
        an empty tuple for a visible library with no documents. ``None`` means
        the library is missing or not visible.

    Raises:
        AccessError: The permission service is temporarily unavailable.
    """
    knowledge_base = str(kb or "").strip()
    if not knowledge_base or _visible_resource(knowledge_base) is None:
        return None
    return _document_keys(knowledge_base)


def library_document_ids(kb: str) -> tuple[str, ...] | None:
    """Return stable ids for the current account's readable documents in one library."""
    knowledge_base = str(kb or "").strip()
    if not knowledge_base:
        return None
    resource = _visible_resource(knowledge_base)
    if resource is None:
        return None
    from deeptutor.knowledge.document_registry import registered_document_ids
    from deeptutor.services.rag.kb_paths import resolve_kb_dir

    keys = _document_keys(knowledge_base)
    metadata_file = resolve_kb_dir(resource.base_dir, resource.name) / "metadata.json"
    ids = registered_document_ids(metadata_file, list(keys))
    return tuple(ids[key] for key in keys)


def document_text(kb: str, document_key: str, *, max_chars: int) -> str:
    """Read bounded text from one document visible to the current account.

    Args:
        kb: Knowledge-base identifier returned by the catalog.
        document_key: Relative document path within the knowledge base.
        max_chars: Positive maximum number of characters to return.

    Returns:
        The first max_chars characters extracted in an isolated process, with
        a 60-second timeout. The access facade's document-path check is the
        only authorization, so it accepts every reference the facade resolves
        (bare names, Casdoor account ids and explicit learning sources), and
        it enforces document containment.

    Raises:
        DocumentUnavailable: The library is inaccessible or the document cannot
            be read, extracted, or yields only whitespace.
        ValueError: max_chars is not positive.
    """
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    knowledge_base = str(kb or "").strip()
    key = str(document_key or "").strip()
    try:
        if not knowledge_base or not key:
            raise DocumentUnavailable("Document is not available")
        path = resolve_kb_document_path(knowledge_base, key)
        if path is None:
            raise DocumentUnavailable("Document is not available")

        from deeptutor.utils.document_extractor import extract_text_from_path_isolated

        extraction = extract_text_from_path_isolated(path, max_chars=max_chars, timeout=60.0)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            text = asyncio.run(extraction)
        else:
            # The synchronous catalog can also be called from an active event loop.
            with ThreadPoolExecutor(max_workers=1) as executor:
                text = executor.submit(asyncio.run, extraction).result()
        if path.suffix.lower() == ".pdf" and text:
            # The indexing parser needs page markers to recognize scans; readers need body text.
            text = re.sub(r"(?m)^--- Page \d+ ---\n\s*(?=^--- Page \d+ ---|\Z)", "", text).strip()
        if not text or not text.strip():
            raise DocumentUnavailable("Document has no extractable text")
        return text[:max_chars]
    except DocumentUnavailable:
        raise
    except AccessError as exc:
        if exc.status_code == 503:
            raise DocumentUnavailable(
                "Document is temporarily unavailable. Please try again later."
            ) from exc
        raise DocumentUnavailable("Document is not available") from exc
    except Exception as exc:
        raise DocumentUnavailable("Document could not be read or extracted") from exc


def document_text_by_id(kb: str, document_id: str, *, max_chars: int) -> str:
    """Check access and extract text for a document addressed by stable id."""
    if max_chars <= 0:
        raise ValueError("max_chars must be positive")
    knowledge_base = str(kb or "").strip()
    identity = str(document_id or "").strip()
    try:
        info = book_by_id(knowledge_base, identity)
        if info is None:
            raise DocumentUnavailable("Document is not available")
        resource = resolve_kb(knowledge_base, require_write=False)
        if resource is None:
            raise DocumentUnavailable("Document is not available")
        from deeptutor.knowledge.document_registry import document_id_for_path
        from deeptutor.services.rag.kb_paths import resolve_kb_dir
        from deeptutor.utils.document_extractor import extract_text_from_path_isolated

        metadata_file = resolve_kb_dir(resource.base_dir, resource.name) / "metadata.json"
        path = resolve_kb_document_path(knowledge_base, info.document_key)
        if path is None:
            raise DocumentUnavailable("Document is not available")
        expected = path.stat()
        # Extract an immutable private snapshot, not a path that another request
        # may repopulate while the isolated worker is starting.
        with path.open("rb") as source, TemporaryDirectory(prefix="catalog-document-") as directory:
            before = os.fstat(source.fileno())
            if (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
            ) != (
                expected.st_dev,
                expected.st_ino,
                expected.st_size,
                expected.st_mtime_ns,
                expected.st_ctime_ns,
            ) or document_id_for_path(metadata_file, info.document_key) != identity:
                raise DocumentUnavailable("Document is not available")
            snapshot = Path(directory) / f"document{path.suffix}"
            with snapshot.open("wb") as target:
                shutil.copyfileobj(source, target)
            copied = os.fstat(source.fileno())
            if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                copied.st_size,
                copied.st_mtime_ns,
                copied.st_ctime_ns,
            ):
                raise DocumentUnavailable("Document is not available")
            extraction = extract_text_from_path_isolated(
                snapshot, max_chars=max_chars, timeout=60.0
            )
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                text = asyncio.run(extraction)
            else:
                with ThreadPoolExecutor(max_workers=1) as executor:
                    text = executor.submit(asyncio.run, extraction).result()
        after = path.stat()
        if (
            document_id_for_path(metadata_file, info.document_key) != identity
            or book_by_id(knowledge_base, identity) != info
            or (
                expected.st_dev,
                expected.st_ino,
                expected.st_size,
                expected.st_mtime_ns,
                expected.st_ctime_ns,
            )
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns)
        ):
            raise DocumentUnavailable("Document is not available")
        if path.suffix.lower() == ".pdf" and text:
            text = re.sub(r"(?m)^--- Page \d+ ---\n\s*(?=^--- Page \d+ ---|\Z)", "", text).strip()
        if not text or not text.strip():
            raise DocumentUnavailable("Document has no extractable text")
        return text[:max_chars]
    except DocumentUnavailable:
        raise
    except AccessError as exc:
        if exc.status_code == 503:
            raise DocumentUnavailable(
                "Document is temporarily unavailable. Please try again later."
            ) from exc
        raise DocumentUnavailable("Document is not available") from exc
    except Exception as exc:
        raise DocumentUnavailable("Document could not be read or extracted") from exc


def _optional_text(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    return None


def _authors(value: Any) -> tuple[str, ...]:
    if isinstance(value, str):
        return (value.strip(),) if value.strip() else ()
    if isinstance(value, list):
        return tuple(str(name).strip() for name in value if str(name or "").strip())
    return ()


def _visible_knowledge_base_ids() -> set[str]:
    return {
        knowledge_base
        for row in list_visible_knowledge_bases()
        if (knowledge_base := str(row.get("id") or "").strip())
    }


def _visible_resource(knowledge_base: str) -> Any | None:
    try:
        return resolve_kb(knowledge_base, require_write=False)
    except AccessError as exc:
        if exc.status_code == 503:
            raise
        return None
    except (OSError, ValueError):
        return None


def _document_keys(knowledge_base: str) -> tuple[str, ...]:
    """Read every document key through the caller's access-checked manifest."""
    manifest = resolve_kb_manifest(knowledge_base, limit=0)
    if manifest is None or not manifest.enumerable or manifest.matched <= 0:
        return ()
    complete = resolve_kb_manifest(knowledge_base, limit=manifest.matched)
    if complete is None or not complete.enumerable:
        return ()
    return tuple(document.name for document in complete.documents)


def _title_index(resource: Any) -> Any:
    from deeptutor.services.rag.book_meta_index import BookMetaIndex

    return BookMetaIndex(resource.base_dir)


def _toc_entries(catalog: Any) -> tuple[TocEntry, ...]:
    if catalog is None:
        return ()
    entries: list[TocEntry] = []
    for section in getattr(catalog, "sections", ()) or ():
        if not isinstance(section, dict):
            continue
        level = section.get("level")
        if type(level) is not int:
            continue
        title = section.get("title")
        page = section.get("start_page")
        entries.append(
            TocEntry(
                title=title if isinstance(title, str) else "",
                level=level,
                page=page if type(page) is int else None,
            )
        )
    return tuple(entries)


__all__ = [
    "BookEntry",
    "BookInfo",
    "DocumentUnavailable",
    "LibraryEntry",
    "MalformedSourceReference",
    "SourcePage",
    "SourceUnavailable",
    "TocEntry",
    "VisualSource",
    "book_info",
    "book_by_id",
    "document_text",
    "document_text_by_id",
    "library_document_ids",
    "library_documents",
    "list_books",
    "list_libraries",
    "rag_search",
    "resolve_source_page",
    "storage_identity",
    "visual_source",
]
