# Modified by the Gradus project, 2026.
"""RAGService end-to-end behavior tests (with a fake pipeline)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

import pytest

from deeptutor.services.rag.factory import RETIRED_PROVIDER_MESSAGE
from deeptutor.services.rag.service import RAGService
from deeptutor.services.rag.smart_retriever import SmartRetriever


class _FakePipeline:
    """Minimal pipeline stub that records calls and returns canned results."""

    def __init__(self, search_result: Dict[str, Any] | None = None) -> None:
        self.calls: list[dict] = []
        self.search_result = search_result or {
            "answer": "fake answer",
            "sources": [{"id": 1}],
            "provider": "tm_fts",  # deliberately wrong; service must overwrite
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
    from deeptutor.services.rag import index_probe

    monkeypatch.setattr(
        index_probe, "latest_ready_provider_version", lambda *args: {"version": "fake"}
    )
    pipeline = _FakePipeline()
    service = RAGService(kb_base_dir=str(tmp_path))
    # No metadata.json under tmp_path → KBs resolve to the default provider.
    service._pipelines["cheap_first"] = pipeline  # type: ignore[attr-defined]
    return service, pipeline


def test_provider_argument_honored_for_known_provider(tmp_path) -> None:
    """An explicit known provider wins (used at create time); unknown/legacy
    strings collapse to the default engine."""
    assert RAGService(kb_base_dir=str(tmp_path), provider="tm_fts").provider == "tm_fts"
    assert RAGService(kb_base_dir=str(tmp_path), provider="raganything").provider == "cheap_first"


@pytest.mark.asyncio
async def test_search_force_overwrites_provider_in_result(fake_service) -> None:
    """Even if the underlying pipeline lies about its provider, RAGService normalizes."""
    service, pipeline = fake_service
    pipeline.search_result = {"answer": "x", "provider": "raganything"}

    result = await service.search(query="hello", kb_name="kb")
    assert result["provider"] == "cheap_first"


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
        '{"knowledge_bases": {"kb": {"rag_provider": "tm_fts"}}}',
        encoding="utf-8",
    )

    service = RAGService(kb_base_dir=str(tmp_path))

    assert service._resolve_provider("kb") == "tm_fts"


def test_ragservice_prefers_authoritative_config_over_stale_metadata(tmp_path) -> None:
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "metadata.json").write_text('{"rag_provider": "cheap_first"}', encoding="utf-8")
    (tmp_path / "kb_config.json").write_text(
        '{"knowledge_bases": {"kb": {"rag_provider": "tm_fts"}}}',
        encoding="utf-8",
    )

    service = RAGService(kb_base_dir=str(tmp_path))

    assert service._resolve_provider("kb") == "tm_fts"


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", ["lightrag", "graphrag"])
async def test_search_of_a_library_on_a_retired_engine_answers_why(tmp_path, retired) -> None:
    (tmp_path / "kb").mkdir()
    (tmp_path / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"kb": {"rag_provider": retired}}}), encoding="utf-8"
    )
    events: list[tuple[str, str, dict]] = []

    async def sink(event_type: str, message: str = "", metadata: dict | None = None) -> None:
        events.append((event_type, message, metadata or {}))

    result = await RAGService(kb_base_dir=str(tmp_path)).search(
        query="hello", kb_name="kb", event_sink=sink
    )

    assert result["provider"] == retired
    assert result["error_type"] == "retired_provider"
    assert result["answer"] == RETIRED_PROVIDER_MESSAGE
    assert events[-1][2]["call_state"] == "error"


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
    service, pipeline = fake_service
    (Path(service.kb_base_dir) / "kb").mkdir()

    assert await service.add_documents(kb_name="kb", file_paths=["doc.txt"]) is True
    assert pipeline.calls[-1] == {
        "op": "add_documents",
        "kb_name": "kb",
        "files": ["doc.txt"],
    }


@pytest.mark.asyncio
async def test_smart_retrieve_aggregates_passages_with_query_hints(
    fake_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, pipeline = fake_service
    pipeline.search_result = {"answer": "PASSAGE", "content": "PASSAGE", "provider": "x"}

    async def _fake_aggregate(_self, _ctx, passages):
        return "AGG:" + "|".join(passages)

    monkeypatch.setattr(SmartRetriever, "_aggregate", _fake_aggregate, raising=True)

    out = await service.smart_retrieve(
        context="anything",
        kb_name="kb",
        query_hints=["q1", "q2"],
    )
    assert out["answer"].startswith("AGG:")
    assert out["answer"].count("PASSAGE") == 2
    assert len(out["sources"]) == 2
    queries = [c["query"] for c in pipeline.calls if c["op"] == "search"]
    assert queries == ["q1", "q2"]


@pytest.mark.asyncio
async def test_smart_retrieve_returns_empty_when_no_passages(
    fake_service,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, pipeline = fake_service
    pipeline.search_result = {"answer": "", "content": "", "provider": "x"}

    out = await service.smart_retrieve(
        context="anything",
        kb_name="kb",
        query_hints=["q"],
    )
    assert out == {"answer": "", "sources": []}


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
    service._pipelines["cheap_first"] = _NoDeletePipeline()  # type: ignore[attr-defined]

    assert await service.delete(kb_name="demo") is True
    assert not kb_dir.exists()


@pytest.mark.asyncio
async def test_generate_queries_strips_list_markers_not_leading_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The LLM returns a numbered list; only the list marker should be removed.
    # A query that itself begins with a number ("2024 ...", "5G ...") must keep
    # it — lstrip("0123456789.-) ") ate those because it is a char set, not a
    # prefix.
    import deeptutor.services.llm as llm_module

    async def _fake_complete(_prompt: str, *, system_prompt: str | None = None) -> str:
        return "1. 2024 budget forecast\n2. 5G network rollout\n- climate policy"

    monkeypatch.setattr(llm_module, "complete", _fake_complete, raising=True)

    async def _unused_search(**_kwargs: object) -> dict:
        return {}

    retriever = SmartRetriever(search=_unused_search)

    queries = await retriever._generate_queries("some context", 3)

    assert queries == ["2024 budget forecast", "5G network rollout", "climate policy"]
