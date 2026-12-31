"""Web fallback configuration and retained dense migration behavior."""

import asyncio

import pytest

from deeptutor.services.rag.hybrid.config import HybridConfig
from deeptutor.services.rag.hybrid.index import build_index
from tests.services.rag.hybrid_index_support import FakeEmbed, corpus  # noqa: F401


@pytest.mark.parametrize(
    "raw,expected",
    [(None, 0.5), ("0", 0.0), ("1", 1.0), ("0.7", 0.7), ("invalid", 0.5), ("1.1", 0.5)],
)
def test_web_threshold_keeps_its_default_and_validated_override(monkeypatch, raw, expected):
    name = "DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD"
    monkeypatch.delenv(name, raising=False)
    if raw is not None:
        monkeypatch.setenv(name, raw)
    assert HybridConfig.from_env().web_threshold == expected


@pytest.mark.parametrize("model", [None, "synthetic-migration-model"])
def test_dense_migration_uses_explicit_model_or_stable_default(monkeypatch, corpus, model):
    for name in (
        "DEEPTUTOR_KB_EMBED_URL",
        "DEEPTUTOR_KB_RERANK_URL",
        "DEEPTUTOR_KB_EMBED_MODEL",
        "DEEPTUTOR_KB_RERANK_MODEL",
        "DEEPTUTOR_KB_API_KEY_ENV",
    ):
        monkeypatch.setenv(name, "retired-setting")
    requests = []

    class Embed(FakeEmbed):
        async def embed(self, texts, **kwargs):
            requests.append(kwargs)
            return await super().embed(texts, **kwargs)

    manifest = asyncio.run(
        build_index(
            corpus,
            Embed(),
            embed_url="https://synthetic.example/embeddings",
            key_env="SYNTHETIC_MIGRATION_KEY",
            embed_model=model,
        )
    )
    expected_model = model or "BAAI/bge-m3"
    assert manifest["model"] == expected_model
    assert manifest["format"] == 2
    assert manifest["count"] == 5
    assert requests == [
        {
            "url": "https://synthetic.example/embeddings",
            "key_env": "SYNTHETIC_MIGRATION_KEY",
            "model": expected_model,
        }
    ]
