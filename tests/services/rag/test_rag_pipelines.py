# Modified by the Gradus project, 2026.
"""RAGService end-to-end behavior tests (with a fake pipeline)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest

from deeptutor.services.rag.service import RAGService


class _FakePipeline:
    """Minimal pipeline stub that records calls and returns canned results."""

    def __init__(self, search_result: Dict[str, Any] | None = None) -> None:
        self.calls: list[dict] = []
        self.search_result = search_result or {
            "answer": "fake answer",
            "sources": [{"id": 1}],
            "provider": "kiwix",  # deliberately wrong; service must overwrite
        }

    async def initialize(self, kb_name: str, file_paths, **kwargs) -> bool:
        self.calls.append({"op": "initialize", "kb_name": kb_name, "files": list(file_paths)})
        return True

    async def add_documents(self, kb_name: str, file_paths, **kwargs) -> bool:
        self.calls.append({"op": "add_documents", "kb_name": kb_name, "files": list(file_paths)})
        return True

    async def search(self, query: str, kb_name: str, **kwargs) -> Dict[str, Any]:
        self.calls.append({"op": "search", "query": query, "kb_name": kb_name, "kwargs": kwargs})
        return dict(self.search_result)

    async def delete(self, kb_name: str) -> bool:
        self.calls.append({"op": "delete", "kb_name": kb_name})
        return True


@pytest.fixture
def fake_service(tmp_path, monkeypatch) -> tuple[RAGService, _FakePipeline]:
    pipeline = _FakePipeline()
    service = RAGService(kb_base_dir=str(tmp_path))
    # No metadata.json under tmp_path → KBs resolve to the default provider.
    service._pipelines["library_search"] = pipeline  # type: ignore[attr-defined]
    return service, pipeline


def test_provider_argument_honored_for_known_provider(tmp_path) -> None:
    """An explicit known provider wins (trimmed/lowercased); unknown names raise."""
    assert (
        RAGService(kb_base_dir=str(tmp_path), provider="  LIBRARY_SEARCH  ").provider
        == "library_search"
    )
    with pytest.raises(ValueError, match="Unknown RAG provider") as exc_info:
        RAGService(kb_base_dir=str(tmp_path), provider="no_such_engine")
    assert "library_search" in str(exc_info.value)


def test_initializer_and_document_adder_reject_unknown_provider(tmp_path: Path) -> None:
    from deeptutor.knowledge.add_documents import DocumentAdder
    from deeptutor.knowledge.initializer import KnowledgeBaseInitializer

    with pytest.raises(ValueError, match="Unknown RAG provider"):
        KnowledgeBaseInitializer("demo", base_dir=str(tmp_path), rag_provider="no_such_engine")

    kb_dir = tmp_path / "demo"
    kb_dir.mkdir()
    with pytest.raises(ValueError, match="Unknown RAG provider"):
        DocumentAdder("demo", base_dir=str(tmp_path), rag_provider="no_such_engine")


@pytest.mark.asyncio
async def test_search_force_overwrites_provider_in_result(fake_service) -> None:
    """Even if the underlying pipeline lies about its provider, RAGService overwrites it."""
    service, pipeline = fake_service
    pipeline.search_result = {"answer": "x", "provider": "other_engine"}

    result = await service.search(query="hello", kb_name="kb")
    assert result["provider"] == "library_search"


@pytest.mark.asyncio
async def test_search_forwards_mode_kwarg_to_pipeline(fake_service) -> None:
    """Mode-aware engines must receive explicit retrieval mode overrides."""
    service, pipeline = fake_service
    await service.search(query="hi", kb_name="kb", mode="hybrid", top_k=5)

    last = pipeline.calls[-1]
    assert last["op"] == "search"
    assert last["kwargs"].get("mode") == "hybrid"
    assert last["kwargs"].get("top_k") == 5


def test_ragservice_routes_provider_from_kb_config_when_metadata_missing(tmp_path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (tmp_path / "kb_config.json").write_text(
        '{"knowledge_bases": {"kb": {"rag_provider": "library_search"}}}',
        encoding="utf-8",
    )

    service = RAGService(kb_base_dir=str(tmp_path))

    assert service._resolve_provider("kb") == "library_search"


def test_ragservice_prefers_authoritative_config_over_stale_metadata(tmp_path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "metadata.json").write_text('{"rag_provider": "library_search"}', encoding="utf-8")
    (tmp_path / "kb_config.json").write_text(
        '{"knowledge_bases": {"kb": {"rag_provider": "library_search"}}}',
        encoding="utf-8",
    )

    service = RAGService(kb_base_dir=str(tmp_path))

    assert service._resolve_provider("kb") == "library_search"


@pytest.mark.asyncio
async def test_search_aliases_answer_and_content(fake_service) -> None:
    """Pipelines that only return ``content`` should still expose ``answer`` and vice versa."""
    service, pipeline = fake_service

    pipeline.search_result = {"content": "only-content", "provider": "x"}
    result = await service.search(query="q", kb_name="kb")
    assert result["answer"] == "only-content"
    assert result["content"] == "only-content"
    assert result["query"] == "q"

    pipeline.search_result = {"answer": "only-answer", "provider": "x"}
    result = await service.search(query="q2", kb_name="kb")
    assert result["content"] == "only-answer"
    assert result["answer"] == "only-answer"


@pytest.mark.asyncio
async def test_add_documents_delegates_to_pipeline(fake_service) -> None:
    original, pipeline = fake_service
    service = RAGService(kb_base_dir=original.kb_base_dir, provider="kiwix")
    service._pipelines["kiwix"] = pipeline
    (Path(service.kb_base_dir) / "kb").mkdir()

    assert await service.add_documents(kb_name="kb", file_paths=["doc.txt"]) is True
    assert pipeline.calls[-1] == {
        "op": "add_documents",
        "kb_name": "kb",
        "files": ["doc.txt"],
    }


@pytest.mark.asyncio
async def test_delete_removes_kb_directory_when_pipeline_lacks_delete(tmp_path) -> None:
    """Fallback path: delete the KB dir directly if the pipeline does not implement delete."""
    kb_dir = tmp_path / "demo"
    (kb_dir / "raw").mkdir(parents=True)
    (kb_dir / "raw" / "f.txt").write_text("hi")

    class _NoDeletePipeline:
        async def initialize(self, *a, **k):
            return True

        async def search(self, *a, **k):
            return {}

    service = RAGService(kb_base_dir=str(tmp_path))
    service._pipelines["library_search"] = _NoDeletePipeline()  # type: ignore[attr-defined]

    assert await service.delete(kb_name="demo") is True
    assert not kb_dir.exists()
