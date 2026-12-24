"""Offline checks using synthetic text, SQLite and fake provider clients.

Run without application dependencies or pytest's application conftest:
    python -m unittest discover -s tests/scripts -p test_measure_dense_retrieval.py -v
"""

from __future__ import annotations

import asyncio
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from scripts import measure_dense_retrieval as m


def source(chunk_id: int, page: int | None = 2, digest: str = "digest") -> dict:
    return {"chunk_id": chunk_id, "source_digest": digest, "page_index": page}


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self):
        self.calls = []
        self.fail_on_call = None
        self.bad_indices = False

    async def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if len(self.calls) == self.fail_on_call:
            raise RuntimeError("synthetic-private-key BOOK TEXT provider body")
        body = kwargs["json"]
        if "documents" in body:
            return FakeResponse(
                {
                    "results": [
                        {"index": i, "relevance_score": float(i)}
                        for i in range(len(body["documents"]))
                    ]
                }
            )
        embedding = [1.0] + [0.0] * (m.DIMENSIONS - 1)
        return FakeResponse(
            {
                "data": [
                    {"index": 0 if self.bad_indices else i, "embedding": embedding}
                    for i in reversed(range(len(body["input"])))
                ]
            }
        )


class FakeJudge:
    requests_issued = 0

    def __init__(self, scores=None, exhausted=False):
        self.scores = scores
        self.exhausted = exhausted
        self.calls = []

    async def score(self, query, candidates):
        self.calls.append((query, candidates))
        self.requests_issued = 2
        return SimpleNamespace(
            scores=self.scores if self.scores is not None else [2.0] * len(candidates),
            requests_used=2,
            input_tokens=42,
            cost=None,
            budget_exhausted=self.exhausted,
        )


class PureTests(unittest.TestCase):
    def test_gold_digest_and_explicit_zero_based_inclusive_pages(self):
        gold = {"source_digest": "digest", "start_page": 0, "end_page": 2}
        for page in (0, 1, 2):
            self.assertTrue(m.gold_match(source(1, page), gold))
        for page in (-1, 3, None, True, "2"):
            self.assertFalse(m.gold_match(source(1, page), gold))
        self.assertFalse(m.gold_match(source(1, digest="other"), gold))
        self.assertFalse(m.gold_match({"page_index": 1, "document_key": "same"}, gold))
        self.assertFalse(m.gold_match({**source(1), "origin": "web"}, gold))
        self.assertFalse(m.gold_match({**source(1), "source_type": "web"}, gold))
        self.assertFalse(m.gold_match(source(1), {**gold, "source_digest": ""}))

    def test_metrics_first_hit_and_cutoffs(self):
        gold = {"source_digest": "digest", "start_page": 2, "end_page": 2}
        misses = [source(i, digest="miss") for i in range(10)]
        self.assertEqual(m.metrics([], gold), {"recall@5": 0, "recall@10": 0, "mrr": 0})
        for rank in (1, 5, 6, 10, 11):
            rows = misses[: rank - 1] + [source(99), source(100)]
            result = m.metrics(rows, gold)
            self.assertEqual(result["recall@5"], float(rank <= 5))
            self.assertEqual(result["recall@10"], float(rank <= 10))
            self.assertAlmostEqual(result["mrr"], 1 / rank)

    def test_cached_baseline_preserves_ranks_and_errors_are_misses(self):
        gold = {"source_digest": "digest", "start_page": 2, "end_page": 2}
        run = m.baseline_observation(
            {
                "runs": {
                    "kb": {
                        "sources": [{**source(1), "origin": "web"}, source(2)],
                        "seconds": 32.5,
                    }
                }
            }
        )
        self.assertEqual(m.metrics(run["sources"], gold)["mrr"], 0.5)
        self.assertEqual(len(run["sources"]), 2)
        hit = m.observation([source(2)], 1, 2)
        hit["metrics"] = m.metrics(hit["sources"], gold)
        error = m.observation([], 0, 0)
        error.update(error="incomplete_jev_scores", metrics=m.metrics([], gold))
        summary = m.summarize(
            [
                {"runs": dict.fromkeys(m.ARMS, hit)},
                {"runs": dict.fromkeys(m.ARMS, error)},
            ]
        )
        self.assertEqual(summary["E"]["errors"], 1)
        self.assertEqual(summary["E"]["metrics"]["recall@5"], 0.5)
        self.assertEqual(summary["E"]["p50_seconds"], 3)
        self.assertIsNone(summary["E"]["jev_usage"]["input_tokens"]["total"])

    def test_rrf_consensus_duplicates_ties_and_limit(self):
        self.assertEqual(m.rrf([[1, 2, 3], [3, 4, 1]]), [1, 3, 2, 4])
        self.assertEqual(m.rrf([[9, 9, 3], [3]], limit=2), [3, 9])
        self.assertEqual(m.rrf([[8], [2]]), [2, 8])
        self.assertEqual(m.rrf([]), [])
        self.assertEqual(len(m.rrf([list(range(90))])), 50)
        # k=60 (rather than score addition or a different rank constant).
        self.assertEqual(
            m.rrf([[1] + list(range(3, 70)) + [2], [2]]), [2] + [1] + list(range(3, 51))
        )

    def test_dense_known_cosines_mask_ties_and_blocks(self):
        matrix = m.normalize([[1, 0], [3, 4], [-1, 0], [1, 0]], dimensions=2).astype("f2")
        self.assertEqual(m.dense_top_k(matrix, np.array([1, 0]), np.ones(4, bool), 3), [0, 3, 1])
        self.assertEqual(
            m.dense_top_k(matrix, np.array([1, 0]), np.array([0, 1, 1, 0], bool), 10), [1, 2]
        )
        self.assertEqual(m.dense_top_k(matrix, np.array([1, 0]), np.zeros(4, bool), 10), [])
        large = np.tile(np.array([0, 1], dtype="f2"), (8200, 1))
        large[-1] = [1, 0]
        self.assertEqual(m.dense_top_k(large, np.array([1, 0]), np.ones(8200, bool), 1), [8199])

    def test_invalid_vectors(self):
        for value in ([[0, 0]], [[float("nan"), 1]], [[float("inf"), 1]], [[1]], [1, 2]):
            with self.assertRaises(m.MeasurementError):
                m.normalize(value, dimensions=2)

    def test_resumable_offsets_not_sqlite_ids_or_batch_numbers(self):
        for offset in (0, 1, 63, 64, 65, 130):
            self.assertEqual(
                m.resume_offset({"offset": offset, "complete": offset == 130}, 130), offset
            )
        for offset in (-1, 131, True, 1.2, None):
            with self.assertRaises(m.MeasurementError):
                m.resume_offset({"offset": offset, "complete": False}, 130)
        with self.assertRaises(m.MeasurementError):
            m.resume_offset({"offset": 130, "complete": False}, 130)

    def test_endpoint_forms_and_credentials_rejected(self):
        for suffix in ("", "/", "/v1", "/v1/", "/v1/embeddings"):
            self.assertEqual(
                m.embedding_url("http://infinity:7997" + suffix),
                "http://infinity:7997/v1/embeddings",
            )
        self.assertEqual(
            m.embedding_url("https://embed.example/custom"), "https://embed.example/custom"
        )
        for raw in ("", "file:///tmp/x", "http://key@host", "https://host?key=secret"):
            with self.assertRaises(m.MeasurementError):
                m.embedding_url(raw)

    def test_output_inside_repo_or_symlink_rejected(self):
        with self.assertRaises(m.MeasurementError):
            m.external_path(m.ROOT / "results.json")
        with tempfile.TemporaryDirectory() as folder:
            link = Path(folder) / "link"
            link.symlink_to(m.ROOT, target_is_directory=True)
            with self.assertRaises(m.MeasurementError):
                m.write_json(link / "results.json", {})


class StorageTests(unittest.TestCase):
    def setUp(self):
        settings = patch.dict(
            "os.environ",
            {
                "DEEPTUTOR_KB_API_KEY_ENV": "",
                "DEEPTUTOR_KB_EMBED_API_KEY_ENV": "",
                "DEEPTUTOR_KB_RERANK_URL": "https://rerank.example/custom",
                "DEEPTUTOR_KB_EMBED_MODEL": m.EMBED_MODEL,
                "DEEPTUTOR_KB_RERANK_MODEL": m.RERANK_MODEL,
            },
        )
        settings.start()
        self.addCleanup(settings.stop)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.out = Path(self.temp.name)
        self.connection = sqlite3.connect(":memory:")
        self.addCleanup(self.connection.close)
        self.connection.execute(
            "CREATE TABLE chunks (id INTEGER PRIMARY KEY, document_key TEXT, "
            "source_digest TEXT, page_index INTEGER, content TEXT)"
        )
        self.connection.executemany(
            "INSERT INTO chunks VALUES (?, ?, ?, ?, ?)",
            [
                (7, "book", "digest", 0, "PRIVATE BOOK TEXT first"),
                (19, "book", "digest", 2, "PRIVATE BOOK TEXT second"),
                (91, "book2", "digest2", None, "PRIVATE BOOK TEXT third"),
            ],
        )
        self.chunks, self.scope, self.fingerprint = m.snapshot_rows(self.connection)
        self.identity = m.vector_identity(
            "kb_textbooks", {"version": "version-3"}, self.fingerprint
        )

    def test_snapshot_no_text_export_and_content_change_detected(self):
        self.assertEqual([row["chunk_id"] for row in self.chunks], [7, 19, 91])
        self.assertEqual(set(self.chunks[0]), set(m.LOCATOR_FIELDS))
        self.assertNotIn("PRIVATE", json.dumps(self.chunks))
        self.assertEqual(self.scope[0], {"document_key": "book", "page_index": 0})
        self.connection.execute("UPDATE chunks SET content='changed' WHERE id=19")
        self.assertNotEqual(m.snapshot_rows(self.connection)[2], self.fingerprint)

    def test_interrupt_resume_and_vector_io(self):
        client = FakeClient()
        client.fail_on_call = 2
        store = m.VectorStore(self.out, self.identity, self.chunks)
        with redirect_stderr(io.StringIO()), self.assertRaises(RuntimeError):
            asyncio.run(m.embed_corpus(self.connection, store, client, "http://fake", 2))
        self.assertEqual(m.read_json(self.out / "manifest.json")["offset"], 2)
        with self.assertRaises(m.MeasurementError):
            m.load_vectors(self.out, self.identity, self.chunks)
        resumed = m.VectorStore(self.out, self.identity, self.chunks)
        client = FakeClient()
        with redirect_stderr(io.StringIO()) as progress:
            asyncio.run(m.embed_corpus(self.connection, resumed, client, "http://fake", 2))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][1]["json"]["input"], ["PRIVATE BOOK TEXT third"])
        self.assertIn("committed offset: 2/3", progress.getvalue())
        self.assertIn("chunks/s", progress.getvalue())
        vectors = m.load_vectors(self.out, self.identity, self.chunks)
        self.assertEqual(vectors.dtype, np.float16)
        np.testing.assert_allclose(np.linalg.norm(vectors.astype("f4"), axis=1), 1)
        self.assertEqual(vectors.shape, (3, 1024))
        # Completed embed makes no new requests.
        with redirect_stderr(io.StringIO()):
            asyncio.run(m.embed_corpus(self.connection, resumed, client, "http://fake", 64))
        self.assertEqual(len(client.calls), 1)
        for name in ("manifest.json", "chunk_ids.json"):
            text = (self.out / name).read_text()
            self.assertNotIn("PRIVATE BOOK TEXT", text)
            self.assertNotIn("synthetic-private-key", text)

    def test_uncommitted_rows_are_overwritten(self):
        store = m.VectorStore(self.out, self.identity, self.chunks)
        first = np.zeros((1, 1024), dtype="f4")
        first[0, 0] = 1
        store.append(0, first)
        store.vectors[1:] = 42
        store.vectors.flush()
        resumed = m.VectorStore(self.out, self.identity, self.chunks)
        tail = np.zeros((2, 1024), dtype="f4")
        tail[:, 1] = 1
        resumed.append(1, tail)
        vectors = m.load_vectors(self.out, self.identity, self.chunks)
        np.testing.assert_array_equal(vectors[0], first[0])
        np.testing.assert_array_equal(vectors[1:], tail)
        with self.assertRaises(m.MeasurementError):
            resumed.append(1, tail)

    def test_resume_rejects_identity_chunk_order_and_file_corruption(self):
        store = m.VectorStore(self.out, self.identity, self.chunks)
        with self.assertRaises(m.MeasurementError):
            m.VectorStore(self.out, {**self.identity, "fingerprint": "changed"}, self.chunks)
        with self.assertRaises(m.MeasurementError):
            m.VectorStore(self.out, self.identity, list(reversed(self.chunks)))
        store.append(0, [[1] + [0] * 1023] * 3)
        store.vectors[1] = 0
        store.vectors.flush()
        with self.assertRaises(m.MeasurementError):
            m.load_vectors(self.out, self.identity, self.chunks)
        store.path.unlink()
        with self.assertRaises(m.MeasurementError):
            m.VectorStore(self.out, self.identity, self.chunks)

    def test_vector_shape_and_dtype_validation(self):
        for shape, dtype in (((3, 1024), "f4"), ((2, 1024), "f2"), ((3, 512), "f2")):
            with tempfile.TemporaryDirectory() as folder:
                out = Path(folder)
                m.VectorStore(out, self.identity, self.chunks)
                matrix = np.lib.format.open_memmap(
                    out / "vectors.f16.npy", mode="w+", dtype=dtype, shape=shape
                )
                matrix.flush()
                with self.assertRaises(m.MeasurementError):
                    m.VectorStore(out, self.identity, self.chunks)

    def test_embedding_response_indices_reordered_and_validated(self):
        client = FakeClient()
        vectors = asyncio.run(m.embed_texts(client, "http://fake", ["a", "b"]))
        self.assertEqual(vectors.shape, (2, 1024))
        client.bad_indices = True
        with self.assertRaises(m.MeasurementError):
            asyncio.run(m.embed_texts(client, "http://fake", ["a", "b"]))

    def test_configured_endpoint_models_and_key_names(self):
        client = FakeClient()
        settings = {
            "DEEPTUTOR_KB_API_KEY_ENV": "CUSTOM_RANK_KEY",
            "DEEPTUTOR_KB_EMBED_API_KEY_ENV": "CUSTOM_EMBED_KEY",
            "CUSTOM_RANK_KEY": "synthetic-rank-secret",
            "CUSTOM_EMBED_KEY": "synthetic-embed-secret",
            "DEEPTUTOR_KB_EMBED_MODEL": "custom-embedding",
            "DEEPTUTOR_KB_RERANK_MODEL": "custom-reranker",
            "DEEPTUTOR_KB_RERANK_URL": "https://rank.example/custom",
        }
        with patch.dict("os.environ", settings):
            asyncio.run(m.embed_texts(client, "https://embed.example/custom", ["synthetic"]))
            asyncio.run(m.provider_rerank(client, "query", [{"content": "synthetic"}]))
            identity = m.vector_identity("books", {"version": "v1"}, "fingerprint")
        self.assertEqual(identity["model"], "custom-embedding")
        self.assertEqual(client.calls[0][0], "https://embed.example/custom")
        self.assertEqual(client.calls[1][0], "https://rank.example/custom")
        for call, model, secret in zip(
            client.calls,
            ("custom-embedding", "custom-reranker"),
            ("synthetic-embed-secret", "synthetic-rank-secret"),
        ):
            self.assertEqual(call[1]["json"]["model"], model)
            self.assertEqual(call[1]["headers"], {"Authorization": f"Bearer {secret}"})

    def test_unset_rerank_endpoint_never_sends_request(self):
        client = FakeClient()
        with patch.dict("os.environ", {"DEEPTUTOR_KB_RERANK_URL": ""}):
            with self.assertRaises(m.MeasurementError):
                asyncio.run(m.provider_rerank(client, "query", [{"content": "synthetic"}]))
        self.assertEqual(client.calls, [])

    def test_cli_options_override_environment(self):
        captured = []

        async def run(args):
            import os

            captured.append((args, dict(os.environ)))
            return 0

        with (
            patch.object(m, "run", run),
            patch.object(m.logging, "disable"),
            patch.dict("os.environ"),
        ):
            result = m.main(
                [
                    "measure",
                    "--kb",
                    "kb_sample",
                    "--out",
                    "/tmp/dense-config-test",
                    "--questions",
                    "/tmp/questions.json",
                    "--baseline",
                    "/tmp/baseline.json",
                    "--vectors",
                    "/tmp/vectors",
                    "--embed-url",
                    "https://embed.example/custom",
                    "--rerank-url",
                    "https://rank.example/score",
                    "--embed-model",
                    "custom-embedding",
                    "--rerank-model",
                    "custom-reranker",
                    "--key-env",
                    "CUSTOM_KEY",
                ]
            )
        self.assertEqual(result, 0)
        args, env = captured[0]
        self.assertEqual(args.embed_url, "https://embed.example/custom")
        self.assertEqual(env["DEEPTUTOR_KB_EMBED_URL"], "https://embed.example/custom")
        self.assertEqual(env["DEEPTUTOR_KB_RERANK_URL"], "https://rank.example/score")
        self.assertEqual(env["DEEPTUTOR_KB_EMBED_MODEL"], "custom-embedding")
        self.assertEqual(env["DEEPTUTOR_KB_RERANK_MODEL"], "custom-reranker")
        self.assertEqual(env["DEEPTUTOR_KB_API_KEY_ENV"], "CUSTOM_KEY")

    def test_full_measurement_with_fakes_and_no_text_output(self):
        question = {
            "id": "q1",
            "question": "PRIVATE QUESTION",
            "gold": {
                "document_key": "book",
                "source_digest": "digest",
                "start_page": 0,
                "end_page": 2,
            },
        }
        baseline = {
            "runs": {
                "kb": {
                    "sources": [{**source(19), "content": "PRIVATE BASELINE"}],
                    "seconds": 32.5,
                    "error": None,
                }
            }
        }
        vectors = np.zeros((3, 1024), dtype="f2")
        vectors[:, 0] = 1
        client, judge = FakeClient(), FakeJudge()
        searches = []

        def search(query, top_k):
            searches.append((query, top_k))
            return [source(91, None, "digest2"), source(19)]

        with patch.dict("os.environ", {"SILICONFLOW_API_KEY": "synthetic-private-key"}):
            record = asyncio.run(
                m.measure_question(
                    question,
                    baseline,
                    vectors,
                    self.chunks,
                    np.array([True, True, False]),
                    self.connection,
                    search,
                    client,
                    "http://fake",
                    judge,
                    100,
                )
            )
        self.assertEqual(len(client.calls), 2)  # One embedding and one rerank, no baseline call.
        self.assertEqual(searches, [("PRIVATE QUESTION", 100)])
        self.assertEqual(len(judge.calls), 1)
        self.assertTrue(all(run["error"] is None for run in record["runs"].values()))
        self.assertEqual(record["runs"]["A"]["seconds"], 32.5)
        self.assertIsNone(record["runs"]["A"]["timing_seconds"]["retrieval"])
        self.assertEqual(record["runs"]["E"]["jev_usage"]["input_tokens"], 42)
        self.assertIsNone(record["runs"]["E"]["jev_usage"]["cost"])
        for arm in m.ARMS[1:]:
            self.assertNotIn(91, [row["chunk_id"] for row in record["runs"][arm]["sources"]])
        for arm in ("D", "E"):
            self.assertEqual(
                record["runs"][arm]["timing_seconds"]["retrieval"],
                record["runs"]["C"]["timing_seconds"]["retrieval"],
            )
        report = {"complete": True, "records": [record], "limits": m.LIMITS}
        m.save_report(self.out, report)
        self.assertEqual(report["summary"]["E"]["jev_usage"]["cost"]["total"], None)
        for filename in ("results.json", "summary.md"):
            text = (self.out / filename).read_text()
            for private in ("PRIVATE", "synthetic-private-key", "content", "excerpt"):
                # The explanatory word "excerpts" is allowed in the report limits.
                if private == "excerpt":
                    continue
                self.assertNotIn(private, text)

    def test_stage_failure_is_safe_and_counts_as_misses(self):
        client = FakeClient()
        client.fail_on_call = 1
        baseline = {"runs": {"kb": {"sources": [], "seconds": 1, "error": None}}}
        record = asyncio.run(
            m.measure_question(
                {
                    "id": "q",
                    "question": "PRIVATE QUESTION",
                    "gold": {"source_digest": "digest", "start_page": 0, "end_page": 2},
                },
                baseline,
                np.zeros((3, 1024), "f2"),
                self.chunks,
                np.ones(3, bool),
                self.connection,
                lambda *_: self.fail("FTS called after embedding failure"),
                client,
                "http://fake",
                FakeJudge(),
                100,
            )
        )
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(record["runs"]["B"]["error"], "RuntimeError")
        self.assertEqual(record["runs"]["E"]["jev_usage"]["requests"], 0)
        self.assertNotIn("PRIVATE", json.dumps(record))
        summary = m.summarize([record])
        for arm in m.ARMS[1:]:
            self.assertEqual(summary[arm]["errors"], 1)
            self.assertEqual(summary[arm]["metrics"]["mrr"], 0)
            self.assertIsNone(summary[arm]["p50_seconds"])

    def test_reranker_failure_does_not_skip_jev(self):
        client, judge = FakeClient(), FakeJudge()
        client.fail_on_call = 2
        vectors = np.zeros((3, 1024), "f2")
        vectors[:, 0] = 1
        question = {
            "id": "q",
            "question": "query",
            "gold": {"source_digest": "digest", "start_page": 0, "end_page": 2},
        }
        baseline = {"runs": {"kb": {"sources": [], "seconds": 1}}}
        with patch.dict("os.environ", {"SILICONFLOW_API_KEY": "synthetic-private-key"}):
            record = asyncio.run(
                m.measure_question(
                    question,
                    baseline,
                    vectors,
                    self.chunks,
                    np.ones(3, bool),
                    self.connection,
                    lambda *_: [source(19)],
                    client,
                    "http://fake",
                    judge,
                    100,
                )
            )
        self.assertEqual(record["runs"]["D"]["error"], "RuntimeError")
        self.assertIsNone(record["runs"]["E"]["error"])
        self.assertEqual(len(judge.calls), 1)
        self.assertNotIn("synthetic-private-key", json.dumps(record))

    def test_siliconflow_truncation_and_jev_incomplete(self):
        rows = [{**source(1), "content": "a" * 2000}, {**source(2), "content": "b"}]
        client = FakeClient()
        with patch.dict("os.environ", {"SILICONFLOW_API_KEY": "synthetic-private-key"}):
            ranked = asyncio.run(m.provider_rerank(client, "query", rows))
        self.assertEqual([row["chunk_id"] for row in ranked], [2, 1])
        request = client.calls[0][1]["json"]
        self.assertEqual(len(request["documents"][0]), 1500)
        self.assertFalse(request["return_documents"])
        for judge in (FakeJudge([1, None]), FakeJudge([1, 2], exhausted=True)):
            ranked, usage, complete = asyncio.run(m.jev_rerank(judge, "query", rows))
            self.assertFalse(complete)
            self.assertEqual(ranked, [])
            self.assertEqual(usage["requests"], 2)
            self.assertEqual(len(judge.calls[0][1][0]), 2000)  # Production fits its own text.

    def test_dataset_alignment_and_rejected_entries(self):
        gold = {"document_key": "book", "source_digest": "digest", "start_page": 0, "end_page": 2}
        settings = {"kb": "kb_textbooks", "section_ids": ["q", "rejected"]}
        cache = {
            "version": 1,
            "settings": settings,
            "questions": {
                "q": {"id": "q", "status": "ready", "gold": gold, "question": "query"},
                "rejected": {"status": "rejected", "excerpt": "PRIVATE"},
            },
        }
        baseline = {
            "settings": settings,
            "complete": True,
            "records": [{"id": "q", "gold": gold, "runs": {"kb": {}}}],
        }
        qpath, bpath = self.out / "questions.json", self.out / "baseline.json"
        m.write_json(qpath, cache)
        m.write_json(bpath, baseline)
        questions, records = m.load_dataset(qpath, bpath, "kb_textbooks")
        self.assertEqual([row["id"] for row in questions], ["q"])
        self.assertEqual(list(records), ["q"])
        baseline["records"][0]["gold"] = {**gold, "source_digest": "different"}
        m.write_json(bpath, baseline)
        with self.assertRaises(m.MeasurementError):
            m.load_dataset(qpath, bpath, "kb_textbooks")
        baseline["records"] = []
        m.write_json(bpath, baseline)
        with self.assertRaises(m.MeasurementError):
            m.load_dataset(qpath, bpath, "kb_textbooks")


if __name__ == "__main__":
    unittest.main()
