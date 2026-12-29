# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest

from deeptutor.knowledge.add_documents import (
    DocumentAdder,
    RawDocumentRemoval,
    add_documents,
    remove_raw_document,
)
from deeptutor.services.rag.service import RAGService
from tests._support.library_seed import seed_library


def test_document_adder_reads_provider_from_kb_config_when_metadata_missing(
    tmp_path: Path,
) -> None:
    kb_dir = tmp_path / "fts-kb"
    (kb_dir / "raw").mkdir(parents=True)
    (tmp_path / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"fts-kb": {"path": "fts-kb", "rag_provider": "library_search"}}}
        ),
        encoding="utf-8",
    )

    adder = DocumentAdder(kb_name="fts-kb", base_dir=str(tmp_path))

    assert adder.rag_provider == "library_search"


def test_document_adder_preserves_explicit_bound_provider(tmp_path: Path) -> None:
    kb_dir = tmp_path / "fts-kb"
    (kb_dir / "raw").mkdir(parents=True)

    adder = DocumentAdder(
        kb_name="fts-kb",
        base_dir=str(tmp_path),
        rag_provider="library_search",
    )

    assert adder.rag_provider == "library_search"


def test_add_documents_rejects_a_service_reported_broken_library(
    tmp_path: Path, library_search
) -> None:
    kb_dir = tmp_path / "kb"
    label = library_search.fresh_label()
    seed_library(kb_dir, label, {"one.txt": "synthetic passage"})
    database = Path(library_search.environment["LIBRARY_SEARCH_DATA_DIR"]) / f"{label}.sqlite3"
    with closing(sqlite3.connect(database)) as connection:
        connection.execute("DROP TABLE chunks")
        connection.commit()

    class MustNotAdd:
        async def add_documents(self, *_args, **_kwargs):
            raise AssertionError("an unusable library must be rejected before writing")

    service = RAGService(kb_base_dir=str(tmp_path), provider="library_search")
    service._pipelines["library_search"] = MustNotAdd()
    with pytest.raises(ValueError, match="reindex required: .*vector_index_corrupt"):
        asyncio.run(service.add_documents("kb", []))


@pytest.mark.asyncio
async def test_document_adder_captures_and_revalidates_its_owner(tmp_path, make_user, monkeypatch):
    from deeptutor.access import Unauthenticated
    from deeptutor.access.account import account_context, get_current_user
    from deeptutor.knowledge.add_documents import DocumentIndexResult
    from deeptutor.multi_user.identity import delete_user
    from deeptutor.services.workspace import get_content_workspace_service
    from deeptutor.services.workspace.context import current_workspace_id, workspace_context

    owner = make_user("index-owner")
    other = make_user("other-account")
    kb_dir = tmp_path / "owned-kb"
    kb_dir.mkdir()
    with account_context(owner.id):
        workspace_id = get_content_workspace_service().create_workspace("Indexing")["workspace_id"]
        with workspace_context(workspace_id):
            adder = DocumentAdder("owned-kb", str(tmp_path), rag_provider="library_search")
    seen = []

    async def index(files):
        seen.append((get_current_user().id, current_workspace_id()))
        return DocumentIndexResult(processed_files=files, failures=[])

    monkeypatch.setattr(adder, "_process_new_documents", index)
    with account_context(other.id), workspace_context():
        await adder.process_new_documents([])
        assert get_current_user().id == other.id
        assert current_workspace_id() == ""
        delete_user(owner.username)
        with pytest.raises(Unauthenticated):
            await adder.process_new_documents([])
    assert seen == [(owner.id, workspace_id)]


def test_document_adder_allows_empty_library_search_kb_to_bootstrap(tmp_path: Path) -> None:
    """Create-then-upload (no files at create time) must not look uninitialized."""
    (tmp_path / "Medicine").mkdir()

    adder = DocumentAdder(
        kb_name="Medicine",
        base_dir=str(tmp_path),
        rag_provider="library_search",
    )

    assert adder.rag_provider == "library_search"
    assert adder.raw_dir.is_dir()


def test_document_adder_unwritable_kb_is_not_reported_as_uninitialized(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir = tmp_path / "Medicine"
    kb_dir.mkdir()
    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.ensure_data_volume_writable",
        lambda _path: (_ for _ in ()).throw(
            PermissionError(
                "Data directory is not writable by the running process "
                "(euid=1000, egid=1000): /app/data/knowledge_bases/Medicine "
                "is uid=99 gid=100 mode=0755."
            )
        ),
    )

    with pytest.raises(PermissionError, match="not writable") as caught:
        DocumentAdder(kb_name="Medicine", base_dir=str(tmp_path), rag_provider="library_search")

    assert "not initialized" not in str(caught.value)


def test_remove_raw_document_deletes_file_and_hash_without_index(
    tmp_path: Path,
) -> None:
    # Deliberately NO provider index: an error-state KB may have none, yet its
    # raw files must stay removable (DocumentAdder would refuse to construct).
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    doc = raw_dir / "big.pdf"
    doc.write_text("x", encoding="utf-8")
    (kb_dir / "metadata.json").write_text(
        json.dumps({"file_hashes": {"big.pdf": "deadbeef"}, "keep": True}),
        encoding="utf-8",
    )

    removal = remove_raw_document(kb_dir, doc)

    assert removal == RawDocumentRemoval(rel_path="big.pdf", was_indexed=True)
    assert not doc.exists()
    metadata = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert metadata["file_hashes"] == {}
    assert metadata["keep"] is True  # unrelated metadata is preserved


def test_remove_raw_document_reports_unindexed_file(tmp_path: Path) -> None:
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    doc = raw_dir / "never_indexed.pdf"
    doc.write_text("x", encoding="utf-8")
    # No metadata.json at all — the file failed before any hash was recorded.

    removal = remove_raw_document(kb_dir, doc)

    assert removal.rel_path == "never_indexed.pdf"
    assert removal.was_indexed is False
    assert not doc.exists()


def test_remove_raw_document_uses_relative_key_for_nested_file(
    tmp_path: Path,
) -> None:
    kb_dir = tmp_path / "kb"
    nested = kb_dir / "raw" / "papers" / "2024"
    nested.mkdir(parents=True)
    doc = nested / "a.pdf"
    doc.write_text("x", encoding="utf-8")
    (kb_dir / "metadata.json").write_text(
        json.dumps({"file_hashes": {"papers/2024/a.pdf": "hash", "other.pdf": "keep"}}),
        encoding="utf-8",
    )

    removal = remove_raw_document(kb_dir, doc)

    assert removal.was_indexed is True
    assert removal.rel_path == "papers/2024/a.pdf"
    remaining = json.loads((kb_dir / "metadata.json").read_text(encoding="utf-8"))
    assert remaining["file_hashes"] == {"other.pdf": "keep"}
