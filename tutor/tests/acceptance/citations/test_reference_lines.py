"""What the numbered source rows keep about each source, and what a reference line shows of it."""

from __future__ import annotations

import re
from types import SimpleNamespace
from typing import Any

from tm.services import citation_sources
from tm.services.bridge import BridgeSource


def _bsrc(chunk_id: str, *, document_key: str, window_of: tuple = (), title: str = "教材A") -> BridgeSource:
    return BridgeSource(
        title=title,
        locator_kind="page",
        page=3,
        section=None,
        chunk_type="definition",
        score=0.9,
        chunk_id=chunk_id,
        block_ids=("b1",),
        text="正文片段",
        document_key=document_key,
        window_of=window_of,
    )


def test_bundle_meta_carries_chunk_document_page_and_window_members() -> None:
    owner = SimpleNamespace(_bundle_meta={})
    items = [
        _bsrc("c-1", document_key="doc-A"),
        _bsrc("win-7", document_key="doc-B", window_of=("m1", "m2"), title="教材B"),
    ]
    sources = [
        "[来源: 教材A, p.3; definition; 0.90; c-1] 正文一",
        "[来源: 教材B, §2.1; definition; 0.80; win-7] 正文二",
    ]
    citation_sources.number_bundle(owner, sources, items=items)
    assert owner._bundle_meta[1]["chunk_id"] == "c-1"
    assert owner._bundle_meta[1]["document_key"] == "doc-A"
    assert owner._bundle_meta[1]["page"] == 3
    assert owner._bundle_meta[2]["chunk_id"] == "win-7"
    assert owner._bundle_meta[2]["document_key"] == "doc-B"
    assert list(owner._bundle_meta[2]["window_of"]) == ["m1", "m2"]


def test_bundle_meta_without_items_keeps_src_only() -> None:
    owner = SimpleNamespace(_bundle_meta={})
    citation_sources.number_bundle(owner, ["[来源: 教材A, p.3; definition; 0.90; c-1] 正文"])
    assert owner._bundle_meta == {1: {"src": "教材A, p.3; definition; 0.90; c-1"}}


def _render(meta: dict[Any, Any], text: str = "正文 [c:1]。") -> str:
    owner = SimpleNamespace(
        _loc_cleanup=lambda loc: re.sub(r"c:\s*\d+", "", loc or "").strip(),
        CIT_MARK_RE=re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]"),
        _bundle_meta={1: meta},
    )
    return citation_sources.render_citations(owner, text, "math")


def _ref_line(rendered: str, n: int = 1) -> str:
    lines = [ln for ln in rendered.splitlines() if ln.startswith("::ref[") and ln.endswith(f'{{n="{n}"}}')]
    assert lines, f"reference directive {n} missing:\n{rendered}"
    return lines[0]


def test_chunk_type_with_slash_keeps_book_and_page() -> None:
    line = _ref_line(_render({
        "src": "教材甲, p.12; 图表/插图; 1.90; a758f0c1e2",
        "title": "教材甲", "page": 12, "chunk_id": "a758f0c1e2", "document_key": "doc-A",
    }))
    assert "教材甲" in line and "p.12" in line, line
    assert "图表/插图" not in line, "chunk type must not appear in the reference line (R4)"
    assert "1.90" not in line, "score must not appear in the reference line (R4)"
    assert "a758f0c1e2" not in line, "chunk id digest must not appear in the reference line (R4)"


def test_filename_title_loses_extension() -> None:
    line = _ref_line(_render({
        "src": "textbook-7.pdf, p.3; 定义; 0.80; cid-9",
        "title": "textbook-7.pdf", "page": 3, "chunk_id": "cid-9", "document_key": "textbook-7.pdf",
    }))
    assert "textbook-7, p.3" in line, line
    assert ".pdf" not in line, "a filename title must lose its extension (R4)"
    assert "0.80" not in line and "cid-9" not in line


def test_without_title_falls_back_to_head_segment() -> None:
    line = _ref_line(_render({"src": "教材乙, p.5; 图表/插图; 1.90; dig-1"}))
    assert "教材乙" in line and "p.5" in line, line
    assert "图表/插图" not in line and "1.90" not in line and "dig-1" not in line, line
