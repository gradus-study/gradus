"""Document-format adapters that produce versioned page blocks."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import html
import json
import math
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

from .markdown_sections import split_markdown_by_headings
from .models import (
    AdapterIdentity,
    BlockKind,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)
from .v2 import (
    DocumentFinalizer,
    MinerUMiddleIndex,
    ProvenanceBuilder,
)

if TYPE_CHECKING:
    from .fffd_repair import FffdRepairStep

_PAGE_FURNITURE_TYPES = frozenset({"header", "footer", "page_header", "page_footer", "page_number"})


@dataclass(frozen=True, slots=True)
class AdapterSource:
    """Inputs shared by source-specific block adapters."""

    path: Path
    kb_dir: Path
    document_key: str
    source_digest: str
    parsed: Any


class BlockAdapter(ABC):
    """Convert one parser result into the stable tm_blocks format."""

    name: str
    version: str

    @abstractmethod
    def convert(self, source: AdapterSource) -> TmBlocksDocument:
        """Return a structurally valid page-block document."""

    def finalize(
        self,
        document: TmBlocksDocument,
        *,
        middle: MinerUMiddleIndex | None = None,
        normalized_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
        page_sizes: dict[int, tuple[float, float]] | None = None,
    ) -> None:
        """Apply shared v2 derivations to an ID-assigned document."""
        DocumentFinalizer().finalize(
            document,
            middle=middle,
            normalized_bboxes=normalized_bboxes,
            page_sizes=page_sizes,
        )


class CodeBodyCleaner:
    """Remove explicit HTML wrappers around MinerU code bodies."""

    _WRAPPER_TAGS = "div|pre|code|span|p|section|article|figure|figcaption|blockquote"
    _OPEN_TAG = re.compile(
        rf"^\s*<(?P<tag>{_WRAPPER_TAGS})\b[^>]*>",
        flags=re.IGNORECASE,
    )
    _CLOSE_TAG = re.compile(
        rf"</(?P<tag>{_WRAPPER_TAGS})\s*>\s*\Z",
        flags=re.IGNORECASE,
    )
    _SUB = re.compile(
        r"<sub\b[^>]*>([^<]*)</sub\s*>",
        flags=re.IGNORECASE,
    )
    _SUP = re.compile(
        r"<sup\b[^>]*>([^<]*)</sup\s*>",
        flags=re.IGNORECASE,
    )
    _ORPHAN_SCRIPT_TAG = re.compile(
        r"</?(?:sub|sup)\b[^>]*>",
        flags=re.IGNORECASE,
    )

    def clean(self, value: str) -> str:
        text = html.unescape(value)
        previous = None
        while previous != text:
            previous = text
            text = self._SUB.sub(r"_{\1}", text)
            text = self._SUP.sub(r"^{\1}", text)
        while opening := self._OPEN_TAG.match(text):
            closing = self._CLOSE_TAG.search(text)
            if closing is None or (closing.group("tag").lower() != opening.group("tag").lower()):
                break
            text = text[opening.end() : closing.start()]
        return self._ORPHAN_SCRIPT_TAG.sub("", text).strip()


class SourceExtraCollector:
    """Preserve MinerU fields that do not have a first-class block field."""

    READ_KEYS: frozenset[str] = frozenset(
        {
            "type",
            "text",
            "content",
            "list_items",
            "image_caption",
            "table_caption",
            "chart_caption",
            "code_caption",
            "table_footnote",
            "image_footnote",
            "chart_footnote",
            "code_footnote",
            "table_body",
            "code_body",
            "img_path",
            "image_path",
            "bbox",
            "page_idx",
            "page_index",
            "text_level",
            "sub_type",
        }
    )

    def collect(self, record: dict) -> dict:
        extra: dict[str, Any] = {}
        for key, value in record.items():
            if not isinstance(key, str) or key in self.READ_KEYS:
                continue
            try:
                json.dumps(value, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError, OverflowError):
                continue
            extra[key] = value
        return extra


class MinerUBlockMapper:
    """Map one MinerU content-list record to a block."""

    @staticmethod
    def _string_values(value: Any) -> list[str]:
        if isinstance(value, str):
            return [value] if value.strip() else []
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        return [str(value)] if value is not None and str(value).strip() else []

    @classmethod
    def _list_items(cls, value: Any) -> list[str]:
        if isinstance(value, str):
            return [value] if value.strip() else []
        if not isinstance(value, list):
            return []
        pieces: list[str] = []
        for item in value:
            pieces.extend(cls._list_items(item))
        return pieces

    @staticmethod
    def source_bbox_norm(value: Any) -> tuple[float, float, float, float] | None:
        """Validate and return a content-list bbox in MinerU's 0-1000 space."""
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            return None
        try:
            values = tuple(float(item) for item in value)
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(item) for item in values):
            return None
        if any(item < -1 or item > 1001 for item in values):
            return None
        return tuple(min(1000.0, max(0.0, item)) for item in values)

    @staticmethod
    def _norm_bbox(value: Any, page_size: tuple[float, float] | None) -> tuple[float, ...] | None:
        if page_size is None or not isinstance(value, (list, tuple)) or len(value) != 4:
            return None
        values = MinerUBlockMapper.source_bbox_norm(value)
        if values is None:
            return None
        width, height = page_size
        return (
            values[0] * width / 1000.0,
            values[1] * height / 1000.0,
            values[2] * width / 1000.0,
            values[3] * height / 1000.0,
        )

    @classmethod
    def kind(cls, block_type: str, text_level: Any) -> tuple[BlockKind, int | None]:
        if block_type == "text":
            if type(text_level) is int:
                return "heading", text_level
            return "text", None
        mapping: dict[str, BlockKind] = {
            "equation": "equation",
            "image": "image",
            "table": "table",
            "chart": "chart",
            "list": "list",
            "code": "code",
            "aside_text": "aside_text",
            "page_footnote": "page_footnote",
        }
        if block_type in _PAGE_FURNITURE_TYPES:
            return "furniture", None
        return mapping.get(block_type, "other"), None

    @classmethod
    def map(
        cls,
        block: dict[str, Any],
        *,
        block_id: str,
        page_size: tuple[float, float] | None,
        asset_dir: Path | None = None,
    ) -> TmBlock:
        block_type = str(block.get("type") or "").strip().lower()
        kind, heading_level = cls.kind(block_type, block.get("text_level"))
        if block_type == "code" and "code_body" in block:
            text_pieces = [CodeBodyCleaner().clean(str(block.get("code_body") or ""))]
        else:
            text_pieces = [
                str(block.get(key) or "")
                for key in ("text", "content")
                if str(block.get(key) or "").strip()
            ]
        if kind == "list":
            text_pieces.extend(cls._list_items(block.get("list_items")))
        caption: list[str] = []
        for key in ("image_caption", "table_caption", "chart_caption", "code_caption"):
            caption.extend(cls._string_values(block.get(key) or []))
        footnote: list[str] = []
        for key in (
            "table_footnote",
            "image_footnote",
            "chart_footnote",
            "code_footnote",
        ):
            footnote.extend(cls._string_values(block.get(key) or []))
        table_body = str(block.get("table_body") or "")
        image_path = block.get("img_path", block.get("image_path"))
        if image_path is not None:
            image_path = str(image_path)
            if not image_path.strip():
                image_path = None
            elif asset_dir is not None and Path(image_path).is_absolute():
                try:
                    image_path = (
                        Path(image_path).resolve().relative_to(asset_dir.resolve()).as_posix()
                    )
                except ValueError:
                    image_path = Path(image_path).name
        return TmBlock(
            block_id=block_id,
            kind=kind,
            text="\n".join(text_pieces),
            heading_level=heading_level,
            bbox=cls._norm_bbox(block.get("bbox"), page_size),
            caption=caption,
            footnote=footnote,
            image_path=image_path,
            table_html=table_body if table_body.strip() else None,
            source_kind=block_type or None,
            sub_type=(str(block["sub_type"]) if block.get("sub_type") is not None else None),
            source_extra=SourceExtraCollector().collect(block),
            origin="mineru",
        )


class NativeTextFallback:
    """Recover the PDF text layer only when MinerU supplied no page prose."""

    def apply(self, native: str, blocks: list[TmBlock], page_index: int) -> None:
        prose = [block for block in blocks if block.kind != "furniture"]
        if not prose:
            return
        located = "\n\n".join(block.readable_text() for block in prose).strip()
        if located:
            return
        native = native.strip()
        if native:
            blocks.append(
                TmBlock(
                    block_id=f"mineru-p{page_index}-native",
                    kind="text",
                    text=native,
                    provenance=ProvenanceBuilder().for_native_pdf(),
                    origin="native_pdf",
                )
            )


class MinerUBlockAdapter(BlockAdapter):
    """Adapt MinerU ``content_list`` records to physical PDF pages."""

    name = "mineru"
    version = "2"

    def __init__(
        self,
        mapper: MinerUBlockMapper | None = None,
        repair_step: FffdRepairStep | None = None,
    ) -> None:
        self.mapper = mapper or MinerUBlockMapper()
        self.fallback = NativeTextFallback()
        self.repair_step = repair_step
        self.version = type(self).version
        if repair_step is not None and repair_step.enabled and repair_step.signature:
            self.version = f"{self.version}+{repair_step.signature}"

    @staticmethod
    def _page_index(block: dict[str, Any]) -> int | None:
        value = block.get("page_idx", block.get("page_index"))
        return value if type(value) is int and value >= 0 else None

    @staticmethod
    def _markdown_block(source: AdapterSource) -> TmBlock | None:
        markdown = str(getattr(source.parsed, "markdown", "") or "").strip()
        if not markdown:
            return None
        return TmBlock(
            block_id="mineru-unlocated-markdown",
            kind="text",
            text=markdown,
            origin="markdown",
        )

    def convert(self, source: AdapterSource) -> TmBlocksDocument:
        from deeptutor.services.rag.source_pages import SourcePageError
        from deeptutor.utils import pdf_backend

        records = getattr(source.parsed, "blocks", None) or []
        middle = MinerUMiddleIndex.from_artifact_dir(getattr(source.parsed, "artifact_dir", None))
        try:
            facts = pdf_backend.page_layout_facts(source.path)
        except pdf_backend.EncryptedPDFError as exc:
            raise SourcePageError(
                "Password protected PDFs cannot supply teaching evidence."
            ) from exc
        page_count = len(facts)
        pages = [
            TmPage(
                page_index=index,
                page_label=label,
                blocks=[],
                visual_status="present" if has_visuals else "unknown",
            )
            for index, (label, _size, has_visuals) in enumerate(facts)
        ]
        unlocated: list[TmBlock] = []
        normalized_by_object: dict[int, tuple[float, float, float, float]] = {}
        page_sizes = {index: size for index, (_label, size, _visuals) in enumerate(facts)}
        located_nonfurniture = False
        for position, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            raw_index = self._page_index(record)
            page_size = (
                page_sizes.get(raw_index)
                if raw_index is not None and raw_index < page_count
                else None
            )
            block = self.mapper.map(
                record,
                block_id=f"mineru-b{position}",
                page_size=page_size,
                asset_dir=(
                    Path(asset_dir)
                    if (asset_dir := getattr(source.parsed, "asset_dir", None))
                    else None
                ),
            )
            normalized_bbox = self.mapper.source_bbox_norm(record.get("bbox"))
            if normalized_bbox is not None:
                normalized_by_object[id(block)] = normalized_bbox
            furniture = block.kind == "furniture"
            if page_size is not None:
                pages[raw_index].blocks.append(block)
                if not furniture:
                    located_nonfurniture = True
            elif furniture:
                continue
            elif raw_index is None:
                if block.readable_text():
                    unlocated.append(block)
            else:
                unlocated.append(block)
        needed_indices = [
            index
            for index, page in enumerate(pages)
            if not any(block.readable_text() for block in page.blocks)
        ]
        native_text = (
            pdf_backend.page_layout_facts(source.path, text_mode="texts", pages=needed_indices)[1]
            if needed_indices
            else []
        )
        for index, native in zip(needed_indices, native_text, strict=False):
            self.fallback.apply(native, pages[index].blocks, index)
        extra = "\n\n".join(block.readable_text() for block in unlocated)
        if (
            not extra.strip()
            and (not located_nonfurniture or bool(unlocated))
            and str(getattr(source.parsed, "engine", "") or "") not in {"text_only", "native_pdf"}
        ):
            if markdown := self._markdown_block(source):
                unlocated.append(markdown)
        engine = str(getattr(source.parsed, "engine", "") or "mineru")
        parser_signature = str(getattr(source.parsed, "parser_signature", "") or "")
        source_file = source.path.name
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name=self.name, version=self.version),
            source=SourceIdentity(
                source_hash=source.source_digest,
                parser_signature=parser_signature,
                engine=engine,
                file_name=source_file,
            ),
            locator_kind="page",
            page_count=page_count,
            pages=pages,
            unlocated=unlocated,
        )
        document.assign_block_ids()
        normalized_bboxes = {
            block.block_id: normalized_by_object[id(block)]
            for page in document.pages
            for block in page.blocks
            if id(block) in normalized_by_object
        }
        normalized_bboxes.update(
            {
                block.block_id: normalized_by_object[id(block)]
                for block in document.unlocated
                if id(block) in normalized_by_object
            }
        )
        self.finalize(
            document,
            middle=middle,
            normalized_bboxes=normalized_bboxes,
            page_sizes=page_sizes,
        )
        if self.repair_step is not None:
            self.repair_step.apply(document)
        return document


class FigureCaptionLinker:
    """Associate at most one nearby short text box with each picture."""

    MAX_HEIGHT = 45.0
    MAX_GAP = 40.0

    @staticmethod
    def _rect(box: dict[str, Any]) -> tuple[float, float, float, float] | None:
        bbox = box.get("bbox")
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            return None
        try:
            rect = tuple(float(value) for value in bbox)
        except (TypeError, ValueError):
            return None
        return rect if all(math.isfinite(value) for value in rect) else None

    @staticmethod
    def _gap(text: tuple[float, ...], figure: tuple[float, ...]) -> float | None:
        overlap = min(text[2], figure[2]) - max(text[0], figure[0])
        if overlap <= 0:
            return None
        if text[3] <= figure[1]:
            return figure[1] - text[3]
        if text[1] >= figure[3]:
            return text[1] - figure[3]
        return 0.0

    def link(
        self,
        boxes: list[dict[str, Any]],
        fragments: list[str],
    ) -> tuple[set[int], dict[int, list[str]]]:
        pictures: list[tuple[int, tuple[float, ...]]] = []
        candidates: list[tuple[int, tuple[float, ...]]] = []
        for index, box in enumerate(boxes):
            rect = self._rect(box)
            if rect is None:
                continue
            if str(box.get("class")) == "picture":
                pictures.append((index, rect))
            elif str(box.get("class")) == "text" and rect[3] - rect[1] <= self.MAX_HEIGHT:
                candidates.append((index, rect))
        used: set[int] = set()
        captions: dict[int, list[str]] = {}
        for picture_index, picture in pictures:
            options: list[tuple[float, float, int]] = []
            for text_index, text in candidates:
                if text_index in used:
                    continue
                gap = self._gap(text, picture)
                if gap is not None and gap <= self.MAX_GAP:
                    options.append((gap, text[1], text_index))
            if not options:
                continue
            _gap, _top, text_index = min(options)
            text = fragments[text_index].strip() if text_index < len(fragments) else ""
            if text:
                used.add(text_index)
                captions[picture_index] = [text]
        return used, captions


class MarkdownBlockAdapter(BlockAdapter):
    """Turn heading-delimited Markdown into one text block per section."""

    name = "markdown"
    version = "2"

    @staticmethod
    def _title(path: Path, unit: str, title: str | None) -> str:
        if title:
            return title
        first = next((line.strip() for line in unit.splitlines() if line.strip()), "")
        if first.startswith("#"):
            return first.lstrip("#").strip() or path.stem
        return path.stem

    def convert(self, source: AdapterSource) -> TmBlocksDocument:
        markdown = str(getattr(source.parsed, "markdown", "") or "")
        units, outline = split_markdown_by_headings(markdown)
        pages: list[TmPage] = []
        for index, unit in enumerate(units):
            title = outline[index].title if index < len(outline) else None
            section_title = self._title(source.path, unit, title)
            pages.append(
                TmPage(
                    page_index=index,
                    page_label=str(index + 1),
                    blocks=[
                        TmBlock(
                            block_id=f"markdown-s{index}-b0",
                            kind="text",
                            text=unit,
                            origin="markdown",
                        )
                    ],
                    visual_status="unknown",
                    section_title=section_title,
                    section_path=[section_title],
                )
            )
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name=self.name, version=self.version),
            source=SourceIdentity(
                source_hash=source.source_digest,
                parser_signature=str(getattr(source.parsed, "parser_signature", "") or ""),
                engine=str(getattr(source.parsed, "engine", "") or "markdown"),
                file_name=source.path.name,
            ),
            locator_kind="section",
            page_count=None,
            pages=pages,
            unlocated=[],
        )
        document.assign_block_ids()
        self.finalize(document)
        return document


class LegacyDocumentAdapter(BlockAdapter):
    """Adapt legacy objects exposing page/section text and metadata to blocks."""

    name = "legacy"
    version = "2"

    @staticmethod
    def _metadata(document: Any) -> dict[str, Any]:
        return dict(getattr(document, "metadata", {}) or {})

    def convert(self, source: AdapterSource) -> TmBlocksDocument:
        documents = list(getattr(source.parsed, "documents", []) or [])
        page_documents = [
            document
            for document in documents
            if type(self._metadata(document).get("page_index")) is int
            and self._metadata(document)["page_index"] >= 0
        ]
        locator_kind = (
            "page" if page_documents and len(page_documents) == len(documents) else "section"
        )
        pages: list[TmPage] = []
        page_count: int | None = None
        if locator_kind == "page":
            grouped: dict[int, list[Any]] = {}
            for document in page_documents:
                metadata = self._metadata(document)
                grouped.setdefault(int(metadata["page_index"]), []).append(document)
            declared = [
                int(metadata["page_count"])
                for document in documents
                if type((metadata := self._metadata(document)).get("page_count")) is int
            ]
            page_count = max(declared) if declared else (max(grouped, default=-1) + 1)
            for page_index, grouped_documents in sorted(grouped.items()):
                first = self._metadata(grouped_documents[0])
                searchable = [
                    document
                    for document in grouped_documents
                    if self._metadata(document).get("page_status") == "searchable"
                ]
                pages.append(
                    TmPage(
                        page_index=page_index,
                        page_label=str(first.get("page_label") or ""),
                        blocks=[
                            TmBlock(
                                block_id=f"legacy-p{page_index}-b{block_index}",
                                kind="text",
                                text=str(getattr(document, "text", "") or ""),
                                origin="legacy",
                            )
                            for block_index, document in enumerate(searchable)
                        ],
                        visual_status=(
                            "present" if first.get("visual_status") == "present" else "unknown"
                        ),
                    )
                )
        else:
            for index, document in enumerate(documents):
                metadata = self._metadata(document)
                title = str(metadata.get("section") or source.path.stem)
                pages.append(
                    TmPage(
                        page_index=index,
                        page_label=str(index + 1),
                        blocks=[
                            TmBlock(
                                block_id=f"legacy-s{index}-b0",
                                kind="text",
                                text=str(getattr(document, "text", "") or ""),
                                origin="legacy",
                            )
                        ],
                        visual_status=(
                            "present" if metadata.get("visual_status") == "present" else "unknown"
                        ),
                        section_title=title,
                        section_path=[title],
                    )
                )
        first_metadata = self._metadata(documents[0]) if documents else {}
        source_hash = str(first_metadata.get("source_digest") or source.source_digest)
        engine = str(first_metadata.get("parse_engine") or "legacy")
        parser_signature = str(first_metadata.get("parser_signature") or "")
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name=self.name, version=self.version),
            source=SourceIdentity(
                source_hash=source_hash,
                parser_signature=parser_signature,
                engine=engine,
                file_name=source.path.name,
            ),
            locator_kind=locator_kind,
            page_count=page_count,
            pages=pages,
            unlocated=[],
        )
        document.assign_block_ids()
        self.finalize(document)
        return document


__all__ = [
    "AdapterSource",
    "BlockAdapter",
    "CodeBodyCleaner",
    "FigureCaptionLinker",
    "LegacyDocumentAdapter",
    "MarkdownBlockAdapter",
    "MinerUBlockAdapter",
    "MinerUBlockMapper",
    "NativeTextFallback",
    "SourceExtraCollector",
]
