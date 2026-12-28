"""Synthetic dense-index fixtures shared by index persistence tests."""

import numpy as np
import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.client import HybridUnavailable
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage


@pytest.fixture(autouse=True)
def endpoint_settings(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_URL", "https://provider.example/embeddings")
    monkeypatch.setenv("DEEPTUTOR_KB_RERANK_URL", "https://provider.example/rerank")
    monkeypatch.setenv("DEEPTUTOR_KB_API_KEY_ENV", "SILICONFLOW_API_KEY")
    monkeypatch.delenv("DEEPTUTOR_KB_EMBED_MODEL", raising=False)
    monkeypatch.delenv("DEEPTUTOR_KB_RERANK_MODEL", raising=False)
    monkeypatch.delenv("HYBRID_DENSE_BACKEND", raising=False)


class FakeEmbed:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    async def embed(self, texts, **kwargs):
        if len(self.calls) == self.fail_at:
            raise HybridUnavailable("synthetic_failure")
        self.calls.append(texts)
        values = np.zeros((len(texts), 1024), dtype="float32")
        for index, text in enumerate(texts):
            values[index, int(text.rsplit(" ", 1)[1])] = 1
        return values


@pytest.fixture
def corpus(tmp_path):
    directory = tmp_path / "v-test"
    directory.mkdir()
    connection = storage.create_database(storage.database_path(directory))
    storage.replace_document(
        connection,
        document_key="synthetic",
        chunks=[
            {
                "document_key": "synthetic",
                "source_digest": "a" * 64,
                "file_name": "synthetic.md",
                "page_index": index,
                "page": index + 1,
                "locator_kind": "page",
                "content": f"synthetic vector {index}",
            }
            for index in range(5)
        ],
    )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(directory)
    return directory


async def build(directory, client):
    return await dense.build_index(
        directory,
        client,
        batch_size=2,
        embed_url="http://infinity:7997/embeddings",
        key_env="INFINITY_API_KEY",
    )
