"""Offline checks for the derived-index CLI and production measurement arm."""

import asyncio

import pytest

from scripts import measure_dense_retrieval as measurement

pytestmark = pytest.mark.usefixtures("http_log_levels")


def test_measure_production_arm_keeps_scope_scores_and_no_text():
    scope, calls = object(), []

    class Pipeline:
        async def search(self, query, kb, **kwargs):
            calls.append((query, kb, kwargs))
            return {
                "sources": [
                    {
                        "chunk_id": "synthetic-id",
                        "source_digest": "digest",
                        "page_index": 2,
                        "score": 0.8,
                        "text": "private synthetic text",
                    }
                ],
                "retrieval": {"degraded": False, "calibration": "bge_reranker"},
            }

    question = {
        "question": "synthetic request",
        "gold": {"source_digest": "digest", "start_page": 2, "end_page": 2},
    }
    result = asyncio.run(measurement.measure_production(Pipeline(), question, "books", scope))
    assert calls == [("synthetic request", "books", {"top_k": 10, "row_scope": scope})]
    assert result["sources"][0]["score"] == 0.8
    assert result["error"] is None and result["degraded"] is False
    assert "private" not in str(result)


def test_measure_production_error_is_sanitized():
    class Pipeline:
        async def search(self, *args, **kwargs):
            raise RuntimeError("private synthetic key and text")

    result = asyncio.run(
        measurement.measure_production(
            Pipeline(),
            {
                "question": "synthetic",
                "gold": {"source_digest": "digest", "start_page": 2, "end_page": 2},
            },
            "books",
            None,
        )
    )
    assert result["sources"] == [] and result["error"] == "RuntimeError"
    assert "private" not in str(result)
