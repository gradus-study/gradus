"""When a built catalog is kept, served again, and built anew.

Two files keep it: the sampled tree of a whole library, and the complete table of
contents of each book that was opened. Every book here is synthetic.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.rag.pipelines.library_search import book_catalog, parse_signatures
from deeptutor.services.rag.pipelines.library_search.book_catalog import (
    TreeCatalogBuilder,
    TreeDocument,
    TreeSection,
)
from tests._support.parsed_pages import DIGEST
from tests._support.parsed_pages import block as _block
from tests._support.parsed_pages import document as _document
from tests._support.parsed_pages import page as _page
from tests._support.parsed_pages import seed_cache as _seed_cache
from tests._support.parsed_pages import toc_pages as _toc_pages
from tests._support.recognized_books import (
    add_book,
    printed_pdf,
    recognize,
    resource,
)
from tests.services.rag._catalog_service_support import (
    catalog_dir,
    catalogs,
    document_id,
    edit_tree,
    maybe_document_id,
    tree_file,
)

pytestmark = pytest.mark.usefixtures("explicit_account")

KEY = "synthetic.pdf"


@pytest.fixture
def library(libraries):
    return libraries.site("books")


@pytest.fixture
def book(library) -> Path:
    """One indexed book in ``library``; the value is its parsed file."""
    parsed = add_book(library, KEY, _toc_pages(), edition="1")
    library.index()
    return parsed


def _build(library) -> dict[str, TreeDocument]:
    documents, _storage = TreeCatalogBuilder.build(resource(library))
    return {document.file_name: document for document in documents}


def _open(library, key: str = KEY):
    return TreeCatalogBuilder.document_sections(resource(library), document_id(library, key))


def _kept(library, key: str = KEY):
    key_id = maybe_document_id(library, key)
    return (
        None
        if key_id is None
        else TreeCatalogBuilder.cached_document_sections(resource(library), key_id)
    )


def _titles(catalog) -> list[str]:
    return [section["title"] for section in catalog.sections]


def _tree_file(library) -> Path:
    return tree_file(library)


def _edit_tree(library, key: str, **fields: Any) -> None:
    edit_tree(library, key, **fields)


def _one_section(title: str, end_page: int) -> list[dict[str, Any]]:
    return [
        {"title": title, "start_page": 0, "end_page": end_page, "locator_kind": "page", "level": 2}
    ]


# The table of contents of one opened book


def test_document_sections_reads_only_the_requested_book(library, monkeypatch) -> None:
    """One reader request must not rebuild every book's complete catalog."""
    parsed = {
        key: add_book(library, key, [_page(0, [_block("heading", f"Chapter {key}")])])
        for key in ("first.pdf", "second.pdf")
    }
    library.add({"notes.md": "# 笔记\n\n合成正文。\n", "other.md": "# 另一份\n\n合成正文。\n"})
    library.index()
    _build(library)
    # A new process knows nothing of the parsed files; the tree stays on the disk.
    monkeypatch.setattr(TreeCatalogBuilder, "_heading_cache", {})
    opened: list[Path] = []
    read_text = Path.read_text

    def recorded(self, *args, **kwargs):
        opened.append(self)
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", recorded)

    catalog = _open(library, "second.pdf")

    assert catalog.document.document_key == document_id(library, "second.pdf")
    assert _titles(catalog) == ["Chapter second.pdf"]
    assert parsed["second.pdf"] in opened
    assert parsed["first.pdf"] not in opened
    # A text takes its sections from its own chunks, not from those of its neighbours.
    assert _titles(_open(library, "other.md")) == ["另一份"]
    assert sorted(catalogs(library)) == ["other.md", "second.pdf"]


def test_a_rejected_catalog_is_cleared_and_warned_with_counts_only(library, caplog) -> None:
    """The quality gate empties a debris catalog and warns once.

    The warning names the rule and counts; it never carries chapter text.
    """
    add_book(
        library,
        KEY,
        [
            _page(0, [_block("heading", "Chapter 1 Synthetic Topic ..... 3")]),
            _page(9, [_block("heading", "Chapter 2 Synthetic Other ..... 9")]),
            _page(40, [_block("text", "Synthetic last page.")]),
        ],
    )
    library.index()
    assert len(_build(library)[KEY].sections) == 2
    caplog.clear()

    with caplog.at_level("WARNING"):
        catalog = _open(library)

    assert catalog is not None
    assert catalog.sections == ()
    [warning] = [record for record in caplog.records if record.levelname == "WARNING"]
    message = warning.getMessage()
    assert "rule=toc_leaders" in message
    assert "chapters=2" in message
    assert "html" not in message
    assert "Synthetic" not in message
    # Neither which book it was.
    assert "synthetic" not in message


def test_document_sections_persists_and_reuses_the_complete_catalog(library, book) -> None:
    first = _open(library)

    assert first is not None
    assert _titles(first) == [
        "第一章 合成主题",
        "第一节 | 合成小节",
        "第二章 另一主题",
        "第一节 | 另一小节",
    ]
    [path] = catalogs(library).values()
    # The document key itself never becomes part of the file name.
    assert "synthetic" not in path.name

    second = _kept(library)
    assert second is not None
    assert second.sections == first.sections
    assert second.document.document_key == document_id(library, KEY)
    assert second.truncated is False

    # It is the file that answers, not another build.
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["sections"][0]["title"] = "只在文件里"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert _titles(_kept(library))[0] == "只在文件里"


def test_cached_document_freshness_does_not_read_passages(library, book, monkeypatch) -> None:
    from deeptutor.services.rag import library_search_readers

    assert _open(library) is not None
    requests: list[dict[str, Any]] = []
    client = library_search_readers.from_env()

    class RecordingClient:
        async def read(self, request):
            requests.append(request)
            return await client.read(request)

    monkeypatch.setattr(library_search_readers, "from_env", lambda: RecordingClient())

    assert _kept(library) is not None
    assert sum(request["kind"] == "document_passages" for request in requests) == 0


def test_inventory_digest_change_misses_the_document_catalog(library, book, monkeypatch) -> None:
    assert _open(library) is not None
    original = book_catalog.read_document_inventory

    def changed(directory):
        return [
            {
                **item,
                "versions": [
                    {**item["versions"][0], "source_digest": "a-different-synthetic-digest"}
                ],
            }
            for item in original(directory)
        ]

    monkeypatch.setattr(book_catalog, "read_document_inventory", changed)

    assert _kept(library) is None


def test_a_persisted_catalog_is_never_served_to_another_library(
    libraries, library, book, make_user
) -> None:
    """The same document key in a library of the same name must not share a file."""
    student = make_user("student")
    other = libraries.own(student.id, library.name)
    assert _open(library) is not None
    assert _kept(library) is not None

    # The second library has no index for this document, so it must not read
    # the first library's file even though the document key is identical.
    assert _kept(other) is None

    with account_context(student.id):
        add_book(other, KEY, [_page(0, [_block("heading", "自己的章节")])], edition="own")
        other.index()
        assert _kept(other) is None
        assert _titles(_open(other)) == ["自己的章节"]
    assert "第一章 合成主题" in _titles(_kept(library))


def test_a_replaced_book_is_not_answered_from_the_catalog_of_the_old_one(library, book) -> None:
    """The new file takes the same key in the same index, beside the kept catalog."""
    folder = catalog_dir(library)
    assert "第一章 合成主题" in _titles(_open(library))
    [path] = catalogs(library).values()

    def swap(edition: str) -> None:
        pages = {"1": _toc_pages(), "2": [_page(0, [_block("heading", "换过的章节")])]}
        add_book(library, KEY, pages[edition], edition=edition)
        library.index()

    swap("2")
    assert catalog_dir(library) == folder
    assert path.exists()
    assert _kept(library) is None

    # It goes by the content: with the first file back, the kept catalog is right again.
    swap("1")
    assert "第一章 合成主题" in _titles(_kept(library))

    swap("2")
    assert _titles(_open(library)) == ["换过的章节"]
    assert _titles(_kept(library)) == ["换过的章节"]
    assert catalogs(library) == {KEY: path}


def test_a_replaced_text_is_not_answered_from_the_catalog_of_the_old_one(library) -> None:
    """A text has no parsed file whose change would show: only its content tells."""
    library.add({"guide.md": "# 旧的小节\n\n合成正文。\n"})
    library.index()
    assert _titles(_open(library, "guide.md")) == ["旧的小节"]

    library.add({"guide.md": "# 换过的小节\n\n合成正文。\n"})
    library.index()

    assert _kept(library, "guide.md") is None
    assert _titles(_open(library, "guide.md")) == ["换过的小节"]


def test_document_catalog_is_stale_when_any_freshness_input_changes(
    library, book, monkeypatch
) -> None:
    assert _open(library) is not None
    assert _kept(library) is not None

    # A rule/version bump invalidates the persisted list.
    version = book_catalog._CATALOG_RULE_VERSION
    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", version + 1)
    assert _kept(library) is None
    monkeypatch.setattr(book_catalog, "_CATALOG_RULE_VERSION", version)
    assert _kept(library) is not None

    # The parser signature used by the index changed.
    parse_dir = book_catalog.TreeCatalogBuilder._parse_storage_dir(library.folder)
    records = parse_signatures.read_parse_signatures(parse_dir)
    key = document_id(library, KEY)
    changed = {key: {**records[key], "parser_signature": "another-sig"}}
    parse_signatures.write_parse_signatures(parse_dir, changed)
    assert _kept(library) is None
    parse_signatures.write_parse_signatures(parse_dir, records)
    assert _kept(library) is not None

    # The index does not say any more which parser it used.
    (parse_dir / parse_signatures.PARSE_SIGNATURES_FILENAME).unlink()
    assert _kept(library) is None
    parse_signatures.write_parse_signatures(parse_dir, records)
    assert _kept(library) is not None

    # A rewritten parse cache changes ``_parse_state``.
    stat = book.stat()
    os.utime(book, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    assert _kept(library) is None


def test_a_corrupt_document_catalog_is_rebuilt(library, book) -> None:
    first = _open(library)
    assert first is not None
    [path] = catalogs(library).values()
    path.write_text("{not json", encoding="utf-8")

    assert _kept(library) is None
    rebuilt = _open(library)

    assert rebuilt is not None
    assert rebuilt.sections == first.sections
    assert json.loads(path.read_text(encoding="utf-8"))["sections"] == list(first.sections)


def test_forgetting_a_document_removes_its_persisted_catalog(library, book) -> None:
    assert _open(library) is not None
    [path] = catalogs(library).values()

    TreeCatalogBuilder.forget_document_catalog(resource(library), document_id(library, KEY))

    assert not path.exists()
    assert _kept(library) is None


def test_a_truncated_document_catalog_keeps_its_flag_when_reused(
    library, book, monkeypatch
) -> None:
    monkeypatch.setattr(book_catalog, "_MAX_DOCUMENT_SECTIONS", 3)

    first = _open(library)

    assert first is not None
    assert first.truncated is True
    assert len(first.sections) == 3
    cached = _kept(library)
    assert cached is not None
    assert cached.truncated is True
    assert cached.sections == first.sections


# The tree of a whole library


def test_whole_book_fallback_is_not_cached_after_headings_arrive(library) -> None:
    library.add({KEY: printed_pdf("one", "two", "three", "four", "five", "six")})
    library.index()

    before = _build(library)[KEY]

    assert before.sections == (TreeSection(KEY, 0, 5, "page", 2),)
    assert before.parse_state == {"file": "", "size": 0, "mtime_ns": 0}

    recognize(library, KEY, _toc_pages())
    after = _build(library)[KEY]

    titles = [section.title for section in after.sections]
    assert len(titles) > 1
    assert "第一章 合成主题" in titles
    assert after.parse_state is not None
    assert after.parse_state["file"] == "ovisocr@3.json"


def test_unchanged_missing_parse_cache_reuses_the_catalog(library, book) -> None:
    book.unlink()
    first = _build(library)[KEY]
    assert _build(library)[KEY] == first
    assert first.parse_state == {"file": "", "size": 0, "mtime_ns": 0}

    _edit_tree(library, KEY, sections=_one_section("只在文件里", 5))
    second = _build(library)[KEY]

    assert second.sections == (TreeSection("只在文件里", 0, 5, "page", 2),)
    assert second.parse_state == first.parse_state


def test_markdown_document_has_no_parse_state_and_is_reused(library) -> None:
    library.add({"guide.md": "# 合成小节\n\n合成正文。\n"})
    library.index()
    first = _build(library)["guide.md"]
    assert _build(library)["guide.md"] == first
    assert first.parse_state is None

    _edit_tree(library, "guide.md", sections=_one_section("只在文件里", 0))
    second = _build(library)["guide.md"]

    assert [section.title for section in second.sections] == ["只在文件里"]
    assert second.parse_state is None


@pytest.mark.parametrize("missing", ["parse_state", "rule_version"])
def test_catalog_without_parse_state_is_rebuilt(library, book, missing) -> None:
    """A tree of an earlier release says less of how it was built."""
    built = _build(library)[KEY]
    _edit_tree(library, KEY, sections=_one_section("stale", 5))
    assert [section.title for section in _build(library)[KEY].sections] == ["stale"]

    payload = json.loads(_tree_file(library).read_text(encoding="utf-8"))
    if missing == "parse_state":
        del payload["documents"][0]["parse_state"]
    else:
        payload["rule_version"] = 1
    _tree_file(library).write_text(json.dumps(payload), encoding="utf-8")

    assert _build(library)[KEY] == built


#: What a damaged parser result could claim of a book whose only text is on page index 9.
CLAIMED = [
    {"title": "inside", "start_page": 9, "end_page": 9, "locator_kind": "page"},
    {"title": "past the end", "start_page": 20, "end_page": 30, "locator_kind": "page"},
    {"title": "straddles", "start_page": 0, "end_page": 40, "level": 7},
    {"title": "  ", "start_page": 9, "end_page": 9, "locator_kind": "page"},
]


def test_out_of_range_sections_round_trip_to_a_cache_hit(library, monkeypatch) -> None:
    """What ``build`` writes is exactly what the next ``build`` accepts."""
    add_book(library, "narrow.pdf", [_page(9, [_block("text", "合成正文。")])])
    add_book(library, "good.pdf", [_page(i, [_block("text", f"正文 {i}")]) for i in range(6)])
    library.index()
    calls: list[str] = []

    # The real one keeps to the pages of the book, so only a stand-in goes past them.
    def sections(cls, document, cache_root, **_kwargs):
        calls.append(str(document["document_key"]))
        return CLAIMED

    monkeypatch.setattr(TreeCatalogBuilder, "_pdf_sections", classmethod(sections))

    first = _build(library)
    written = _tree_file(library).stat().st_mtime_ns
    payload = json.loads(_tree_file(library).read_text(encoding="utf-8"))
    assert len(TreeCatalogBuilder._deserialize(payload)) == 2

    second = _build(library)

    assert sorted(calls) == sorted(
        [document_id(library, "good.pdf"), document_id(library, "narrow.pdf")]
    )
    assert _tree_file(library).stat().st_mtime_ns == written
    assert first == second
    narrow = second["narrow.pdf"]
    assert (narrow.min_page, narrow.max_page) == (9, 9)
    assert narrow.sections == (
        TreeSection("inside", 9, 9, "page", 2),
        TreeSection("straddles", 9, 9, "page", 2),
    )


@pytest.mark.parametrize(
    ("pages", "claimed", "repaired"),
    [
        (
            (9, 3),
            CLAIMED,
            (TreeSection("inside", 9, 9, "page", 2), TreeSection("straddles", 9, 9, "page", 2)),
        ),
        (
            (4, 2),
            [{"title": "gone", "start_page": 50, "end_page": 60, "locator_kind": "page"}],
            (TreeSection(KEY, 4, 4, "page", 2),),
        ),
    ],
    ids=["some sections left", "no section left"],
)
def test_an_inverted_page_range_is_repaired(pages, claimed, repaired) -> None:
    """No index of today holds one, so the repair is asked directly."""
    first, last = pages

    fixed = TreeCatalogBuilder._repaired_document(
        _document(min_page=first, max_page=last), claimed, parse_state=None
    )

    assert (fixed.min_page, fixed.max_page) == (first, first)
    assert fixed.sections == repaired


def test_a_document_with_no_valid_section_gets_the_whole_book_section(library, monkeypatch) -> None:
    add_book(library, KEY, [_page(4, [_block("text", "合成正文。")])])
    library.index()
    claimed = [{"title": "gone", "start_page": 50, "end_page": 60, "locator_kind": "page"}]
    # As above: the real one keeps to the pages of the book.
    monkeypatch.setattr(
        TreeCatalogBuilder, "_pdf_sections", classmethod(lambda cls, *_args, **_kwargs: claimed)
    )

    document = _build(library)[KEY]

    assert document.sections == (TreeSection(KEY, 4, 4, "page", 2),)
    assert TreeCatalogBuilder._is_whole_book_fallback(document)


def test_one_invalid_cached_document_only_rebuilds_that_document(library) -> None:
    for key in ("a.pdf", "b.pdf"):
        add_book(library, key, [_page(0, [_block("heading", f"章节 {key}")])])
    library.index()
    _build(library)
    _edit_tree(library, "a.pdf", sections=_one_section("只在文件里", 0))
    _edit_tree(library, "b.pdf", max_page=-1)  # legacy file with one inverted book

    rebuilt = _build(library)

    assert {key: [s.title for s in rebuilt[key].sections] for key in rebuilt} == {
        "a.pdf": ["只在文件里"],
        "b.pdf": ["章节 b.pdf"],
    }
    assert list(rebuilt) == ["a.pdf", "b.pdf"]
    written = _tree_file(library).stat().st_mtime_ns
    assert _build(library) == rebuilt
    assert _tree_file(library).stat().st_mtime_ns == written


# The parsed file behind it


def test_rewritten_parse_cache_rebuilds_the_catalog(library, book) -> None:
    first = _build(library)[KEY]

    recognize(
        library,
        KEY,
        [
            _page(0, [_block("heading", "第一章 改名后的章")]),
            _page(1, [_block("heading", "第二章 改名后的章")]),
        ],
    )
    second = _build(library)[KEY]

    assert first.parse_state != second.parse_state
    assert "第一章 改名后的章" in {section.title for section in second.sections}
    assert "第一章 改名后的章" not in {section.title for section in first.sections}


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
