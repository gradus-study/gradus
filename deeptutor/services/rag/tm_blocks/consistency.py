"""Unified consistency gate for ``ocr_pages`` documents.

Runs on the server side after a converter produced a document (or when one is
imported): it validates and reports, it never repairs and never modifies the
payload.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
from typing import Any

from .latex_norm import ALL_RULES, LatexNormalizer
from .ocr_adapters import FormulaDelimiters, validate_ocr_pages
from .page_elements import (
    BBOX_SPACE_V2,
    CATEGORIES,
    MANUAL_ENGINE,
    VENDOR_ENGINES,
    VENDOR_KEYS,
    VENDOR_RAW_RE,
    VISUAL_CATEGORIES,
    bbox_problem,
)

logger = logging.getLogger(__name__)

ERROR = "error"
WARNING = "warning"

#: reading-order heuristic: share of inverted element pairs (by y0) above which a page is suspect
REORDER_SHARE = 0.5
REORDER_MIN_ELEMENTS = 4


@dataclass(frozen=True)
class GateIssue:
    page_index: int | None
    element_index: int | None
    code: str
    severity: str
    detail: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_index": self.page_index,
            "element_index": self.element_index,
            "code": self.code,
            "severity": self.severity,
            "detail": self.detail,
        }


@dataclass
class GateReport:
    issues: list[GateIssue] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not any(issue.severity == ERROR for issue in self.issues)

    @property
    def counts(self) -> dict[str, int]:
        """Issue counts by severity (``error``, ``warning``) and by code."""
        counts: dict[str, int] = {ERROR: 0, WARNING: 0}
        for issue in self.issues:
            counts[issue.severity] = counts.get(issue.severity, 0) + 1
            counts[issue.code] = counts.get(issue.code, 0) + 1
        return counts

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "counts": self.counts,
            "issues": [issue.to_dict() for issue in self.issues],
        }


class ConsistencyGate:
    """Check an ``ocr_pages`` payload; ``strict`` makes unknown categories errors."""

    _MATH_RULES = frozenset(ALL_RULES) - {"bare_latex"}

    def __init__(self, strict: bool = True) -> None:
        self.strict = strict
        self._normalizer = LatexNormalizer()
        self._delimiters = FormulaDelimiters()

    # ------------------------------------------------------------------ entry

    def check(
        self,
        payload: Any,
        *,
        page_count: int | None = None,
        entry_dir: Path | None = None,
    ) -> GateReport:
        report = GateReport()
        try:
            validate_ocr_pages(payload, page_count=page_count)
        except ValueError as exc:
            report.issues.append(GateIssue(None, None, "schema", ERROR, str(exc)))
        if not isinstance(payload, dict) or not isinstance(payload.get("pages"), list):
            return report
        version = payload.get("version")
        default_space = self._default_space(payload.get("engine"))
        seen: set[int] = set()
        for record in payload["pages"]:
            if not isinstance(record, dict):
                continue
            index = record.get("page_index")
            if type(index) is int:
                if index in seen:
                    self._add(report, index, None, "page_index_duplicate", ERROR, f"duplicate page_index {index}")
                seen.add(index)
            self._page(report, record, version, entry_dir, default_space)
        return report

    @staticmethod
    def _default_space(engine: Any) -> str:
        """The bbox space a v1 page without ``bbox_space`` has: its adapter's default (Paddle: pixel)."""
        from .ocr_adapters import OcrAdapterRegistry

        adapter = OcrAdapterRegistry.classes().get(str(engine or "").strip().lower())
        return str(getattr(adapter, "default_bbox_space", None) or BBOX_SPACE_V2)

    # ------------------------------------------------------------------- page

    @staticmethod
    def _add(
        report: GateReport,
        page: int | None,
        element: int | None,
        code: str,
        severity: str,
        detail: str = "",
    ) -> None:
        report.issues.append(GateIssue(page, element, code, severity, detail))

    def _page(
        self,
        report: GateReport,
        record: dict[str, Any],
        version: Any,
        entry_dir: Path | None,
        default_space: str = BBOX_SPACE_V2,
    ) -> None:
        index = record.get("page_index")
        page = index if type(index) is int else None
        space = record.get("bbox_space")
        pixel = False
        if version != 2 and space in (None, ""):
            space = default_space
        if version == 2:
            if space not in (None, "", BBOX_SPACE_V2):
                self._add(report, page, None, "bbox_space", ERROR, f"v2 bbox_space must be norm1000: {space!r}")
                pixel = True  # boxes of another unit cannot be range-checked
        elif space == "pixel":
            pixel = True
            self._add(report, page, None, "legacy_pixel", WARNING, "v1 page with pixel boxes")
        elements = record.get("elements")
        elements = elements if isinstance(elements, list) else []
        if version == 2 and (record.get("source") or "ocr") == "ocr":
            self._vendor(report, record, page, elements, entry_dir)
        boxes: list[tuple[int, float]] = []
        has_formula = any(
            isinstance(e, dict) and e.get("category") == "display_formula" for e in elements
        )
        for number, element in enumerate(elements):
            if isinstance(element, dict):
                self._element(report, page, number, element, pixel, has_formula, boxes)
        self._reading_order(report, page, boxes)

    def _vendor(
        self,
        report: GateReport,
        record: dict[str, Any],
        page: int | None,
        elements: list[Any],
        entry_dir: Path | None,
    ) -> None:
        engine = record.get("engine")
        if engine == MANUAL_ENGINE and not elements:
            return  # a manual page has no vendor response
        if engine not in VENDOR_ENGINES:
            self._add(report, page, None, "page_engine", ERROR, f"page engine {engine!r} is not a vendor engine")
        raw = record.get("vendor_raw")
        if raw in (None, ""):
            self._add(report, page, None, "vendor_raw_missing", ERROR, "ocr page without vendor_raw")
            return
        match = VENDOR_RAW_RE.match(raw) if isinstance(raw, str) else None
        if match is None or int(match.group(1)) != page or match.group(2) != engine:
            self._add(
                report, page, None, "vendor_raw_path", ERROR,
                f"vendor_raw {raw!r} does not match page {page!r} and engine {engine!r}",
            )
            return
        if entry_dir is None:
            return
        target = Path(entry_dir) / raw
        if not target.is_file():
            self._add(report, page, None, "vendor_raw_absent", ERROR, f"{raw} is missing")
            return
        try:
            stored = json.loads(target.read_text(encoding="utf-8"))
            archived = stored.get("engine") if isinstance(stored, dict) else None
        except (OSError, ValueError) as exc:
            self._add(report, page, None, "vendor_raw_engine", ERROR, f"{raw} is unreadable: {exc}")
            return
        if archived != engine:
            self._add(
                report, page, None, "vendor_raw_engine", ERROR,
                f"{raw} engine {archived!r} differs from page engine {engine!r}",
            )

    # ---------------------------------------------------------------- element

    def _element(
        self,
        report: GateReport,
        page: int | None,
        number: int,
        element: dict[str, Any],
        pixel: bool,
        has_formula: bool,
        boxes: list[tuple[int, float]],
    ) -> None:
        add = self._add
        leaked = sorted(VENDOR_KEYS & set(element))
        if leaked:
            add(report, page, number, "vendor_leak", ERROR, f"vendor keys in element: {leaked}")
        category = element.get("category")
        if not isinstance(category, str):
            add(
                report, page, number, "category", ERROR if self.strict else WARNING,
                f"category is not a string: {type(category).__name__}",
            )
            category = None  # unhashable values must not reach the set lookups below
        elif category not in CATEGORIES:
            add(
                report, page, number, "category", ERROR if self.strict else WARNING,
                f"unknown category {category!r}",
            )
        content = element.get("content")
        content = content if isinstance(content, str) else ""
        if not content.strip() and category not in VISUAL_CATEGORIES:
            add(report, page, number, "empty_content", ERROR, f"empty content for {category!r}")
        bbox = element.get("bbox")
        if bbox is not None and not pixel:
            problem = bbox_problem(bbox)
            if problem is not None:
                add(report, page, number, problem[0], ERROR, problem[1])
            else:
                x0, y0, x1, y1 = (float(v) for v in bbox)
                if x0 == x1 or y0 == y1:
                    add(report, page, number, "bbox_empty", WARNING, f"zero-area bbox {list(bbox)}")
                boxes.append((number, y0))
        elif bbox is None and category in ("image", "chart"):
            add(report, page, number, "visual_no_bbox", WARNING, f"{category} without bbox")
        lowered = content.lower()
        if category != "table" and ("<table" in lowered or "<tr" in lowered):
            add(report, page, number, "table_label", WARNING, f"table markup labelled {category!r}")
        if category == "formula_number" and not has_formula:
            add(report, page, number, "orphan_formula_number", WARNING, "formula_number without display_formula")
        if category == "display_formula":
            self._formula(report, page, number, content)

    def _formula(self, report: GateReport, page: int | None, number: int, content: str) -> None:
        latex = self._delimiters.strip(content)
        if not latex:
            self._add(report, page, number, "formula_empty", ERROR, "display_formula without LaTeX")
            return
        _, hits = self._normalizer.normalize(latex, {"unbalanced"})
        if hits.get("unbalanced"):
            self._add(report, page, number, "latex_unbalanced", WARNING, "unbalanced delimiters in LaTeX")
        once, _ = self._normalizer.normalize(latex, set(self._MATH_RULES))
        twice, _ = self._normalizer.normalize(once, set(self._MATH_RULES))
        if once != twice:
            self._add(report, page, number, "latex_norm_unstable", ERROR, "normalize_latex is not idempotent")

    def _reading_order(self, report: GateReport, page: int | None, boxes: list[tuple[int, float]]) -> None:
        if len(boxes) < REORDER_MIN_ELEMENTS:
            return
        tops = [top for _, top in boxes]
        pairs = len(tops) * (len(tops) - 1) // 2
        inverted = sum(1 for i in range(len(tops)) for j in range(i + 1, len(tops)) if tops[i] > tops[j])
        if inverted / pairs > REORDER_SHARE:
            self._add(
                report, page, None, "reading_order_suspect", WARNING,
                f"{inverted} of {pairs} element pairs are in reverse vertical order",
            )


__all__ = ["ConsistencyGate", "GateIssue", "GateReport"]
