# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio
from collections.abc import Callable
import json
from pathlib import Path

import pytest

from deeptutor.knowledge.add_documents import (
    DocumentAdder,
    RawDocumentRemoval,
    add_documents,
    remove_raw_document,
)
from deeptutor.services.rag.index_probe import require_index_for_adding
from tests.rag_fixtures import seed_ready_fts


def _write_provider_version(kb_dir: Path, provider: str) -> None:
    version_dir = kb_dir / "version-1"
    version_dir.mkdir(parents=True)
    if provider == "graphrag":
        output_dir = version_dir / "output"
        output_dir.mkdir()
        (output_dir / "entities.parquet").write_bytes(b"placeholder")
    elif provider == "lightrag":
        (version_dir / "kv_store_doc_status.json").write_text(
            json.dumps({"doc": {"status": "processed", "chunks_list": ["chunk"]}}),
            encoding="utf-8",
        )
    else:
        (version_dir / "docstore.json").write_text("{}", encoding="utf-8")
        (version_dir / "index_store.json").write_text("{}", encoding="utf-8")
    meta = {"provider": provider, "signature": provider, "version": "version-1"}
    if provider == "lightrag":
        meta.update(
            {
                "lightrag_adapter_schema": 2,
                "parser_bridge_schema": 1,
                "state": "published",
            }
        )
    (version_dir / "meta.json").write_text(
        json.dumps(meta),
        encoding="utf-8",
    )
    if provider == "cheap_first":
        seed_ready_fts(version_dir)


def test_document_adder_reads_provider_from_kb_config_when_metadata_missing(
    tmp_path: Path,
) -> None:
    kb_dir = tmp_path / "graph-kb"
    (kb_dir / "raw").mkdir(parents=True)
    _write_provider_version(kb_dir, "graphrag")
    (tmp_path / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {"graph-kb": {"path": "graph-kb", "rag_provider": "graphrag"}}}
        ),
        encoding="utf-8",
    )

    adder = DocumentAdder(kb_name="graph-kb", base_dir=str(tmp_path))

    assert adder.rag_provider == "graphrag"


def test_document_adder_preserves_explicit_bound_provider(tmp_path: Path) -> None:
    kb_dir = tmp_path / "graph-kb"
    (kb_dir / "raw").mkdir(parents=True)
    _write_provider_version(kb_dir, "graphrag")

    adder = DocumentAdder(
        kb_name="graph-kb",
        base_dir=str(tmp_path),
        rag_provider="graphrag",
    )

    assert adder.rag_provider == "graphrag"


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
            adder = DocumentAdder("owned-kb", str(tmp_path), rag_provider="tm_fts")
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


@pytest.mark.parametrize("provider", ["cheap_first", "lightrag"])
def test_document_adder_allows_empty_kb_to_bootstrap(monkeypatch, tmp_path: Path, provider) -> None:
    from deeptutor.services import config
    from deeptutor.services.llm.config import LLMConfig
    from deeptutor.services.rag.pipelines.lightrag import roles

    monkeypatch.setattr(
        config,
        "load_lightrag_settings",
        lambda: {
            "version": 2,
            "role_models": {"base": {"profile_id": "fixture", "model_id": "fixture"}},
        },
    )
    monkeypatch.setattr(
        roles,
        "resolve_selection",
        lambda *_args, **_kwargs: LLMConfig(
            model="fixture", binding="openai", api_key="offline-fixture"
        ),
    )
    from deeptutor.services.embedding.config import EmbeddingConfig

    monkeypatch.setattr(
        "deeptutor.services.embedding.get_embedding_config",
        lambda: EmbeddingConfig(
            model="embed-fixture", api_key="fake", dim=3, base_url="https://embed.test"
        ),
    )
    (tmp_path / "empty-kb").mkdir()

    adder = DocumentAdder(
        kb_name="empty-kb",
        base_dir=str(tmp_path),
        rag_provider=provider,
    )

    assert adder.rag_provider == provider
    assert adder.raw_dir.is_dir()
    if provider == "lightrag":
        assert adder.accepted_indexing_snapshot.extract.config.model == "fixture"
        assert adder.accepted_indexing_snapshot.vlm is None


def test_adding_rejects_unready_existing_version(tmp_path: Path) -> None:
    kb_dir = tmp_path / "kb"
    kb_dir.mkdir()
    version_dir = kb_dir / "version-1"
    version_dir.mkdir()
    (version_dir / "docstore.json").write_text("{}", encoding="utf-8")
    (version_dir / "meta.json").write_text(
        json.dumps({"provider": "cheap_first", "signature": "sig", "version": "version-1"}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="reindex required"):
        require_index_for_adding(kb_dir, "cheap_first")


def test_document_adder_allows_empty_cheap_first_kb_to_bootstrap(tmp_path: Path) -> None:
    """Create-then-upload (no files at create time) must not look uninitialized."""
    (tmp_path / "Medicine").mkdir()

    adder = DocumentAdder(
        kb_name="Medicine",
        base_dir=str(tmp_path),
        rag_provider="cheap_first",
    )

    assert adder.rag_provider == "cheap_first"
    assert adder.raw_dir.is_dir()


@pytest.mark.parametrize("provider", ["graphrag"])
def test_empty_provider_kb_bootstraps_on_first_upload(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    kb_dir = tmp_path / "empty"
    (kb_dir / "raw").mkdir(parents=True)
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.register_knowledge_base("empty")
    manager.config["knowledge_bases"]["empty"]["rag_provider"] = provider
    manager._save_config()
    manager.update_kb_status(name="empty", status="ready")
    assert manager.get_info("empty")["status"] == "ready"

    doc = tmp_path / "lesson.md"
    doc.write_text("Lesson", encoding="utf-8")
    initialized: list[tuple[str, list[str]]] = []

    class FakeRagService:
        def __init__(self, *, kb_base_dir: str) -> None:
            assert kb_base_dir == str(tmp_path)

        async def initialize(
            self,
            *,
            kb_name: str,
            file_paths: list[str],
            indexed_file_callback: Callable[[list[str]], None],
        ) -> bool:
            initialized.append((kb_name, file_paths))
            indexed_file_callback(file_paths)
            return True

        def _resolve_provider(self, _kb_name: str) -> str:
            return provider

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", FakeRagService)

    assert asyncio.run(add_documents("empty", [str(doc)], base_dir=str(tmp_path))) == 1
    assert initialized == [("empty", [str(doc)])]
    assert KnowledgeBaseManager(base_dir=str(tmp_path)).get_info("empty")["status"] == "ready"


def test_unready_index_reports_probe_summary(tmp_path: Path) -> None:
    kb_dir = tmp_path / "kb"
    (kb_dir / "raw").mkdir(parents=True)
    version = kb_dir / "version-1"
    version.mkdir()
    (version / "meta.json").write_text(
        '{"provider": "cheap_first", "signature": "sig", "version": "version-1"}',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="no ready cheap_first index") as caught:
        require_index_for_adding(kb_dir, "cheap_first")

    assert "not initialized" not in str(caught.value)
    assert "Index version is not published and ready." in str(caught.value)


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
        DocumentAdder(kb_name="Medicine", base_dir=str(tmp_path), rag_provider="cheap_first")

    assert "not initialized" not in str(caught.value)


def test_empty_kb_bootstrap_hashes_only_files_confirmed_by_index(
    monkeypatch, tmp_path: Path
) -> None:
    from deeptutor.knowledge import add_documents as add_module

    raw_dir = tmp_path / "kb" / "raw"
    raw_dir.mkdir(parents=True)
    indexed = raw_dir / "indexed.txt"
    skipped = raw_dir / "skipped.txt"
    indexed.write_text("searchable", encoding="utf-8")
    skipped.write_text("", encoding="utf-8")

    class PartialIndexService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def initialize(self, *_args, **kwargs) -> bool:
            kwargs["indexed_file_callback"]([str(indexed)])
            return True

        def _resolve_provider(self, _name: str) -> str:
            return "cheap_first"

    statuses: list[dict] = []
    manager = type(
        "Manager", (), {"update_kb_status": lambda _self, **kwargs: statuses.append(kwargs)}
    )()
    monkeypatch.setattr(add_module, "RAGService", PartialIndexService)

    count = asyncio.run(
        add_module._bootstrap_index_from_files(
            "kb", [str(indexed), str(skipped)], str(tmp_path), manager
        )
    )

    metadata = json.loads((tmp_path / "kb" / "metadata.json").read_text(encoding="utf-8"))
    assert count == 1
    assert set(metadata["file_hashes"]) == {"indexed.txt"}
    assert metadata["last_indexed_count"] == 1
    assert statuses[-1]["progress"]["indexed_count"] == 1


def test_process_new_documents_returns_failures_without_marking_processed(
    monkeypatch, tmp_path: Path
) -> None:
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_provider_version(kb_dir, "cheap_first")
    doc = raw_dir / "bad.txt"
    doc.write_text("hello", encoding="utf-8")

    class _FailingRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            raise RuntimeError("provider exploded")

    monkeypatch.setattr(
        "deeptutor.knowledge.add_documents.RAGService",
        _FailingRagService,
    )

    adder = DocumentAdder(kb_name="kb", base_dir=str(tmp_path))
    result = asyncio.run(adder.process_new_documents([doc]))

    assert result.processed_files == []
    assert result.failed_count == 1
    assert "provider exploded" in result.failure_summary()
    assert adder.get_ingested_hashes() == {}


def test_lightrag_hash_bookkeeping_failure_does_not_deny_published_success(
    monkeypatch, tmp_path: Path
) -> None:
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_provider_version(kb_dir, "lightrag")
    doc = raw_dir / "published.txt"
    doc.write_text("hello", encoding="utf-8")

    class _SuccessfulRagService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs) -> bool:
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _SuccessfulRagService)
    adder = DocumentAdder(
        kb_name="kb",
        base_dir=str(tmp_path),
        rag_provider="lightrag",
        accepted_indexing_snapshot=object(),
    )
    monkeypatch.setattr(
        adder,
        "_record_successful_hash",
        lambda _path: (_ for _ in ()).throw(OSError("metadata unavailable")),
    )

    result = asyncio.run(adder.process_new_documents([doc]))

    assert result.processed_files == [doc]
    assert result.failures == []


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


@pytest.mark.parametrize("storage", ["version-1"])
def test_empty_bootstrap_does_not_replace_broken_existing_index(tmp_path, storage):
    kb_dir = tmp_path / "kb"
    (kb_dir / storage).mkdir(parents=True)
    with pytest.raises(ValueError, match="reindex|not initialized"):
        require_index_for_adding(kb_dir, "cheap_first")


def _cheap_first_adder(tmp_path: Path, names: list[str]) -> tuple[DocumentAdder, list[Path]]:
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_provider_version(kb_dir, "cheap_first")
    files = []
    for name in names:
        path = raw_dir / name
        path.write_text(name, encoding="utf-8")
        files.append(path)
    return DocumentAdder(kb_name="kb", base_dir=str(tmp_path), rag_provider="cheap_first"), files


def test_cheap_first_indexes_a_folder_batch_in_one_publish(monkeypatch, tmp_path: Path) -> None:
    adder, files = _cheap_first_adder(tmp_path, ["a.txt", "b.txt"])
    calls: list[list[str]] = []

    class _BatchService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, _kb_name, file_paths, **kwargs):
            calls.append(list(file_paths))
            kwargs["indexed_file_callback"](file_paths)
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _BatchService)

    result = asyncio.run(adder.process_new_documents(files))

    assert calls == [[str(path) for path in files]]
    assert result.processed_files == files
    assert result.failures == []
    assert set(adder.get_ingested_hashes()) == {"a.txt", "b.txt"}


def test_cheap_first_batch_reports_files_the_provider_skipped(monkeypatch, tmp_path: Path) -> None:
    adder, files = _cheap_first_adder(tmp_path, ["kept.txt", "skipped.txt"])

    class _PartialService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, _kb_name, file_paths, **kwargs):
            kwargs["indexed_file_callback"](file_paths[:1])
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _PartialService)

    result = asyncio.run(adder.process_new_documents(files))

    assert result.processed_files == [files[0]]
    assert result.failed_count == 1
    assert "skipped" in result.failure_summary()
    assert set(adder.get_ingested_hashes()) == {"kept.txt"}


def test_cheap_first_batch_failure_retries_one_file_at_a_time(monkeypatch, tmp_path: Path) -> None:
    adder, files = _cheap_first_adder(tmp_path, ["a.txt", "b.txt"])
    calls: list[list[str]] = []

    class _FallbackService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, _kb_name, file_paths, **_kwargs):
            calls.append(list(file_paths))
            if len(file_paths) > 1:
                raise RuntimeError("batch exploded")
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _FallbackService)

    result = asyncio.run(adder.process_new_documents(files))

    assert calls == [[str(path) for path in files], [str(files[0])], [str(files[1])]]
    assert result.processed_files == files
    assert result.failures == []


def test_cheap_first_batch_permission_error_is_not_retried(monkeypatch, tmp_path: Path) -> None:
    from deeptutor.services.setup.data_volume import DataVolumePermissionError

    adder, files = _cheap_first_adder(tmp_path, ["a.txt", "b.txt"])
    calls: list[int] = []

    class _DeniedService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, *_args, **_kwargs):
            calls.append(1)
            raise PermissionError("denied")

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _DeniedService)

    with pytest.raises(DataVolumePermissionError):
        asyncio.run(adder.process_new_documents(files))
    assert calls == [1]


def test_non_cheap_first_provider_still_indexes_one_file_per_call(
    monkeypatch, tmp_path: Path
) -> None:
    kb_dir = tmp_path / "kb"
    raw_dir = kb_dir / "raw"
    raw_dir.mkdir(parents=True)
    _write_provider_version(kb_dir, "graphrag")
    files = []
    for name in ("a.txt", "b.txt"):
        path = raw_dir / name
        path.write_text(name, encoding="utf-8")
        files.append(path)
    calls: list[list[str]] = []

    class _PerFileService:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        async def add_documents(self, _kb_name, file_paths, **_kwargs):
            calls.append(list(file_paths))
            return True

    monkeypatch.setattr("deeptutor.knowledge.add_documents.RAGService", _PerFileService)
    adder = DocumentAdder(kb_name="kb", base_dir=str(tmp_path), rag_provider="graphrag")

    result = asyncio.run(adder.process_new_documents(files))

    assert calls == [[str(files[0])], [str(files[1])]]
    assert result.processed_files == files


@pytest.mark.parametrize("provider", ["cheap_first", "tm_fts"])
def test_empty_fts_kb_bootstraps_version_1_and_is_searchable(tmp_path: Path, provider: str) -> None:
    from deeptutor.services.rag.pipelines.tm_fts.pipeline import TmFtsPipeline

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir(parents=True)
    (kb_dir / "metadata.json").write_text(
        json.dumps({"rag_provider": provider, "parse_policy": "cache_only"}),
        encoding="utf-8",
    )

    doc = tmp_path / "synthetic_chapter.md"
    doc.write_text(
        "# Linear Algebra\n\nEigenvalues and eigenvectors characterize linear transformations.\n",
        encoding="utf-8",
    )

    adder = DocumentAdder(kb_name="kb", base_dir=str(tmp_path), rag_provider=provider)
    staged = adder.add_documents([str(doc)])
    assert len(staged) == 1

    result = asyncio.run(adder.process_new_documents(staged))
    assert result.processed_count == 1
    assert not result.has_failures
    adder.update_metadata(result.processed_count)

    assert (kb_dir / "version-1" / "tm_fts.sqlite3").is_file()
    assert (kb_dir / "version-1" / "meta.json").is_file()

    search_result = asyncio.run(TmFtsPipeline(str(tmp_path)).search("Eigenvalues", "kb"))
    assert search_result["sources"]
    assert "Eigenvalues" in search_result["content"]


@pytest.mark.parametrize("provider", ["cheap_first", "tm_fts"])
def test_broken_fts_version_still_requires_reindex(tmp_path: Path, provider: str) -> None:
    kb_dir = tmp_path / "kb"
    (kb_dir / "raw").mkdir(parents=True)
    version = kb_dir / "version-1"
    version.mkdir()
    (version / "meta.json").write_text(
        json.dumps({"provider": provider, "signature": provider, "version": "version-1"}),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="reindex required") as caught:
        require_index_for_adding(kb_dir, provider)

    assert "not initialized" not in str(caught.value)


@pytest.mark.parametrize("provider", ["cheap_first", "tm_fts"])
def test_empty_fts_kb_bootstraps_multiple_files_and_both_are_searchable(
    tmp_path: Path, provider: str
) -> None:
    from deeptutor.services.rag.pipelines.tm_fts.pipeline import TmFtsPipeline

    kb_dir = tmp_path / "kb"
    kb_dir.mkdir(parents=True)
    (kb_dir / "metadata.json").write_text(
        json.dumps({"rag_provider": provider, "parse_policy": "cache_only"}),
        encoding="utf-8",
    )

    doc1 = tmp_path / "chapter_one.md"
    doc1.write_text(
        "# Linear Algebra\n\nEigenvalues characterize linear transformations.\n",
        encoding="utf-8",
    )
    doc2 = tmp_path / "chapter_two.md"
    doc2.write_text(
        "# Classical Mechanics\n\nHamiltonian dynamics describes phase space trajectories.\n",
        encoding="utf-8",
    )

    adder = DocumentAdder(kb_name="kb", base_dir=str(tmp_path), rag_provider=provider)
    staged = adder.add_documents([str(doc1), str(doc2)])
    assert len(staged) == 2

    result = asyncio.run(adder.process_new_documents(staged))
    assert result.processed_count == 2
    assert not result.has_failures
    adder.update_metadata(result.processed_count)

    assert (kb_dir / "version-1" / "tm_fts.sqlite3").is_file()
    assert (kb_dir / "version-1" / "meta.json").is_file()

    pipeline = TmFtsPipeline(str(tmp_path))
    first_hit = asyncio.run(pipeline.search("Eigenvalues", "kb"))
    second_hit = asyncio.run(pipeline.search("Hamiltonian", "kb"))
    assert first_hit["sources"]
    assert "Eigenvalues" in first_hit["content"]
    assert second_hit["sources"]
    assert "Hamiltonian" in second_hit["content"]
