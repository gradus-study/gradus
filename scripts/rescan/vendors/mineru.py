# MIT-licensed project file (not derived from DeepTutor sources).
"""MinerU (VLM backend) result directory -> v2 page elements.

Refactored from the rerun14 ``mineru_to_raw.py`` (``block_elements``, ``page_elements``, ``build_raw``). The
content_list boxes are already norm1000 of the page; two hard checks guard that (no value above 1000, and the
first layout block must sit where a content_list item sits, within 3 units). Output is the unrotated page frame.

Mapping (content_list v1): text -> text (``text_level`` set -> paragraph_title; no doc_title); ref_text ->
reference_content; list -> text (items joined by newline); equation / interline_equation -> display_formula
(``$$ .. $$``); table -> figure_title (caption, before) + table (HTML) + footnote (after); image / chart ->
image (empty content) + figure_title and footnote (after); code -> figure_title (before) + native ``code``
(body, no fence); algorithm -> figure_title (before) + algorithm (fenced body); header, footer, page_number,
page_footnote, aside_text -> header, footer, number, footnote, aside_text; anything else -> text.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .archive import MINERU_ENGINE, VendorArchive
from .base import ConvertedPage, VendorConverter, check_structured, round_box

DIRECT = {
    "header": "header",
    "footer": "footer",
    "page_number": "number",
    "page_footnote": "footnote",
    "aside_text": "aside_text",
    "ref_text": "reference_content",
}
GRID_TOLERANCE = 3.0


def _strs(value: Any) -> list[str]:
    return [str(item).strip() for item in value if str(item).strip()] if isinstance(value, list) else []


class MinerUVlmConverter(VendorConverter):
    engine = MINERU_ENGINE
    doc_engine = "mineru"
    repair_method = "mineru_fallback"

    @staticmethod
    def block_elements(item: dict[str, Any]) -> list[tuple[str, str]]:
        """One content_list item -> ``[(category, content)]`` in reading order."""
        kind = item.get("type")
        if kind == "text":
            body = (item.get("text") or "").strip()
            return [("paragraph_title" if item.get("text_level") else "text", body)] if body else []
        if kind in DIRECT:
            body = (item.get("text") or "").strip()
            return [(DIRECT[kind], body)] if body else []
        if kind in ("equation", "interline_equation"):
            body = (item.get("text") or item.get("content") or "").strip()
            if not body:
                return []
            if not body.startswith("$$"):
                body = "$$ " + body.strip("$ \n") + " $$"
            return [("display_formula", body)]
        if kind == "list":
            items = item.get("list_items") or ([item["text"]] if item.get("text") else [])
            body = "\n".join(str(entry).strip() for entry in items if str(entry).strip())
            return [("text", body)] if body else []
        if kind == "table":
            out = [("figure_title", c) for c in _strs(item.get("table_caption"))]
            body = (item.get("table_body") or "").strip()
            if body:
                out.append(("table", body))
            return out + [("footnote", c) for c in _strs(item.get("table_footnote"))]
        if kind in ("image", "chart"):
            return (
                [("image", "")]
                + [("figure_title", c) for c in _strs(item.get("image_caption"))]
                + [("footnote", c) for c in _strs(item.get("image_footnote"))]
            )
        if kind in ("code", "algorithm"):
            body = (item.get("code_body") or item.get("text") or "").strip()
            out = [("figure_title", c) for c in _strs(item.get("code_caption"))]
            if body:
                if kind == "algorithm":
                    if not body.startswith("```"):
                        body = "```\n" + body + "\n```"
                    out.append(("algorithm", body))
                else:
                    out.append(("code", body))
            return out
        body = (item.get("text") or "").strip()
        return [("text", body)] if body else []

    @classmethod
    def page_elements(cls, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for item in items:
            box = cls._box(item)
            for category, content in cls.block_elements(item):
                element: dict[str, Any] = {"category": category, "content": content}
                if box is not None:
                    element["bbox"] = round_box(box)
                out.append(element)
        return out

    @staticmethod
    def _box(item: dict[str, Any]) -> list[float] | None:
        """The item's bbox as 4 floats, ``None`` when it has none; anything else (a polygon) is an error."""
        box = item.get("bbox")
        if box is None:
            return None
        if (
            not isinstance(box, (list, tuple))
            or len(box) != 4
            or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in box)
        ):
            raise ValueError(f"content_list bbox must be exactly 4 finite numbers: {box!r}")
        return [float(v) for v in box]

    @staticmethod
    def _find(result_dir: Path, pattern: str) -> Path:
        found = sorted(result_dir.glob(pattern))
        if not found:
            raise ValueError(f"MinerU result has no {pattern} in {result_dir}")
        return found[0]

    def convert_dir(
        self,
        result_dir: Path,
        *,
        page_map: list[int],
        meta: dict[str, Any] | None = None,
    ) -> list[ConvertedPage]:
        """Pages of one result directory in job order; ``page_map[k]`` is the book page of job page k."""
        directory = Path(result_dir)
        content_path = self._find(directory, "*_content_list.json")
        content = json.loads(content_path.read_text(encoding="utf-8"))
        content_v2 = json.loads(self._find(directory, "*_content_list_v2.json").read_text(encoding="utf-8"))
        model = json.loads(self._find(directory, "*_model.json").read_text(encoding="utf-8"))
        layout = json.loads((directory / "layout.json").read_text(encoding="utf-8"))
        pdf_info = layout["pdf_info"]
        if len(pdf_info) != len(page_map):
            raise ValueError(f"job has {len(pdf_info)} pages (layout.json) but page_map has {len(page_map)}")
        task_prefix = content_path.name.split("_content_list")[0]
        by_page: dict[int, list[dict[str, Any]]] = {}
        for item in content:
            page_idx = int(item["page_idx"])
            if not 0 <= page_idx < len(pdf_info):
                raise ValueError(f"content_list page_idx {page_idx} is outside 0..{len(pdf_info) - 1}")
            by_page.setdefault(page_idx, []).append(item)
        pages: list[ConvertedPage] = []
        for job_page, book_page in enumerate(page_map):
            items = by_page.get(job_page, [])
            self._check_grid(job_page, book_page, items, pdf_info[job_page])
            elements = self.page_elements(items)
            check_structured(book_page, elements)
            record: dict[str, Any] = {
                "page_index": int(book_page),
                "engine": self.engine,
                "bbox_space": "norm1000",
                "source": "ocr",
                "elements": elements,
            }
            payload = VendorArchive.mineru_payload(
                directory,
                job_page,
                items=items,
                content_list_v2=content_v2[job_page] if job_page < len(content_v2) else None,
                model=model[job_page] if job_page < len(model) else None,
                layout_page=pdf_info[job_page],
                layout=layout,
                task_prefix=task_prefix,
                extra_meta=meta,
            )
            pages.append(ConvertedPage(int(book_page), record, payload))
        return pages

    @staticmethod
    def _check_grid(job_page: int, book_page: int, items: list[dict[str, Any]], layout_page: dict[str, Any]) -> None:
        boxes: list[list[float]] = []
        for item in items:
            box = MinerUVlmConverter._box(item)
            if box is None:
                continue
            if max(box) > 1000:
                raise ValueError(f"job page {job_page} (book page {book_page}): bbox is not norm1000")
            boxes.append(box)
        size = layout_page.get("page_size")
        first = next((b for b in layout_page.get("para_blocks") or [] if b.get("bbox")), None)
        if first is None or not items or not size:
            return
        if not (isinstance(size, (list, tuple)) and len(size) >= 2 and size[0] > 0 and size[1] > 0):
            raise ValueError(f"job page {job_page} (book page {book_page}): invalid page_size {size!r}")
        ref_x = first["bbox"][0] / size[0] * 1000
        ref_y = first["bbox"][1] / size[1] * 1000
        if not any(abs(b[0] - ref_x) < GRID_TOLERANCE and abs(b[1] - ref_y) < GRID_TOLERANCE for b in boxes):
            raise ValueError(f"job page {job_page} (book page {book_page}): bbox grid check failed")
