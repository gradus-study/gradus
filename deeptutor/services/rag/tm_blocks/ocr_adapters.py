"""Block adapters for structured OCR engines (OvisOCR3, PaddleOCR-VL).

Both engines are first converted (outside this module) to the shared
``ocr_pages`` JSON document, then adapted here to a ``TmBlocksDocument``::

    {"schema": "ocr_pages", "version": 1, "engine": "ovisocr" | "paddlevl",
     "engine_version": "...",
     "pages": [{"page_index": 0, "image_width": 0, "image_height": 0,
                "bbox_space": "norm1000" | "pixel",
                "elements": [{"category": "...", "content": "...",
                              "bbox": [x0, y0, x1, y1]}]}]}

``source.parsed`` carries ``ocr_pages`` (dict), ``asset_dir`` (Path, needed when
the document has image/chart elements), and optionally ``engine`` and
``parser_signature``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
from typing import Any

from ..webp_images import WEBP_MAX_SIDE, WebpEncoder
from ..webp_images import WEBP_QUALITY as _WEBP_QUALITY
from .adapters import AdapterSource, BlockAdapter
from .latex_norm import ALL_RULES, LatexNormalizer
from .models import (
    AdapterIdentity,
    BlockKind,
    BlockOrigin,
    SourceIdentity,
    TmBlock,
    TmBlocksDocument,
    TmPage,
)
from .page_elements import PageElementsValidator
from .v2 import ProvenanceBuilder

logger = logging.getLogger(__name__)

# Re-exported for the OCR cache import script and its manifest provenance.
WEBP_RULE = WebpEncoder.RULE

BBox = tuple[float, float, float, float]

OCR_SOURCES = ("ocr", "text_layer")
BBOX_SPACES = ("norm1000", "pixel")
TEXT_LAYER_FLAG = "source:text_layer"


def ocr_pages_digest(payload: Any) -> str:
    """sha256 of the canonical JSON (sorted keys) of an ``ocr_pages`` document."""
    payload = _without_vendor_raw(payload)
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _without_vendor_raw(payload: Any) -> Any:
    """The document without page-level ``vendor_raw`` (an archive pointer, not content).

    The input is never modified; a document without such keys is returned as is."""
    pages = payload.get("pages") if isinstance(payload, dict) else None
    if not isinstance(pages, list) or not any(
        isinstance(page, dict) and "vendor_raw" in page for page in pages
    ):
        return payload
    stripped = [
        {key: value for key, value in page.items() if key != "vendor_raw"}
        if isinstance(page, dict)
        else page
        for page in pages
    ]
    return {**payload, "pages": stripped}


def validate_ocr_pages(
    payload: Any,
    *,
    engine: str | None = None,
    page_count: int | None = None,
) -> None:
    """Validate an ``ocr_pages`` document; raise ``ValueError`` on the first problem.

    Always checks schema, version, engine (when ``engine`` is given), the page
    list, each page's ``bbox_space`` and the optional page/element ``source``
    values. With ``page_count`` it also checks that every ``page_index`` is an
    int inside ``0..page_count-1`` and unique.

    Versions 1 and 2 are accepted. Version 1 rules are unchanged (``pixel``
    boxes still read); version 2 pages are ``norm1000`` only and are checked
    by ``PageElementsValidator``. Category, ``vendor_raw`` and geometry checks
    belong to ``ConsistencyGate``.
    """
    if not isinstance(payload, dict):
        raise ValueError("ocr_pages must be an object")
    version = payload.get("version")
    if payload.get("schema") != "ocr_pages" or type(version) is not int or version not in (1, 2):
        raise ValueError("ocr_pages must have schema 'ocr_pages' and version 1 or 2")
    v2_validator = PageElementsValidator() if version == 2 else None
    declared = payload.get("engine")
    if engine is not None and declared != engine:
        raise ValueError(f"ocr_pages engine {declared!r} does not match {engine!r}")
    pages = payload.get("pages")
    if not isinstance(pages, list):
        raise ValueError("ocr_pages.pages must be a list")
    seen: set[int] = set()
    for record in pages:
        if not isinstance(record, dict):
            raise ValueError("ocr_pages page record must be an object")
        if v2_validator is not None:
            v2_validator.validate_page(record)
        else:
            space = record.get("bbox_space")
            if space not in (None, "") and space not in BBOX_SPACES:
                raise ValueError(f"Unknown bbox_space: {space!r}")
            if record.get("source") not in (None, *OCR_SOURCES):
                raise ValueError(f"Unknown page source: {record.get('source')!r}")
            elements = record.get("elements")
            if elements is not None and not isinstance(elements, list):
                raise ValueError("ocr_pages page elements must be a list")
            for element in elements or []:
                if not isinstance(element, dict):
                    raise ValueError("ocr_pages element must be an object")
                if element.get("source") not in (None, *OCR_SOURCES):
                    raise ValueError(f"Unknown element source: {element.get('source')!r}")
        if page_count is not None:
            index = record.get("page_index")
            if type(index) is not int or not 0 <= index < page_count:
                raise ValueError(f"ocr_pages page_index out of range: {index!r}")
            if index in seen:
                raise ValueError(f"Duplicate ocr_pages page_index: {index}")
            seen.add(index)


class OcrCategories:
    """Source-category to block-kind tables shared by both engines."""

    FURNITURE = frozenset({"header", "footer", "number", "header_image", "footer_image"})
    TEXT = frozenset(
        {
            "text",
            "content",
            "abstract",
            "reference",
            "reference_content",
            "vertical_text",
        }
    )
    PAGE_FOOTNOTE = frozenset({"footnote", "vision_footnote"})
    VISUAL = frozenset({"image", "chart"})
    CAPTION_FOR_VISUAL = frozenset({"figure_title"})
    CAPTION_FOR_TABLE = frozenset({"figure_title", "table_title"})
    CAPTION_ALL = frozenset({"figure_title", "table_title"})


class OcrBBoxConverter:
    """Convert an engine bbox to PDF points (top-left origin), clamped."""

    @staticmethod
    def source(value: Any) -> BBox | None:
        if not isinstance(value, (list, tuple)) or len(value) != 4:
            return None
        try:
            values = tuple(float(item) for item in value)
        except (TypeError, ValueError):
            return None
        if not all(math.isfinite(item) for item in values):
            return None
        return values  # type: ignore[return-value]

    def convert(
        self,
        value: Any,
        *,
        space: str,
        image_size: tuple[float, float],
        page_size: tuple[float, float],
    ) -> BBox | None:
        box = self.source(value)
        if box is None:
            return None
        page_w, page_h = page_size
        if space == "norm1000":
            scale_x, scale_y = page_w / 1000.0, page_h / 1000.0
        elif space == "pixel":
            image_w, image_h = image_size
            if image_w <= 0 or image_h <= 0:
                return None
            scale_x, scale_y = page_w / image_w, page_h / image_h
        else:
            raise ValueError(f"Unknown bbox_space: {space!r}")
        x0, y0, x1, y1 = (
            box[0] * scale_x,
            box[1] * scale_y,
            box[2] * scale_x,
            box[3] * scale_y,
        )
        x0, x1 = sorted((min(max(x0, 0.0), page_w), min(max(x1, 0.0), page_w)))
        y0, y1 = sorted((min(max(y0, 0.0), page_h), min(max(y1, 0.0), page_h)))
        return (x0, y0, x1, y1)


class AlgorithmClassifier:
    """Deterministically decide whether an ``algorithm`` element is real code."""

    _LATEX = re.compile(r"\\[A-Za-z]+|\$")
    _MARKERS = re.compile(r";|\{|\}|==|\bdef\s|\bfor\s*\(|\bend\b")

    def is_code(self, content: str) -> bool:
        if self._LATEX.search(content):
            return False
        lines = [line for line in content.splitlines() if line.strip()]
        if len(lines) < 3:
            return False
        indented = sum(1 for line in lines if line[0] in " \t")
        return indented >= 2 or len(self._MARKERS.findall(content)) >= 2


class FormulaDelimiters:
    """Strip display/inline math delimiters from engine formula content."""

    _PATTERNS = (
        re.compile(r"^\$\$(.*)\$\$$", re.S),
        re.compile(r"^\\\[(.*)\\\]$", re.S),
        re.compile(r"^\\\((.*)\\\)$", re.S),
        re.compile(r"^\$(.*)\$$", re.S),
    )

    def strip(self, content: str) -> str:
        value = content.strip()
        for pattern in self._PATTERNS:
            match = pattern.match(value)
            if match:
                return match.group(1).strip()
        if value.startswith("$$") or value.endswith("$$"):
            return value.strip("$").strip()
        return value

    _TAG_SAFE = re.compile(r"^[\w.\-\u2013:, ']+$")

    @classmethod
    def tag_number(cls, content: str) -> str:
        """The number without outer parentheses, or "" when unsafe for ``\\tag``."""
        value = content.strip()
        value = re.sub(r"^[(（]\s*|\s*[)）]$", "", value).strip()
        return value if cls._TAG_SAFE.match(value) else ""


@dataclass(slots=True)
class OcrElement:
    """One engine element with its converted bbox and attachment state."""

    index: int
    category: str
    content: str
    bbox: BBox | None
    consumed: bool = False
    tag: str | None = None
    tag_raw: str | None = None
    captions: list[str] = field(default_factory=list)
    source: str = "ocr"
    #: a reader crop of the printed formula / table (``element["crop"]["bbox"]``, norm1000)
    crop_bbox: BBox | None = None


class OcrPageLinker:
    """Attach formula numbers and figure/table titles to their owners."""

    @staticmethod
    def _centre(element: OcrElement) -> float | None:
        if element.bbox is None:
            return None
        return (element.bbox[1] + element.bbox[3]) / 2.0

    PAGE_HEIGHT_SLACK = 0.02
    HEIGHT_FACTOR = 1.5

    def attach_formula_numbers(
        self,
        elements: list[OcrElement],
        page_height: float = 0.0,
    ) -> None:
        """Attach each formula number to the nearest display formula.

        The vertical-centre distance must be at most 1.5 x the larger of the two
        heights plus 2 % of the page height; otherwise the number stays a text
        block. Without boxes only an immediate neighbour in reading order counts.
        """
        formulas = [e for e in elements if e.category == "display_formula"]
        if not formulas:
            return
        for number in [e for e in elements if e.category == "formula_number"]:
            content = number.content.strip()
            tag = FormulaDelimiters.tag_number(content)
            if not tag:
                continue
            free = [f for f in formulas if f.tag is None]
            if not free:
                continue
            centre = self._centre(number)

            def distance(formula: OcrElement) -> tuple[float, int]:
                other = self._centre(formula)
                if centre is None or other is None:
                    return (math.inf, abs(formula.index - number.index))
                return (abs(centre - other), abs(formula.index - number.index))

            target = min(free, key=distance)
            if not self._near(number, target, page_height):
                continue
            target.tag = tag
            target.tag_raw = content
            number.consumed = True

    def _near(self, number: OcrElement, formula: OcrElement, page_height: float) -> bool:
        if number.bbox is None or formula.bbox is None:
            return abs(number.index - formula.index) == 1
        height = max(
            number.bbox[3] - number.bbox[1],
            formula.bbox[3] - formula.bbox[1],
        )
        limit = self.HEIGHT_FACTOR * height + self.PAGE_HEIGHT_SLACK * page_height
        gap = abs(self._centre(number) - self._centre(formula))  # type: ignore[operator]
        return gap <= limit

    def attach_captions(self, elements: list[OcrElement]) -> None:
        live = [e for e in elements if not e.consumed]
        for position, owner in enumerate(live):
            if owner.category in OcrCategories.VISUAL:
                accepted = OcrCategories.CAPTION_FOR_VISUAL
                order = (1, -1)
            elif owner.category == "table":
                accepted = OcrCategories.CAPTION_FOR_TABLE
                order = (-1, 1)
            else:
                continue
            for step in order:
                at = position + step
                if not 0 <= at < len(live):
                    continue
                candidate = live[at]
                if (
                    candidate.consumed
                    or candidate.category not in accepted
                    or not candidate.content.strip()
                ):
                    continue
                owner.captions.append(candidate.content.strip())
                candidate.consumed = True
                break


class OcrImageCropper:
    """Render a bbox of the source PDF to a WebP (see ``WebpEncoder.encode``)."""

    SCALE = 2.0
    WEBP_QUALITY = _WEBP_QUALITY
    MIN_SIDE_PT = 1.0

    def __init__(self, src: str | Path | bytes, asset_dir: Path | None) -> None:
        self.src = src
        self.asset_dir = asset_dir
        self._pending: dict[
            tuple[int, tuple[float, float, float, float], float], list[tuple[Path, str, str]]
        ] = {}
        self._defer = False

    def flush(self) -> None:
        if not self._pending:
            return
        from io import BytesIO

        from PIL import Image

        from deeptutor.utils import pdf_backend

        keys = list(self._pending)
        rendered = pdf_backend.render_regions(
            self.src, [(page, clip, scale) for page, clip, scale in keys]
        )
        for key, png in zip(keys, rendered, strict=True):
            for target, prefix, kind in self._pending[key]:
                temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp.webp")
                try:
                    with Image.open(BytesIO(png)) as decoded:
                        image = decoded.convert("RGB")
                    data, _ = WebpEncoder.encode(image, "formula" if prefix == "f" else kind)
                    temporary.write_bytes(data)
                    os.replace(temporary, target)
                finally:
                    temporary.unlink(missing_ok=True)
        self._pending.clear()

    def crop(
        self,
        page_index: int,
        ordinal: int,
        bbox: BBox,
        prefix: str = "",
        kind: str = "image",
    ) -> str | None:
        if self.asset_dir is None:
            raise ValueError(
                "source.parsed.asset_dir is required when the document has image or chart elements"
            )
        x0, y0, x1, y1 = bbox
        if x1 - x0 < self.MIN_SIDE_PT or y1 - y0 < self.MIN_SIDE_PT:
            return None
        name = f"p{page_index:03d}_{prefix}{ordinal:02d}.webp"
        self.asset_dir.mkdir(parents=True, exist_ok=True)
        # WebP cannot encode more than 16383 px per side: clamp the scale on huge pages
        scale = min(self.SCALE, (WEBP_MAX_SIDE - 2) / max(x1 - x0, y1 - y0))
        key = (page_index, (x0, y0, x1, y1), scale)
        self._pending.setdefault(key, []).append((self.asset_dir / name, prefix, kind))
        if not self._defer:
            self.flush()
        return name


@dataclass(slots=True)
class _Normalized:
    text: str
    flags: list[str]


class OcrLatexPolicy:
    """Run ``latex_norm`` over block content and translate hits into flags."""

    _MATH_SPAN = re.compile(r"\$\$.+?\$\$|(?<!\\)\$(?:\\.|[^$\\])+?(?<!\\)\$", re.S)

    def __init__(self, rules: set[str] | None) -> None:
        self.rules = None if rules is None else set(rules)
        active = set(ALL_RULES) if self.rules is None else set(self.rules)
        # bare_latex is report-only and only meaningful for prose.
        self._math_rules = active - {"bare_latex"}
        self._span_rules = active & {"spaced_words", "edge_spacing"}
        self._prose_report = active & {"bare_latex"}
        self._prose_post = active & {"matrix_suspect", "unbalanced"}
        self._normalizer = LatexNormalizer()

    @staticmethod
    def _flags(hits: dict[str, int]) -> list[str]:
        flags: list[str] = []
        for name in ("spaced_words", "edge_spacing"):
            if hits.get(name):
                flags.append(f"norm:{name}={hits[name]}")
        if hits.get("bare_latex"):
            flags.append("bare_latex_suspect")
        if hits.get("matrix_suspect"):
            flags.append("matrix_suspect")
        if hits.get("unbalanced"):
            flags.append("latex_unbalanced")
        return flags

    @staticmethod
    def _add(total: dict[str, int], hits: dict[str, int]) -> None:
        for name, count in hits.items():
            total[name] = total.get(name, 0) + count

    def math(self, latex: str) -> _Normalized:
        """Equation and inline-formula content: never reports bare_latex."""
        value, hits = self._normalizer.normalize(latex, self._math_rules)
        return _Normalized(value, self._flags(hits))

    def prose(self, text: str) -> _Normalized:
        total: dict[str, int] = {}
        if self._prose_report:
            _, hits = self._normalizer.normalize(text, self._prose_report)
            self._add(total, hits)
        value = text
        pieces: list[str] = []
        position = 0
        for span in self._MATH_SPAN.finditer(value):
            pieces.append(value[position : span.start()])
            raw = span.group(0)
            delimiter = "$$" if raw.startswith("$$") else "$"
            inner = raw[len(delimiter) : -len(delimiter)]
            inner, hits = self._normalizer.normalize(inner, self._span_rules)
            self._add(total, hits)
            pieces.append(f"{delimiter}{inner}{delimiter}")
            position = span.end()
        pieces.append(value[position:])
        value = "".join(pieces)
        if self._prose_post:
            _, hits = self._normalizer.normalize(value, self._prose_post)
            self._add(total, hits)
        return _Normalized(value, self._flags(total))


class StructuredOcrBlockAdapter(BlockAdapter):
    """Convert ``ocr_pages`` JSON from a structured OCR engine to tm_blocks."""

    engine: str
    default_bbox_space: str
    _origin: BlockOrigin

    def __init__(self, latex_rules: set[str] | None = None) -> None:
        self.latex_rules = None if latex_rules is None else set(latex_rules)
        self.version = self._cache_version(type(self).version, self.latex_rules)
        self._converter = OcrBBoxConverter()
        self._linker = OcrPageLinker()
        self._algorithms = AlgorithmClassifier()
        self._delimiters = FormulaDelimiters()
        self._latex = OcrLatexPolicy(self.latex_rules)

    @staticmethod
    def _cache_version(base: str, rules: set[str] | None) -> str:
        """Base version plus suffixes that change the converted output.

        ``+n<V>`` appears once ``LatexNormalizer.VERSION`` moves past "1"
        (the baseline folded into the base version); non-default latex rules
        add ``+r<digest>``.
        """
        version = base
        if LatexNormalizer.VERSION != "1":
            version = f"{version}+n{LatexNormalizer.VERSION}"
        if rules is not None and set(rules) != set(ALL_RULES):
            digest = hashlib.sha256(",".join(sorted(rules)).encode()).hexdigest()[:8]
            version = f"{version}+r{digest}"
        return version

    # -------------------------------------------------------------- validation

    def _payload(self, source: AdapterSource) -> dict[str, Any]:
        parsed = source.parsed
        payload = getattr(parsed, "ocr_pages", None)
        if not isinstance(payload, dict):
            raise ValueError("source.parsed.ocr_pages must be an ocr_pages dict")
        declared = payload.get("engine")
        if payload.get("schema") == "ocr_pages" and payload.get("version") in (1, 2):
            if declared != self.engine:
                raise ValueError(
                    f"ocr_pages engine {declared!r} does not match adapter {self.engine!r}"
                )
        validate_ocr_pages(payload, engine=self.engine)
        given = getattr(parsed, "engine", None)
        if given not in (None, "") and given != declared:
            raise ValueError(
                f"source.parsed.engine {given!r} does not match ocr_pages engine {declared!r}"
            )
        return payload

    # ------------------------------------------------------------------ blocks

    def _block(
        self,
        kind: BlockKind,
        element: OcrElement,
        *,
        text: str = "",
        **fields: Any,
    ) -> TmBlock:
        return TmBlock(
            block_id="",
            kind=kind,
            text=text,
            bbox=element.bbox,
            source_kind=element.category,
            origin=self._origin,
            **fields,
        )

    def _map_element(
        self,
        element: OcrElement,
        page_index: int,
        cropper: OcrImageCropper,
        ordinal: dict[str, int],
    ) -> tuple[TmBlock, list[str]] | None:
        category = element.category
        content = element.content.strip()
        if category in OcrCategories.FURNITURE:
            return self._block("furniture", element, text=content), []
        if category == "doc_title" or category == "paragraph_title":
            if not content:
                return None
            level = 1 if category == "doc_title" else 2
            return (
                self._block(
                    "heading",
                    element,
                    text=re.sub(r"^#+\s*", "", content),
                    heading_level=level,
                ),
                [],
            )
        if category == "display_formula":
            if not content:
                return None
            normalized = self._latex.math(self._delimiters.strip(content))
            latex = normalized.text
            extra: dict[str, Any] = {}
            if element.tag is not None:
                latex = f"{latex} \\tag{{{element.tag}}}".strip()
                extra["formula_number"] = element.tag_raw
            fields: dict[str, Any] = {}
            if element.crop_bbox is not None and cropper.asset_dir is not None:
                # The printed formula for human readers next to a structurally suspect LaTeX; its
                # own ordinal namespace (``pNNN_fNN.webp``) keeps figure / table file names stable
                ordinal["formula"] = ordinal.get("formula", 0) + 1
                fields["image_path"] = cropper.crop(
                    page_index, ordinal["formula"], element.crop_bbox, prefix="f", kind="formula"
                )
            return (
                self._block("equation", element, text=latex, source_extra=extra, **fields),
                normalized.flags,
            )
        if category == "inline_formula":
            if not content:
                return None
            normalized = self._latex.math(self._delimiters.strip(content))
            return (
                self._block("text", element, text=f"${normalized.text}$"),
                normalized.flags,
            )
        if category in OcrCategories.VISUAL:
            kind: BlockKind = "image" if category == "image" else "chart"
            image_path: str | None = None
            if element.bbox is not None:
                ordinal["image"] += 1
                image_path = cropper.crop(page_index, ordinal["image"], element.bbox)
            return (
                self._block(
                    kind,
                    element,
                    text="" if image_path else content,
                    caption=list(element.captions),
                    image_path=image_path,
                ),
                [],
            )
        if category == "table":
            is_html = "<table" in content.lower() or "<tr" in content.lower()
            image_path = None
            if element.bbox is not None:
                ordinal["image"] += 1
                image_path = cropper.crop(
                    page_index, ordinal["image"], element.crop_bbox or element.bbox, kind="table"
                )
            return (
                self._block(
                    "table",
                    element,
                    text="" if is_html else content,
                    table_html=content if is_html else None,
                    caption=list(element.captions),
                    image_path=image_path,
                ),
                [],
            )
        if category == "code":
            # an engine-native `code` element (e.g. a MinerU fallback) or one restored from a born-digital text
            # layer (scripts.rescan.coderestore): code by construction, no algorithm classification
            body = re.sub(r"^```[^\n]*\n|\n```$", "", content)
            return (self._block("code", element, text=body), []) if body.strip() else None
        if category == "algorithm":
            if not content:
                return None
            if self._algorithms.is_code(content):
                body = re.sub(r"^```[^\n]*\n|\n```$", "", content)
                return self._block("code", element, text=body), []
            normalized = self._latex.prose(content)
            return (
                self._block("text", element, text=normalized.text, sub_type="algorithm"),
                normalized.flags,
            )
        if category == "aside_text":
            if not content:
                return None
            normalized = self._latex.prose(content)
            return self._block("aside_text", element, text=normalized.text), normalized.flags
        if category in OcrCategories.PAGE_FOOTNOTE:
            if not content:
                return None
            normalized = self._latex.prose(content)
            return (
                self._block("page_footnote", element, text=normalized.text),
                normalized.flags,
            )
        if (
            category in OcrCategories.TEXT
            or category in OcrCategories.CAPTION_ALL
            or category == "formula_number"
        ):
            if not content:
                return None
            normalized = self._latex.prose(content)
            return self._block("text", element, text=normalized.text), normalized.flags
        if not content:
            return None
        return self._block("other", element, text=content, sub_type=category), []

    def _crop_bbox(
        self,
        raw: dict[str, Any],
        image_size: tuple[float, float],
        page_size: tuple[float, float],
    ) -> BBox | None:
        """The structure-check crop of an element (``{"crop": {"bbox": norm1000}}``), in PDF points."""
        crop = raw.get("crop")
        if not isinstance(crop, dict) or crop.get("bbox") is None:
            return None
        return self._converter.convert(
            crop.get("bbox"), space="norm1000", image_size=image_size, page_size=page_size
        )

    def _page_blocks(
        self,
        record: dict[str, Any],
        page_size: tuple[float, float],
        cropper: OcrImageCropper,
        version: int = 1,
    ) -> list[tuple[TmBlock, list[str], str]]:
        page_index = int(record["page_index"])
        page_source = record.get("source") or "ocr"
        if version == 2:
            # v2 pages are norm1000 whatever the adapter default or the audit image size says
            space = "norm1000"
            image_size = (0.0, 0.0)
        else:
            space = str(record.get("bbox_space") or self.default_bbox_space)
            image_size = (
                float(record.get("image_width") or 0),
                float(record.get("image_height") or 0),
            )
        pixel_unusable = space == "pixel" and (image_size[0] <= 0 or image_size[1] <= 0)
        if pixel_unusable:
            logger.warning(
                "%s page %d: pixel bbox space without a usable image size; boxes are dropped",
                self.engine,
                page_index,
            )
        elements: list[OcrElement] = []
        for index, raw in enumerate(record.get("elements") or []):
            if not isinstance(raw, dict):
                continue
            elements.append(
                OcrElement(
                    index=index,
                    category=str(raw.get("category") or "").strip().lower(),
                    content=str(raw.get("content") or ""),
                    source=raw.get("source") or page_source,
                    bbox=self._converter.convert(
                        raw.get("bbox"),
                        space=space,
                        image_size=image_size,
                        page_size=page_size,
                    ),
                    crop_bbox=self._crop_bbox(raw, image_size, page_size),
                )
            )
        self._linker.attach_formula_numbers(elements, page_size[1])
        self._linker.attach_captions(elements)
        ordinal = {"image": 0}
        blocks: list[tuple[TmBlock, list[str], str]] = []
        for element in elements:
            if element.consumed:
                continue
            mapped = self._map_element(element, page_index, cropper, ordinal)
            if mapped is not None:
                block, flags = mapped
                if pixel_unusable:
                    flags = [*flags, "bbox_unavailable"]
                blocks.append((block, flags, element.source))
        return blocks

    # ----------------------------------------------------------------- convert

    def convert(self, source: AdapterSource) -> TmBlocksDocument:
        from deeptutor.services.rag.source_pages import SourcePageError
        from deeptutor.utils import pdf_backend

        payload = self._payload(source)
        engine_version = str(payload.get("engine_version") or "") or None
        asset_value = getattr(source.parsed, "asset_dir", None)
        asset_dir = Path(asset_value) if asset_value else None
        parser_signature = str(getattr(source.parsed, "parser_signature", "") or "")
        provenance = ProvenanceBuilder()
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
        cropper = OcrImageCropper(source.path, asset_dir)
        cropper._defer = True
        seen: set[int] = set()
        for record in payload["pages"]:
            index = record.get("page_index") if isinstance(record, dict) else None
            if type(index) is not int or not 0 <= index < page_count:
                raise ValueError(f"ocr_pages page_index out of range: {index!r}")
            if index in seen:
                raise ValueError(f"Duplicate ocr_pages page_index: {index}")
            seen.add(index)
            rect = facts[index][1]
            for block, flags, element_source in self._page_blocks(
                record,
                (float(rect[0]), float(rect[1])),
                cropper,
                version=int(payload.get("version") or 1),
            ):
                if block.kind != "furniture":
                    from_text_layer = element_source == "text_layer"
                    block.provenance = provenance.for_ocr(
                        block,
                        engine=self.engine,
                        engine_version=engine_version,
                        extra_flags=([*flags, TEXT_LAYER_FLAG] if from_text_layer else flags),
                        method="text_layer" if from_text_layer else "ocr_structured",
                    )
                pages[index].blocks.append(block)
        cropper.flush()
        document = TmBlocksDocument(
            adapter=AdapterIdentity(name=self.name, version=self.version),
            source=SourceIdentity(
                source_hash=source.source_digest,
                parser_signature=parser_signature,
                engine=self.engine,
                file_name=source.path.name,
            ),
            locator_kind="page",
            page_count=page_count,
            pages=pages,
        )
        document.assign_block_ids()
        self.finalize(document)
        return document


class OvisOcrBlockAdapter(StructuredOcrBlockAdapter):
    """OvisOCR3 structured mode (bboxes in a 0-1000 scale)."""

    name = "ovisocr"
    version = "3"  # WebP crops (2: formula crops)
    engine = "ovisocr"
    default_bbox_space = "norm1000"
    _origin: BlockOrigin = "ovisocr"


class PaddleVlBlockAdapter(StructuredOcrBlockAdapter):
    """PaddleOCR-VL structured result (pixel bboxes of the engine's image)."""

    name = "paddlevl"
    version = "3"  # shares the structured-OCR mapping (WebP crops)
    engine = "paddlevl"
    default_bbox_space = "pixel"
    _origin: BlockOrigin = "paddlevl"


class OcrAdapterRegistry:
    """Select the block adapter for a parse artifact's engine name."""

    @staticmethod
    def classes() -> dict[str, type[BlockAdapter]]:
        from .adapters import MinerUBlockAdapter

        return {
            MinerUBlockAdapter.name: MinerUBlockAdapter,
            OvisOcrBlockAdapter.name: OvisOcrBlockAdapter,
            PaddleVlBlockAdapter.name: PaddleVlBlockAdapter,
        }

    @classmethod
    def for_engine(cls, engine: str | None) -> BlockAdapter:
        """Adapter instance for ``engine``; unknown or empty means MinerU."""
        classes = cls.classes()
        key = str(engine or "").strip().lower()
        return classes.get(key, classes["mineru"])()

    # The OvisOCR3 re-scan replaces MinerU artifacts; Paddle is newer.
    # Code default; the configured ``cache_preference`` (ocr_engines.json) overrides it.
    ENGINE_ORDER: tuple[str, ...] = ("ovisocr", "paddlevl", "mineru")
    _warned_unknown: set[str] = set()
    _warned_lock = threading.Lock()

    @classmethod
    def engine_order(cls, engine: str | None = None) -> tuple[str, ...]:
        """Engine names in preference order, ``engine`` (if known) first.

        The configured ``cache_preference`` is the base; unknown names are
        dropped (with a warning), known adapters it omits are appended so every
        adapter stays findable, repeats are removed.
        """
        from .engine_config import OcrEngineSettings

        known = cls.classes()
        names: list[str] = []
        for name in OcrEngineSettings.load().cache_preference:
            if name not in known:
                with cls._warned_lock:
                    first = name not in cls._warned_unknown
                    cls._warned_unknown.add(name)
                if first:
                    logger.warning("Unknown engine %r in cache_preference ignored", name)
                continue
            if name not in names:
                names.append(name)
        for name in cls.ENGINE_ORDER:
            if name not in names:
                names.append(name)
        key = str(engine or "").strip().lower()
        if key in names:
            names.remove(key)
            names.insert(0, key)
        return tuple(names)

    @classmethod
    def known_filenames(cls) -> tuple[str, ...]:
        """Cache filenames of every known adapter, default preference order."""
        classes = cls.classes()
        return tuple(
            f"{classes[name].name}@{classes[name].version}.json" for name in cls.engine_order()
        )

    @classmethod
    def ordered_filenames(cls, engine: str | None = None) -> tuple[str, ...]:
        """Known filenames with the current engine's adapter first."""
        classes = cls.classes()
        return tuple(
            f"{classes[name].name}@{classes[name].version}.json"
            for name in cls.engine_order(engine)
        )

    @classmethod
    def find_cached(
        cls,
        cache_root: Path | str,
        source_digest: str,
        engine: str | None = None,
        parser_signature: str | None = None,
    ) -> Path | None:
        """First cached tm_blocks file of any known adapter for one source.

        Searches ``tm_blocks/<digest>/*/`` for the known adapter filenames,
        the current engine's adapter first, then OvisOCR, PaddleVL, MinerU.
        With ``parser_signature`` (the signature the FTS index actually used),
        ``tm_blocks/<digest>/<signature>/`` is searched first; without a match
        or without a signature the order above applies unchanged.
        """
        root = Path(cache_root) / "tm_blocks" / source_digest
        classes = cls.classes()
        signature = str(parser_signature or "").strip()
        if signature and "/" not in signature and signature not in {".", ".."}:
            for name in cls.engine_order(engine):
                adapter = classes[name]
                base = f"{adapter.name}@{adapter.version}"
                for pattern in (f"{base}.json", f"{base}+*.json"):
                    found = sorted((root / signature).glob(pattern))
                    if found:
                        return found[0]
        for name in cls.engine_order(engine):
            adapter = classes[name]
            base = f"{adapter.name}@{adapter.version}"
            # The exact name first, then versioned variants (``base+suffix``).
            for pattern in (f"*/{base}.json", f"*/{base}+*.json"):
                found = sorted(root.glob(pattern))
                if found:
                    return found[0]
        return None


__all__ = [
    "AlgorithmClassifier",
    "OcrAdapterRegistry",
    "OcrBBoxConverter",
    "ocr_pages_digest",
    "OvisOcrBlockAdapter",
    "PaddleVlBlockAdapter",
    "StructuredOcrBlockAdapter",
    "validate_ocr_pages",
]
