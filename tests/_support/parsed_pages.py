# MIT-licensed project file (not derived from DeepTutor sources).
"""Pages of synthetic books, as the parse cache keeps them."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DIGEST = "a" * 64


def block(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, **extra}


def page(index: int, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"page_index": index, "blocks": blocks}


def seed_cache(
    cache_root: Path,
    pages: list[dict[str, Any]],
    *,
    digest: str = DIGEST,
    signature: str = "sig",
    name: str = "ovisocr@3.json",
) -> Path:
    """Write a parsed file by hand, for a book that is in no library."""
    target = cache_root / "tm_blocks" / digest / signature / name
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"source": {"file_name": "synthetic.pdf"}, "pages": pages}
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def document(min_page: int = 0, max_page: int = 5) -> dict[str, Any]:
    return {
        "document_key": "synthetic.pdf",
        "source_digest": DIGEST,
        "file_name": "synthetic.pdf",
        "min_page": min_page,
        "max_page": max_page,
        "engine": "ovisocr",
        "parser_signature": "sig",
    }


def toc_pages() -> list[dict[str, Any]]:
    """A 目录 page, one continuation page, then two body chapter openings."""
    return [
        page(
            0,
            [
                block("heading", "目录"),
                block("heading", "第一章 总则"),
                block("text", "第一节 开端 ..... 3"),
                block("text", "第二节 续篇 ..... 5"),
            ],
        ),
        page(
            1,
            [
                block("text", "第二章 过程 ..... 7"),
                block("text", "第一节 中途 ..... 8"),
                block("text", "第三章 收尾 ..... 9"),
                block("text", "第一节 终点 ..... 10"),
            ],
        ),
        page(
            2,
            [
                block("furniture", "第一章"),
                block("furniture", "合成主题"),
                block("heading", "第一节 | 合成小节"),
                block("text", "合成正文一。"),
            ],
        ),
        page(3, [block("text", "合成正文二。")]),
        page(
            4,
            [
                block("furniture", "第二章"),
                block("furniture", "另一主题"),
                block("heading", "第一节 | 另一小节"),
                block("text", "合成正文三。"),
            ],
        ),
        page(5, [block("text", "合成正文四。")]),
    ]
