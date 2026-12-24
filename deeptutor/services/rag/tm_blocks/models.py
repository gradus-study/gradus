"""Versioned page-block models shared by document adapters and page text."""

from __future__ import annotations

import json
import math
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .table_markdown import HtmlTableToMarkdown, TableMarkdown

SpanKind = Literal["text", "inline_math", "display_math"]
ProvenanceMethod = Literal[
    "mineru",
    "textlayer_repair",
    "ocr_rerun",
    "native_pdf",
    "markdown",
    "ocr_structured",
    "text_layer",
]
Confidence = Literal["high", "low"]
BlockKind = Literal[
    "text",
    "heading",
    "list",
    "equation",
    "image",
    "table",
    "chart",
    "code",
    "aside_text",
    "page_footnote",
    "furniture",
    "other",
]
BlockOrigin = Literal[
    "mineru",
    "native_pdf",
    "pymupdf",
    "markdown",
    "legacy",
    "ovisocr",
    "paddlevl",
]
LocatorKind = Literal["page", "section"]
VisualStatus = Literal["present", "unknown"]
BLOCK_KINDS = frozenset(
    {
        "text",
        "heading",
        "list",
        "equation",
        "image",
        "table",
        "chart",
        "code",
        "aside_text",
        "page_footnote",
        "furniture",
        "other",
    }
)


class TmBlocksError(ValueError):
    """A versioned block document is malformed or internally inconsistent."""


class TmSpan(BaseModel):
    """A text or math fragment with an optional source-level PDF box."""

    model_config = ConfigDict(extra="forbid")

    kind: SpanKind
    text: str
    bbox: tuple[float, float, float, float] | None = None


class BlockProvenance(BaseModel):
    """How one block was produced and whether its text is suspect."""

    model_config = ConfigDict(extra="forbid")

    engine: str
    engine_version: str | None = None
    backend: str | None = None
    method: ProvenanceMethod
    confidence: Confidence
    flags: list[str] = Field(default_factory=list)


class BlockRelations(BaseModel):
    """Cross-block relationships that are stable in the source document."""

    model_config = ConfigDict(extra="forbid")

    continues_from: str | None = None
    group_id: str | None = None


class DerivationRule(BaseModel):
    """Identity and version of a deterministic derivative view."""

    model_config = ConfigDict(extra="forbid")

    name: str
    version: str


class TmBlock(BaseModel):
    """One addressable unit of source content."""

    model_config = ConfigDict(extra="forbid")

    block_id: str
    kind: BlockKind
    text: str = ""
    heading_level: int | None = None
    bbox: tuple[float, float, float, float] | None = None
    caption: list[str] = Field(default_factory=list)
    footnote: list[str] = Field(default_factory=list)
    image_path: str | None = None
    table_html: str | None = None
    latex: str | None = None
    spans: list[TmSpan] = Field(default_factory=list)
    provenance: BlockProvenance | None = None
    relations: BlockRelations = Field(default_factory=BlockRelations)
    source_kind: str | None = None
    sub_type: str | None = None
    source_extra: dict[str, Any] = Field(default_factory=dict)
    origin: BlockOrigin

    def readable_text(self) -> str:
        """Return the exact text this block contributes to page search."""
        pieces = [self.text, self.table_html or ""]
        pieces.extend(self.caption)
        pieces.extend(self.footnote)
        return "\n".join(piece for piece in pieces if piece.strip())

    def table_markdown(self) -> TableMarkdown | None:
        """Return the Markdown view of this table, or ``None`` when unusable."""
        if self.kind != "table" or not self.table_html:
            return None
        return HtmlTableToMarkdown().parts(
            self.table_html,
            caption=" ".join(self.caption),
        )

    def table_text_range(self) -> tuple[int, int] | None:
        """Return the ``readable_text`` range that :meth:`table_markdown` replaces.

        The range starts at the ``<table>`` tag, skipping any whitespace the
        parser left in front of it: page-level trimming strips that whitespace,
        so a range that started at it would be discarded. It covers
        ``table_html`` plus the caption pieces that follow it, all of which the
        Markdown table re-emits (caption above the table). Footnote pieces stay
        outside the range and keep their plain position.
        """
        if self.kind != "table" or not str(self.table_html or "").strip():
            return None
        html = str(self.table_html or "")
        lead = HtmlTableToMarkdown.leading_space(html)
        start = (len(self.text) + 1 if self.text.strip() else 0) + lead
        end = start + len(html) - lead
        for caption in self.caption:
            if caption.strip():
                end += 1 + len(caption)
        return start, end


class TmPage(BaseModel):
    """Blocks located on one physical page or one synthetic section page."""

    model_config = ConfigDict(extra="forbid")

    page_index: int
    page_label: str
    blocks: list[TmBlock] = Field(default_factory=list)
    visual_status: VisualStatus
    section_title: str | None = None
    section_path: list[str] | None = None


class AdapterIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    version: str


class SourceIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_hash: str
    parser_signature: str
    engine: str
    file_name: str


class TmBlocksDocument(BaseModel):
    """The stable, versioned interchange format for parsed source content."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    schema_name: Literal["tm_blocks"] = Field(default="tm_blocks", alias="schema")
    version: Literal[2] = 2
    adapter: AdapterIdentity
    source: SourceIdentity
    locator_kind: LocatorKind
    page_count: int | None = None
    pages: list[TmPage] = Field(default_factory=list)
    unlocated: list[TmBlock] = Field(default_factory=list)
    derivations: dict[str, DerivationRule] = Field(default_factory=dict)

    def assign_block_ids(self) -> None:
        """Assign canonical page/section and unlocated block identifiers."""
        for page in self.pages:
            for block_index, block in enumerate(page.blocks):
                block.block_id = f"p{page.page_index}-b{block_index}"
        for block_index, block in enumerate(self.unlocated):
            block.block_id = f"u-b{block_index}"

    def to_json(self) -> str:
        self.validate_integrity()
        return self.model_dump_json(by_alias=True)

    @classmethod
    def from_json(cls, value: str | bytes) -> TmBlocksDocument:
        try:
            payload = json.loads(value)
            document = cls.model_validate(payload)
            document.validate_integrity()
            return document
        except TmBlocksError:
            raise
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            raise TmBlocksError(f"Invalid tm_blocks document: {exc}") from exc

    def validate_integrity(self) -> None:
        """Reject duplicate ids, invalid geometry, locators, and derivatives."""
        from .v2 import InlineSpanSplitter

        if "search_view" not in self.derivations:
            raise TmBlocksError("Missing search_view derivation")
        seen: set[str] = set()
        page_indexes: set[int] = set()
        expected_blocks = [
            (
                f"u-b{block_index}",
                block,
            )
            for block_index, block in enumerate(self.unlocated)
        ]
        expected_blocks.extend(
            (
                f"p{page.page_index}-b{block_index}",
                block,
            )
            for page in self.pages
            for block_index, block in enumerate(page.blocks)
        )
        for expected_id, block in expected_blocks:
            if block.block_id != expected_id:
                raise TmBlocksError(
                    f"Non-canonical block_id: {block.block_id!r}; expected {expected_id!r}"
                )
            if not block.block_id or block.block_id in seen:
                raise TmBlocksError(f"Duplicate or empty block_id: {block.block_id!r}")
            seen.add(block.block_id)
            if block.kind not in BLOCK_KINDS:
                raise TmBlocksError(f"Invalid block kind: {block.kind!r}")
            if block.bbox is not None:
                try:
                    valid_bbox = len(block.bbox) == 4 and all(
                        math.isfinite(float(value)) for value in block.bbox
                    )
                except (TypeError, ValueError):
                    valid_bbox = False
                if not valid_bbox:
                    raise TmBlocksError(f"Invalid bbox for block {block.block_id!r}")
            if block.provenance is not None:
                fffd_flags = [
                    flag
                    for flag in block.provenance.flags
                    if flag.startswith("fffd:")
                ]
                if fffd_flags and block.provenance.confidence != "low":
                    raise TmBlocksError(
                        f"Block {block.block_id!r} has replacement-character flags "
                        "but is not low confidence"
                    )
            for span in block.spans:
                if span.bbox is None:
                    continue
                try:
                    valid_span_bbox = len(span.bbox) == 4 and all(
                        math.isfinite(float(value)) for value in span.bbox
                    )
                except (TypeError, ValueError):
                    valid_span_bbox = False
                if not valid_span_bbox:
                    raise TmBlocksError(
                        f"Invalid span bbox for block {block.block_id!r}"
                    )
        for page in self.pages:
            if type(page.page_index) is not int or page.page_index < 0:
                raise TmBlocksError(f"Invalid page_index: {page.page_index!r}")
            if page.page_index in page_indexes:
                raise TmBlocksError(f"Duplicate page_index: {page.page_index}")
            page_indexes.add(page.page_index)
        if self.page_count is not None:
            if type(self.page_count) is not int or self.page_count < 0:
                raise TmBlocksError("page_count must be a non-negative integer")
        if self.locator_kind == "section":
            if self.page_count is not None:
                raise TmBlocksError("Section documents cannot declare page_count")
            if any(page.section_title is None for page in self.pages):
                raise TmBlocksError("Every section page needs a section_title")
        for block in (*self.unlocated, *(block for page in self.pages for block in page.blocks)):
            continues_from = block.relations.continues_from
            if continues_from is not None and continues_from not in seen:
                raise TmBlocksError(
                    f"Block {block.block_id!r} continues from unknown block "
                    f"{continues_from!r}"
                )
            if not block.spans:
                continue
            if block.kind == "equation":
                if block.latex is None or any(
                    span.kind != "display_math" or span.text != block.latex
                    for span in block.spans
                ):
                    raise TmBlocksError(
                        f"Equation spans for {block.block_id!r} must match its latex"
                    )
            elif InlineSpanSplitter.join(block.spans) != block.text:
                raise TmBlocksError(
                    f"Spans for block {block.block_id!r} do not round-trip its text"
                )


__all__ = [
    "AdapterIdentity",
    "BLOCK_KINDS",
    "BlockProvenance",
    "BlockRelations",
    "BlockKind",
    "BlockOrigin",
    "Confidence",
    "DerivationRule",
    "LocatorKind",
    "ProvenanceMethod",
    "SourceIdentity",
    "TmBlock",
    "TmBlocksDocument",
    "TmBlocksError",
    "TmPage",
    "TmSpan",
    "SpanKind",
    "VisualStatus",
]
