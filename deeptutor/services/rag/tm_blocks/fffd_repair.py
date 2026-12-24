"""Opt-in repair of blocks containing Unicode replacement characters."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from .models import BlockProvenance, TmBlock, TmBlocksDocument
from .v2 import ContinuationLinker, InlineSpanSplitter


class FffdRepairStrategy(ABC):
    """Supply a source block for replacing one damaged block."""

    method: str = "ocr_rerun"

    @abstractmethod
    def replacement(self, page_index: int, block: TmBlock) -> TmBlock | None:
        """Return a replacement source block, or ``None`` when unavailable."""


class OcrRerunIndex:
    """Match original page boxes against a MinerU OCR rerun."""

    _MATCHABLE_KINDS = frozenset({"text", "code", "heading", "list"})

    def __init__(
        self,
        document: TmBlocksDocument,
        page_map: dict[int, int],
        *,
        min_iou: float = 0.5,
    ) -> None:
        self.document = document
        self.page_map = dict(page_map)
        self.min_iou = min_iou

    @classmethod
    def from_artifact_dir(
        cls,
        artifact_dir: str | Path,
        pdf_path: str | Path,
        page_map: dict[int, int],
    ) -> OcrRerunIndex:
        from .adapters import AdapterSource, MinerUBlockAdapter

        content_dir = Path(artifact_dir)
        content_files = sorted(content_dir.glob("*_content_list.json"))
        if not content_files:
            raise FileNotFoundError(
                f"No *_content_list.json artifact found in {content_dir}"
            )
        payload: Any = json.loads(content_files[0].read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(
                f"MinerU content list must be a JSON array: {content_files[0]}"
            )
        pdf = Path(pdf_path)
        with pdf.open("rb") as handle:
            digest = hashlib.file_digest(handle, "sha256").hexdigest()
        source = AdapterSource(
            path=pdf,
            kb_dir=pdf.parent,
            document_key=pdf.name,
            source_digest=digest,
            parsed=SimpleNamespace(
                markdown="",
                blocks=payload,
                asset_dir=None,
                engine="mineru",
                parser_signature="ocr_rerun",
                artifact_dir=content_dir,
            ),
        )
        return cls(MinerUBlockAdapter().convert(source), page_map)

    @staticmethod
    def _intersection_area(
        left: tuple[float, float, float, float],
        right: tuple[float, float, float, float],
    ) -> float:
        width = min(left[2], right[2]) - max(left[0], right[0])
        height = min(left[3], right[3]) - max(left[1], right[1])
        if width <= 0 or height <= 0:
            return 0.0
        return width * height

    @classmethod
    def _iou(
        cls,
        left: tuple[float, float, float, float],
        right: tuple[float, float, float, float],
    ) -> float:
        left_area = max(0.0, left[2] - left[0]) * max(0.0, left[3] - left[1])
        right_area = max(0.0, right[2] - right[0]) * max(
            0.0, right[3] - right[1]
        )
        if left_area == 0 or right_area == 0:
            return 0.0
        intersection = cls._intersection_area(left, right)
        union = left_area + right_area - intersection
        return intersection / union if union > 0 else 0.0

    def match(
        self,
        page_index: int,
        bbox: tuple[float, float, float, float],
    ) -> TmBlock | None:
        rerun_page_index = self.page_map.get(page_index)
        if rerun_page_index is None:
            return None
        page = next(
            (
                candidate
                for candidate in self.document.pages
                if candidate.page_index == rerun_page_index
            ),
            None,
        )
        if page is None:
            return None
        best: TmBlock | None = None
        best_iou = -1.0
        for block in page.blocks:
            if block.kind not in self._MATCHABLE_KINDS or block.bbox is None:
                continue
            iou = self._iou(bbox, block.bbox)
            if iou > best_iou:
                best = block
                best_iou = iou
        if best is None or best_iou < self.min_iou or best_iou <= 0:
            return None
        return best


class OcrRerunStrategy(FffdRepairStrategy):
    """Use unambiguous OCR rerun matches as replacement text."""

    def __init__(self, index: OcrRerunIndex) -> None:
        self.index = index

    def replacement(self, page_index: int, block: TmBlock) -> TmBlock | None:
        if block.bbox is None:
            return None
        candidate = self.index.match(page_index, block.bbox)
        if candidate is None:
            return None
        if "\ufffd" in candidate.text or not candidate.text.strip():
            return None
        return candidate


@dataclass(frozen=True, slots=True)
class RepairReport:
    """Counts from one opt-in replacement-character repair pass."""

    candidates: int
    repaired: int
    unrepaired: int
    fffd_before: int
    fffd_after: int


class FffdRepairStep:
    """Apply an explicitly enabled replacement-character repair strategy."""

    def __init__(
        self,
        strategy: FffdRepairStrategy | None = None,
        *,
        enabled: bool = False,
    ) -> None:
        self.strategy = strategy
        self.enabled = enabled

    @property
    def signature(self) -> str:
        """Return the cache-significant strategy name when active."""
        if not self.enabled or self.strategy is None:
            return ""
        return self.strategy.method

    @staticmethod
    def _blocks(document: TmBlocksDocument) -> list[tuple[int, TmBlock]]:
        values = [
            (page.page_index, block)
            for page in document.pages
            for block in page.blocks
        ]
        values.extend((-1, block) for block in document.unlocated)
        return values

    @classmethod
    def _fffd_count(cls, document: TmBlocksDocument) -> int:
        return sum(
            block.text.count("\ufffd") for _page_index, block in cls._blocks(document)
        )

    def apply(self, document: TmBlocksDocument) -> RepairReport:
        """Repair eligible blocks in place and return aggregate counts."""
        if not self.enabled or self.strategy is None:
            return RepairReport(0, 0, 0, 0, 0)

        blocks = self._blocks(document)
        fffd_before = self._fffd_count(document)
        candidates = 0
        repaired = 0
        for page_index, block in blocks:
            if block.kind == "furniture" or "\ufffd" not in block.text:
                continue
            candidates += 1
            count = block.text.count("\ufffd")
            replacement = self.strategy.replacement(page_index, block)
            if replacement is None or replacement.provenance is None:
                continue
            block.text = replacement.text
            if block.kind == "equation":
                block.latex = InlineSpanSplitter._equation_latex(block.text)
            block.spans = InlineSpanSplitter().split(block.text, kind=block.kind)
            source = replacement.provenance
            block.provenance = BlockProvenance(
                engine=source.engine,
                engine_version=source.engine_version,
                backend=source.backend,
                method=self.strategy.method,
                confidence="high",
                flags=[f"fffd_repaired:{count}"],
            )
            repaired += 1

        for _page_index, block in blocks:
            block.relations.continues_from = None
        ContinuationLinker().link(document)
        fffd_after = self._fffd_count(document)
        document.validate_integrity()
        return RepairReport(
            candidates=candidates,
            repaired=repaired,
            unrepaired=candidates - repaired,
            fffd_before=fffd_before,
            fffd_after=fffd_after,
        )


__all__ = [
    "FffdRepairStep",
    "FffdRepairStrategy",
    "OcrRerunIndex",
    "OcrRerunStrategy",
    "RepairReport",
]
