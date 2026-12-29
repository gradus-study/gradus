"""The table of contents a reader receives from service-owned passages."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from tests._support.library_seed import seed_library
from tests._support.recognized_books import CatalogRoute

KB = "books"


@pytest.fixture
def books(libraries):
    return libraries.site(KB)


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


def _seed(books: Any, library_search: Any, documents: dict[str, Any]) -> dict[str, str]:
    return seed_library(books.folder, library_search.fresh_label(), documents)


def _resource(books: Any) -> SimpleNamespace:
    return SimpleNamespace(base_dir=books.base, name=books.name)


def _catalog(books: Any, library_search: Any, documents: dict[str, Any], key: str):
    ids = _seed(books, library_search, documents)
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    catalog = TreeCatalogBuilder.document_sections(_resource(books), ids[key])
    assert catalog is not None
    return catalog


def test_markdown_catalog_returns_sections_from_service_passages(books, library_search) -> None:
    catalog = _catalog(
        books,
        library_search,
        {
            "guide.md": [
                {"text": "安装", "section": "安装"},
                {"text": "合成正文一。", "section": "安装"},
                {"text": "配置", "section": "配置"},
            ]
        },
        "guide.md",
    )

    assert [
        (section["title"], section["level"], section["start_page"], section["end_page"])
        for section in catalog.sections
    ] == [("安装", 2, None, None), ("配置", 2, None, None)]


def test_catalog_route_returns_a_private_no_store_response(
    books, route, explicit_account, library_search
) -> None:
    ids = _seed(
        books,
        library_search,
        {
            "guide.md": [
                {"text": "安装", "section": "安装"},
                {"text": "配置", "section": "配置"},
            ]
        },
    )

    response = route.get(explicit_account, KB, ids["guide.md"])

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.json()["document_key"] == ids["guide.md"]
    assert response.json()["source"] == "tree_catalog"
    assert response.json()["truncated"] is False
    assert [item["title"] for item in response.json()["sections"]] == ["安装", "配置"]


def test_catalog_route_reuses_the_same_observable_catalog(
    books, route, explicit_account, library_search
) -> None:
    ids = _seed(
        books,
        library_search,
        {"guide.md": [{"text": "安装", "section": "安装"}]},
    )

    first = route.get(explicit_account, KB, ids["guide.md"])
    second = route.get(explicit_account, KB, ids["guide.md"])

    assert second.status_code == 200, second.text
    assert second.json() == first.json()


def test_unknown_document_id_is_a_generic_404(
    route, explicit_account, libraries, library_search
) -> None:
    books = libraries.site(KB)
    _seed(books, library_search, {"known.md": "合成正文。"})

    response = route.get(explicit_account, KB, "missing-document")

    assert response.status_code == 404
    assert response.json() == {"detail": "Document not found"}


def test_each_document_gets_only_its_own_sections(
    books, route, explicit_account, library_search
) -> None:
    ids = _seed(
        books,
        library_search,
        {
            "first.md": [{"text": "第一章", "section": "第一章"}],
            "second.md": [{"text": "第二章", "section": "第二章"}],
        },
    )

    responses = [
        route.get(explicit_account, KB, ids["first.md"]),
        route.get(explicit_account, KB, ids["second.md"]),
    ]

    assert [[item["title"] for item in response.json()["sections"]] for response in responses] == [
        ["第一章"],
        ["第二章"],
    ]


def test_catalog_hard_bound_flags_a_large_response() -> None:
    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    sections = [{"title": f"主题 {index}"} for index in range(2005)]

    bounded, truncated = TreeCatalogBuilder._bounded_sections(sections)

    assert truncated is True
    assert len(bounded) == 2000
    assert bounded[-1]["title"] == "主题 1999"


def test_catalog_build_uses_the_registered_document_id(books, library_search) -> None:
    ids = _seed(
        books,
        library_search,
        {"guide.md": [{"text": "安装", "section": "安装"}]},
    )

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    catalog = TreeCatalogBuilder.document_sections(_resource(books), ids["guide.md"])

    assert catalog is not None
    assert catalog.sections[0]["title"] == "安装"


def test_catalog_for_an_unindexed_document_is_absent(books, library_search) -> None:
    _seed(books, library_search, {"guide.md": "合成正文。"})

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    catalog = TreeCatalogBuilder.document_sections(_resource(books), "not-registered")

    assert catalog is None


def test_catalog_resource_can_be_reopened_from_the_library_directory(
    tmp_path: Path, library_search
) -> None:
    root = tmp_path / "books"
    ids = seed_library(
        root,
        library_search.fresh_label(),
        {"guide.md": [{"text": "安装", "section": "安装"}]},
    )

    from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder

    catalog = TreeCatalogBuilder.document_sections(
        SimpleNamespace(base_dir=root.parent, name=root.name), ids["guide.md"]
    )

    assert catalog is not None
    assert [section["title"] for section in catalog.sections] == ["安装"]
