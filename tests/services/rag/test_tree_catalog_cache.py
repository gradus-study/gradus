"""Tree catalog cache states, TOC pages and chapter nodes.

All parse-cache fixtures are synthetic (invented headings and short strings).
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.cheap_first.book_catalog import (
    TreeCatalogBuilder,
    TreeDocument,
    TreeSection,
)
from deeptutor.services.rag.pipelines.tm_fts import storage
from deeptutor.services.rag.pipelines.tm_fts.section_view import (
    SectionViewAnnotator,
    section_title_for_page,
)

DIGEST = "a" * 64


def _block(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text, **extra}


def _page(index: int, blocks: list[dict[str, Any]]) -> dict[str, Any]:
    return {"page_index": index, "blocks": blocks}


def _seed_cache(
    cache_root: Path,
    pages: list[dict[str, Any]],
    *,
    digest: str = DIGEST,
    signature: str = "sig",
    name: str = "ovisocr@3.json",
) -> Path:
    target = cache_root / "tm_blocks" / digest / signature / name
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {"source": {"file_name": "synthetic.pdf"}, "pages": pages}
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return target


def _toc_pages() -> list[dict[str, Any]]:
    """A 目录 page, one continuation page, then two body chapter openings."""
    return [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("heading", "第一章 总则"),
                _block("text", "第一节 开端 ..... 3"),
                _block("text", "第二节 续篇 ..... 5"),
            ],
        ),
        _page(
            1,
            [
                _block("text", "第二章 过程 ..... 7"),
                _block("text", "第一节 中途 ..... 8"),
                _block("text", "第三章 收尾 ..... 9"),
                _block("text", "第一节 终点 ..... 10"),
            ],
        ),
        _page(
            2,
            [
                _block("furniture", "第一章"),
                _block("furniture", "合成主题"),
                _block("heading", "第一节 | 合成小节"),
                _block("text", "合成正文一。"),
            ],
        ),
        _page(3, [_block("text", "合成正文二。")]),
        _page(
            4,
            [
                _block("furniture", "第二章"),
                _block("furniture", "另一主题"),
                _block("heading", "第一节 | 另一小节"),
                _block("text", "合成正文三。"),
            ],
        ),
        _page(5, [_block("text", "合成正文四。")]),
    ]


def _document(min_page: int = 0, max_page: int = 5) -> dict[str, Any]:
    return {
        "document_key": "synthetic.pdf",
        "source_digest": DIGEST,
        "file_name": "synthetic.pdf",
        "min_page": min_page,
        "max_page": max_page,
        "engine": "ovisocr",
        "parser_signature": "sig",
    }


def _patch_build(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    min_page: int = 0,
    max_page: int = 5,
    chunks: list[dict[str, Any]] | None = None,
) -> None:
    raw = {
        "document_key": "synthetic.pdf",
        "source_digest": DIGEST,
        "file_name": "synthetic.pdf",
        "min_page": min_page,
        "max_page": max_page,
    }

    def paths(cls, _resource):
        return tmp_path, tmp_path, tmp_path

    def chunk_catalog(cls, _database):
        return [dict(raw)], list(chunks or [])

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(TreeCatalogBuilder, "_chunk_catalog", classmethod(chunk_catalog))


def _seed_chunks(
    tmp_path: Path,
    *,
    digest: str = DIGEST,
    key: str = "synthetic.pdf",
) -> None:
    """The indexed rows the persisted document catalog checks for freshness."""
    database = storage.database_path(tmp_path)
    connection = (
        storage.connect_database(database)
        if database.is_file()
        else storage.create_database(database)
    )
    try:
        storage.replace_document(
            connection,
            document_key=key,
            chunks=[
                {
                    "document_key": key,
                    "source_digest": digest,
                    "file_name": key,
                    "page_index": 0,
                    "page": 1,
                    "section": None,
                    "locator_kind": "page",
                    "content": "合成正文。",
                }
            ],
        )
        connection.commit()
    finally:
        connection.close()


def test_document_sections_reads_only_the_requested_book(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """One reader request must not rebuild every book's complete catalog."""
    keys = ("first.pdf", "second.pdf")
    documents = [
        TreeDocument(
            document_key=key,
            source_digest=DIGEST,
            file_name=key,
            min_page=0,
            max_page=0,
            sections=(TreeSection(f"Chapter {key}", 0, 0, "page", 1),),
            parse_state={"file": "ovisocr@3.json", "size": 1, "mtime_ns": 1},
        )
        for key in keys
    ]
    raw_documents = [
        {
            "document_key": key,
            "source_digest": DIGEST,
            "file_name": key,
            "min_page": 0,
            "max_page": 0,
        }
        for key in keys
    ]
    chunks = [
        {
            "document_key": key,
            "source_digest": DIGEST,
            "page_index": 0,
            "locator_kind": "page",
            "content": "text",
        }
        for key in keys
    ]
    seen: list[tuple[str, list[str]]] = []

    def paths(cls, _resource):
        return tmp_path, tmp_path, tmp_path

    def build(cls, _resource):
        return documents, tmp_path, tmp_path

    def chunk_catalog(cls, _database):
        return [dict(raw) for raw in raw_documents], [dict(chunk) for chunk in chunks]

    def page_map(cls, document, document_chunks, _cache_root=None):
        seen.append(
            (
                str(document["document_key"]),
                [str(chunk["document_key"]) for chunk in document_chunks],
            )
        )
        return [
            {
                "title": "Chapter one",
                "start_page": 0,
                "end_page": 0,
                "locator_kind": "page",
                "level": 1,
            }
        ]

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(TreeCatalogBuilder, "build", classmethod(build))
    monkeypatch.setattr(TreeCatalogBuilder, "_chunk_catalog", classmethod(chunk_catalog))
    monkeypatch.setattr(TreeCatalogBuilder, "page_map_sections", classmethod(page_map))

    catalog = TreeCatalogBuilder.document_sections(object(), "second.pdf")

    assert catalog is not None
    assert catalog.document.document_key == "second.pdf"
    # The uncapped page map ran once, on the requested book's chunks only.
    assert seen == [("second.pdf", ["second.pdf"])]


def test_a_rejected_catalog_is_cleared_and_warned_with_counts_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The quality gate empties a debris catalog and warns once.

    The warning names the rule and counts; it never carries chapter text.
    """
    raw = {
        "document_key": "synthetic.pdf",
        "source_digest": DIGEST,
        "file_name": "synthetic.pdf",
        "min_page": 0,
        "max_page": 40,
    }
    documents = [
        TreeDocument(
            document_key="synthetic.pdf",
            source_digest=DIGEST,
            file_name="synthetic.pdf",
            min_page=0,
            max_page=40,
            sections=(TreeSection("Synthetic Topic", 0, 0, "page", 1),),
        )
    ]
    chunks = [
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "page_index": 0,
            "locator_kind": "page",
            "content": "text",
        }
    ]

    def paths(cls, _resource):
        return tmp_path, tmp_path, tmp_path

    def build(cls, _resource):
        return documents, tmp_path, tmp_path

    def chunk_catalog(cls, _database):
        return [dict(raw)], [dict(chunk) for chunk in chunks]

    def page_map(cls, _document, _document_chunks, _cache_root=None):
        return [
            {
                "title": "Synthetic Topic ..... 3",
                "start_page": 0,
                "end_page": 0,
                "locator_kind": "page",
                "level": 1,
            },
            {
                "title": "Synthetic Other ..... 9",
                "start_page": 9,
                "end_page": 9,
                "locator_kind": "page",
                "level": 1,
            },
        ]

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(TreeCatalogBuilder, "build", classmethod(build))
    monkeypatch.setattr(TreeCatalogBuilder, "_chunk_catalog", classmethod(chunk_catalog))
    monkeypatch.setattr(TreeCatalogBuilder, "page_map_sections", classmethod(page_map))

    with caplog.at_level("WARNING"):
        catalog = TreeCatalogBuilder.document_sections(object(), "synthetic.pdf")

    assert catalog is not None
    assert catalog.sections == ()
    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "rule=toc_leaders" in message
    assert "chapters=2" in message
    assert "html" not in message
    assert "Synthetic" not in message


def test_document_sections_persists_and_reuses_the_complete_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    _seed_cache(tmp_path, _toc_pages())
    _seed_chunks(tmp_path)

    first = TreeCatalogBuilder.document_sections(object(), "synthetic.pdf")

    assert first is not None
    assert len(first.sections) > 1
    files = list(tmp_path.glob("p1b11d_document_catalog_*.json"))
    assert len(files) == 1
    # The document key itself never becomes part of the file name.
    assert "synthetic" not in files[0].name

    def explode(cls, *_args):
        raise AssertionError("a fresh persisted catalog must not rebuild")

    monkeypatch.setattr(TreeCatalogBuilder, "document_sections", classmethod(explode))
    second = TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf")

    assert second is not None
    assert second.sections == first.sections
    assert second.document.document_key == "synthetic.pdf"
    assert second.truncated is False


def test_a_persisted_catalog_is_never_served_to_another_library(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The same document key in a different library must not share a file."""
    libraries = {"first": tmp_path / "first" / "knowledge_bases", "second": tmp_path / "second"}

    def paths(cls, resource):
        root = libraries[str(resource.name)]
        return root, root, root

    raw = _document()

    def chunk_catalog(cls, _database):
        return [dict(raw)], []

    monkeypatch.setattr(TreeCatalogBuilder, "_paths", classmethod(paths))
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_chunk_catalog",
        classmethod(chunk_catalog),
    )
    first = SimpleNamespace(name="first", base_dir=libraries["first"])
    second = SimpleNamespace(name="second", base_dir=libraries["second"])
    for root in libraries.values():
        root.mkdir(parents=True, exist_ok=True)
    _seed_cache(libraries["first"], _toc_pages())
    _seed_chunks(libraries["first"])

    built = TreeCatalogBuilder.document_sections(first, "synthetic.pdf")

    assert built is not None
    assert TreeCatalogBuilder.cached_document_sections(first, "synthetic.pdf") is not None
    # The second library has no index for this document, so it must not read
    # the first library's file even though the document key is identical.
    assert TreeCatalogBuilder.cached_document_sections(second, "synthetic.pdf") is None
    _seed_chunks(libraries["second"], digest="c" * 64)
    assert TreeCatalogBuilder.cached_document_sections(second, "synthetic.pdf") is None


def test_document_catalog_is_stale_when_any_freshness_input_changes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from deeptutor.services.rag.pipelines.cheap_first import book_catalog

    _patch_build(monkeypatch, tmp_path)
    cache_path = _seed_cache(tmp_path, _toc_pages())
    _seed_chunks(tmp_path)
    assert TreeCatalogBuilder.document_sections(object(), "synthetic.pdf") is not None
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is not None

    # A rule/version bump invalidates the persisted list.
    monkeypatch.setattr(
        book_catalog,
        "_CATALOG_RULE_VERSION",
        book_catalog._CATALOG_RULE_VERSION + 1,
    )
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None
    monkeypatch.setattr(
        book_catalog,
        "_CATALOG_RULE_VERSION",
        book_catalog._CATALOG_RULE_VERSION - 1,
    )
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is not None

    # A new source digest is a different document.
    _seed_chunks(tmp_path, digest="c" * 64)
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None
    _seed_chunks(tmp_path)
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is not None

    # The parser signature used by the index changed.
    storage.write_parse_signatures(
        tmp_path,
        {
            "synthetic.pdf": {
                "source_digest": DIGEST,
                "engine": "ovisocr",
                "parser_signature": "another-sig",
            }
        },
    )
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None
    (tmp_path / storage.PARSE_SIGNATURES_FILENAME).unlink()
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is not None

    # A rewritten parse cache changes ``_parse_state``.
    stat = cache_path.stat()
    os.utime(cache_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None


def test_a_corrupt_document_catalog_is_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    _seed_cache(tmp_path, _toc_pages())
    _seed_chunks(tmp_path)
    first = TreeCatalogBuilder.document_sections(object(), "synthetic.pdf")
    assert first is not None
    path = next(tmp_path.glob("p1b11d_document_catalog_*.json"))
    path.write_text("{not json", encoding="utf-8")

    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None
    rebuilt = TreeCatalogBuilder.document_sections(object(), "synthetic.pdf")

    assert rebuilt is not None
    assert rebuilt.sections == first.sections
    assert json.loads(path.read_text(encoding="utf-8"))["sections"] == list(first.sections)


def test_forgetting_a_document_removes_its_persisted_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    _seed_cache(tmp_path, _toc_pages())
    _seed_chunks(tmp_path)
    assert TreeCatalogBuilder.document_sections(object(), "synthetic.pdf") is not None
    path = next(tmp_path.glob("p1b11d_document_catalog_*.json"))

    TreeCatalogBuilder.forget_document_catalog(object(), "synthetic.pdf")

    assert not path.exists()
    assert TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf") is None


def test_a_truncated_document_catalog_keeps_its_flag_when_reused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    _seed_cache(tmp_path, _toc_pages())
    _seed_chunks(tmp_path)
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "page_map_sections",
        classmethod(lambda cls, *_args, **_kwargs: []),
    )

    first = TreeCatalogBuilder.document_sections(object(), "synthetic.pdf")

    assert first is not None
    assert first.truncated is True
    cached = TreeCatalogBuilder.cached_document_sections(object(), "synthetic.pdf")
    assert cached is not None
    assert cached.truncated is True
    assert cached.sections == first.sections


def test_whole_book_fallback_is_not_cached_after_headings_arrive(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)

    before, _storage, _database = TreeCatalogBuilder.build(object())

    assert [(s.title, s.start_page, s.end_page) for s in before[0].sections] == [
        ("synthetic.pdf", 0, 5)
    ]
    assert before[0].parse_state == {"file": "", "size": 0, "mtime_ns": 0}

    _seed_cache(tmp_path, _toc_pages())
    after, _storage, _database = TreeCatalogBuilder.build(object())

    titles = [section.title for section in after[0].sections]
    assert len(titles) > 1
    assert "第一章 合成主题" in titles
    assert after[0].parse_state is not None
    assert after[0].parse_state["file"] == "ovisocr@3.json"


def test_unchanged_missing_parse_cache_reuses_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    calls: list[tuple[str, str]] = []

    def sections(cls, document, cache_root):
        calls.append((str(document["document_key"]), str(document["source_digest"])))
        return [
            {
                "title": "stable",
                "start_page": 0,
                "end_page": 5,
                "locator_kind": "page",
                "level": 2,
            }
        ]

    monkeypatch.setattr(TreeCatalogBuilder, "_pdf_sections", classmethod(sections))

    first, _storage, _database = TreeCatalogBuilder.build(object())
    second, _storage, _database = TreeCatalogBuilder.build(object())

    assert calls == [("synthetic.pdf", DIGEST)]
    assert first == second
    assert second[0].parse_state == {"file": "", "size": 0, "mtime_ns": 0}


def test_markdown_document_has_no_parse_state_and_is_reused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    chunks = [
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "section",
            "section": "合成小节",
            "page_index": 0,
            "content": "合成正文。",
        }
    ]
    _patch_build(monkeypatch, tmp_path, chunks=chunks)
    calls: list[str] = []

    def sections(cls, document, document_chunks, limit=None):
        calls.append(str(document["document_key"]))
        return [
            {
                "title": "合成小节",
                "start_page": 0,
                "end_page": 5,
                "locator_kind": "section",
                "level": 2,
            }
        ]

    monkeypatch.setattr(TreeCatalogBuilder, "_markdown_sections", classmethod(sections))

    first, _storage, _database = TreeCatalogBuilder.build(object())
    second, _storage, _database = TreeCatalogBuilder.build(object())

    assert calls == ["synthetic.pdf"]
    assert first == second
    assert second[0].parse_state is None


def test_catalog_without_parse_state_is_rebuilt(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_pdf_sections",
        classmethod(
            lambda cls, document, cache_root: [
                {
                    "title": "rebuilt",
                    "start_page": 0,
                    "end_page": 5,
                    "locator_kind": "page",
                    "level": 2,
                }
            ]
        ),
    )
    (tmp_path / "p1b11d_tree_catalog.json").write_text(
        json.dumps(
            {
                "catalog_version": 3,
                "rule_version": 1,
                "documents": [
                    {
                        "document_key": "synthetic.pdf",
                        "source_digest": DIGEST,
                        "file_name": "synthetic.pdf",
                        "min_page": 0,
                        "max_page": 5,
                        "sections": [
                            {
                                "title": "stale",
                                "start_page": 0,
                                "end_page": 5,
                                "locator_kind": "page",
                            }
                        ],
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    documents, _storage, _database = TreeCatalogBuilder.build(object())

    assert documents[0].sections[0].title == "rebuilt"


def _patch_two_documents(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    documents: list[dict[str, Any]],
) -> None:
    monkeypatch.setattr(
        TreeCatalogBuilder, "_paths", classmethod(lambda cls, _r: (tmp_path, tmp_path, tmp_path))
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_chunk_catalog",
        classmethod(lambda cls, _db: ([dict(item) for item in documents], [])),
    )


def test_inverted_pages_and_out_of_range_sections_round_trip_to_a_cache_hit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """What ``build`` writes is exactly what the next ``build`` accepts."""
    documents = [
        {
            "document_key": "inverted.pdf",
            "source_digest": DIGEST,
            "file_name": "inverted.pdf",
            "min_page": 9,
            "max_page": 3,
        },
        {
            "document_key": "good.pdf",
            "source_digest": "b" * 64,
            "file_name": "good.pdf",
            "min_page": 0,
            "max_page": 5,
        },
    ]
    _patch_two_documents(monkeypatch, tmp_path, documents)
    calls: list[str] = []

    def sections(cls, document, cache_root):
        calls.append(str(document["document_key"]))
        return [
            {"title": "inside", "start_page": 9, "end_page": 9, "locator_kind": "page"},
            {"title": "past the end", "start_page": 20, "end_page": 30, "locator_kind": "page"},
            {"title": "straddles", "start_page": 0, "end_page": 40, "level": 7},
            {"title": "  ", "start_page": 9, "end_page": 9, "locator_kind": "page"},
        ]

    monkeypatch.setattr(TreeCatalogBuilder, "_pdf_sections", classmethod(sections))

    first, _s, _d = TreeCatalogBuilder.build(object())
    cache_file = tmp_path / "p1b11d_tree_catalog.json"
    written = cache_file.stat().st_mtime_ns
    payload = json.loads(cache_file.read_text(encoding="utf-8"))
    assert len(TreeCatalogBuilder._deserialize(payload)) == 2

    second, _s, _d = TreeCatalogBuilder.build(object())

    assert sorted(calls) == ["good.pdf", "inverted.pdf"]
    assert cache_file.stat().st_mtime_ns == written
    assert first == second
    inverted = next(item for item in second if item.document_key == "inverted.pdf")
    assert (inverted.min_page, inverted.max_page) == (9, 9)
    assert [(s.title, s.start_page, s.end_page, s.level) for s in inverted.sections] == [
        ("inside", 9, 9, 2),
        ("straddles", 9, 9, 2),
    ]


def test_a_document_with_no_valid_section_gets_the_whole_book_section(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_two_documents(
        monkeypatch,
        tmp_path,
        [
            {
                "document_key": "a.pdf",
                "source_digest": DIGEST,
                "file_name": "a.pdf",
                "min_page": 4,
                "max_page": 2,
            }
        ],
    )
    monkeypatch.setattr(
        TreeCatalogBuilder,
        "_pdf_sections",
        classmethod(
            lambda cls, document, cache_root: [
                {"title": "gone", "start_page": 50, "end_page": 60, "locator_kind": "page"}
            ]
        ),
    )

    documents, _s, _d = TreeCatalogBuilder.build(object())

    assert documents[0].sections == (TreeSection("a.pdf", 4, 4, "page", 2),)
    assert TreeCatalogBuilder._is_whole_book_fallback(documents[0])


def test_one_invalid_cached_document_only_rebuilds_that_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    documents = [
        {
            "document_key": key,
            "source_digest": digest,
            "file_name": key,
            "min_page": 0,
            "max_page": 5,
        }
        for key, digest in (("a.pdf", DIGEST), ("b.pdf", "b" * 64))
    ]
    _patch_two_documents(monkeypatch, tmp_path, documents)
    calls: list[str] = []

    def sections(cls, document, cache_root):
        calls.append(str(document["document_key"]))
        return [{"title": "s", "start_page": 0, "end_page": 5, "locator_kind": "page"}]

    monkeypatch.setattr(TreeCatalogBuilder, "_pdf_sections", classmethod(sections))
    TreeCatalogBuilder.build(object())
    cache_file = tmp_path / "p1b11d_tree_catalog.json"
    payload = json.loads(cache_file.read_text(encoding="utf-8"))
    payload["documents"][1]["max_page"] = -1  # legacy file with one inverted book
    cache_file.write_text(json.dumps(payload), encoding="utf-8")
    calls.clear()

    rebuilt, _s, _d = TreeCatalogBuilder.build(object())

    assert calls == ["b.pdf"]
    assert [item.document_key for item in rebuilt] == ["a.pdf", "b.pdf"]
    calls.clear()
    TreeCatalogBuilder.build(object())
    assert calls == []


def test_toc_pages_are_skipped_and_body_chapters_become_level_one(
    tmp_path: Path,
) -> None:
    _seed_cache(tmp_path, _toc_pages())

    sections = TreeCatalogBuilder._pdf_sections(_document(), tmp_path)
    by_title = {section["title"]: section for section in sections}

    assert "第一章 总则" not in by_title
    assert "第二章 过程" not in by_title
    assert "第三章 收尾" not in by_title
    chapters = [section for section in sections if section["level"] == 1]
    assert [(s["title"], s["start_page"], s["end_page"]) for s in chapters] == [
        ("第一章 合成主题", 2, 3),
        ("第二章 另一主题", 4, 5),
    ]
    section_nodes = [section for section in sections if section["level"] == 2]
    assert {s["title"] for s in section_nodes} == {
        "第一节 | 合成小节",
        "第一节 | 另一小节",
    }
    assert all(s["start_page"] >= 2 for s in section_nodes)


def test_single_chapter_head_does_not_create_chapter_nodes(tmp_path: Path) -> None:
    pages = [
        _page(0, [_block("heading", "目录")]),
        _page(1, [_block("furniture", "第一章"), _block("furniture", "合成主题")]),
        _page(2, [_block("text", "合成正文。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)

    # One chapter head is not enough evidence; it stays out of the catalog and
    # ``build`` falls back to the whole-book section.
    assert sections == []


def test_toc_continuation_with_split_entries_is_skipped(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第一节 开端 ..... 4"),
            ],
        ),
        _page(
            1,
            [
                _block("furniture", "第二章"),
                _block("heading", "过程"),
                _block("text", "9"),
                _block("furniture", "第三章"),
                _block("heading", "收尾"),
                _block("text", "20"),
                _block("furniture", "第四章"),
                _block("heading", "附录"),
                _block("text", "31"),
            ],
        ),
        _page(
            2,
            [
                _block("furniture", "第一章"),
                _block("furniture", "合成主题"),
                _block("heading", "第一节 | 合成小节"),
            ],
        ),
        _page(
            3,
            [_block("furniture", "第二章"), _block("furniture", "另一主题")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)

    assert [s["title"] for s in sections if s["level"] == 1] == [
        "第一章 合成主题",
        "第二章 另一主题",
    ]
    assert "第二章 过程" not in {s["title"] for s in sections}


def test_english_book_without_chapter_markers_keeps_its_sections(
    tmp_path: Path,
) -> None:
    pages = [
        _page(0, [_block("heading", "Introduction")]),
        _page(1, [_block("heading", "Methods")]),
        _page(2, [_block("heading", "Results")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)

    assert [(s["title"], s["start_page"], s["level"]) for s in sections] == [
        ("Introduction", 0, 2),
        ("Methods", 1, 2),
        ("Results", 2, 2),
    ]


def test_chapter_nodes_survive_section_sampling() -> None:
    items = [
        {"title": "第一章", "start_page": 0, "end_page": 9, "level": 1},
        {"title": "第二章", "start_page": 10, "end_page": 19, "level": 1},
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(30)
    ]

    sampled = TreeCatalogBuilder._sample_sections(items, 6)

    assert {item["title"] for item in sampled if item["level"] == 1} == {
        "第一章",
        "第二章",
    }
    assert len(sampled) == 6

    many_chapters = [
        {"title": f"第{index}章", "start_page": index, "end_page": index, "level": 1}
        for index in range(6)
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(6)
    ]
    capped = TreeCatalogBuilder._sample_sections(many_chapters, 3)
    assert len(capped) == 3
    assert len([item for item in capped if item["level"] == 1]) == 1

    # A book with more chapters than the catalog cap samples them evenly
    # instead of pushing every section out.
    huge = [
        {"title": f"第{index}章", "start_page": index, "end_page": index, "level": 1}
        for index in range(124)
    ] + [
        {"title": f"节{index}", "start_page": index, "end_page": index, "level": 2}
        for index in range(40)
    ]
    huge_capped = TreeCatalogBuilder._sample_sections(huge, 80)
    assert len(huge_capped) <= 80
    assert len([item for item in huge_capped if item["level"] == 1]) <= 80 // 3
    assert any(item["level"] == 2 for item in huge_capped)

    assert TreeCatalogBuilder._sample_sections(items, None) == items


def test_repeated_running_header_keeps_one_chapter_head(tmp_path: Path) -> None:
    pages = [
        _page(0, [_block("heading", "目录")]),
        _page(
            1,
            [_block("furniture", "第一章"), _block("furniture", "合成主题")],
        ),
        _page(2, [_block("furniture", "第一章"), _block("furniture", "合成主题")]),
        _page(
            3,
            [_block("furniture", "第二章"), _block("furniture", "另一主题")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = [section for section in sections if section["level"] == 1]

    assert [(s["title"], s["start_page"], s["end_page"]) for s in chapters] == [
        ("第一章 合成主题", 1, 2),
        ("第二章 另一主题", 3, 3),
    ]


def test_section_and_chapter_levels_round_trip() -> None:
    document = TreeDocument(
        document_key="synthetic.pdf",
        source_digest=DIGEST,
        file_name="synthetic.pdf",
        min_page=0,
        max_page=5,
        sections=(
            TreeSection("第一章 合成主题", 2, 5, "page", 1),
            TreeSection("第一节 | 合成小节", 2, 3, "page", 2),
        ),
        parse_state={"file": "ovisocr@3.json", "size": 12, "mtime_ns": 34},
    )

    restored = TreeCatalogBuilder._deserialize(
        json.loads(json.dumps(TreeCatalogBuilder._serialize([document])))
    )

    assert restored == [document]
    assert [section.level for section in restored[0].sections] == [1, 2]


def test_old_section_without_level_reads_as_two() -> None:
    payload = {
        "catalog_version": 3,
        "rule_version": 1,
        "documents": [
            {
                "document_key": "synthetic.pdf",
                "source_digest": DIGEST,
                "file_name": "synthetic.pdf",
                "min_page": 0,
                "max_page": 5,
                "parse_state": {"file": "", "size": 0, "mtime_ns": 0},
                "sections": [
                    {
                        "title": "旧节",
                        "start_page": 0,
                        "end_page": 5,
                        "locator_kind": "page",
                    }
                ],
            }
        ],
    }

    documents = TreeCatalogBuilder._deserialize(payload)

    assert documents[0].sections[0].level == 2


def test_section_view_prefers_the_section_over_its_chapter() -> None:
    sections = [
        {"title": "第一章", "start_page": 2, "end_page": 9, "level": 1},
        {"title": "第一节", "start_page": 2, "end_page": 4, "level": 2},
        {"title": "第二节", "start_page": 5, "end_page": 9, "level": 2},
    ]

    assert section_title_for_page(sections, 3) == "第一节"
    assert section_title_for_page(sections, 5) == "第二节"
    assert section_title_for_page(sections, 0) is None
    legacy = [
        {"title": "早", "start_page": 0, "end_page": 9},
        {"title": "晚", "start_page": 0, "end_page": 9},
    ]
    assert section_title_for_page(legacy, 4) == "早"


def test_page_map_sections_include_chapters_for_search_views(
    tmp_path: Path,
) -> None:
    _seed_cache(tmp_path, _toc_pages())
    chunks = [
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 2,
            "content": "合成正文一。",
        },
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 3,
            "content": "合成正文二。",
        },
        {
            "document_key": "synthetic.pdf",
            "source_digest": DIGEST,
            "locator_kind": "page",
            "page_index": 5,
            "content": "合成正文四。",
        },
    ]

    sections = SectionViewAnnotator(tmp_path).sections(chunks)

    assert sections is not None
    assert any(section.get("level") == 1 for section in sections)
    views = SectionViewAnnotator(tmp_path).annotate(chunks)
    assert views[1]["search_view"].endswith("第一节 | 合成小节")


def test_parse_state_tracks_the_cache_file_fingerprint(tmp_path: Path) -> None:
    document = _document()
    assert TreeCatalogBuilder._parse_state(tmp_path, document) == {
        "file": "",
        "size": 0,
        "mtime_ns": 0,
    }
    path = _seed_cache(tmp_path, _toc_pages())
    state = TreeCatalogBuilder._parse_state(tmp_path, document)
    stat = path.stat()
    assert state == {
        "file": "ovisocr@3.json",
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def test_whole_page_multiline_text_toc_start_is_skipped(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block(
                    "text",
                    "目录\n第一章 总则 ..... 3\n第一节 开端 ..... 4\n第二章 过程 ..... 9",
                ),
            ],
        ),
        _page(
            1,
            [
                _block(
                    "text",
                    "第三章 收尾 ..... 20\n第一节 终点 ..... 21\n第四章 附录 ..... 30",
                ),
            ],
        ),
        _page(
            2,
            [_block("heading", "第一章 合成主题"), _block("text", "合成正文一。")],
        ),
        _page(
            3,
            [_block("heading", "第二章 另一主题"), _block("text", "合成正文二。")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    titles = {section["title"] for section in sections}
    assert "第一章 总则" not in titles
    assert "第三章 收尾" not in titles
    assert [section["title"] for section in sections if section["level"] == 1] == [
        "第一章 合成主题",
        "第二章 另一主题",
    ]


def test_table_of_contents_start_page_is_recognized(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Table of Contents"),
                _block("text", "Chapter 1 Breadth ..... 1"),
                _block("text", "Chapter 2 Vectors ..... 9"),
                _block("text", "Chapter 3 Signals ..... 20"),
            ],
        ),
        _page(
            1,
            [_block("heading", "Chapter 1 Breadth"), _block("text", "Synthetic body.")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=1), tmp_path)
    headings = [section["title"] for section in sections if section["level"] == 2]
    assert "Chapter 1 Breadth" in headings


def test_bilingual_toc_title_is_recognized() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录 CONTENTS"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 9"),
            ],
        )
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_single_page_contents_at_a_glance_is_not_a_section(tmp_path: Path) -> None:
    """The brief contents title page is a TOC page though no contents follows."""
    pages = [
        _page(
            0,
            [
                _block("heading", "Contents at a Glance"),
                _block("text", "Chapter 1 Breadth 1"),
                _block("text", "Chapter 2 Vectors 9"),
            ],
        ),
        _page(
            1,
            [_block("heading", "Chapter 1 Breadth"), _block("text", "Synthetic body.")],
        ),
        _page(
            2,
            [_block("heading", "Chapter 2 Vectors"), _block("text", "Synthetic body.")],
        ),
    ]
    _seed_cache(tmp_path, pages)

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)
    titles = [section["title"] for section in sections]
    assert "Contents at a Glance" not in titles
    assert "Chapter 1 Breadth" in titles


@pytest.fixture
def table_shaped_toc_pages(tmp_path: Path):
    """TOC rows OCR'd into empty-text tables still continue the contents run.

    ``table_html`` carries the marker rows, the chapter title stays a heading
    and the page number a digit-only short text block, as in the real
    《医学物理学》 pages 15/16.
    """
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("heading", "第一章 力学基本定律"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 运动的描述</td><td>1</td></tr>"
                        "<tr><td>第二节 运动定律</td><td>5</td></tr></table>"
                    ),
                ),
                _block("heading", "第二章 流体力学 血液流动 28"),
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第一节 理想流体</td><td>28</td></tr></table>"),
                ),
                _block("furniture", "13"),
            ],
        ),
        _page(
            1,
            [
                _block(
                    "text",
                    "第三节 阻尼振动 ..... 50\n一、阻尼振动 ..... 50\n二、受迫振动和共振 ..... 51",
                ),
                _block("heading", "第三章 振动"),
                _block(
                    "text",
                    "第一节 简谐振动 ..... 43\n第二节 简谐振动的合成 ..... 46",
                ),
                _block("heading", "第四章 机械波"),
                _block("furniture", "14"),
            ],
        ),
        _page(
            2,
            [
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第四节 多普勒效应</td><td>63</td></tr>"
                        "<tr><td>第五节 声波</td><td>64</td></tr>"
                        "<tr><td>第六节 超声波</td><td>67</td></tr></table>"
                    ),
                ),
                _block("heading", "第五章 分子动理论 液体的表面现象"),
                _block("text", "73"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 分子动理论</td><td>73</td></tr>"
                        "<tr><td>第二节 理想气体</td><td>75</td></tr></table>"
                    ),
                ),
                _block("furniture", "15"),
            ],
        ),
        _page(
            3,
            [
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第三节 循环过程</td><td>96</td></tr></table>"),
                ),
                _block("heading", "第六章 热力学基础"),
                _block("text", "90"),
                _block(
                    "table",
                    "",
                    table_html=(
                        "<table><tr><td>第一节 热力学的基本概念</td><td>90</td></tr>"
                        "<tr><td>第二节 热力学第一定律</td><td>91</td></tr></table>"
                    ),
                ),
                _block("heading", "第七章 静电场"),
                _block("text", "104"),
                _block(
                    "table",
                    "",
                    table_html=("<table><tr><td>第一节 电场</td><td>104</td></tr></table>"),
                ),
                _block("furniture", "16"),
            ],
        ),
        # Body chapter opening: bare marker + name furniture, study goals and
        # real prose paragraphs. Must stay out of the TOC set.
        _page(
            4,
            [
                _block("furniture", "第五章"),
                _block("furniture", "分子动理论 液体的表面现象"),
                _block("heading", "学习要求"),
                _block(
                    "text",
                    "1. 掌握理想气体分子的状态方程、压强公式、能量公式；弯曲液面的附加压强。\n\n"
                    "2. 理解理想气体分子的微观模型、分子动理论的统计方法、液体的表面现象。",
                ),
                _block(
                    "text",
                    "分子动理论从物质的微观结构出发，用统计的方法研究大量分子的热运动，"
                    "本章讨论理想气体的压强与能量以及液体的表面现象。",
                ),
            ],
        ),
        _page(
            5,
            [
                _block("furniture", "第五章 分子动理论 液体的表面现象"),
                _block(
                    "text",
                    "当分子间距离大于平衡距离时，分子间表现为引力，随着距离增大，引力趋近于零。",
                ),
            ],
        ),
        _page(
            6,
            [
                _block("furniture", "第六章"),
                _block("furniture", "热力学基础"),
                _block("heading", "学习要求"),
                _block("text", "掌握热力学第一定律及其在理想气体各过程中的应用。"),
            ],
        ),
    ]
    _seed_cache(tmp_path, pages)
    return tmp_path, pages


def test_table_toc_rows_keep_all_four_continuation_pages(table_shaped_toc_pages) -> None:
    tmp_path, pages = table_shaped_toc_pages

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0, 1, 2, 3}


def test_table_toc_pages_are_excluded_from_body_chapter_sections(table_shaped_toc_pages) -> None:
    tmp_path, _pages = table_shaped_toc_pages

    chapters = [
        (section["title"], section["start_page"])
        for section in TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
        if section["level"] == 1
    ]
    assert chapters == [
        ("第五章 分子动理论 液体的表面现象", 4),
        ("第六章 热力学基础", 6),
    ]


def test_body_chapter_opening_with_learning_requirements_is_not_toc() -> None:
    blocks = [
        _block("furniture", "第五章"),
        _block("furniture", "分子动理论 液体的表面现象"),
        _block("heading", "学习要求"),
        _block(
            "text",
            "1. 掌握理想气体分子的状态方程、压强公式、能量公式；弯曲液面的附加压强。\n\n"
            "2. 理解理想气体分子的微观模型、分子动理论的统计方法、液体的表面现象。",
        ),
        _block(
            "table",
            "",
            table_html=(
                "<table><tr><td>第一节 分子动理论</td><td>73</td></tr>"
                "<tr><td>第二节 理想气体</td><td>75</td></tr></table>"
            ),
        ),
    ]

    assert TreeCatalogBuilder._toc_like_page(blocks) is False


def test_exercise_page_with_short_lines_is_not_toc() -> None:
    blocks = [
        _block("heading", "习题"),
        _block("text", "1. 求质点的运动方程。"),
        _block("text", "2. 计算两点的相差。"),
        _block("text", "3. 讨论阻尼振动的能量。"),
        _block("text", "4. 说明驻波的形成。"),
    ]

    assert TreeCatalogBuilder._toc_like_page(blocks) is False


def test_toc_start_must_be_near_the_front() -> None:
    pages = [_page(index, [_block("text", "合成正文。")]) for index in range(50)]
    pages[45] = _page(
        45,
        [
            _block("heading", "目录"),
            _block("text", "第一章 总则 ..... 3"),
            _block("text", "第二章 过程 ..... 9"),
        ],
    )

    assert TreeCatalogBuilder._toc_page_indexes(pages) == set()


def test_exercise_glossary_and_index_pages_are_not_toc() -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 总则 ..... 3"),
                _block("text", "第二章 过程 ..... 9"),
            ],
        ),
        _page(
            1,
            [
                _block("heading", "习题"),
                _block("text", "1. 计算 第一节 的篇幅。"),
                _block("text", "2. 证明 第二章 的结论。"),
                _block("text", "3. 讨论 随后的细节。"),
            ],
        ),
        _page(
            2,
            [
                _block("heading", "术语表"),
                _block("text", "线性表 linear list 12"),
                _block("text", "顺序表 sequential list 13"),
                _block("text", "链表 linked list 14"),
            ],
        ),
        _page(
            3,
            [
                _block("heading", "索引"),
                _block("text", "abstract 12"),
                _block("text", "algorithm 15"),
                _block("text", "array 18"),
            ],
        ),
    ]

    assert TreeCatalogBuilder._toc_page_indexes(pages) == {0}


def test_running_page_headers_do_not_create_per_page_chapters(tmp_path: Path) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 绪论 ..... 3"),
                _block("text", "第二章 线性表 ..... 9"),
                _block("text", "第三章 树 ..... 20"),
            ],
        ),
        _page(1, [_block("heading", "第一章 绪论"), _block("text", "正文一。")]),
        _page(2, [_block("furniture", "第二章"), _block("text", "例 2.1")]),
        _page(3, [_block("furniture", "第二章"), _block("text", "解：正文继续。")]),
        _page(
            4,
            [
                _block("furniture", "第二章"),
                _block("heading", "第一节 | 线性表的定义"),
                _block("text", "正文二。"),
            ],
        ),
        _page(5, [_block("furniture", "第二章"), _block("text", "正文三。")]),
        # A heading-style running header later in the chapter is no new start.
        _page(6, [_block("heading", "第二章 续论"), _block("text", "正文四。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("第一章 绪论", 1), ("第二章", 2)]


def test_english_running_headers_and_page_numbers_keep_one_chapter(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "Contents"),
                _block("text", "Chapter 1 Breadth ..... 1"),
                _block("text", "Chapter 2 Vectors ..... 9"),
            ],
        ),
        _page(1, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 3")]),
        _page(2, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 5")]),
        _page(3, [_block("furniture", "Chapter 1 The Breadth and Depth of DSP 7")]),
        _page(
            4,
            [
                _block("furniture", "CHAPTER 2"),
                _block("text", "In this chapter we study vectors."),
            ],
        ),
        _page(5, [_block("furniture", "CHAPTER 2"), _block("text", "More prose.")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("Chapter 1 The Breadth and Depth of DSP", 1), ("CHAPTER 2", 4)]


def test_split_english_chapter_opener_keeps_the_chapter_at_its_first_page(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "INTRODUCTION"),
                _block("text", "1"),
                _block("text", "合成正文一。"),
            ],
        ),
        # The running header starts with the printed page number, so it can
        # never be the first evidence of this chapter.
        _page(1, [_block("furniture", "2 CHAPTER 1 INTRODUCTION"), _block("text", "合成正文二。")]),
        _page(
            2,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "NEXT CHAPTER"),
                _block("text", "2"),
                _block("text", "合成正文三。"),
            ],
        ),
        _page(3, [_block("furniture", "4 CHAPTER 2 NEXT CHAPTER"), _block("text", "合成正文四。")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = [
        (section["title"], section["start_page"], section["end_page"])
        for section in sections
        if section["level"] == 1
    ]

    # The opener itself is the chapter start; the later running header is not.
    assert chapters == [
        ("CHAPTER 1 INTRODUCTION", 0, 1),
        ("CHAPTER 2 NEXT CHAPTER", 2, 3),
    ]


def test_split_english_chapter_opener_rejects_a_page_number() -> None:
    """A running CHAPTER header above the page number is not a chapter opener."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("text", "42"),
        _block("heading", "INTRODUCTION"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_accepts_the_number_after_the_title() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "METHODS"),
        _block("text", "3"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) == (
        "chapter 3",
        "CHAPTER 3 METHODS",
        "methods",
    )


def test_split_english_chapter_opener_accepts_the_number_before_the_title() -> None:
    """Two-column OCR may put a designed numeral block left of the title."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "4"),
        _block("heading", "RESULTS"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) == (
        "chapter 4",
        "CHAPTER 4 RESULTS",
        "results",
    )


def test_split_english_chapter_opener_rejects_a_year() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("text", "2024"),
        _block("heading", "INTRODUCTION"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_rejects_a_trailing_year() -> None:
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("heading", "INTRODUCTION"),
        _block("text", "2024"),
    ]

    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0) is None


def test_split_english_chapter_opener_rejects_a_furniture_page_number() -> None:
    """A running page number is furniture too, so a bare numeral is not enough."""
    blocks = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "42"),
        _block("heading", "INTRODUCTION"),
    ]

    # Page 42's printed number is 42: the leading furniture numeral is the
    # page number, not a chapter number.
    assert (
        TreeCatalogBuilder._split_chapter_opener(
            blocks,
            0,
            page_index=41,
            page_numbers={41: 42},
        )
        is None
    )
    # Without a pagination model, a numeral next to the physical page number
    # is still treated as that page's number.
    assert TreeCatalogBuilder._split_chapter_opener(blocks, 0, page_index=41) is None
    # A numeral that is not the page's number keeps its chapter meaning.
    assert TreeCatalogBuilder._split_chapter_opener(
        [
            _block("furniture", "CHAPTER"),
            _block("furniture", "4"),
            _block("heading", "INTRODUCTION"),
        ],
        0,
        page_index=41,
        page_numbers={41: 42},
    ) == ("chapter 4", "CHAPTER 4 INTRODUCTION", "introduction")


def test_split_english_chapter_opener_keeps_number_equal_to_its_printed_page() -> None:
    """Chapter 1 on printed page 1 is proved by the page's ``1.1`` section."""
    before = [
        _block("furniture", "CHAPTER"),
        _block("furniture", "1"),
        _block("heading", "INTRODUCTION"),
        _block("heading", "1.1 SCOPE"),
        _block("text", "合成正文。"),
    ]
    assert TreeCatalogBuilder._split_chapter_opener(
        before,
        0,
        page_index=0,
        page_numbers={0: 1},
    ) == ("chapter 1", "CHAPTER 1 INTRODUCTION", "introduction")

    after = [
        _block("furniture", "CHAPTER"),
        _block("heading", "INTRODUCTION"),
        _block("furniture", "1"),
        _block("heading", "1.1 SCOPE"),
        _block("text", "合成正文。"),
    ]
    assert TreeCatalogBuilder._split_chapter_opener(
        after,
        0,
        page_index=0,
        page_numbers={0: 1},
    ) == ("chapter 1", "CHAPTER 1 INTRODUCTION", "introduction")


def test_split_chapter_opener_rejects_furniture_page_numbers_on_both_sides(
    tmp_path: Path,
) -> None:
    """A running page number before or after the name never starts a chapter."""
    before = [
        _page(
            index,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", str(index + 1)),
                _block("heading", "RUNNING SECTION"),
                _block("text", "合成正文。"),
            ],
        )
        for index in range(6)
    ]
    _seed_cache(tmp_path / "before", before)
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path / "before")
    assert [section for section in sections if section["level"] == 1] == []

    after = [
        _page(
            index,
            [
                _block("furniture", "CHAPTER"),
                _block("heading", "RUNNING SECTION"),
                _block("furniture", str(index + 1)),
                _block("text", "合成正文。"),
            ],
        )
        for index in range(6)
    ]
    _seed_cache(tmp_path / "after", after)
    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=5), tmp_path / "after")
    assert [section for section in sections if section["level"] == 1] == []


def test_split_chapter_opener_keeps_a_real_number_beside_running_page_numbers(
    tmp_path: Path,
) -> None:
    """Pagination on every page must not hide a real split chapter opener."""
    pages = [
        _page(index, [_block("text", "合成正文。"), _block("furniture", str(index + 1))])
        for index in range(6)
    ]
    pages.extend(
        [
            _page(
                10,
                [
                    _block("furniture", "CHAPTER"),
                    _block("furniture", "2"),
                    _block("heading", "FIRST"),
                ],
            ),
            _page(
                20,
                [
                    _block("furniture", "CHAPTER"),
                    _block("heading", "SECOND"),
                    _block("furniture", "3"),
                ],
            ),
        ]
    )
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=20), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("CHAPTER 2 FIRST", 10), ("CHAPTER 3 SECOND", 20)]


def test_a_real_chapter_opener_on_a_page_numbered_like_its_chapter(
    tmp_path: Path,
) -> None:
    """The page's ``1.1`` section proves chapter 1 on printed page 1."""
    pages = [
        _page(
            0,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", "1"),
                _block("heading", "INTRODUCTION"),
                _block("heading", "1.1 SCOPE"),
                _block("text", "合成正文。"),
            ],
        )
    ]
    pages.extend(
        _page(index, [_block("text", "合成正文。"), _block("furniture", str(index + 1))])
        for index in range(1, 6)
    )
    pages.append(
        _page(
            6,
            [
                _block("furniture", "CHAPTER"),
                _block("furniture", "2"),
                _block("heading", "NEXT"),
                _block("heading", "2.1 SCOPE"),
            ],
        )
    )
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=6), tmp_path)
    chapters = [
        (section["title"], section["start_page"]) for section in sections if section["level"] == 1
    ]

    assert chapters == [("CHAPTER 1 INTRODUCTION", 0), ("CHAPTER 2 NEXT", 6)]


def test_running_page_numbers_need_a_pagination_pattern() -> None:
    pages = [_page(index, [_block("furniture", str(index + 1))]) for index in range(8)]
    assert TreeCatalogBuilder._running_page_numbers(pages) == {
        index: index + 1 for index in range(8)
    }

    # Two openers whose numerals happen to differ from their pages are not a
    # pagination model, so they stay chapter numbers.
    sparse = [
        _page(0, [_block("furniture", "3")]),
        _page(40, [_block("furniture", "4")]),
    ]
    assert TreeCatalogBuilder._running_page_numbers(sparse) == {}


def test_repeated_chapter_number_under_a_new_part_stays(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("heading", "第一章 总论")]),
        _page(2, [_block("heading", "第二章 脏腑")]),
        _page(30, [_block("heading", "第一章 概论")]),
        _page(31, [_block("heading", "第二章 证治")]),
        _page(60, [_block("heading", "第一章 概论")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=60), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    # A new part restarts the numbering under a different title; the same
    # title under the same marker keeps its first page only.
    assert chapters == ["第一章 总论", "第二章 脏腑", "第一章 概论", "第二章 证治"]


def test_single_character_chapter_name_is_kept(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("furniture", "第四章"), _block("furniture", "树")]),
        _page(2, [_block("furniture", "第五章"), _block("furniture", "图")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=2), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    assert chapters == ["第四章 树", "第五章 图"]


def test_catalog_limit_counts_chapter_nodes_too(tmp_path: Path) -> None:
    _seed_cache(tmp_path, _toc_pages())

    sections = TreeCatalogBuilder._pdf_sections(_document(), tmp_path, limit=2)

    assert len(sections) == 2
    assert any(section["level"] == 1 for section in sections)
    assert any(section["level"] == 2 for section in sections)


def test_english_chapter_number_keeps_its_first_body_page(tmp_path: Path) -> None:
    pages = [
        _page(1, [_block("heading", "Chapter 1 First Part")]),
        _page(2, [_block("heading", "Chapter 2 Middle")]),
        _page(30, [_block("heading", "Chapter 1 Another Part")]),
        _page(31, [_block("text", "body")]),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=31), tmp_path)
    chapters = [section["title"] for section in sections if section["level"] == 1]

    assert chapters == ["Chapter 1 First Part", "Chapter 2 Middle"]


def test_chapter_style_heading_without_a_recorded_head_stays_section(
    tmp_path: Path,
) -> None:
    pages = [
        _page(
            0,
            [
                _block("heading", "目录"),
                _block("text", "第一章 甲 ..... 2"),
                _block("text", "第二章 乙 ..... 3"),
                _block("text", "第三章 丁 ..... 4"),
            ],
        ),
        _page(1, [_block("furniture", "第一章"), _block("furniture", "甲")]),
        _page(
            2,
            [
                _block("furniture", "第二章"),
                _block("furniture", "乙"),
                _block("heading", "第二章 丙"),
                _block("text", "正文。"),
            ],
        ),
        _page(
            3,
            [
                *[_block("text", f"正文{index}。") for index in range(8)],
                _block("heading", "第三章 丁"),
            ],
        ),
    ]
    _seed_cache(tmp_path, pages)

    sections = TreeCatalogBuilder._pdf_sections(_document(max_page=3), tmp_path)
    chapters = {section["title"] for section in sections if section["level"] == 1}
    section_nodes = {section["title"] for section in sections if section["level"] == 2}

    assert chapters == {"第一章 甲", "第二章 丙"}
    # Recorded chapter marker: the level-2 chapter heading goes away.
    assert "第二章 丙" not in section_nodes
    # No chapter head was recorded for it: keep the heading as a section.
    assert "第三章 丁" in section_nodes


def test_rewritten_parse_cache_rebuilds_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _patch_build(monkeypatch, tmp_path)
    _seed_cache(tmp_path, _toc_pages())
    first, _storage, _database = TreeCatalogBuilder.build(object())

    _seed_cache(
        tmp_path,
        [
            _page(0, [_block("heading", "第一章 改名后的章")]),
            _page(1, [_block("heading", "第二章 改名后的章")]),
        ],
    )
    second, _storage, _database = TreeCatalogBuilder.build(object())

    assert first[0].parse_state != second[0].parse_state
    assert "第一章 改名后的章" in {section.title for section in second[0].sections}
    assert "第一章 改名后的章" not in {section.title for section in first[0].sections}


def test_heading_cache_rereads_when_the_parse_file_mtime_changes(
    tmp_path: Path,
) -> None:
    path = _seed_cache(
        tmp_path,
        [
            _page(0, [_block("heading", "第一章 旧名")]),
            _page(1, [_block("heading", "第二章 旧名")]),
        ],
    )
    document = _document(max_page=1)
    arguments = (
        tmp_path,
        document["document_key"],
        document["source_digest"],
        document["engine"],
        document["parser_signature"],
    )

    first = TreeCatalogBuilder._cached_headings(*arguments)
    payload = {
        "source": {"file_name": "synthetic.pdf"},
        "pages": [
            _page(0, [_block("heading", "第一章 新名")]),
            _page(1, [_block("heading", "第二章 新名")]),
        ],
    }
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    second = TreeCatalogBuilder._cached_headings(*arguments)

    assert [item["title"] for item in first] == ["第一章 旧名", "第二章 旧名"]
    assert [item["title"] for item in second] == ["第一章 新名", "第二章 新名"]
