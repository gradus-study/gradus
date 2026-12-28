"""Regenerate with ``python -m tests.fixtures.library_search_golden.generate --write``.

Run only after reviewing an intentional retrieval-contract change. The command runs
the same offline public-entry scenarios as pytest, with isolated synthetic storage.
Inspect the JSON diff before accepting it; never regenerate to silence a failure.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
from dataclasses import asdict, dataclass
from functools import wraps
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Any

import httpx
import numpy as np
import pytest

from deeptutor.knowledge.document_registry import ensure_library_label
from deeptutor.services.rag.hybrid import index as dense_index
from deeptutor.services.rag.hybrid import search as hybrid
from deeptutor.services.rag.hybrid.client import SiliconFlow
from deeptutor.services.rag.hybrid.config import HybridConfig
from deeptutor.services.rag.hybrid.own_libraries import OWN_POOL
from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.row_scope import PageBounds, RowScope
from tests.services.rag.test_fulltext_index_recall import _add_figure, _page

HERE = Path(__file__).parent


@dataclass(frozen=True)
class Question:
    name: str
    query: str
    library: str = "shared"
    mode: str = "reference"
    failure: str = ""


QUESTIONS = (
    Question("hybrid_zh", "星砂如何形成回声"),
    Question("hybrid_en", "How does star sand echo resonate?"),
    Question("keyword_library", "星砂如何形成回声", library="keywords"),
    Question("own_grouping", "星砂如何形成回声", mode="own"),
    Question("document_scope", "星砂如何形成回声"),
    Question("page_scope", "星砂如何形成回声"),
    Question("exclusions", "星砂如何形成回声"),
    Question("discipline_backfill", "星砂如何形成回声"),
    Question("figure_locator", "图 2-1 星砂回声表示什么"),
    Question("or_fallback", "star sand absentword"),
    Question("rerank_failure", "星砂如何形成回声", failure="rerank"),
    Question("vector_failure", "星砂如何形成回声", failure="embeddings"),
    Question("attachment_candidates", "星砂如何形成回声", mode="attachment"),
)


def vector(text: str) -> list[float]:
    """A platform-independent synthetic embedding, without a random generator."""
    raw = hashlib.shake_256(text.encode()).digest(1024)
    return [(value - 127.5) / 128 for value in raw]


def tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+|[\u4e00-\u9fff]", text.casefold()))


class Model:
    """Fixed model replies still pass through the production lane writer and validator."""

    def __init__(self, question: Question, language: str):
        self.question = question
        self.language = language

    async def complete(self, prompt: str, **kwargs: Any) -> str:
        assert self.question.query in prompt
        queries = (
            ["星砂 回声", "星砂 共振"]
            if self.language == "zh"
            else ["star sand echo", "sand resonance"]
        )
        if self.question.name == "or_fallback":
            queries = ["星砂 缺失词"] if self.language == "zh" else ["star absentword"]
        return json.dumps(
            {"queries": queries, "scope": {"main": ["math"], "fine": [], "reason": ""}},
            ensure_ascii=False,
        )


class Network:
    """Only the HTTP boundary is synthetic; production clients validate every reply."""

    def __init__(self):
        self.failure = ""
        self.embeddings: list[list[str]] = []
        self.reranks: list[dict[str, Any]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        kind = request.url.path.rsplit("/", 1)[-1]
        if kind == "embeddings":
            self.embeddings.append(body["input"])
        elif kind == "rerank":
            self.reranks.append({"query": body["query"], "documents": body["documents"]})
        else:
            raise AssertionError(f"Unexpected external request: {request.method} {request.url}")
        if kind == self.failure:
            return httpx.Response(503, json={"error": "synthetic unavailable"})
        if kind == "embeddings":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": vector(text)}
                        for i, text in enumerate(body["input"])
                    ]
                },
            )
        query = tokens(body["query"])
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "index": i,
                        "relevance_score": round(len(query & tokens(text)) / max(1, len(query)), 6),
                    }
                    for i, text in enumerate(body["documents"])
                ]
            },
        )


def corpus() -> dict[str, dict[str, list[str]]]:
    """Five invented documents, with 200 passages and copies across the own files."""
    books: dict[str, dict[str, list[str]]] = {
        "shared": {"geometry.pdf": [], "botany.pdf": []},
        "keywords": {"manual.pdf": []},
        "own": {"notes.pdf": [], "copy.pdf": []},
    }
    for documents in books.values():
        for key in documents:
            pages = documents[key]
            for i in range(40):
                if i % 2:
                    text = f"Star sand echo {'resonance ' * (i % 7)}in a paper garden. Tile {i}."
                else:
                    text = f"星砂 回声 {'共振 ' * (i % 9)}在纸花园里转弯。格子 {i}。"
                if i % 5 == 0:
                    text = f"Quiet amber tile {i} rests in an invented garden."
                if key not in {"notes.pdf", "copy.pdf"}:
                    text += f" Shelf {key.removesuffix('.pdf')}."
                pages.append(text)
    return books


async def build(root: Path, client: SiliconFlow) -> tuple[Path, dict[str, Any]]:
    """Build through the same full-text and native dense entries as existing index tests."""
    base = root / "libraries"
    books = corpus()
    for library, documents in books.items():
        raw = base / library / "raw"
        raw.mkdir(parents=True)
        paths = []
        for key in documents:
            path = raw / key
            path.write_bytes(b"synthetic")
            paths.append(str(path))

        def load(path: Path, _kb: Path, documents=documents):
            return [_page(path.name, i, text) for i, text in enumerate(documents[path.name])]

        fts = FulltextIndex(str(base), cache_root=root / "parse-cache", document_loader=load)
        assert await fts.initialize(library, paths)
        (base / library / "doc_meta.json").write_text(
            json.dumps(
                {
                    key: {
                        "discipline": "physics" if key == "botany.pdf" else "math",
                        "tags": ["preferred"] if key == "geometry.pdf" else [],
                    }
                    for key in documents
                }
            )
        )
    (base / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    name: {
                        "purpose": "textbook",
                        "rag_provider": "library_search",
                        "tag_weights": {"preferred": 1.3},
                    }
                    for name in books
                }
            }
        )
    )
    directory = base / "shared" / "version-1"
    _add_figure(
        storage.database_path(directory), document_key="geometry.pdf", page_index=10, label="2-1"
    )
    manifest = await dense_index.build_index(
        directory,
        client,
        batch_size=80,
        embed_url=client.config.embed_url,
        key_env="",
        embed_model=client.config.embed_model,
    )
    assert manifest["format"] == 2
    assert np.load(directory / manifest["codes"], mmap_mode="r").shape == (80, 1024)
    return base, books


def _source(row: dict[str, Any]) -> dict[str, Any]:
    return {
        key: row.get(key)
        for key in ("chunk_id", "document_key", "page_index", "score", "library_ref")
    }


async def regenerate(
    root: Path, monkeypatch: pytest.MonkeyPatch, question: Question
) -> dict[str, Any]:
    """Run a public search and record stable outputs plus observed search-plan inputs.

    Pass-through observers record real FTS calls and fusion results; they never change
    inputs, rankings or exceptions. Concurrent independent calls are sorted for storage.
    """
    network = Network()
    config = HybridConfig(
        embed_url="https://synthetic.invalid/embeddings",
        rerank_url="https://synthetic.invalid/rerank",
        embed_model="synthetic",
        rerank_model="synthetic",
        key_env="",
        attempts=1,
    )
    client = SiliconFlow(config, transport=httpx.MockTransport(network.handle))
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_MODEL", "synthetic")
    monkeypatch.setattr(hybrid, "shared_client", lambda: client)
    base, books = await build(root, client)
    network.embeddings.clear()
    network.failure = question.failure
    settings = LibrarySearchConfig(
        max_queries=4,
        max_rounds=1,
        figure_retrieval=False,
        discipline_filter="on" if question.name == "discipline_backfill" else "off",
        discipline_backfill_min=60,
        trace_enabled=True,
    )
    pipeline = LibrarySearchPipeline(
        str(base),
        config=settings,
        lane_writers={
            language: LLMLaneQueryWriter(language, settings, Model(question, language))
            for language in ("zh", "en")
        },
    )
    calls: list[dict[str, Any]] = []
    fusions: list[dict[str, Any]] = []
    dense_calls: list[dict[str, Any]] = []
    original_fts = LibrarySearchPipeline._fts_queries
    original_fusion = hybrid.reciprocal_rank_fusion
    original_dense = dense_index.DenseIndex.search

    @wraps(original_dense)
    def observe_dense(self, embedding, **kwargs):
        rows = original_dense(self, embedding, **kwargs)
        dense_calls.append(
            {
                "top_k": kwargs["top_k"],
                "document_keys": kwargs.get("document_keys"),
                "result": [row["chunk_id"] for row in rows],
            }
        )
        return rows

    @wraps(original_fts)
    def observe_fts(self, directory, **kwargs):
        rows = original_fts(self, directory, **kwargs)
        calls.append(
            {
                "library": ensure_library_label(directory.parent / "metadata.json"),
                "lanes": [QueryText(query).primary_language for query in kwargs["queries"]],
                "doc_weights": {},
                **kwargs,
                "hits": [
                    {
                        "chunk_id": row["chunk_id"],
                        "score": row.get("bm25_score"),
                        "stage": row.get("match_stage"),
                    }
                    for row in rows
                ],
            }
        )
        return rows

    @wraps(original_fusion)
    def observe_fusion(rankings, **kwargs):
        rows = original_fusion(rankings, **kwargs)
        fusions.append(
            {
                "limit": kwargs.get("limit", 50),
                "rankings": [[row["chunk_id"] for row in group] for group in rankings],
                "result": [row["chunk_id"] for row in rows],
            }
        )
        return rows

    monkeypatch.setattr(LibrarySearchPipeline, "_fts_queries", observe_fts)
    monkeypatch.setattr(hybrid, "reciprocal_rank_fusion", observe_fusion)
    monkeypatch.setattr(dense_index.DenseIndex, "search", observe_dense)
    kwargs: dict[str, Any] = {"top_k": 10}
    if question.name == "document_scope":
        kwargs["document_keys"] = ["botany.pdf"]
    if question.name == "page_scope":
        kwargs["row_scope"] = RowScope(
            documents=frozenset({"geometry.pdf"}),
            page_bounds=PageBounds("geometry.pdf", 8, 14),
        )
    if question.name == "exclusions":
        held = ChunkIdentity.of(
            {
                "document_key": "geometry.pdf",
                "locator_kind": "page",
                "page_index": 2,
                "content": books["shared"]["geometry.pdf"][2],
            }
        )[0]
        kwargs.update(
            exclude_chunk_ids=[held],
            row_scope=RowScope(
                exclude_documents=frozenset({"botany.pdf"}),
                exclude_pages={"geometry.pdf": ((8, 12),)},
            ),
        )
    if question.name == "discipline_backfill":
        kwargs["discipline"] = {"main": "math", "source": "course"}
    if question.mode == "own":
        result = await pipeline.search_own_libraries(
            question.query, {"own": base / "own"}, intent=None
        )
        sources = result["own"].sources
    elif question.mode == "attachment":
        from deeptutor.adapters.tm_service.student_content_search import search_student_content
        from deeptutor.services.session import get_session_store
        from tests.adapters.test_tm_search_material_kind import send
        from tests.services.rag.long_attachment import store_attachment

        await get_session_store().create_session(session_id="session-1")
        await send("session-1", "a1", turn_id="turn-1")
        store_attachment(books["own"]["notes.pdf"])
        response = await search_student_content("turn-1", question.query, top_k=10)
        sources = [source.model_dump() for source in response.sources]
        result = {"retrieval": {}, "response": response.model_dump()}
    else:
        result = await pipeline.search(question.query, question.library, **kwargs)
        sources = result["sources"]
    assert sources, (question.name, result)
    facts = result["retrieval"]
    request = {
        "entry": (
            "LibrarySearchPipeline.search_own_libraries"
            if question.mode == "own"
            else "search_student_content"
            if question.mode == "attachment"
            else "LibrarySearchPipeline.search"
        ),
        "question": question.query,
        "library": question.library if question.mode == "reference" else question.mode,
        "failure": question.failure,
        **kwargs,
    }
    if question.mode == "own":
        request["top_k"] = None
    scope = request.get("row_scope")
    if scope is not None:
        request["row_scope"] = {
            **asdict(scope),
            "documents": sorted(scope.documents) if scope.documents is not None else None,
            "exclude_documents": sorted(scope.exclude_documents),
        }
    snapshot = {
        "request": request,
        "sources": [_source(row) for row in sources],
        "plan": {
            "rerank_pool": hybrid.RERANK_POOL,
            "own_group_cap": OWN_POOL,
            "query_order": (
                result["retrieval"].get("queries", [])
                if question.mode == "own"
                else [
                    item["query"]
                    for lane in facts.get("lanes", [])
                    for item in lane.get("queries", [])
                    if item.get("status") == "executed"
                ]
            ),
            "dense_inputs": network.embeddings,
            "dense_calls": dense_calls,
            "keyword_calls": sorted(calls, key=lambda row: json.dumps(row, sort_keys=True)),
            "lanes": facts.get("lanes", []),
            "locator": facts.get("trace", {}),
            "discipline_filter": facts.get("discipline_filter"),
            "discipline_rounds": facts.get("discipline_rounds", []),
            "fusions": fusions,
            "rerank_calls": sorted(
                network.reranks, key=lambda row: json.dumps(row, sort_keys=True)
            ),
        },
        "outcome": {
            key: facts.get(key)
            for key in ("hybrid_failure", "candidate_count", "held_passages", "qgate")
        },
    }
    if question.mode == "own":
        snapshot["outcome"].update(failure=result["own"].failure, held=result["own"].held)
    if question.mode == "attachment":
        snapshot["outcome"] = {
            key: result["response"][key] for key in ("outcome", "reason_code", "returned_count")
        }
    return json.loads(json.dumps(snapshot))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--export-corpus", action="store_true")
    args = parser.parse_args()
    if args.export_corpus:
        export_corpus()
        return
    cache = Path.home() / ".cache" / "lss04" / "golden"
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="generate-", dir=cache) as temporary:
        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                str(HERE),
                "-q",
                "--basetemp",
                temporary + "/pytest",
            ],
            env={
                **os.environ,
                "LIBRARY_SEARCH_GOLDEN_WRITE": "1",
                "DEEPTUTOR_HOME": temporary,
                "TMPDIR": temporary,
            },
            check=False,
        )
        raise SystemExit(completed.returncode)


def export_corpus() -> None:
    """Freeze the complete synthetic storage and original SQ8 artifacts for service parity."""
    cache = Path(os.environ.get("TMPDIR", str(Path.home() / ".cache" / "lss04")))
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="corpus-", dir=cache) as temporary:
        config = HybridConfig(
            embed_url="https://synthetic.invalid/embeddings",
            rerank_url="https://synthetic.invalid/rerank",
            embed_model="synthetic",
            rerank_model="synthetic",
            key_env="",
            attempts=1,
        )
        client = SiliconFlow(config, transport=httpx.MockTransport(Network().handle))
        base, books = asyncio.run(build(Path(temporary), client))
        libraries = {}
        for label in books:
            directory = base / label / "version-1"
            connection = storage.connect_database(storage.database_path(directory), read_only=True)
            try:
                cursor = connection.execute("SELECT * FROM chunks ORDER BY id")
                columns = [column[0] for column in cursor.description]
                chunks = [dict(zip(columns, row, strict=True)) for row in cursor]
                fts = [
                    list(row)
                    for row in connection.execute(
                        "SELECT rowid, search_text, document_key FROM chunks_fts ORDER BY rowid"
                    )
                ]
            finally:
                connection.close()
            libraries[label] = {"chunks": chunks, "fts": fts}
            for chunk in libraries[label]["chunks"]:
                chunk["public_chunk_id"] = ChunkIdentity.of(chunk)[0]
            if label == "shared":
                manifest = json.loads((directory / dense_index.NUMPY_MANIFEST).read_text())
                libraries[label]["vectors"] = {
                    name: {
                        "shape": list(array.shape),
                        "dtype": str(array.dtype),
                        "bytes": base64.b64encode(array.tobytes()).decode("ascii"),
                    }
                    for name in ("codes", "ids", "parameters", "centroid", "list_order")
                    for array in [np.load(directory / manifest[name], allow_pickle=False)]
                }
        (HERE / "corpus.json").write_text(
            json.dumps(libraries, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
        )


if __name__ == "__main__":
    main()
