# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from deeptutor.services.rag.tm_blocks import (
    AdapterSource,
    LegacyDocumentAdapter,
    MarkdownBlockAdapter,
    PageTextBuilder,
)


def _source(path: Path, parsed: object) -> AdapterSource:
    return AdapterSource(
        path=path,
        kb_dir=path.parent.parent,
        document_key=path.name,
        source_digest="b" * 64,
        parsed=parsed,
    )


def test_markdown_sections_have_titles_and_downstream_section_locator(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "guide.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "# Introduction\n\nAlpha.\n\n## Detail\n\nGamma.\n",
        encoding="utf-8",
    )
    document = MarkdownBlockAdapter().convert(
        _source(
            path,
            SimpleNamespace(
                markdown=path.read_text(encoding="utf-8"),
                parser_signature="markdown-test",
                engine="markdown",
            ),
        )
    )
    assert document.locator_kind == "section"
    assert document.page_count is None
    assert all(page.section_title for page in document.pages)
    pages = PageTextBuilder(path, document_key="guide.md").build(document)
    assert [page.metadata["section"] for page in pages] == [
        "Introduction",
        "Detail",
    ]
    assert all(page.metadata["locator_kind"] == "section" for page in pages)
    assert all("page_index" not in page.metadata for page in pages)
    assert all("page" not in page.metadata for page in pages)
    assert pages[0].text == document.pages[0].blocks[0].text
    block_ids = [
        block.block_id for page in document.pages for block in page.blocks
    ]
    assert block_ids == ["p0-b0", "p1-b0"]
    assert len(block_ids) == len(set(block_ids))


def test_legacy_loader_documents_remain_individual_page_documents(
    tmp_path: Path,
) -> None:
    path = tmp_path / "raw" / "legacy.pdf"
    parsed = SimpleNamespace(
        documents=[
            SimpleNamespace(
                text=text,
                metadata={
                    "file_name": path.name,
                    "document_key": path.name,
                    "source_digest": "c" * 64,
                    "source_schema_version": 1,
                    "page_index": 2,
                    "page": 3,
                    "page_label": "3",
                    "page_status": "searchable",
                    "parse_engine": "legacy",
                },
            )
            for text in ("first", "second")
        ]
    )
    document = LegacyDocumentAdapter().convert(_source(path, parsed))
    pages = PageTextBuilder(path, document_key=path.name).build(document)
    assert [page.text for page in pages] == ["first", "second"]
    assert all(page.metadata["page_index"] == 2 for page in pages)
    assert [page.block_spans[0][0] for page in pages] == ["p2-b0", "p2-b1"]
    block_ids = [
        block.block_id for page in document.pages for block in page.blocks
    ]
    assert block_ids == ["p2-b0", "p2-b1"]
    assert len(block_ids) == len(set(block_ids))


def test_legacy_non_searchable_page_does_not_become_a_chunk(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "scan.pdf"
    parsed = SimpleNamespace(
        documents=[
            SimpleNamespace(
                text="[Unsearchable PDF page 1]",
                metadata={
                    "file_name": path.name,
                    "document_key": path.name,
                    "source_digest": "d" * 64,
                    "source_schema_version": 1,
                    "page_index": 0,
                    "page": 1,
                    "page_status": "needs_ocr",
                },
            )
        ]
    )
    document = LegacyDocumentAdapter().convert(_source(path, parsed))
    pages = PageTextBuilder(path, document_key=path.name).build(document)
    assert pages[0].text == ""
    assert pages[0].metadata["page_status"] == "needs_ocr"
    assert document.pages[0].blocks == []
