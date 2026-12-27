# Modified by the Gradus project, 2026.
"""Factory and tool-wrapper provider routing tests."""

from __future__ import annotations

import pytest

from deeptutor.services.rag.factory import (
    DEFAULT_PROVIDER,
    RETIRED_PROVIDER_MESSAGE,
    RetiredProviderError,
    get_pipeline,
    list_pipelines,
    normalize_provider_name,
)
from deeptutor.tools.rag_tool import (
    RAGService,
    get_available_providers,
    get_current_provider,
)


class TestNormalizeProviderName:
    """Unknown or empty names resolve to the default."""

    @pytest.mark.parametrize(
        "value",
        [
            None,
            "",
            "  ",
            "cheap_first",
            "CheapFirst",
            "raganything",
            "raganything_docling",
            "totally_unknown_xyz",
        ],
    )
    def test_collapses_to_default(self, value) -> None:
        assert normalize_provider_name(value) == DEFAULT_PROVIDER


class TestPipelineFactory:
    def test_list_pipelines_contains_only_registered_providers(self) -> None:
        pipelines = list_pipelines()
        assert isinstance(pipelines, list)
        assert {p["id"] for p in pipelines} == {
            DEFAULT_PROVIDER,
            "lightrag-server",
            "ima",
            "weknora",
            "tm_fts",
            "cheap_first",
        }

    def test_get_pipeline_returns_singleton(self) -> None:
        try:
            first = get_pipeline()
            second = get_pipeline()
        except (ValueError, ImportError) as exc:
            pytest.skip(f"CheapFirst optional dependency missing: {exc}")
        assert first is second

    def test_get_pipeline_collapses_unknown_to_default_singleton(self) -> None:
        """Unknown / legacy provider names resolve to the default pipeline."""
        try:
            a = get_pipeline("cheap_first")
            b = get_pipeline("raganything")  # legacy string → default
            c = get_pipeline("nonexistent_xyz")
        except (ValueError, ImportError) as exc:
            pytest.skip(f"CheapFirst optional dependency missing: {exc}")
        assert a is b is c

    def test_get_pipeline_dispatches_known_provider(self) -> None:
        """A real provider name builds its own pipeline (not the default)."""
        pipe = get_pipeline("lightrag-server", kb_base_dir="/tmp/kb-test")
        assert type(pipe).__name__ == "LightRagServerPipeline"

    @pytest.mark.parametrize("retired", ["lightrag", "graphrag"])
    def test_get_pipeline_refuses_a_retired_engine_instead_of_using_another(
        self, retired: str
    ) -> None:
        with pytest.raises(RetiredProviderError) as error:
            get_pipeline(retired, kb_base_dir="/tmp/kb-test")
        assert str(error.value) == RETIRED_PROVIDER_MESSAGE
        assert error.value.code == "retired_provider"


class TestRAGServiceClassHelpers:
    def test_list_providers_contains_only_registered_providers(self) -> None:
        providers = RAGService.list_providers()
        assert {p["id"] for p in providers} == {
            DEFAULT_PROVIDER,
            "lightrag-server",
            "ima",
            "weknora",
            "tm_fts",
            "cheap_first",
        }

    def test_has_provider_default_true(self) -> None:
        assert RAGService.has_provider(DEFAULT_PROVIDER) is True

    def test_has_provider_unknown_false(self) -> None:
        assert RAGService.has_provider("nonexistent") is False
        assert RAGService.has_provider("") is False

    def test_get_current_provider_collapses_unknown_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("RAG_PROVIDER", "raganything")  # unknown → default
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
