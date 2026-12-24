"""Render one document's persisted reader TOC for the ``book_toc`` tool.

The data comes from the same per-document catalogue the reader serves (see
``TreeCatalogBuilder.cached_document_sections``); this module only formats it.
Nothing here parses a book or rebuilds a missing catalogue.
"""

# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Section rows one answer may carry. A 900-page book's full tree would flood
#: the context window; the reader can still show the complete catalogue.
BOOK_TOC_MAX_ROWS = 200
#: Maximum characters for a single section title in the rendered TOC.
BOOK_TOC_MAX_TITLE_CHARS = 200
#: Maximum total characters returned by ``render_book_toc``.
BOOK_TOC_MAX_CHARS = 16000

_TEXT: dict[str, dict[str, str]] = {
    "en": {
        "heading": "Table of contents — `{kb}` / `{doc}` ({count} sections)",
        "page": "p. {page}",
        "section": "section",
        "truncated": (
            "[truncated — showing the first {shown} of {total} sections. "
            "Use rag to sample the omitted chapters.]"
        ),
        "catalog_truncated": (
            "[The reader's persisted catalogue was already truncated, so this list "
            "may be incomplete.]"
        ),
        "no_toc": (
            "No persisted table of contents is available for `{doc}` in `{kb}`. "
            "The document may not be indexed yet, or its reader catalogue has not "
            "been built. Confirm the document identifier with `kb_files`; use "
            "`rag` to sample key chapters for now."
        ),
    },
    "zh": {
        "heading": "目录 — `{kb}` / `{doc}`（共 {count} 个章节/小节）",
        "page": "第 {page} 页",
        "section": "节",
        "truncated": (
            "[已截断：只列出前 {shown} 个，共 {total} 个章节/小节。其余章节请用 rag 抽查。]"
        ),
        "catalog_truncated": "[阅读器持久化的目录本身已截断，因此这份列表可能不完整。]",
        "no_toc": (
            "`{kb}` 中没有 `{doc}` 的持久化目录。该文档可能尚未建好索引，"
            "或阅读器目录还没有生成。请先用 `kb_files` 确认文档标识，"
            "再改用 `rag` 抽查关键章节。"
        ),
    },
}


class BookTocRenderer:
    """Format the reader's persisted catalogue for the model-facing tool."""

    @staticmethod
    def _language(value: str | None) -> str:
        return "zh" if str(value or "").lower().startswith("zh") else "en"

    @staticmethod
    def _row(
        section: Mapping[str, Any],
        language: str,
        *,
        max_title_chars: int = BOOK_TOC_MAX_TITLE_CHARS,
    ) -> str:
        text = _TEXT[language]
        # One row per section: a heading read from a PDF sometimes carries hard
        # line breaks, and those must not turn into extra lines of their own.
        title = " ".join(str(section.get("title") or "").split())
        title_limit = max(1, int(max_title_chars))
        if len(title) > title_limit:
            title = f"{title[: max(1, title_limit - 1)].rstrip()}…"
        try:
            level = int(section.get("level") or 2)
        except (TypeError, ValueError):
            level = 2
        start_page = section.get("start_page")
        if type(start_page) is int:
            locator = text["page"].format(page=start_page + 1)
        elif str(section.get("locator_kind") or "") == "section":
            locator = text["section"]
        else:
            locator = "?"
        indent = "" if level <= 1 else "  "
        return f"{indent}- [L{level}] {title} — {locator}"

    @classmethod
    def render_no_book_toc(cls, *, kb_name: str, document: str, language: str = "en") -> str:
        """The explicit miss message, naming the two useful next moves."""
        text = _TEXT[cls._language(language)]
        return text["no_toc"].format(kb=kb_name, doc=document)

    @classmethod
    def render_book_toc(
        cls,
        catalog: Any,
        *,
        kb_name: str,
        document: str,
        language: str = "en",
        max_rows: int = BOOK_TOC_MAX_ROWS,
        max_chars: int = BOOK_TOC_MAX_CHARS,
    ) -> tuple[str, dict[str, Any]]:
        """Format a persisted catalogue and report how much of it was shown.

        ``catalog.sections`` uses the reader's zero-based page fields, exactly as
        they are persisted. Page locators are rendered 1-based; section-located
        documents (Markdown and similar) say ``section`` rather than inventing a
        page number.
        """
        lang = cls._language(language)
        text = _TEXT[lang]
        sections = tuple(
            section for section in getattr(catalog, "sections", ()) if isinstance(section, Mapping)
        )
        total = len(sections)
        limit = max(1, int(max_rows))
        char_limit = max(1, int(max_chars))
        catalog_truncated = bool(getattr(catalog, "truncated", False))

        heading = text["heading"].format(kb=kb_name, doc=document, count=total)
        max_trunc_notice = text["truncated"].format(shown=total, total=total)
        footer_reserve = len(max_trunc_notice) + 1
        if catalog_truncated:
            footer_reserve += len(text["catalog_truncated"]) + 1

        row_lines: list[str] = []
        used_chars = len(heading)
        for section in sections[:limit]:
            row = cls._row(section, lang)
            if used_chars + 1 + len(row) + footer_reserve > char_limit and row_lines:
                break
            row_lines.append(row)
            used_chars += 1 + len(row)

        shown_count = len(row_lines)
        truncated = total > shown_count

        lines = [heading, *row_lines]
        if truncated:
            lines.append(text["truncated"].format(shown=shown_count, total=total))
        if catalog_truncated:
            lines.append(text["catalog_truncated"])
        metadata = {
            "kb_name": kb_name,
            "doc": document,
            "status": "ok",
            "sections": total,
            "shown": shown_count,
            "truncated": truncated,
            "catalog_truncated": catalog_truncated,
        }
        return "\n".join(lines), metadata


__all__ = [
    "BOOK_TOC_MAX_CHARS",
    "BOOK_TOC_MAX_ROWS",
    "BOOK_TOC_MAX_TITLE_CHARS",
    "BookTocRenderer",
]
