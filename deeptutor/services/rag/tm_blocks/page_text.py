"""Derive page/section text and block spans from versioned blocks."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from deeptutor.services.rag.source_pages import SOURCE_SCHEMA_VERSION

from .caption_binding import (
    FrontMatterDecision,
    front_matter_boundary,
    is_front_matter_page,
)
from .models import TmBlock, TmBlocksDocument, TmPage
from .table_markdown import TableMarkdown
from .v2 import InlineSpanSplitter, ProvenanceBuilder
from .visuals import TmVisualBlock, TmVisualBlockAssembler


@dataclass(frozen=True, slots=True)
class PageText:
    """A chunkable document with offsets back into its contributing blocks."""

    page_index: int
    text: str
    metadata: dict[str, Any]
    block_spans: list[tuple[str, int, int]]
    reference_spans: list[tuple[str, int, int]] = field(default_factory=list)
    chunk_locators: dict[str, Any] = field(
        default_factory=dict,
        repr=False,
        compare=False,
    )
    visual_blocks: tuple[TmVisualBlock, ...] = ()
    # ``(start, end, table)`` for table HTML that renders as Markdown; the
    # offsets index into ``text``, which stays the plain search view.
    table_spans: tuple[tuple[int, int, TableMarkdown], ...] = ()

    def writer_slice(self, start: int, end: int) -> str:
        """Return one chunk's writer-facing text.

        ``text`` keeps today's plain bytes for search. Inside the chunk, a
        table's HTML and caption become a Markdown table; a table cut by the
        chunk boundary still shows its header and every row the chunk covers.
        When a chunk touches the table region but covers no data row (only the
        caption or closing markup), that range keeps its plain text.
        """
        plain = self.text[start:end]
        selected = [
            (view_start, view_end, table)
            for view_start, view_end, table in self.table_spans
            if view_start < end and start < view_end
        ]
        if not selected:
            return plain
        pieces: list[str] = []
        position = start
        for view_start, view_end, table in selected:
            overlap_start = max(start, view_start)
            overlap_end = min(end, view_end)
            pieces.append(self.text[position:overlap_start])
            rendered = table.slice(
                overlap_start - view_start,
                overlap_end - view_start,
            )
            # No data row in this chunk: keep the plain caption/markup rather
            # than replacing it with nothing.
            pieces.append(rendered if rendered else self.text[overlap_start:overlap_end])
            position = overlap_end
        pieces.append(self.text[position:end])
        return "".join(pieces)


class PageTextBuilder:
    """Produce the only page text, status, engine, and span representation."""

    REFERENCE_EXCLUDED_KINDS = frozenset({"image", "chart", "table"})

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        document_key: str | None = None,
        asset_dir: str | Path | None = None,
    ) -> None:
        self.path = Path(path) if path is not None else None
        self.document_key = document_key
        self.asset_dir = Path(asset_dir) if asset_dir is not None else None
        self._native_indices: list[int] = []
        self._native_texts: dict[int, str] | None = None

    @staticmethod
    def _join(
        blocks: list[TmBlock],
        *,
        markdown_tables: bool = True,
    ) -> tuple[
        str,
        list[tuple[str, int, int]],
        list[tuple[int, int, TableMarkdown]],
    ]:
        pieces: list[str] = []
        spans: list[tuple[str, int, int]] = []
        table_spans: list[tuple[int, int, TableMarkdown]] = []
        offset = 0
        for index, block in enumerate(blocks):
            if index:
                pieces.append("\n\n")
                offset += 2
            text = block.readable_text()
            start = offset
            pieces.append(text)
            offset += len(text)
            spans.append((block.block_id, start, offset))
            if markdown_tables and block.kind == "table":
                table = block.table_markdown()
                region = block.table_text_range()
                if table is not None and region is not None:
                    table_spans.append((start + region[0], start + region[1], table))
        return "".join(pieces), spans, table_spans

    @staticmethod
    def _trimmed(
        text: str,
        spans: list[tuple[str, int, int]],
        table_spans: list[tuple[int, int, TableMarkdown]] | None = None,
    ) -> tuple[
        str,
        list[tuple[str, int, int]],
        list[tuple[int, int, TableMarkdown]],
    ]:
        stripped = text.strip()
        if not stripped:
            return "", [(block_id, 0, 0) for block_id, _start, _end in spans], []
        left = len(text) - len(text.lstrip())
        limit = len(stripped)
        shifted = [
            (
                block_id,
                max(0, min(limit, start - left)),
                max(0, min(limit, end - left)),
            )
            for block_id, start, end in spans
        ]
        views: list[tuple[int, int, TableMarkdown]] = []
        for start, end, table in table_spans or []:
            if start < left:
                # Leading trim reached into the table markup: row offsets no
                # longer line up, so keep this region as plain text.
                continue
            view_start = max(0, min(limit, start - left))
            view_end = max(0, min(limit, end - left))
            if view_start < view_end:
                views.append((view_start, view_end, table))
        return stripped, shifted, views

    @classmethod
    def _reference_spans(
        cls,
        blocks: list[TmBlock],
        spans: list[tuple[str, int, int]],
    ) -> list[tuple[str, int, int]]:
        return [
            span
            for span, block in zip(spans, blocks, strict=False)
            if block.kind not in cls.REFERENCE_EXCLUDED_KINDS
        ]

    def _native_fallback(self, page: TmPage) -> TmBlock | None:
        if self.path is None or self.path.suffix.lower() != ".pdf":
            return None
        from deeptutor.utils import pdf_backend

        try:
            if self._native_texts is None:
                self._native_texts = {}
            if page.page_index not in self._native_texts:
                extracted = pdf_backend.page_text_blocks(
                    self.path, [page.page_index], tolerant=True
                )
                self._native_texts[page.page_index] = "\n".join(block[4] for block in extracted[0])
            native = self._native_texts.get(page.page_index, "").strip()
        except Exception:
            self._native_texts = {}
            return None
        if not native:
            return None
        return TmBlock(
            block_id=f"p{page.page_index}-b{len(page.blocks)}",
            kind="text",
            text=native,
            spans=InlineSpanSplitter().split(native, kind="text"),
            provenance=ProvenanceBuilder().for_native_pdf(),
            origin="native_pdf",
        )

    def _path_values(self, document: TmBlocksDocument) -> tuple[str, str]:
        path = self.path or Path(document.source.file_name)
        key = self.document_key
        if key is None:
            try:
                key = path.resolve().relative_to(Path.cwd().resolve()).as_posix()
            except ValueError:
                key = path.name
        return str(path), key

    def _page_metadata(
        self,
        document: TmBlocksDocument,
        page: TmPage,
        *,
        parse_engine: str,
        page_status: str,
    ) -> dict[str, Any]:
        file_path, document_key = self._path_values(document)
        return {
            "file_name": self.path.name if self.path is not None else Path(file_path).name,
            "file_path": file_path,
            "document_key": document_key,
            "source_digest": document.source.source_hash,
            "source_schema_version": SOURCE_SCHEMA_VERSION,
            "page_index": page.page_index,
            "page": page.page_index + 1,
            "page_label": page.page_label,
            "page_count": (
                document.page_count if document.page_count is not None else len(document.pages)
            ),
            "parser_signature": document.source.parser_signature,
            "parse_engine": parse_engine,
            "page_status": page_status,
            "visual_status": page.visual_status,
        }

    def _section_metadata(
        self,
        document: TmBlocksDocument,
        page: TmPage,
    ) -> dict[str, Any]:
        file_path, document_key = self._path_values(document)
        return {
            "file_name": self.path.name if self.path is not None else Path(file_path).name,
            "document_key": document_key,
            "source_digest": document.source.source_hash,
            "section": page.section_title,
            "locator_kind": "section",
        }

    def _build_page(
        self,
        document: TmBlocksDocument,
        page: TmPage,
        front_matter: FrontMatterDecision | None = None,
    ) -> PageText:
        file_path, document_key = self._path_values(document)
        visual_blocks = TmVisualBlockAssembler(self.asset_dir).build(
            document,
            page,
            source_path=Path(file_path),
            document_key=document_key,
            front_matter=front_matter,
        )
        prose = [block for block in page.blocks if block.kind != "furniture"]
        # Front matter (contents, preface) keeps its flat tables: the writer does
        # not answer from them and the TOC HTML is noisy rather than tabular.
        markdown_tables = front_matter is None or not is_front_matter_page(
            page.page_index,
            front_matter,
        )
        if not page.blocks:
            fallback = self._native_fallback(page)
            if fallback is not None:
                page.blocks.append(fallback)
                document.assign_block_ids()
                prose = [fallback]
                visual_blocks = TmVisualBlockAssembler(self.asset_dir).build(
                    document,
                    page,
                    source_path=Path(file_path),
                    document_key=document_key,
                    front_matter=front_matter,
                )
                prose = [block for block in page.blocks if block.kind != "furniture"]
        if not prose:
            return PageText(
                page_index=page.page_index,
                text="",
                metadata=self._page_metadata(
                    document,
                    page,
                    parse_engine="native_pdf",
                    page_status="needs_ocr",
                ),
                block_spans=[],
                reference_spans=[],
                visual_blocks=visual_blocks,
            )
        raw, spans, table_spans = self._join(
            prose,
            markdown_tables=markdown_tables,
        )
        text, spans, table_spans = self._trimmed(raw, spans, table_spans)
        if not text:
            fallback = self._native_fallback(page)
            if fallback is not None:
                page.blocks.append(fallback)
                document.assign_block_ids()
                prose = [block for block in page.blocks if block.kind != "furniture"]
                raw, spans, table_spans = self._join(
                    prose,
                    markdown_tables=markdown_tables,
                )
                text, spans, table_spans = self._trimmed(
                    raw,
                    spans,
                    table_spans,
                )
                visual_blocks = TmVisualBlockAssembler(self.asset_dir).build(
                    document,
                    page,
                    source_path=Path(file_path),
                    document_key=document_key,
                    front_matter=front_matter,
                )
        native_only = all(
            block.origin == "native_pdf" or not block.readable_text() for block in prose
        )
        parse_engine = "native_pdf" if native_only else document.source.engine
        return PageText(
            page_index=page.page_index,
            text=text,
            metadata=self._page_metadata(
                document,
                page,
                parse_engine=parse_engine,
                page_status="searchable" if text else "needs_ocr",
            ),
            block_spans=spans,
            reference_spans=self._reference_spans(prose, spans),
            visual_blocks=visual_blocks,
            table_spans=tuple(table_spans),
        )

    def _build_legacy_page(
        self,
        document: TmBlocksDocument,
        page: TmPage,
        block: TmBlock,
    ) -> PageText:
        text = block.readable_text()
        return PageText(
            page_index=page.page_index,
            text=text,
            metadata=self._page_metadata(
                document,
                page,
                parse_engine=document.source.engine,
                page_status="searchable" if text else "needs_ocr",
            ),
            block_spans=[(block.block_id, 0, len(text))],
            reference_spans=[(block.block_id, 0, len(text))],
        )

    def _build_section(
        self,
        document: TmBlocksDocument,
        page: TmPage,
    ) -> list[PageText]:
        if any(block.origin == "markdown" for block in page.blocks):
            documents: list[PageText] = []
            for block in page.blocks:
                text = block.readable_text()
                documents.append(
                    PageText(
                        page_index=page.page_index,
                        text=text,
                        metadata=self._section_metadata(document, page),
                        block_spans=[(block.block_id, 0, len(text))],
                        reference_spans=[(block.block_id, 0, len(text))],
                    )
                )
            return documents
        if any(block.origin == "legacy" for block in page.blocks):
            documents: list[PageText] = []
            for block in page.blocks:
                text = block.readable_text()
                documents.append(
                    PageText(
                        page_index=page.page_index,
                        text=text,
                        metadata=self._section_metadata(document, page),
                        block_spans=[(block.block_id, 0, len(text))],
                        reference_spans=[(block.block_id, 0, len(text))],
                    )
                )
            return documents
        prose = [block for block in page.blocks if block.kind != "furniture"]
        raw, spans, table_spans = self._join(prose)
        text, spans, table_spans = self._trimmed(raw, spans, table_spans)
        return [
            PageText(
                page_index=page.page_index,
                text=text,
                metadata=self._section_metadata(document, page),
                block_spans=spans,
                reference_spans=self._reference_spans(prose, spans),
                table_spans=tuple(table_spans),
            )
        ]

    def _unlocated_document(self, document: TmBlocksDocument) -> PageText | None:
        has_located = any(
            block.kind != "furniture" for page in document.pages for block in page.blocks
        )
        if not (
            document.unlocated
            or (not has_located and document.source.engine not in {"text_only", "native_pdf"})
        ):
            return None
        raw, spans, table_spans = self._join(document.unlocated)
        text, spans, table_spans = self._trimmed(raw, spans, table_spans)
        if not text:
            return None
        file_path, document_key = self._path_values(document)
        return PageText(
            page_index=-1,
            text=text,
            metadata={
                "file_name": self.path.name if self.path is not None else Path(file_path).name,
                "file_path": file_path,
                "document_key": document_key,
                "source_digest": document.source.source_hash,
                "source_schema_version": SOURCE_SCHEMA_VERSION,
                "page_status": "unlocated",
                "parse_engine": document.source.engine,
            },
            block_spans=spans,
            reference_spans=self._reference_spans(document.unlocated, spans),
            table_spans=tuple(table_spans),
        )

    def build(self, document: TmBlocksDocument) -> list[PageText]:
        document.validate_integrity()
        self._native_indices = [page.page_index for page in document.pages]
        self._native_texts = None
        if document.locator_kind == "section":
            values = [
                item for page in document.pages for item in self._build_section(document, page)
            ]
            return values
        values: list[PageText] = []
        front_matter = front_matter_boundary(document.pages)  # once per document
        for page in document.pages:
            legacy_blocks = [block for block in page.blocks if block.origin == "legacy"]
            if legacy_blocks:
                values.extend(
                    self._build_legacy_page(document, page, block) for block in legacy_blocks
                )
            else:
                values.append(self._build_page(document, page, front_matter))
        unlocated = self._unlocated_document(document)
        if unlocated is not None:
            values.append(unlocated)
        return values


__all__ = ["PageText", "PageTextBuilder"]
