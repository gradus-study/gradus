"""Service-backed recall reads and per-call caching."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx

from deeptutor.services.rag.pipelines.library_search import recall
from deeptutor.services.rag.pipelines.library_search.document_language import (
    document_language,
)
from tests._support.library_seed import seed_library


def test_book_languages_reads_content_only_on_cache_miss(tmp_path, monkeypatch, library_search):
    directory = tmp_path / "synthetic-kb"
    books = {
        "zh.md": ["矩阵的秩", "线性空间", "特征值"],
        "en.md": ["eigenvalue", "linear algebra", "vector space"],
        "mixed.md": ["矩阵", "linear algebra"],
    }
    ids = seed_library(
        directory,
        library_search.fresh_label(),
        {name: [{"text": text} for text in texts] for name, texts in books.items()},
    )
    pipeline = SimpleNamespace(_document_languages={})
    post = httpx.AsyncClient.post
    requests = []

    async def observed_post(self, url, **kwargs):
        payload = kwargs.get("json", {})
        if payload.get("kind") == "document_passages":
            requests.append(payload)
        return await post(self, url, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "post", observed_post)
    keys = list(ids.values())
    expected = tuple(
        dict.fromkeys(
            language
            for language in map(document_language, books.values())
            if language in {"zh", "en"}
        )
    )

    assert asyncio.run(recall.book_languages(pipeline, directory, keys)) == expected
    assert len(requests) == len(books)

    requests.clear()
    assert asyncio.run(recall.book_languages(pipeline, directory, keys)) == expected
    assert requests == []
