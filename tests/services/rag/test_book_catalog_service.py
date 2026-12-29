"""Book catalogs built from service-owned passages."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from tests._support.library_seed import seed_library


def test_catalog_sections_match_markdown_passages_from_service(
    tmp_path: Path, library_search
) -> None:
    root = tmp_path / "books"
    ids = seed_library(
        root,
        library_search.fresh_label(),
        {
            "synthetic.md": [
                {"text": "第一章 合成主题", "section": "第一章 合成主题"},
                {"text": "合成正文。", "section": "第一章 合成主题"},
                {"text": "第二章 另一主题", "section": "第二章 另一主题"},
            ]
        },
    )
    resource = SimpleNamespace(base_dir=root.parent, name=root.name)

    catalog = TreeCatalogBuilder.document_sections(resource, ids["synthetic.md"])

    assert catalog is not None
    assert [section["title"] for section in catalog.sections] == [
        "第一章 合成主题",
        "第二章 另一主题",
    ]
