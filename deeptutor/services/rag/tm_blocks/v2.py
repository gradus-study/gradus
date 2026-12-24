"""V2 span, provenance, relation, and document-finalization primitives."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Iterable, Literal

from .models import (
    BlockKind,
    BlockProvenance,
    DerivationRule,
    TmBlock,
    TmBlocksDocument,
    TmSpan,
)
from .search_view import SearchViewBuilder

MiddleBox = tuple[str, str, tuple[float, float, float, float]]


class InlineSpanSplitter:
    """Split block source text into text and math spans without rewriting it."""

    @staticmethod
    def _equation_latex(text: str) -> str:
        value = text.strip()
        if value.startswith("$$") and value.endswith("$$") and len(value) >= 4:
            return value[2:-2].strip()
        return value

    def split(self, text: str, *, kind: BlockKind) -> list[TmSpan]:
        """Return lossless spans for one block's source text."""
        if not text:
            return []
        if kind == "equation":
            return [TmSpan(kind="display_math", text=self._equation_latex(text))]

        spans: list[TmSpan] = []
        text_start = 0
        index = 0
        while index < len(text):
            if text[index] == "\\" and index + 1 < len(text) and text[index + 1] == "$":
                index += 2
                continue
            if text[index] != "$":
                index += 1
                continue
            if index + 1 < len(text) and text[index + 1] == "$":
                index += 2
                continue
            closing = index + 1
            while closing < len(text):
                if (
                    text[closing] == "\\"
                    and closing + 1 < len(text)
                    and text[closing + 1] == "$"
                ):
                    closing += 2
                    continue
                if text[closing] == "$":
                    break
                closing += 1
            if closing >= len(text):
                index += 1
                continue
            if text_start < index:
                spans.append(TmSpan(kind="text", text=text[text_start:index]))
            spans.append(TmSpan(kind="inline_math", text=text[index + 1 : closing]))
            index = closing + 1
            text_start = index
        if text_start < len(text):
            spans.append(TmSpan(kind="text", text=text[text_start:]))
        return spans

    @staticmethod
    def join(spans: Iterable[TmSpan]) -> str:
        """Join spans using their source-view delimiters."""
        pieces: list[str] = []
        for span in spans:
            if span.kind == "text":
                pieces.append(span.text)
            elif span.kind == "inline_math":
                pieces.append(f"${span.text}$")
            else:
                pieces.append(f"$$\n{span.text}\n$$")
        return "".join(pieces)


class MinerUMiddleIndex:
    """Read span-level PDF boxes from a MinerU middle or layout artifact."""

    def __init__(
        self,
        pdf_info: list[dict[str, Any]] | None = None,
        *,
        backend: str | None = None,
        engine_version: str | None = None,
    ) -> None:
        self._pdf_info = pdf_info or []
        self.backend = backend
        self.engine_version = engine_version

    @classmethod
    def from_artifact_dir(cls, path: str | Path | None) -> MinerUMiddleIndex:
        """Load the preferred valid artifact, returning an empty index on failure."""
        if path is None:
            return cls()
        artifact_dir = Path(path)
        candidates: list[Path] = []
        try:
            candidates.extend(sorted(artifact_dir.glob("*_middle.json")))
        except OSError:
            return cls()
        layout = artifact_dir / "layout.json"
        if layout not in candidates:
            candidates.append(layout)
        for candidate in candidates:
            try:
                payload = json.loads(candidate.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(payload, dict):
                continue
            pdf_info = payload.get("pdf_info")
            if not isinstance(pdf_info, list) or not all(
                isinstance(page, dict) for page in pdf_info
            ):
                continue
            backend = payload.get("_backend")
            engine_version = payload.get("_version_name")
            return cls(
                pdf_info,
                backend=str(backend) if backend is not None else None,
                engine_version=(
                    str(engine_version) if engine_version is not None else None
                ),
            )
        return cls()

    @staticmethod
    def _normalize_content(value: Any) -> str:
        return "".join(str(value or "").split())

    @classmethod
    def _normalized_bbox(
        cls,
        bbox: Any,
        page_size: Any,
    ) -> tuple[float, float, float, float] | None:
        if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
            return None
        if not isinstance(page_size, (list, tuple)) or len(page_size) < 2:
            return None
        try:
            values = tuple(float(value) for value in bbox)
            width, height = float(page_size[0]), float(page_size[1])
        except (TypeError, ValueError):
            return None
        if (
            width <= 0
            or height <= 0
            or not all(math.isfinite(value) for value in (*values, width, height))
        ):
            return None
        return (
            values[0] * 1000.0 / width,
            values[1] * 1000.0 / height,
            values[2] * 1000.0 / width,
            values[3] * 1000.0 / height,
        )

    @classmethod
    def _span_entries(
        cls,
        node: Any,
    ) -> list[tuple[str, str, tuple[float, float, float, float]]]:
        entries: list[tuple[str, str, tuple[float, float, float, float]]] = []
        if isinstance(node, list):
            for child in node:
                entries.extend(cls._span_entries(child))
            return entries
        if not isinstance(node, dict):
            return entries
        if isinstance(node.get("spans"), list):
            for span in node["spans"]:
                if not isinstance(span, dict):
                    continue
                bbox = span.get("bbox")
                if not isinstance(bbox, (list, tuple)) or len(bbox) != 4:
                    continue
                try:
                    values = tuple(float(value) for value in bbox)
                except (TypeError, ValueError):
                    continue
                if not all(math.isfinite(value) for value in values):
                    continue
                content = (
                    span.get("content")
                    or span.get("text")
                    or span.get("latex")
                    or ""
                )
                entries.append(
                    (
                        str(span.get("type") or "").strip().lower(),
                        cls._normalize_content(content),
                        values,
                    )
                )
        for key in ("blocks", "lines"):
            if isinstance(node.get(key), list):
                entries.extend(cls._span_entries(node[key]))
        return entries

    def span_boxes(
        self,
        page_index: int,
        block_bbox_norm: tuple[float, float, float, float] | list[float] | None,
        page_size_pt: tuple[float, float] | None,
    ) -> list[MiddleBox] | None:
        """Return all source-provided span boxes for one uniquely matched block."""
        if (
            block_bbox_norm is None
            or page_size_pt is None
            or len(block_bbox_norm) != 4
        ):
            return None
        try:
            wanted = tuple(float(value) for value in block_bbox_norm)
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(value) for value in wanted):
            return None
        page = next(
            (entry for entry in self._pdf_info if entry.get("page_idx") == page_index),
            None,
        )
        if page is None:
            return None
        middle_size = page.get("page_size")
        if (
            not isinstance(middle_size, (list, tuple))
            or len(middle_size) < 2
            or not isinstance(page_size_pt, (list, tuple))
            or len(page_size_pt) < 2
        ):
            return None
        candidates: list[dict[str, Any]] = []
        for block in page.get("para_blocks") or []:
            if not isinstance(block, dict):
                continue
            normalized = self._normalized_bbox(block.get("bbox"), middle_size)
            if normalized is None:
                continue
            if any(
                abs(left - right) > 1.0
                for left, right in zip(wanted, normalized, strict=True)
            ):
                continue
            candidates.append(block)
        if len(candidates) != 1:
            return None
        entries = self._span_entries(candidates[0])
        if not entries:
            return None
        try:
            pdf_width, pdf_height = (
                float(page_size_pt[0]),
                float(page_size_pt[1]),
            )
            middle_width, middle_height = (
                float(middle_size[0]),
                float(middle_size[1]),
            )
        except (TypeError, ValueError):
            return None
        if not all(
            math.isfinite(value)
            for value in (pdf_width, pdf_height, middle_width, middle_height)
        ):
            return None
        if min(pdf_width, pdf_height, middle_width, middle_height) <= 0:
            return None
        scale_x = pdf_width / middle_width
        scale_y = pdf_height / middle_height
        return [
            (
                span_type,
                content,
                (
                    bbox[0] * scale_x,
                    bbox[1] * scale_y,
                    bbox[2] * scale_x,
                    bbox[3] * scale_y,
                ),
            )
            for span_type, content, bbox in entries
        ]


class SpanBoxMatcher:
    """Attach only source-provided middle boxes to split spans."""

    @staticmethod
    def _normalize(value: str) -> str:
        return "".join(value.split())

    def fill(self, spans: list[TmSpan], boxes: list[MiddleBox] | None) -> list[TmSpan]:
        """Return spans with boxes filled from unambiguous one-to-one matches."""
        if not boxes:
            return [
                span.model_copy(update={"bbox": None})
                for span in spans
            ]
        consumed: set[int] = set()
        values: list[TmSpan] = []
        middle_type = {
            "inline_math": "inline_equation",
            "display_math": "interline_equation",
        }
        for span in spans:
            content = self._normalize(span.text)
            bbox: tuple[float, float, float, float] | None = None
            if span.kind == "text":
                matches = [
                    index
                    for index, (kind, value, _box) in enumerate(boxes)
                    if index not in consumed
                    and kind == "text"
                    and value == content
                ]
                if len(matches) == 1:
                    index = matches[0]
                    consumed.add(index)
                    bbox = boxes[index][2]
            else:
                expected = middle_type[span.kind]
                index = next(
                    (
                        index
                        for index, (kind, value, _box) in enumerate(boxes)
                        if index not in consumed
                        and kind == expected
                        and value == content
                    ),
                    None,
                )
                if index is not None:
                    consumed.add(index)
                    bbox = boxes[index][2]
            values.append(span.model_copy(update={"bbox": bbox}))
        return values


class ProvenanceBuilder:
    """Build explicit provenance records for every supported adapter origin."""

    @staticmethod
    def _replacement_flags(block: TmBlock) -> list[str]:
        count = "".join(
            [
                block.text,
                *block.caption,
                *block.footnote,
                block.table_html or "",
            ]
        ).count("\ufffd")
        return [f"fffd:{count}"] if count else []

    def for_mineru(
        self,
        block: TmBlock,
        index: MinerUMiddleIndex,
    ) -> BlockProvenance:
        flags = self._replacement_flags(block)
        return BlockProvenance(
            engine="mineru",
            engine_version=index.engine_version,
            backend=index.backend,
            method="mineru",
            confidence="low" if flags else "high",
            flags=flags,
        )

    def for_ocr(
        self,
        block: TmBlock,
        *,
        engine: str,
        engine_version: str | None = None,
        extra_flags: Iterable[str] = (),
        method: Literal["ocr_structured", "text_layer"] = "ocr_structured",
    ) -> BlockProvenance:
        """Provenance for a structured-OCR block (OvisOCR3, PaddleOCR-VL).

        ``method`` is ``text_layer`` for elements the importer marked as taken
        from the PDF text layer instead of recognized by the OCR engine.
        """
        fffd = self._replacement_flags(block)
        return BlockProvenance(
            engine=engine,
            engine_version=engine_version,
            method=method,
            confidence="low" if fffd else "high",
            flags=[*fffd, *extra_flags],
        )

    def for_native_pdf(self) -> BlockProvenance:
        return BlockProvenance(
            engine="pymupdf",
            method="native_pdf",
            confidence="high",
        )

    def for_markdown(self) -> BlockProvenance:
        return BlockProvenance(
            engine="markdown",
            method="markdown",
            confidence="high",
        )

    def for_pymupdf(self) -> BlockProvenance:
        return BlockProvenance(
            engine="pymupdf",
            method="native_pdf",
            confidence="high",
        )


class ContinuationLinker:
    """Link a page-opening prose block to the preceding page's final prose block.

    Only page-located documents are considered. The physical page indexes must
    be exactly one apart. Furniture, aside text, page footnotes, images, tables,
    and charts are excluded from the candidate sequence. In the remaining
    sequence, the previous page's last block and the next page's first block
    must both be kind ``text``; another kind ends the search rather than being
    skipped. The previous block's visible ending must be an unfinished sentence
    after ignoring trailing whitespace and closing quote/bracket characters.
    The next block must begin with an ASCII lowercase letter or CJK Han
    character.
    """

    _CLOSING = frozenset("”’\"')]）】》")
    _SENTENCE_END = frozenset(".!?。！？；;:：")
    _EXCLUDED_KINDS = frozenset(
        {"furniture", "aside_text", "page_footnote", "image", "table", "chart"}
    )

    @classmethod
    def _prose(cls, page: Any) -> list[TmBlock]:
        return [
            block for block in page.blocks if block.kind not in cls._EXCLUDED_KINDS
        ]

    @classmethod
    def _unfinished(cls, text: str) -> bool:
        value = text.strip()
        while value and value[-1] in cls._CLOSING:
            value = value[:-1].rstrip()
        return bool(value) and value[-1] not in cls._SENTENCE_END

    @staticmethod
    def _continuing_character(text: str) -> bool:
        value = text.lstrip()
        if not value:
            return False
        first = value[0]
        return ("a" <= first <= "z") or ("\u4e00" <= first <= "\u9fff")

    def link(self, document: TmBlocksDocument) -> None:
        """Mutate eligible next-page prose blocks with ``continues_from``."""
        if document.locator_kind != "page":
            return
        pages = sorted(document.pages, key=lambda page: page.page_index)
        for previous, current in zip(pages, pages[1:]):
            if current.page_index - previous.page_index != 1:
                continue
            previous_prose = self._prose(previous)
            current_prose = self._prose(current)
            if not previous_prose or not current_prose:
                continue
            before = previous_prose[-1]
            after = current_prose[0]
            if before.kind != "text" or after.kind != "text":
                continue
            if not before.text.strip() or not after.text.strip():
                continue
            if not self._unfinished(before.text):
                continue
            if not self._continuing_character(after.text):
                continue
            after.relations.continues_from = before.block_id


class DocumentFinalizer:
    """Apply all v2 source-view derivations and cross-block relations."""

    def _provenance(
        self,
        block: TmBlock,
        middle: MinerUMiddleIndex,
        *,
        section: bool,
    ) -> BlockProvenance:
        builder = ProvenanceBuilder()
        if block.origin == "mineru":
            return builder.for_mineru(block, middle)
        if block.origin in ("ovisocr", "paddlevl"):
            return builder.for_ocr(block, engine=block.origin)
        if block.origin == "native_pdf":
            return builder.for_native_pdf()
        if block.origin == "pymupdf":
            return builder.for_pymupdf()
        if block.origin == "legacy" and not section:
            return builder.for_native_pdf()
        return builder.for_markdown()

    def finalize(
        self,
        document: TmBlocksDocument,
        *,
        middle: MinerUMiddleIndex | None = None,
        normalized_bboxes: dict[str, tuple[float, float, float, float]] | None = None,
        page_sizes: dict[int, tuple[float, float]] | None = None,
    ) -> None:
        """Finalize identifiers, spans, provenance, derivatives, and links."""
        index = middle or MinerUMiddleIndex()
        splitter = InlineSpanSplitter()
        matcher = SpanBoxMatcher()
        bboxes = normalized_bboxes or {}
        sizes = page_sizes or {}
        located: list[tuple[int, TmBlock]] = [
            (page.page_index, block)
            for page in document.pages
            for block in page.blocks
        ]
        located.extend((-1, block) for block in document.unlocated)
        for page_index, block in located:
            if block.kind == "furniture":
                continue
            if not block.text.strip():
                if block.provenance is None:
                    block.provenance = self._provenance(
                        block,
                        index,
                        section=document.locator_kind == "section",
                    )
                continue
            if block.kind == "equation":
                block.latex = InlineSpanSplitter._equation_latex(block.text)
            block.spans = splitter.split(block.text, kind=block.kind)
            if block.origin == "mineru" and page_index >= 0:
                boxes = index.span_boxes(
                    page_index,
                    bboxes.get(block.block_id),
                    sizes.get(page_index),
                )
                block.spans = matcher.fill(block.spans, boxes)
            if block.provenance is None:
                block.provenance = self._provenance(
                    block,
                    index,
                    section=document.locator_kind == "section",
                )
        document.derivations = {
            SearchViewBuilder.name: DerivationRule(
                name=SearchViewBuilder.name,
                version=SearchViewBuilder.version,
            )
        }
        ContinuationLinker().link(document)


__all__ = [
    "ContinuationLinker",
    "DocumentFinalizer",
    "InlineSpanSplitter",
    "MinerUMiddleIndex",
    "ProvenanceBuilder",
    "SpanBoxMatcher",
]
