"""The public retrieval entry preserves passage identities, order and measured scores."""

import asyncio
import json
import os

import pytest

from tests.fixtures.library_search_golden.generate import HERE, QUESTIONS, regenerate


def assert_same(actual, expected, path=""):
    """Keep identities and order exact while allowing only one micro-unit of score drift."""
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys(), path
        for key in expected:
            assert_same(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert len(actual) == len(expected), path
        for index, (got, wanted) in enumerate(zip(actual, expected, strict=True)):
            assert_same(got, wanted, f"{path}[{index}]")
    elif isinstance(expected, float) and path.endswith("score"):
        assert actual == pytest.approx(expected, abs=1e-6, rel=0), path
    else:
        assert actual == expected, path


def assert_scenario(actual, question):
    """A refreshed snapshot must still contain the behaviour its scenario promises."""
    sources, plan = actual["sources"], actual["plan"]
    assert sources
    if question.mode == "reference":
        assert {lane["language"] for lane in plan["lanes"]} == {"zh", "en"}
    if question.name == "keyword_library":
        assert actual["outcome"]["hybrid_failure"] == "dense_index_missing"
        assert plan["dense_inputs"] == plan["rerank_calls"] == []
    elif question.name == "vector_failure":
        assert plan["dense_inputs"] == [[question.query]]
        assert plan["rerank_calls"] == []
        assert actual["outcome"]["hybrid_failure"] == "hybrid_request_failed"
    elif question.name == "rerank_failure":
        assert plan["rerank_calls"]
        assert actual["outcome"]["hybrid_failure"] == "hybrid_request_failed"
    elif question.mode == "own":
        assert actual["outcome"]["failure"] is None
        assert {source["document_key"] for source in sources} == {"notes.pdf", "copy.pdf"}
        documents = plan["rerank_calls"][0]["documents"]
        assert len(documents) == len(set(documents)) == 34
        assert len(sources) == 40
    elif question.name == "document_scope":
        assert {source["document_key"] for source in sources} == {"botany.pdf"}
    elif question.name == "page_scope":
        assert {source["document_key"] for source in sources} == {"geometry.pdf"}
        assert all(8 <= source["page_index"] <= 14 for source in sources)
    elif question.name == "exclusions":
        assert {source["document_key"] for source in sources} == {"geometry.pdf"}
        assert all(source["page_index"] not in {2, 8, 9, 10, 11, 12} for source in sources)
        assert actual["outcome"]["held_passages"] > 0
    elif question.name == "discipline_backfill":
        assert plan["discipline_filter"] == {"status": "on", "backfill": "done"}
        assert plan["discipline_rounds"][0]["n_backfill"] > 0
    elif question.name == "figure_locator":
        assert plan["locator"]["figure_locator"] == {"labels": ["2-1"], "chunk_ids": [11]}
        assert [11] in plan["fusions"][0]["rankings"]
    elif question.name == "or_fallback":
        assert {hit["stage"] for call in plan["keyword_calls"] for hit in call["hits"]} == {"OR"}
    elif question.mode == "attachment":
        assert all(source["chunk_id"].startswith("attachment:") for source in sources)
        assert len(plan["rerank_calls"]) == 1
        assert actual["outcome"]["reason_code"] == "retrieved"
    if question.failure or question.library == "keywords":
        assert all(source["score"] is None for source in sources)
    else:
        assert plan["rerank_calls"]
        assert all(source["score"] is not None for source in sources)


@pytest.mark.parametrize("question", QUESTIONS, ids=lambda question: question.name)
def test_library_search_matches_golden(tmp_path, monkeypatch, question):
    actual = asyncio.run(regenerate(tmp_path, monkeypatch, question))
    assert_scenario(actual, question)
    path = HERE / (question.name + ".json")
    if os.environ.get("LIBRARY_SEARCH_GOLDEN_WRITE") == "1":
        path.write_text(json.dumps(actual, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    expected = json.loads(path.read_text(encoding="utf-8"))
    assert_same(actual, expected, question.name)
