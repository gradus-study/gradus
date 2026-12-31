"""Catalog section titles in the search view.

Each page-located chunk's search view gets the title of the catalog section
that covers its page. The sections come from the tree catalog
derivation (``TreeCatalogBuilder._markdown_sections`` / ``_pdf_sections`` in
``library_search/book_catalog.py``); this module only maps pages to titles and
never derives a second catalog. Titles go into the search view only, never
into the returned chunk text.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from deeptutor.services.rag.pipelines.library_search.slides import SLIDE_SUFFIXES
from deeptutor.services.rag.tm_blocks.ocr_adapters import OcrAdapterRegistry


def section_title_for_page(
    sections: Sequence[Mapping[str, Any]],
    page_index: Any,
) -> str | None:
    """Title of the section covering ``page_index`` (both ends included).

    Several covering sections: the one with the largest ``start_page`` wins,
    a tie goes to the finer ``level`` (a section over its chapter), then to the
    earlier entry. A non-int page or no
    covering section gives ``None``.
    """
    if type(page_index) is not int:
        return None
    best: Mapping[str, Any] | None = None
    best_rank: tuple[int, int] = (0, 0)
    for section in sections:
        start = section.get("start_page")
        end = section.get("end_page")
        if type(start) is not int or type(end) is not int:
            continue
        if not start <= page_index <= end:
            continue
        level = section.get("level", 2)
        rank = (int(start), int(level) if type(level) is int else 2)
        if best is None or rank > best_rank:
            best = section
            best_rank = rank
    if best is None:
        return None
    title = str(best.get("title") or "").strip()
    return title or None


def with_section_title(search_view: str, title: str | None) -> str:
    """``search_view`` followed by the section title (unchanged when no title)."""
    if not title:
        return search_view
    return f"{search_view} {title}"


def catalog_ready(
    cache_root: Path | None,
    source_digest: str,
    engine: str | None = None,
    parser_signature: str | None = None,
) -> bool:
    """Whether the parse cache holds the heading blocks ``_pdf_sections`` reads.

    Any known adapter's cached ``tm_blocks`` file counts (mineru, ovisocr,
    paddlevl); ``engine`` names the preferred one.
    """
    if cache_root is None or not source_digest:
        return False
    try:
        return (
            OcrAdapterRegistry.find_cached(cache_root, source_digest, engine, parser_signature)
            is not None
        )
    except OSError:
        return False


class SectionViewAnnotator:
    """Append catalog section titles to page chunks' search views, per document.

    Documents are classified exactly like ``TreeCatalogBuilder.build``: a
    document with any titled section-locator chunk uses ``_markdown_sections``,
    any other uses ``_pdf_sections`` (parse-cache headings). A PDF-style
    document whose parse cache is not ready gets no titles and is reported in
    ``catalog_missing`` (no backfill; the next rebuild adds them).
    """

    def __init__(
        self,
        cache_root: Path | None,
        parse_records: Mapping[str, Mapping[str, str]] | None = None,
    ) -> None:
        self.cache_root = Path(cache_root) if cache_root is not None else None
        # document_key -> {source_digest, engine, parser_signature}.
        self.parse_records = dict(parse_records or {})
        self.catalog_missing: list[str] = []

    @staticmethod
    def _document(chunks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        pages = [chunk.get("page_index") for chunk in chunks]
        pages = [page for page in pages if type(page) is int]
        first = chunks[0]
        return {
            "document_key": str(first.get("document_key") or ""),
            "source_digest": str(first.get("source_digest") or ""),
            "file_name": str(first.get("file_name") or ""),
            "min_page": min(pages) if pages else 0,
            "max_page": max(pages) if pages else 0,
        }

    def sections(self, chunks: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
        """Catalog sections for one document's chunks; ``None`` when missing."""
        from deeptutor.services.rag.pipelines.library_search.book_catalog import (
            TreeCatalogBuilder,
        )

        if not chunks:
            return []
        document = self._document(chunks)
        record = self.parse_records.get(document["document_key"])
        if record and record.get("source_digest") == document["source_digest"]:
            document["engine"] = record.get("engine") or None
            document["parser_signature"] = record.get("parser_signature") or None
        markdown = any(
            str(chunk.get("locator_kind")) == "section" and str(chunk.get("section") or "").strip()
            for chunk in chunks
        )
        if not markdown:
            if not any(type(chunk.get("page_index")) is int for chunk in chunks):
                return []
            if Path(document["document_key"]).suffix.lower() in SLIDE_SUFFIXES:
                return []  # Slides have no parse cache that a rebuild could wait for.
            if not catalog_ready(
                self.cache_root,
                document["source_digest"],
                document.get("engine"),
                document.get("parser_signature"),
            ):
                return None
        # The full section list, not the tree catalog's 80-section sample.
        return TreeCatalogBuilder.page_map_sections(
            document, list(chunks), cache_root=self.cache_root
        )

    def annotate(self, chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Return the chunks with titles added to page chunks' ``search_view``."""
        by_document: dict[str, list[dict[str, Any]]] = {}
        for chunk in chunks:
            by_document.setdefault(str(chunk.get("document_key") or ""), []).append(chunk)
        titled: dict[int, str] = {}
        for document_key, document_chunks in by_document.items():
            sections = self.sections(document_chunks)
            if sections is None:
                if document_key not in self.catalog_missing:
                    self.catalog_missing.append(document_key)
                continue
            catalog_titles = {str(section.get("title") or "") for section in sections}
            for chunk in document_chunks:
                if type(chunk.get("page_index")) is not int:
                    continue  # section locators without a page get no title
                # A Markdown chunk's catalog section is its own section
                # (several sections can share a page); else map by page.
                own = str(chunk.get("section") or "").strip()[:120]
                if own and own in catalog_titles:
                    titled[id(chunk)] = own
                    continue
                title = section_title_for_page(sections, chunk.get("page_index"))
                if title:
                    titled[id(chunk)] = title
        result: list[dict[str, Any]] = []
        for chunk in chunks:
            title = titled.get(id(chunk))
            if title:
                chunk = dict(chunk)
                view = str(chunk.get("search_view") or "") or str(chunk.get("content") or "")
                chunk["search_view"] = with_section_title(view, title)
            result.append(chunk)
        return result


__all__ = [
    "SectionViewAnnotator",
    "catalog_ready",
    "section_title_for_page",
    "with_section_title",
]
