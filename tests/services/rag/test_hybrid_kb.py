import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.client import (
    HybridUnavailable,
    SiliconFlow,
    retry_after,
    shared_client,
)
from deeptutor.services.rag.hybrid.config import HybridConfig
from deeptutor.services.rag.hybrid.numpy_dense import NumpySQ8
from deeptutor.services.rag.hybrid.ranking import reciprocal_rank_fusion
from deeptutor.services.rag.hybrid.search import rank_candidates
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage

API_ROOT = "https://provider.example/v1"


@pytest.fixture(autouse=True)
def endpoint_settings(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_URL", API_ROOT + "/embeddings")
    monkeypatch.setenv("DEEPTUTOR_KB_RERANK_URL", API_ROOT + "/rerank")
    monkeypatch.setenv("DEEPTUTOR_KB_API_KEY_ENV", "SILICONFLOW_API_KEY")
    monkeypatch.delenv("DEEPTUTOR_KB_EMBED_MODEL", raising=False)
    monkeypatch.delenv("DEEPTUTOR_KB_RERANK_MODEL", raising=False)
    monkeypatch.delenv("HYBRID_DENSE_BACKEND", raising=False)


def configured(**kwargs):
    return replace(HybridConfig.from_env(), **kwargs)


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
                "page_index": i,
                "page": i + 1,
                "locator_kind": "page",
                "content": f"synthetic vector {i}",
            }
            for i in range(5)
        ],
    )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(directory)
    return directory


class FakeEmbed:
    def __init__(self, fail_at=None):
        self.calls = []
        self.fail_at = fail_at

    async def embed(self, texts, **kwargs):
        if len(self.calls) == self.fail_at:
            raise HybridUnavailable("synthetic_failure")
        self.calls.append(texts)
        values = np.zeros((len(texts), 1024), dtype="float32")
        for i, text in enumerate(texts):
            values[i, int(text.rsplit(" ", 1)[1])] = 1
        return values


async def build(directory, client):
    return await dense.build_index(
        directory,
        client,
        batch_size=2,
        embed_url="http://infinity:7997/embeddings",
        key_env="INFINITY_API_KEY",
    )


@pytest.mark.asyncio
async def test_build_resume_real_mmap_and_cache(corpus):
    failing = FakeEmbed(fail_at=1)
    with pytest.raises(HybridUnavailable):
        await build(corpus, failing)
    assert json.loads((corpus / "bge_m3.build.json").read_text())["offset"] == 2
    assert not (corpus / "bge_m3.manifest.json").exists()
    assert not (corpus / dense.NUMPY_MANIFEST).exists()
    resumed = FakeEmbed()
    manifest = await build(corpus, resumed)
    assert [len(batch) for batch in resumed.calls] == [2, 1]
    loaded = dense.load_index(corpus)
    assert loaded is dense.load_index(corpus)
    assert isinstance(loaded.index, NumpySQ8)
    assert isinstance(loaded.index.codes, np.memmap)
    assert not loaded.index.codes.flags.writeable
    query = np.zeros((1, 1024), dtype="float32")
    query[0, 3] = 1
    rows = loaded.search(query, keep=lambda row: row["page_index"] != 1, top_k=2)
    assert rows[0]["page_index"] == 3
    assert manifest["count"] == 5
    assert all(row["page_index"] != 1 for row in rows)
    assert "synthetic vector" not in (corpus / dense.NUMPY_MANIFEST).read_text()


@pytest.mark.asyncio
async def test_stale_build_and_stale_load(corpus):
    await build(corpus, FakeEmbed())
    connection = storage.connect_database(storage.database_path(corpus))
    connection.execute("UPDATE chunks SET content='changed' WHERE id=1")
    connection.commit()
    connection.close()
    with pytest.raises(HybridUnavailable, match="dense_index_stale"):
        dense.load_index(corpus)
    with pytest.raises(HybridUnavailable, match="dense_build_stale"):
        await build(corpus, FakeEmbed())


def test_rrf_dedup_and_limit():
    a, b, c = [{"chunk_id": i} for i in range(3)]
    assert reciprocal_rank_fusion([[a, a, b], [b, c]], limit=3) == [b, a, c]
    assert reciprocal_rank_fusion([[], []]) == []
    assert reciprocal_rank_fusion([[a, b]], limit=1) == [a]


@pytest.mark.asyncio
async def test_retry_after_backoff_both_endpoints(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "not-a-real-key")
    calls, waits = {}, []

    def handle(request):
        path = request.url.path
        calls[path] = calls.get(path, 0) + 1
        assert request.headers["Authorization"] == "Bearer not-a-real-key"
        if calls[path] == 1:
            return httpx.Response(429, headers={"Retry-After": "2"}, json={})
        if calls[path] == 2:
            return httpx.Response(503, json={})
        if path.endswith("embeddings"):
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0] * 1024}]})
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.8}]})

    async def sleep(seconds):
        waits.append(seconds)

    client = SiliconFlow(configured(), transport=httpx.MockTransport(handle), sleep=sleep)
    assert (await client.embed(["synthetic"])).shape == (1, 1024)
    assert (await client.rerank("synthetic", [{"content": "synthetic"}]))[0]["score"] == 0.8
    assert waits[0] >= 2 and waits[2] >= 2
    assert 0 <= waits[1] <= 2 and 0 <= waits[3] <= 2
    assert client.admitted == 0


@pytest.mark.asyncio
async def test_queue_bound_shared_cancellation(monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "not-a-real-key")
    entered, release = asyncio.Event(), asyncio.Event()
    active = maximum = 0

    async def handle(request):
        nonlocal active, maximum
        active += 1
        maximum = max(active, maximum)
        entered.set()
        try:
            await release.wait()
            return httpx.Response(200, json={})
        finally:
            active -= 1

    client = SiliconFlow(
        configured(concurrency=1, queue_size=1), transport=httpx.MockTransport(handle)
    )
    first = asyncio.create_task(client.post(API_ROOT + "/rerank", {}))
    await entered.wait()
    second = asyncio.create_task(client.post(API_ROOT + "/embeddings", {}))
    await asyncio.sleep(0)
    with pytest.raises(HybridUnavailable, match="queue_full"):
        await client.post(API_ROOT + "/rerank", {})
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    release.set()
    await first
    assert maximum == 1 and client.admitted == 0
    assert shared_client() is shared_client()


@pytest.mark.asyncio
@pytest.mark.parametrize("status,attempts", [(429, 3), (500, 3), (401, 1)])
async def test_retry_exhaustion_sanitized(monkeypatch, status, attempts):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "never-emit-this")
    calls = 0

    def handle(request):
        nonlocal calls
        calls += 1
        return httpx.Response(status, text="secret student text")

    async def sleep(_):
        pass

    client = SiliconFlow(configured(attempts=3), transport=httpx.MockTransport(handle), sleep=sleep)
    with pytest.raises(HybridUnavailable, match="^hybrid_request_failed$"):
        await client.embed(["private question"])
    assert calls == attempts and client.admitted == 0


def test_retry_after_http_date_and_invalid(monkeypatch):
    fixed_now = datetime(2025, 1, 1, tzinfo=timezone.utc)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr("deeptutor.services.rag.hybrid.client.datetime", FrozenDateTime)
    date = format_datetime(fixed_now + timedelta(seconds=10), usegmt=True)
    assert retry_after(httpx.Response(429, headers={"Retry-After": date})) == pytest.approx(10)
    for raw in ("junk", "-2", "nan"):
        assert retry_after(httpx.Response(429, headers={"Retry-After": raw})) == 0


@pytest.mark.asyncio
async def test_retry_wait_deadline_preserves_fts(corpus, monkeypatch):
    await build(corpus, FakeEmbed())
    monkeypatch.setenv("SILICONFLOW_API_KEY", "synthetic-only")
    cancelled = False

    async def sleep(_seconds):
        nonlocal cancelled
        try:
            await asyncio.Event().wait()
        finally:
            cancelled = True

    client = SiliconFlow(
        configured(),
        sleep=sleep,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(429, headers={"Retry-After": "120"})
        ),
    )
    fts = [{"chunk_id": 1, "content": "synthetic", "bm25_score": 2}]
    rows, code = await rank_candidates(
        "synthetic",
        corpus,
        fts,
        lambda row: True,
        client=client,
        timeout=0.1,
    )
    assert rows == [dict(fts[0], score=None)] and code == "hybrid_deadline"
    assert cancelled and client.admitted == 0


def test_a_copy_of_a_held_passage_does_not_come_back(tmp_path, monkeypatch):
    """The same text has another id in another book, section or page."""
    from deeptutor.services.rag.hybrid import search
    from tests.services.rag.test_library_search_pipeline import _build

    pipeline, kb, _ = _build(tmp_path, ["linear.pdf"])
    monkeypatch.setattr(search, "audit_kb_coverage", lambda *_a, **_k: {"status": "complete"})
    pipeline._config = replace(pipeline._config, figure_retrieval=False)
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    first = asyncio.run(pipeline.search("eigenvalue", "books"))["sources"]
    held = [row["chunk_id"] for row in first]
    path = storage.database_path(kb / "version-1")
    connection = storage.connect_database(path)
    copies = [
        {
            "document_key": key,
            "source_digest": "b" * 64,
            "file_name": key,
            "locator_kind": "page",
            "page_index": 40 + i,
            "page": 41 + i,
            "content": text,
        }
        for key, texts in {
            "copy.pdf": [f" {row['text']}\n" for row in first],
            "new.pdf": ["An eigenvalue scales its eigenvector."],
        }.items()
        for i, text in enumerate(texts)
    ]
    for key in ("copy.pdf", "new.pdf"):
        storage.replace_document(
            connection,
            document_key=key,
            chunks=[row for row in copies if row["document_key"] == key],
        )
    connection.commit()
    connection.close()

    def found(**kwargs):
        result = asyncio.run(pipeline.search("eigenvalue", "books", **kwargs))
        return {row["document_key"] for row in result["sources"]}, result["retrieval"]

    assert "copy.pdf" in found()[0]
    documents, facts = found(exclude_chunk_ids=held)
    assert documents == {"new.pdf"}
    assert facts["held_passages"] == 2 * len(held)
    assert facts["held_text_unread"] is False
    documents, facts = found(exclude_chunk_ids=held, document_keys=["linear.pdf"])
    assert documents == set() and facts["held_passages"] == len(held)

    def unread(*_args):
        raise RuntimeError("no index")

    monkeypatch.setattr(search.ChunkRefReader, "read", unread)
    documents, facts = found(exclude_chunk_ids=held)
    assert "copy.pdf" in documents and "linear.pdf" not in documents
    assert facts["held_text_unread"] is True
    # Web pages and files of the student have no text in this index: nothing is missing then.
    assert found(exclude_chunk_ids=["web-a-b", "attachment:a:0:0"])[1]["held_text_unread"] is False


@pytest.mark.asyncio
async def test_rank_success_and_fallbacks(corpus, monkeypatch, caplog):
    fts = [{"chunk_id": 1, "content": "private synthetic", "score": 22, "bm25_score": 22}]
    ranked, reason = await rank_candidates("private query", corpus, fts, lambda row: True)
    assert reason == "dense_index_missing" and ranked[0]["score"] is None
    await build(corpus, FakeEmbed())
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    ranked, reason = await rank_candidates("private query", corpus, fts, lambda row: True)
    assert reason == "hybrid_key_absent" and ranked[0]["bm25_score"] == 22

    class Client(FakeEmbed):
        async def rerank(self, query, rows):
            return [dict(row, score=0.9 - i * 0.01) for i, row in enumerate(reversed(rows))]

    ranked, reason = await rank_candidates(
        "synthetic vector 3", corpus, fts, lambda row: row["chunk_id"] != 2, client=Client()
    )
    assert reason is None and ranked[0]["score"] == 0.9
    assert all(row["chunk_id"] != 2 for row in ranked)
    assert "private" not in caplog.text

    class Broken(Client):
        async def rerank(self, query, rows):
            raise HybridUnavailable("rerank_invalid")

    ranked, reason = await rank_candidates(
        "synthetic vector 3", corpus, fts, lambda row: True, client=Broken()
    )
    assert reason == "rerank_invalid"
    assert ranked == [dict(fts[0], score=None)]


@pytest.mark.asyncio
async def test_rank_secondary_label_weight_changes_order_without_changing_scores(monkeypatch):
    from deeptutor.services.rag.hybrid import search as search_module

    class Index:
        def search(self, embedding, *, keep, top_k):
            return [
                {"chunk_id": 1, "document_key": "secondary", "content": "secondary"},
                {"chunk_id": 2, "document_key": "primary", "content": "primary"},
                {"chunk_id": 3, "document_key": "backfill", "content": "backfill"},
            ]

    class Client:
        async def embed(self, texts):
            return np.zeros((1, 1024), dtype="float32")

        async def rerank(self, query, rows):
            scores = {"secondary": 0.9, "primary": 0.8, "backfill": 0.99}
            return [dict(row, score=scores[row["document_key"]]) for row in rows]

    async def direct_to_thread(function, *args, **kwargs):
        return function(*args, **kwargs)

    monkeypatch.setattr("deeptutor.services.rag.hybrid.search.load_index", lambda _: Index())
    monkeypatch.setattr(search_module.asyncio, "to_thread", direct_to_thread)
    fts = [
        {"chunk_id": 1, "document_key": "secondary", "content": "secondary"},
        {"chunk_id": 2, "document_key": "primary", "content": "primary"},
        {"chunk_id": 3, "document_key": "backfill", "content": "backfill", "backfill": True},
    ]

    weighted, failure = await rank_candidates(
        "query",
        Path("synthetic"),
        fts,
        lambda _: True,
        in_scope={"secondary", "primary"},
        secondary_keys={"secondary"},
        secondary_label_weight=0.8,
        client=Client(),
        timeout=5,
    )
    assert failure is None
    assert [row["document_key"] for row in weighted] == ["primary", "secondary", "backfill"]
    assert [row["score"] for row in weighted] == [0.8, 0.9, 0.99]

    unweighted, failure = await rank_candidates(
        "query",
        Path("synthetic"),
        fts,
        lambda _: True,
        in_scope={"secondary", "primary"},
        secondary_keys={"secondary"},
        secondary_label_weight=1.0,
        client=Client(),
        timeout=5,
    )
    assert failure is None
    assert [row["document_key"] for row in unweighted] == ["secondary", "primary", "backfill"]
    assert [row["score"] for row in unweighted] == [0.9, 0.8, 0.99]


@pytest.mark.asyncio
async def test_index_build_does_not_modify_contract_files(corpus):
    root = Path(__file__).resolve().parents[3]

    def contract_hashes():
        return {
            path.relative_to(root): hashlib.sha256(path.read_bytes()).digest()
            for path in (root / "contracts").rglob("*.json")
        }

    before = contract_hashes()
    await build(corpus, FakeEmbed())
    assert contract_hashes() == before


@pytest.mark.asyncio
async def test_restart_replaces_published_generation_and_archives_checkpoint(corpus):
    await build(corpus, FakeEmbed())
    previous = json.loads((corpus / dense.NUMPY_MANIFEST).read_bytes())
    client = FakeEmbed()
    current = await dense.build_index(
        corpus,
        client,
        batch_size=3,
        embed_url="http://infinity:7997/embeddings",
        key_env="INFINITY_API_KEY",
        restart=True,
    )
    assert sum(map(len, client.calls)) == 5
    assert current["codes"] != previous["codes"]
    # The old generation stays usable until the new manifest is published, then goes:
    # each generation of codes is ~333 MB on a disk-bound host.
    assert not (corpus / previous["codes"]).exists()
    assert (corpus / current["codes"]).is_file()
    assert list(corpus.glob("bge_m3.build.json.*.bak"))
    assert dense.load_index(corpus).index.ntotal == 5


def _numpy_generations(directory):
    return {path.name.split(".")[1] for path in directory.glob("bge_m3.*.codes.npy")}


@pytest.mark.asyncio
async def test_consecutive_native_builds_keep_one_numpy_generation(corpus):
    await build(corpus, FakeEmbed())
    for _ in range(2):
        await dense.build_index(
            corpus,
            FakeEmbed(),
            batch_size=3,
            embed_url="http://infinity:7997/embeddings",
            key_env="INFINITY_API_KEY",
            restart=True,
        )
    manifest = json.loads((corpus / dense.NUMPY_MANIFEST).read_bytes())
    assert _numpy_generations(corpus) == {manifest["codes"].split(".")[1]}
    referenced = {manifest[key] for key in ("codes", "ids", "parameters", "centroid", "list_order")}
    assert {path.name for path in corpus.glob("bge_m3.*.npy")} == referenced


@pytest.mark.asyncio
async def test_failed_native_build_removes_only_its_own_files(corpus, monkeypatch):
    await build(corpus, FakeEmbed())
    published = json.loads((corpus / dense.NUMPY_MANIFEST).read_bytes())
    # Leave format-1 rollback files next to the index; a failed build must not touch them.
    format1 = {"index": "bge_m3.legacy.faiss", "ids": "bge_m3.legacy.ids.npy"}
    for name in format1.values():
        (corpus / name).write_bytes(b"rollback")
    (corpus / "bge_m3.manifest.json").write_text(json.dumps(format1))
    before = {path.name for path in corpus.iterdir()}
    monkeypatch.setattr(dense, "_fingerprint", lambda directory, stamp: "changed-during-build")
    with pytest.raises(HybridUnavailable):
        await dense.build_index(
            corpus,
            FakeEmbed(),
            batch_size=3,
            embed_url="http://infinity:7997/embeddings",
            key_env="INFINITY_API_KEY",
            restart=True,
        )
    after = {path.name for path in corpus.iterdir() if not path.name.endswith(".bak")}
    assert {name for name in after if name.endswith(".npy")} == {
        name for name in before if name.endswith(".npy")
    }
    assert json.loads((corpus / dense.NUMPY_MANIFEST).read_bytes()) == published
    assert all((corpus / name).read_bytes() == b"rollback" for name in format1.values())


@pytest.mark.asyncio
async def test_fusion_uses_100_per_arm_but_only_reranks_50(corpus, monkeypatch):
    from deeptutor.services.rag.hybrid import search

    fts = [{"chunk_id": i, "content": f"FTS {i}"} for i in range(100)]
    vector = [{"chunk_id": i, "content": f"dense {i}"} for i in range(50, 150)]

    class Index:
        def search(self, embedding, *, keep, top_k):
            assert top_k == 100
            return vector

    class Client:
        async def embed(self, texts):
            return np.ones((1, 1024), dtype="float32")

        async def rerank(self, query, rows):
            assert len(rows) == 50
            assert len({row["chunk_id"] for row in rows} & set(range(50, 100))) > 25
            assert rows[0]["chunk_id"] == 50
            return [dict(row, score=0.9) for row in rows]

    monkeypatch.setattr(search, "load_index", lambda _: Index())
    ranked, reason = await rank_candidates(
        "synthetic", corpus, fts, lambda _: True, client=Client()
    )
    assert len(ranked) == 50 and reason is None


def test_real_pipeline_fts_without_any_judge_or_siliconflow_key(tmp_path, monkeypatch):
    from dataclasses import replace

    from tests.services.rag.test_library_search_pipeline import _build

    pipeline, _, _ = _build(tmp_path, ["linear.pdf"])
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    pipeline._judge = None
    pipeline._config = replace(pipeline._config, jev_url="", figure_retrieval=False)
    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert result["sources"] and "error_type" not in result
    assert all(row["score"] is None and "jev_score" not in row for row in result["sources"])
    assert result["retrieval"]["judge_requests"] == 0
    assert result["retrieval"]["degraded"] is True


def test_real_pipeline_dense_union_rerank_and_hard_scopes(tmp_path, monkeypatch):
    from dataclasses import replace

    from deeptutor.services.rag.hybrid import search
    from deeptutor.services.rag.pipelines.library_search.row_scope import RowScope
    from tests.services.rag.test_library_search_pipeline import _build

    pipeline, kb, _ = _build(tmp_path, ["complex.pdf", "linear.pdf", "guide.md"])
    pipeline._config = replace(pipeline._config, figure_retrieval=False)
    monkeypatch.setenv("SILICONFLOW_API_KEY", "synthetic-never-log")
    calls = []

    def handle(request):
        payload = json.loads(request.content)
        calls.append((request.url.path, payload))
        if request.url.path.endswith("embeddings"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"index": i, "embedding": [1.0] * 1024}
                        for i in range(len(payload["input"]))
                    ]
                },
            )
        documents = payload["documents"]
        scores = [0.95 if "conformal" in text else 0.4 for text in documents]
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": i, "relevance_score": score} for i, score in enumerate(scores)
                ]
            },
        )

    client = SiliconFlow(configured(), transport=httpx.MockTransport(handle))
    monkeypatch.setattr(search, "shared_client", lambda: client)
    asyncio.run(
        dense.build_index(
            kb / "version-1",
            client,
            batch_size=2,
            embed_url=API_ROOT + "/embeddings",
            key_env="SILICONFLOW_API_KEY",
        )
    )
    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert result["sources"][0]["document_key"] == "complex.pdf"  # dense-only hit
    assert result["sources"][0]["score"] == 0.95
    assert result["retrieval"]["degraded"] is False
    assert all("jev_score" not in row for row in result["sources"])
    assert pipeline._judge.calls == []
    excluded = result["sources"][0]["chunk_id"]
    scoped = asyncio.run(
        pipeline.search(
            "eigenvalue",
            "books",
            document_keys=["linear.pdf", "complex.pdf"],
            exclude_chunk_ids=[excluded],
            row_scope=RowScope(exclude_pages={"complex.pdf": ((6, 6),)}),
        )
    )
    assert {row["document_key"] for row in scoped["sources"]} == {"linear.pdf"}
    assert all(row["chunk_id"] != excluded for row in scoped["sources"])
    assert scoped["retrieval"]["degraded"] is True
    assert any(path.endswith("/rerank") for path, _ in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "results",
    [
        [{"index": 0, "relevance_score": float("inf")}],
        [{"index": 0, "relevance_score": True}],
        [{"index": 0, "relevance_score": 1.1}],
        [{"index": 1, "relevance_score": 0.5}],
        [],
    ],
)
async def test_invalid_rerank_is_not_reported_as_match(results, monkeypatch):
    monkeypatch.setenv("SILICONFLOW_API_KEY", "synthetic")

    def handle(_):
        # Encode non-finite values ourselves; httpx's json encoder rejects them.
        return httpx.Response(200, content=json.dumps({"results": results}))

    client = SiliconFlow(configured(), transport=httpx.MockTransport(handle))
    with pytest.raises(HybridUnavailable, match="^rerank_invalid$"):
        await client.rerank("synthetic", [{"content": "synthetic"}])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["embed", "rerank"])
async def test_unset_endpoint_restores_fts_without_http(corpus, monkeypatch, kind):
    from deeptutor.services.rag.hybrid import search

    await build(corpus, FakeEmbed())
    monkeypatch.delenv(f"DEEPTUTOR_KB_{kind.upper()}_URL")
    monkeypatch.setenv("SILICONFLOW_API_KEY", "synthetic")

    def forbidden(_request):
        pytest.fail("missing endpoint must not send any request")

    client = SiliconFlow(configured(), transport=httpx.MockTransport(forbidden))
    monkeypatch.setattr(search, "shared_client", lambda: client)
    log_calls = []
    monkeypatch.setattr(
        search.logger, "warning", lambda message, *args: log_calls.append((message, args))
    )
    fts = [{"chunk_id": 1, "content": "synthetic private", "bm25_score": 22}]
    ranked, code = await rank_candidates("private query", corpus, fts, lambda _: True)
    assert ranked == [dict(fts[0], score=None)]
    assert code == f"{kind}_url_absent"
    assert log_calls == [("kb_hybrid_degraded code=%s", (code,))]
    assert "private" not in str(log_calls)


@pytest.mark.asyncio
async def test_configured_urls_models_and_custom_key_env_are_used(monkeypatch):
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_URL", "https://embed.example/custom")
    monkeypatch.setenv("DEEPTUTOR_KB_RERANK_URL", "https://rank.example/score")
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_MODEL", "custom-embedding")
    monkeypatch.setenv("DEEPTUTOR_KB_RERANK_MODEL", "custom-reranker")
    monkeypatch.setenv("DEEPTUTOR_KB_API_KEY_ENV", "SYNTHETIC_PROVIDER_KEY")
    monkeypatch.setenv("SYNTHETIC_PROVIDER_KEY", "custom-secret")
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    calls = []

    def handle(request):
        payload = json.loads(request.content)
        calls.append((str(request.url), payload["model"]))
        assert request.headers["Authorization"] == "Bearer custom-secret"
        if payload["model"] == "custom-embedding":
            return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1] * 1024}]})
        return httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.7}]})

    client = SiliconFlow(configured(), transport=httpx.MockTransport(handle))
    await client.embed(["synthetic"])
    assert (await client.rerank("synthetic", [{"content": "synthetic"}]))[0]["score"] == 0.7
    assert calls == [
        ("https://embed.example/custom", "custom-embedding"),
        ("https://rank.example/score", "custom-reranker"),
    ]
    monkeypatch.delenv("SYNTHETIC_PROVIDER_KEY")
    with pytest.raises(HybridUnavailable, match="^hybrid_key_absent$"):
        await client.embed(["synthetic"])
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_configured_model_binds_build_resume_and_cached_load(corpus, monkeypatch):
    await build(corpus, FakeEmbed())
    original = dense.load_index(corpus)
    monkeypatch.setenv("DEEPTUTOR_KB_EMBED_MODEL", "custom-embedding")
    with pytest.raises(HybridUnavailable, match="^dense_index_stale$"):
        dense.load_index(corpus)
    with pytest.raises(HybridUnavailable, match="^dense_build_stale$"):
        await build(corpus, FakeEmbed())

    class Client(FakeEmbed):
        async def embed(self, texts, **kwargs):
            assert kwargs["model"] == "custom-embedding"
            return await super().embed(texts)

    manifest = await dense.build_index(
        corpus, Client(), embed_url=API_ROOT + "/embeddings", key_env="", restart=True
    )
    assert manifest["model"] == "custom-embedding"
    assert dense.load_index(corpus) is not original


def test_config_defaults_have_no_urls(monkeypatch):
    monkeypatch.delenv("DEEPTUTOR_KB_EMBED_URL")
    monkeypatch.delenv("DEEPTUTOR_KB_RERANK_URL")
    assert HybridConfig().embed_url == HybridConfig.from_env().embed_url == ""
    assert HybridConfig().rerank_url == HybridConfig.from_env().rerank_url == ""


@pytest.mark.asyncio
async def test_explicit_empty_key_env_allows_unauthenticated_local_build():
    def handle(request):
        assert "Authorization" not in request.headers
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1] * 1024}]})

    client = SiliconFlow(HybridConfig(), transport=httpx.MockTransport(handle))
    await client.embed(["synthetic"], url="http://local.example/embeddings", key_env="")


@pytest.mark.asyncio
async def test_a_second_copy_of_a_file_takes_no_place_in_the_rerank_pool(monkeypatch):
    from deeptutor.services.rag.hybrid import search as search_module

    rows = [
        {
            "chunk_id": f"{name}-{page}",
            "document_key": name,
            "source_digest": digest,
            "page_index": page,
            "content": f"text {page}",
        }
        for page in range(search_module.RERANK_POOL // 2)
        for name, digest in (("a", "same"), ("b", "same"), ("c", "different"))
    ]
    pools = []

    class Client:
        async def embed(self, _texts):
            return np.zeros((1, 1024), dtype="float32")

        async def rerank(self, _query, pool):
            pools.append(pool)
            return [dict(row, score=0.5) for row in pool]

    monkeypatch.setattr(
        search_module, "load_index", lambda _: SimpleNamespace(search=lambda *_a, **_k: [])
    )
    await rank_candidates("synthetic", Path("unused"), rows, None, client=Client())
    assert [row["document_key"] for row in pools[0]] == ["a", "c"] * (len(pools[0]) // 2)
    assert len(pools[0]) == search_module.RERANK_POOL
