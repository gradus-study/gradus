# Modified by the Gradus project, 2026.
"""Factory and tool-wrapper provider routing tests."""

from __future__ import annotations

import pytest

from deeptutor.services.rag.factory import (
    DEFAULT_PROVIDER,
    get_pipeline,
    list_pipelines,
    normalize_provider_name,
    resolve_provider_name,
)
from deeptutor.tools.rag_tool import (
    RAGService,
    get_available_providers,
    get_current_provider,
)


class TestNormalizeProviderName:
    """Persisted-config helper falls back to default for empty or unknown names."""

    @pytest.mark.parametrize(
        "value",
        [
            None,
            "",
            "  ",
            "library_search",
            "LibrarySearch",
            "no_such_engine",
            "totally_unknown_xyz",
        ],
    )
    def test_collapses_to_default(self, value) -> None:
        assert normalize_provider_name(value) == DEFAULT_PROVIDER


class TestResolveProviderName:
    """Strict input resolver normalizes case/whitespace and rejects unknown names."""

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("library_search", "library_search"),
            ("  LIBRARY_SEARCH  ", "library_search"),
            ("LightRAG-Server", "lightrag-server"),
            ("WeKnora", "weknora"),
        ],
    )
    def test_normalizes_known_provider(self, raw: str, expected: str) -> None:
        assert resolve_provider_name(raw) == expected

    @pytest.mark.parametrize("raw", [None, "", "   ", "LibrarySearch", "no_such_engine"])
    def test_rejects_unknown_or_empty_provider(self, raw) -> None:
        with pytest.raises(ValueError, match="Unknown RAG provider") as exc_info:
            resolve_provider_name(raw)
        message = str(exc_info.value)
        for expected in ("ima", "kiwix", "library_search", "lightrag-server", "weknora"):
            assert expected in message


class TestPipelineFactory:
    def test_list_pipelines_contains_only_registered_providers(self) -> None:
        pipelines = list_pipelines()
        assert isinstance(pipelines, list)
        assert {p["id"] for p in pipelines} == {
            DEFAULT_PROVIDER,
            "lightrag-server",
            "ima",
            "weknora",
        }

    def test_get_pipeline_returns_singleton(self) -> None:
        try:
            first = get_pipeline()
            second = get_pipeline()
        except (ValueError, ImportError) as exc:
            pytest.skip(f"LibrarySearch optional dependency missing: {exc}")
        assert first is second

    def test_get_pipeline_rejects_unknown_provider(self) -> None:
        """Unknown provider names raise ValueError listing available engines."""
        with pytest.raises(ValueError, match="Unknown RAG provider") as exc_info:
            get_pipeline("no_such_engine")
        assert "library_search" in str(exc_info.value)

    def test_get_pipeline_dispatches_known_provider(self) -> None:
        """A real provider name builds its own pipeline (not the default)."""
        pipe = get_pipeline("lightrag-server", kb_base_dir="/tmp/kb-test")
        assert type(pipe).__name__ == "LightRagServerPipeline"


class TestRAGServiceClassHelpers:
    def test_list_providers_contains_only_registered_providers(self) -> None:
        providers = RAGService.list_providers()
        assert {p["id"] for p in providers} == {
            DEFAULT_PROVIDER,
            "lightrag-server",
            "ima",
            "weknora",
        }

    def test_get_current_provider_rejects_unknown_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RAG_PROVIDER", "no_such_engine")
        with pytest.raises(ValueError, match="Unknown RAG provider") as exc_info:
            get_current_provider()
        message = str(exc_info.value)
        for expected in ("library_search", "lightrag-server", "weknora"):
            assert expected in message

    @pytest.mark.asyncio
    async def test_application_startup_fails_on_unknown_rag_provider_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fastapi = pytest.importorskip("fastapi")
        from deeptutor.api import main as api_main

        monkeypatch.setenv("RAG_PROVIDER", "no_such_engine")
        with pytest.raises(ValueError, match="Unknown RAG provider") as exc_info:
            async with api_main._application_lifespan(fastapi.FastAPI()):
                pytest.fail("the application must not start with an unknown RAG_PROVIDER")
        assert "library_search" in str(exc_info.value)

    def test_get_current_provider_normalizes_env_and_defaults_when_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RAG_PROVIDER", "  LightRAG-Server  ")
        assert get_current_provider() == "lightrag-server"
        monkeypatch.setenv("RAG_PROVIDER", "   ")
        assert get_current_provider() == DEFAULT_PROVIDER
        monkeypatch.delenv("RAG_PROVIDER", raising=False)
        assert get_current_provider() == DEFAULT_PROVIDER


class TestToolLayerExports:
    def test_get_available_providers_matches_class_method(self) -> None:
        assert get_available_providers() == RAGService.list_providers()

    def test_rag_search_requires_kb_name(self) -> None:
        import asyncio

        from deeptutor.tools.rag_tool import rag_search

        with pytest.raises(ValueError, match="kb_name"):
            asyncio.run(rag_search(query="hi", kb_name=""))

    def test_rag_search_requires_query(self) -> None:
        import asyncio

        from deeptutor.tools.rag_tool import rag_search

        with pytest.raises(ValueError, match="non-empty"):
            asyncio.run(rag_search(query="", kb_name="any"))
