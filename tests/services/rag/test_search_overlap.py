"""A search waits for no step that does not need the result of another."""

import asyncio
from dataclasses import replace
import sqlite3
from types import SimpleNamespace

import numpy as np
import pytest

from deeptutor.services.rag.hybrid import search as search_module
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries
from tests.services.rag.test_library_search_pipeline import _build

pytestmark = pytest.mark.usefixtures("library_search")

#: Long enough for a step that has started; a step that waits for another never gets there.
WAIT = 2.0


class EmbedSignal:
    """Hybrid client whose embedding request others can wait for; rerank scores by a fixed rule."""

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.requested: asyncio.Event | None = None
        self.cancelled = False

    def event(self) -> asyncio.Event:
        if self.requested is None:
            self.requested = asyncio.Event()
        return self.requested

    def check_available(self) -> None:
        pass

    async def embed(self, _texts):
        self.event().set()
        if self.hang:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        return np.zeros((1, 1024), dtype="float32")

    async def rerank(self, _query, rows):
        return [dict(row, score=0.9) for row in rows]


class WaitingExpander:
    """Query writer that is slow until the question's embedding has been asked for."""

    def __init__(self, client: EmbedSignal) -> None:
        self.client = client
        self.saw_embedding: bool | None = None

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        try:
            await asyncio.wait_for(self.client.event().wait(), WAIT)
            self.saw_embedding = True
        except TimeoutError:
            self.saw_embedding = False
        return ExpandedQueries(["eigenvalue"], "llm")


def _search_rig(tmp_path, monkeypatch, client):
    pipeline, _, _ = _build(tmp_path, ["linear.pdf"])
    pipeline._config = replace(pipeline._config, figure_retrieval=False)
    expander = WaitingExpander(client)
    pipeline._expander = expander
    monkeypatch.setattr(search_module, "shared_client", lambda: client)
    monkeypatch.setattr(
        search_module, "load_index", lambda _: SimpleNamespace(search=lambda *_a, **_k: [])
    )
    return pipeline, expander


def test_the_question_is_embedded_while_its_queries_are_written(tmp_path, monkeypatch):
    client = EmbedSignal()
    pipeline, expander = _search_rig(tmp_path, monkeypatch, client)

    result = asyncio.run(pipeline.search("eigenvalue", "books"))

    assert expander.saw_embedding is True
    assert result["sources"] and {row["score"] for row in result["sources"]} == {0.9}
    assert result["retrieval"]["calibration"] == "bge_reranker"


def test_a_failed_full_text_search_stops_the_embedding_request(tmp_path, monkeypatch):
    client = EmbedSignal(hang=True)
    pipeline, _ = _search_rig(tmp_path, monkeypatch, client)

    def broken(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic read failure")

    pipeline._fts_queries = broken

    async def run():
        result = await pipeline.search("eigenvalue", "books")
        # Checked while the loop runs: closing it would cancel a forgotten task as well.
        return result, client.cancelled

    result, cancelled = asyncio.run(run())

    assert result["error_type"] == "fts_query_failed"
    assert cancelled is True


def test_a_failed_search_of_the_own_libraries_stops_the_embedding_request(tmp_path, monkeypatch):
    client = EmbedSignal(hang=True)
    pipeline, _ = _search_rig(tmp_path, monkeypatch, client)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("synthetic own library failure")

    monkeypatch.setattr(search_module.OwnLibraries, "search", broken)

    async def run():
        try:
            await pipeline.search("eigenvalue", "books")
        except RuntimeError:
            pass
        await asyncio.sleep(0)
        # Checked while the loop runs: closing it would cancel a forgotten task as well.
        return client.cancelled

    assert asyncio.run(run()) is True
