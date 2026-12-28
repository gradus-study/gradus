"""The table of contents the reader shows, from an indexed book to the response.

The route serves the same tree catalog JEV searches by chapter, but without
the 80-section tree sample. Every book here is synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from deeptutor.services.rag.book_catalog_builds import BookCatalogBuilds
from deeptutor.services.rag.pipelines.library_search import book_catalog
from deeptutor.services.rag.pipelines.library_search.book_catalog import TreeCatalogBuilder
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from tests._support.parsed_pages import block as _block
from tests._support.parsed_pages import page as _page
from tests._support.recognized_books import (
    CatalogRoute,
    add_book,
    index_again,
    index_folder,
    kept_catalogs,
    printed_pdf,
    recognize,
    rename_kept_section,
    resource,
)

KB = "books"
PDF_KEY = "synthetic.pdf"
GUIDE = "# 安装\n\n合成正文一。\n\n# 配置\n\n合成正文二。\n"


@pytest.fixture
def books(libraries):
    return libraries.site(KB)


@pytest.fixture
def route() -> CatalogRoute:
    return CatalogRoute()


@pytest.fixture
def read(route, explicit_account):
    """Ask for the catalog of a book, and return the body of the answer."""

    def ask(key: str = PDF_KEY) -> dict[str, Any]:
        response = route.get(explicit_account, KB, key)
        assert response.status_code == 200, response.text
        return response.json()

    return ask


def _toc_book_pages() -> list[dict[str, Any]]:
    """A TOC page, then two body chapters with one section each."""
    return [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 5"),
            ],
        ),
        _page(1, [_block("text", "第一节 开端 ..... 3")]),
        _page(
            2,
            [
                _block("furniture", "第一章"),
                _block("furniture", "合成主题"),
                _block("heading", "第一节 | 合成小节"),
            ],
        ),
        _page(3, [_block("text", "合成正文一。")]),
        _page(
            4,
            [
                _block("furniture", "第二章"),
                _block("furniture", "另一主题"),
                _block("heading", "第一节 | 另一小节"),
            ],
        ),
        _page(5, [_block("text", "合成正文二。")]),
    ]


def _topics(count: int) -> list[dict[str, Any]]:
    """One heading on every page."""
    return [_page(index, [_block("heading", f"主题 {index}")]) for index in range(count)]


def _damage(parsed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let the disk lose what a parsed file says, as a restarted server would find it.

    Size and time stay, so the tree catalog built from the file still counts as current.
    """
    stat = parsed.stat()
    parsed.write_bytes(b"\0" * stat.st_size)
    os.utime(parsed, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    # A new process has not read the file yet.
    monkeypatch.setattr(TreeCatalogBuilder, "_heading_cache", {})


def _full_index_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Collect every query that reads the text of a whole library."""
    reads: list[str] = []
    connect = sqlite3.connect

    def seen(sql: str) -> None:
        if " ".join(sql.split()).endswith("FROM chunks ORDER BY document_key, id"):
            reads.append(sql)

    def traced(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(seen)
        return connection

    monkeypatch.setattr(sqlite3, "connect", traced)
    return reads


# Where the chapters come from


def test_pdf_book_returns_chapters_and_sections_one_based_and_from_the_built_tree(
    books, route, explicit_account
) -> None:
    add_book(books, PDF_KEY, _toc_book_pages())
    books.index()

    response = route.get(explicit_account, KB, PDF_KEY)

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["x-content-type-options"] == "nosniff"
    body = response.json()
    assert body["kb_name"] == KB
    assert body["document_key"] == PDF_KEY
    assert body["page_count"] == 6
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    # The first chapter opens on page index 2 of the parsed file, which is page 3.
    assert [
        (item["level"], item["title"], item["start_page"], item["end_page"])
        for item in body["sections"]
    ] == [
        (1, "第一章 合成主题", 3, 4),
        (2, "第一节 | 合成小节", 3, 4),
        (1, "第二章 另一主题", 5, 6),
        (2, "第一节 | 另一小节", 5, 6),
    ]

    # The response is the tree ``build`` produced (only shifted to 1-based),
    # so JEV's chapter search and the reader's TOC cannot diverge.
    documents, _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert [
        (section.level, section.start_page, section.end_page) for section in documents[0].sections
    ] == [
        (item["level"], item["start_page"] - 1, item["end_page"] - 1) for item in body["sections"]
    ]


def test_pdf_outline_wins_and_is_reported_as_the_catalog_source(books, read) -> None:
    """A synthetic embedded outline replaces inference and names its source."""
    outline = (
        (1, "Synthetic Chapter One", 1),
        (2, "Synthetic Section One", 2),
        (1, "Synthetic Chapter Two", 4),
        (2, "Synthetic Section Two", 5),
    )
    add_book(books, PDF_KEY, _toc_book_pages(), outline=outline)
    books.index()

    body = read()
    cached = read()

    assert cached == body
    assert body["source"] == "pdf_outline"
    assert [
        (item["level"], item["title"], item["start_page"], item["end_page"])
        for item in body["sections"]
    ] == [
        (1, "Synthetic Chapter One", 1, 3),
        (2, "Synthetic Section One", 2, 3),
        (1, "Synthetic Chapter Two", 4, 6),
        (2, "Synthetic Section Two", 5, 6),
    ]


def test_replaced_file_keeps_its_indexed_outline_until_rebuild(books, read) -> None:
    old_pages = _toc_book_pages()
    new_pages = [
        _page(0, [_block("heading", "Synthetic New Chapter")]),
        _page(1, [_block("text", "Synthetic new body.")]),
    ]
    add_book(books, PDF_KEY, old_pages)
    books.index()

    old_sections = read()["sections"]
    assert old_sections

    add_book(books, PDF_KEY, new_pages, edition="new")

    assert read()["sections"] == old_sections

    index_again(books, PDF_KEY)

    assert any(section["title"] == "Synthetic New Chapter" for section in read()["sections"])


def test_whole_book_fallback_is_reported_as_no_catalog(books, read) -> None:
    """A book with its own text has neither parsed headings nor an outline."""
    books.add({PDF_KEY: printed_pdf("one", "two", "three")})
    books.index()
    # An index from before ``source_pages.json``: the last searchable page plus
    # one is all that it can prove.
    (index_folder(books) / "source_pages.json").unlink()

    body = read()

    assert body["sections"] == []
    assert body["source"] == "none"
    assert body["truncated"] is False
    assert body["page_count"] == 3


def test_an_untrustworthy_catalog_is_reported_as_no_catalog(books, read) -> None:
    """Five chapters on five consecutive pages of a long book are running
    headers, so the builder clears the catalog; the route must then answer
    with its normal empty shape, not an error or a partial list."""
    pages = [
        _page(
            index,
            [
                _block("furniture", f"Chapter {index + 1}"),
                _block("heading", f"Synthetic Topic {index + 1}"),
                _block("text", "Synthetic prose that belongs to the chapter opening."),
            ],
        )
        for index in range(5)
    ]
    add_book(books, PDF_KEY, [*pages, _page(79, [_block("text", "Synthetic last page.")])])
    books.index()
    (index_folder(books) / "source_pages.json").unlink()

    body = read()

    # Without the gate the book has a catalog: the rejection is what empties it.
    [sampled], _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert [section.title for section in sampled.sections if section.level == 1] == [
        f"Chapter {number} Synthetic Topic" for number in range(1, 6)
    ]
    assert body["source"] == "none"
    assert body["sections"] == []
    assert body["truncated"] is False
    # No ``source_pages.json``: the last indexed page plus one.
    assert body["page_count"] == 80


def test_a_real_single_section_book_is_not_the_whole_book_fallback(books, read) -> None:
    pages = [_page(0, [_block("heading", "唯一章节")])]
    pages.extend(_page(index, [_block("text", f"正文 {index}")]) for index in range(1, 6))
    add_book(books, PDF_KEY, pages)
    books.index()

    body = read()

    assert body["source"] == "tree_catalog"
    assert body["sections"] == [{"title": "唯一章节", "level": 2, "start_page": 1, "end_page": 6}]


def test_a_single_section_titled_like_the_file_but_partial_is_real(books, read) -> None:
    """A file-named heading that starts mid-document is not the engine fallback."""
    pages = [
        _page(0, [_block("text", "封面")]),
        _page(1, [_block("text", "前言")]),
        _page(2, [_block("heading", PDF_KEY)]),
        _page(3, [_block("text", "正文")]),
        _page(4, [_block("text", "正文")]),
        _page(5, [_block("text", "正文")]),
    ]
    add_book(books, PDF_KEY, pages)
    books.index()

    body = read()

    assert body["source"] == "tree_catalog"
    assert body["sections"] == [{"title": PDF_KEY, "level": 2, "start_page": 3, "end_page": 6}]


def test_the_parse_signature_selects_the_cache_the_index_was_built_from(books, read) -> None:
    """Two caches for one file: the one that was indexed wins over the sorted first."""
    add_book(
        books,
        PDF_KEY,
        [_page(0, [_block("heading", "索引章节")]), _page(1, [_block("text", "新正文")])],
    )
    books.index()
    indexed = storage.read_parse_signatures(index_folder(books))[PDF_KEY]["parser_signature"]
    old = recognize(
        books,
        PDF_KEY,
        [_page(0, [_block("heading", "旧缓存章节")]), _page(1, [_block("text", "旧正文")])],
        signature="00-old",
    )
    assert old.parent.name < indexed

    assert [item["title"] for item in read()["sections"]] == ["索引章节"]
    documents, _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert [section.title for section in documents[0].sections] == ["索引章节"]


# How much of a long catalog is returned


@pytest.mark.parametrize("count", [81, 100])
def test_every_section_over_the_tree_sample_is_returned(books, read, count) -> None:
    add_book(books, PDF_KEY, _topics(count))
    books.index()

    body = read()

    # No chapter nodes: the sampler of the tree keeps exactly its cap.
    [sampled], _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert len(sampled.sections) == 80
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert body["sections"] == [
        {"title": f"主题 {index}", "level": 2, "start_page": index + 1, "end_page": index + 1}
        for index in range(count)
    ]


def test_chapter_nodes_beyond_the_cap_are_returned_in_full(books, read) -> None:
    """30 chapters and 60 sections: the sampled catalog keeps 80, the route all 90."""
    pages: list[dict[str, Any]] = []
    for index in range(30):
        base = index * 3
        opening = [_block("furniture", f"第{index + 1}章"), _block("furniture", f"主题{index}")]
        pages.append(_page(base, opening))
        pages.append(_page(base + 1, [_block("heading", f"第1节 | 小节{index}A")]))
        pages.append(_page(base + 2, [_block("heading", f"第2节 | 小节{index}B")]))
    add_book(books, PDF_KEY, pages)
    books.index()

    body = read()

    [sampled], _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert len(sampled.sections) == 80
    assert body["truncated"] is False
    assert len(body["sections"]) == 90
    assert sum(1 for item in body["sections"] if item["level"] == 1) == 30


def test_the_hard_section_bound_truncates_and_flags_the_response(books, read) -> None:
    # An outline may name many sections on one page, so the book stays short.
    outline = tuple((1, f"主题 {index}", index // 401 + 1) for index in range(2005))
    add_book(
        books, PDF_KEY, [_page(i, [_block("text", f"正文 {i}")]) for i in range(5)], outline=outline
    )
    books.index()

    body = read()

    assert body["truncated"] is True
    assert len(body["sections"]) == 2000
    assert body["sections"][-1]["title"] == "主题 1999"
    # The flag survives the file that the next reader is answered from.
    assert read() == body


def test_falling_back_to_the_sampled_catalog_is_flagged_truncated(books, read, monkeypatch) -> None:
    """The parsed pages are gone, but the tree sampled from them is still there."""
    parsed = add_book(books, PDF_KEY, _topics(100))
    books.index()
    TreeCatalogBuilder.build(resource(books))
    _damage(parsed, monkeypatch)

    body = read()

    assert body["source"] == "tree_catalog"
    assert body["truncated"] is True
    assert len(body["sections"]) == 80
    assert read() == body


def test_sampled_fallback_catalog_still_passes_through_the_quality_gate(
    books, read, monkeypatch
) -> None:
    """The 80-entry sample is judged by the catalog gate before it is served."""
    pages = [_page(index, [_block("text", "Synthetic front-matter prose.")]) for index in range(5)]
    pages += [
        _page(
            index,
            [
                _block("heading", f"Chapter {index - 4} Synthetic Topic {index - 4}"),
                _block("text", "Synthetic prose that belongs to the chapter opening."),
            ],
        )
        for index in range(5, 85)
    ]
    pages.append(_page(89, [_block("text", "Synthetic last page.")]))
    parsed = add_book(books, PDF_KEY, pages)
    books.index()
    [sampled], _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert len(sampled.sections) == 80
    _damage(parsed, monkeypatch)

    body = read()

    assert body["source"] == "none"
    assert body["sections"] == []
    assert body["truncated"] is False


def test_page_count_comes_from_the_source_page_catalog(books, read) -> None:
    """Trailing pages with no searchable chunk still count."""
    pages = [_page(index, [_block("heading", f"章节 {index}")]) for index in range(3)]
    add_book(books, PDF_KEY, pages, page_count=6)
    books.index()

    assert read()["page_count"] == 6
    [document], _storage, _database = TreeCatalogBuilder.build(resource(books))
    assert document.max_page == 2


# Texts, which have sections but no pages


def test_markdown_sections_have_no_pages_and_no_chapter_nodes(books, read) -> None:
    books.add({"guide.md": GUIDE})
    books.index()

    body = read("guide.md")

    # A section locator has no physical page, so pages stay null rather than
    # inventing the synthetic section index build() would use.
    assert body["page_count"] is None
    assert body["source"] == "tree_catalog"
    assert body["truncated"] is False
    assert body["sections"] == [
        {"title": "安装", "level": 2, "start_page": None, "end_page": None},
        {"title": "配置", "level": 2, "start_page": None, "end_page": None},
    ]


def test_a_legacy_markdown_index_without_a_locator_kind_does_not_crash(books, read) -> None:
    """Chunks written before ``locator_kind`` existed must not fail the route."""
    books.add({"guide.md": GUIDE})
    books.index()
    connection = storage.connect_database(storage.database_path(index_folder(books)))
    # The table of today refuses an empty kind, so the old one has no constraints.
    connection.executescript(
        """
        CREATE TABLE old_chunks AS SELECT * FROM chunks;
        DROP TABLE chunks;
        ALTER TABLE old_chunks RENAME TO chunks;
        UPDATE chunks SET locator_kind = NULL;
        """
    )
    connection.close()

    body = read("guide.md")

    assert body["source"] == "none"
    assert body["sections"] == []


# Which book is read


def test_two_documents_of_one_library_build_only_their_own_catalog(books, read) -> None:
    """Opening one book must not build the complete catalog of every book."""
    for name in ("first", "second", "third"):
        add_book(books, f"{name}.pdf", [_page(0, [_block("heading", f"{name} 的章节")])])
    books.index()

    bodies = [read("first.pdf"), read("second.pdf")]

    assert [body["document_key"] for body in bodies] == ["first.pdf", "second.pdf"]
    assert [[item["title"] for item in body["sections"]] for body in bodies] == [
        ["first 的章节"],
        ["second 的章节"],
    ]
    # Neither request built the book that nobody opened.
    assert sorted(kept_catalogs(books)) == ["first.pdf", "second.pdf"]


def test_unknown_document_key_is_a_generic_404_without_a_second_chunk_read(
    books, route, explicit_account, monkeypatch
) -> None:
    add_book(books, PDF_KEY, _toc_book_pages())
    books.index()
    reads = _full_index_reads(monkeypatch)

    response = route.get(explicit_account, KB, "../../secret.pdf")

    assert response.status_code == 404
    assert response.json() == {"detail": "Document not found"}
    # Only ``build`` read the chunks; the missing key stopped there.
    assert len(reads) == 1


# The kept catalog


def test_a_persisted_catalog_is_served_without_a_worker(books, read, monkeypatch) -> None:
    """The second reader answers from the per-document file, not a build."""
    books.add({"guide.md": GUIDE})
    books.index()

    assert [item["title"] for item in read("guide.md")["sections"]] == ["安装", "配置"]
    [kept] = kept_catalogs(books).values()
    rename_kept_section(kept, "只在文件里")
    reads = _full_index_reads(monkeypatch)
    # With no slot for a build, a request that asked for one would be refused.
    monkeypatch.setattr(BookCatalogBuilds, "MAX_CONCURRENT_BUILDS", 0)

    assert [item["title"] for item in read("guide.md")["sections"]] == ["只在文件里", "配置"]
    assert reads == []


def test_a_rule_version_bump_makes_the_persisted_catalog_a_miss(books, read, monkeypatch) -> None:
    """A rules change must not keep serving the old persisted chapter list."""
    books.add({"guide.md": GUIDE})
    books.index()
    read("guide.md")
    [kept] = kept_catalogs(books).values()
    version = book_catalog._CATALOG_RULE_VERSION
    assert json.loads(kept.read_text(encoding="utf-8"))["rule_version"] == version
    rename_kept_section(kept, "旧规则的章节")

    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", version + 1)

    # The stale file was a miss, so the route had to rebuild and overwrite it.
    assert [item["title"] for item in read("guide.md")["sections"]] == ["安装", "配置"]
    assert json.loads(kept.read_text(encoding="utf-8"))["rule_version"] == version + 1


def test_a_finished_build_is_forgotten_so_the_next_request_builds_again(books, route, read) -> None:
    add_book(books, PDF_KEY, [_page(0, [_block("heading", "旧版章节")])])
    books.index()

    assert [item["title"] for item in read()["sections"]] == ["旧版章节"]
    # The finished entry must not cache its result.
    assert route.app.state.book_catalog_builds._running == {}

    add_book(books, PDF_KEY, [_page(0, [_block("heading", "新版章节")])], edition="2")
    index_again(books, PDF_KEY)
    assert [item["title"] for item in read()["sections"]] == ["新版章节"]
