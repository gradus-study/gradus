# MIT-licensed project file (not derived from DeepTutor sources).
"""PaddleOCR-VL (AI Studio job result) -> v2 page elements.

Refactored from the rerun14 ``paddle_to_raw.py`` (``blocks_to_elements``, ``build_raw``); the conversion does
not rotate (rotation belongs to ``to_runner_raw``). Mapping: ``block_label`` -> category (same PP-DocLayout
taxonomy), ``block_content`` (outer whitespace stripped) -> content, ``block_bbox`` (pixels of the Paddle input)
-> norm1000 of the page, clamped, one decimal. Elements keep Paddle's reading order. Blocks without content
survive only for image-like labels.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deeptutor.services.rag.tm_blocks.page_elements import VISUAL_CATEGORIES

from .archive import PADDLE_ENGINE, VendorArchive
from .base import ConvertedPage, VendorConverter, check_structured, round_box

SCALE_TOLERANCE = 0.01


class PaddleVlConverter(VendorConverter):
    engine = PADDLE_ENGINE
    doc_engine = "paddlevl"
    repair_method = "paddle_fallback"

    @staticmethod
    def blocks_to_elements(result: dict[str, Any]) -> list[dict[str, Any]]:
        """One ``layoutParsingResults[i]`` -> ``[{category, content, bbox}]`` (norm1000, page frame)."""
        pruned = result["prunedResult"]
        width, height = float(pruned["width"]), float(pruned["height"])
        if width <= 0 or height <= 0:
            raise ValueError(f"page size must be positive: {width} x {height}")
        out: list[dict[str, Any]] = []
        for block in pruned["parsing_res_list"]:
            content = (block.get("block_content") or "").strip()
            label = block["block_label"]
            if not content and label not in VISUAL_CATEGORIES:
                continue
            x0, y0, x1, y1 = (float(v) for v in block["block_bbox"])
            box = [x0 / width * 1000.0, y0 / height * 1000.0, x1 / width * 1000.0, y1 / height * 1000.0]
            out.append({"category": label, "content": content, "bbox": round_box(box)})
        return out

    def convert_job(
        self,
        lines: list[dict[str, Any]],
        *,
        page_map: list[int],
        pdf_sizes_pt: dict[int, tuple[float, float]] | None = None,
        flags: dict[int, list[tuple[str, str]]] | None = None,
        result_file: Path | str | None = None,
    ) -> list[ConvertedPage]:
        """The job's pages in job order. ``lines``: the parsed JSONL lines; ``page_map[k]``: book page of job page k."""
        results: list[dict[str, Any]] = []
        sizes: list[dict[str, Any]] = []
        log_ids: list[Any] = []
        for line in lines:
            body = line["result"]
            log_ids.append(line.get("logId"))
            results += body["layoutParsingResults"]
            sizes += body["dataInfo"]["pages"]
        if len(results) != len(page_map):
            raise ValueError(f"job has {len(results)} pages but page_map has {len(page_map)}")
        if len(sizes) != len(results):
            raise ValueError(f"dataInfo has {len(sizes)} pages for {len(results)} results")
        log_id: Any = log_ids[0] if len(log_ids) == 1 else log_ids
        pages: list[ConvertedPage] = []
        for job_page, (result, size) in enumerate(zip(results, sizes)):
            book_page = int(page_map[job_page])
            width, height = float(size["width"]), float(size["height"])
            if width <= 0 or height <= 0:
                raise ValueError(f"job page {job_page}: page size must be positive: {width} x {height}")
            rect = (pdf_sizes_pt or {}).get(book_page)
            if rect is not None:
                ratio_x, ratio_y = width / rect[0], height / rect[1]
                if abs(ratio_x - ratio_y) >= SCALE_TOLERANCE:
                    raise ValueError(
                        f"job page {job_page} (book page {book_page}): non-uniform scale {ratio_x:.3f} / {ratio_y:.3f}"
                    )
            elements = self.blocks_to_elements(result)
            for element in elements:
                for category, issue in (flags or {}).get(book_page, []):
                    if element["category"] == category:
                        element["structure_issue"] = issue
            check_structured(book_page, elements)
            pruned = result["prunedResult"]
            record: dict[str, Any] = {
                "page_index": book_page,
                "engine": self.engine,
                "engine_version": "PaddleOCR-VL-1.6",
                "image_width": int(pruned["width"]),
                "image_height": int(pruned["height"]),
                "bbox_space": "norm1000",
                "source": "ocr",
                "elements": elements,
            }
            payload = VendorArchive.paddle_payload(
                result, job_page, log_id=log_id, page_px=size, result_file=result_file
            )
            pages.append(ConvertedPage(book_page, record, payload))
        return pages
