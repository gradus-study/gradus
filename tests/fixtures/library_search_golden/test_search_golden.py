"""Public backend entries must preserve the frozen plan and real-service results."""

import asyncio
from functools import wraps
import json
from pathlib import Path
import sqlite3
from uuid import UUID, uuid5

import pytest

from deeptutor.services.rag.library_search_client import LibrarySearchClient
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.row_scope import PageBounds, RowScope
from tests.fixtures.library_search_golden.generate import HERE, QUESTIONS, Model


def assert_same(actual, expected, path=""):
    """Compare stable outputs exactly, allowing only a micro-unit of score drift."""
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys(), path
        for key in expected:
            assert_same(actual[key], expected[key], f"{path}.{key}")
    elif isinstance(expected, list):
        assert len(actual) == len(expected), f"{path}: {len(actual)} != {len(expected)}"
        for index, (got, wanted) in enumerate(zip(actual, expected, strict=True)):
            assert_same(got, wanted, f"{path}[{index}]")
    elif isinstance(expected, float) and path.endswith("score"):
        assert actual == pytest.approx(expected, abs=1e-6, rel=0), path
    else:
        assert actual == expected, path


def expected_plan(golden, corpus):
    """Translate the recorded local recall inputs into the HTTP plan's vocabulary."""
    request, trace = golden["request"], golden["plan"]
    own = request["library"] == "own"
    scope = request.get("document_keys")
    if own:
        scope = ["copy.pdf", "notes.pdf"]
    elif request.get("discipline"):
        scope = trace["keyword_calls"][0]["document_keys"]
    queries = []
    for index, query in enumerate(trace["query_order"]):
        call = next(
            call
            for call in trace["keyword_calls"]
            if call["queries"] == [query] and call["document_keys"] == scope
        )
        queries.append(
            {
                "query": query,
                "lane": f"own-{index}" if own else f"query-{index}",
                "recall_count": call["per_query_limit"],
                "document_keys": scope,
                "document_weights": call["doc_weights"],
            }
        )
    by_internal = {row["id"]: row["public_chunk_id"] for row in corpus["chunks"]}
    reserved = trace.get("locator", {}).get("figure_locator", {}).get("chunk_ids", [])
    if own:
        groups = {}
        for row in corpus["chunks"]:
            if not any("\u4e00" <= char <= "\u9fff" for char in row["content"]):
                groups.setdefault(row["content"], []).append(row["public_chunk_id"])
        return {
            "question": request["question"],
            "keyword_queries": queries,
            "vector_mode": "disabled",
            "merge_mode": "keyword_groups",
            "keyword_group_cap": trace["own_group_cap"],
            "candidate_cap": trace["rerank_pool"],
            "additional_chunk_ids": [identity for copies in groups.values() for identity in copies],
        }
    return {
        "question": request["question"],
        "reserved_chunk_ids": [by_internal[value] for value in reserved],
        "keyword_queries": queries,
        "vector_mode": "eligible_documents",
        "in_scope_document_keys": scope if request.get("discipline") else None,
        "backfill": {
            "minimum_candidates": 60,
            "queries": [{**query, "document_keys": None} for query in queries],
        }
        if request.get("discipline")
        else None,
        "secondary_document_keys": [],
        "secondary_weight": 0.8,
        "candidate_cap": trace["rerank_pool"],
    }


def translate_service_ids(plan, library_search, label, chunks):
    """Express recorded local identifiers as the service's migrated identifiers."""
    mapping_path = Path(library_search.environment["LIBRARY_SEARCH_DATA_DIR"]) / (
        "service-row-ids.sqlite3"
    )
    with sqlite3.connect(mapping_path) as connection:
        by_kind = {
            kind: dict(
                connection.execute(
                    "SELECT old_id, new_id FROM library_id_map "
                    "WHERE library_label=? AND entity_kind=?",
                    (label, kind),
                )
            )
            for kind in ("document", "passage")
        }

    def documents(values):
        return None if values is None else [by_kind["document"][value] for value in values]

    passages = {row["public_chunk_id"]: by_kind["passage"][row["public_chunk_id"]] for row in chunks}
    for query in plan["keyword_queries"]:
        query["document_keys"] = documents(query["document_keys"])
        query["document_weights"] = {
            by_kind["document"][key]: value
            for key, value in query["document_weights"].items()
        }
    for key in ("in_scope_document_keys", "secondary_document_keys"):
        if plan.get(key) is not None:
            plan[key] = documents(plan[key])
    for key in ("reserved_chunk_ids", "additional_chunk_ids"):
        if key in plan:
            plan[key] = [passages[value] for value in plan[key]]
    if plan.get("backfill") is not None:
        for query in plan["backfill"]["queries"]:
            query["document_keys"] = documents(query["document_keys"])
            query["document_weights"] = {
                by_kind["document"][key]: value
                for key, value in query["document_weights"].items()
            }
    return plan


@pytest.fixture(params=QUESTIONS, ids=lambda question: question.name)
def golden_run(request, library_search, monkeypatch, tmp_path, explicit_account):
    question = request.param
    golden = json.loads((HERE / f"{question.name}.json").read_text(encoding="utf-8"))
    corpus = json.loads((HERE / "corpus.json").read_text(encoding="utf-8"))
    labels = json.loads((library_search.root / "scenarios.json").read_text(encoding="utf-8"))
    check = "plan" if request.node.originalname == "test_backend_sends_recorded_plan" else "output"
    label = labels.get(f"{question.name}-{check}")
    base = library_search.libraries[label].parents[1] if label else tmp_path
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
    sent = []
    send = LibrarySearchClient._post

    @wraps(send)
    async def observe(client, operation, payload):
        recorded = {"path": f"/internal/lib/{operation}", "body": payload}
        sent.append(recorded)
        response = await send(client, operation, payload)
        recorded["response"] = response
        return response

    monkeypatch.setattr(LibrarySearchClient, "_post", observe)
    library_search.models.failure = question.failure
    kwargs = {
        key: value
        for key, value in golden["request"].items()
        if key in {"top_k", "document_keys", "exclude_chunk_ids", "discipline"}
    }
    if row_scope := golden["request"].get("row_scope"):
        bounds = row_scope.get("page_bounds")
        kwargs["row_scope"] = RowScope(
            documents=frozenset(row_scope["documents"]) if row_scope["documents"] else None,
            exclude_documents=frozenset(row_scope["exclude_documents"]),
            exclude_pages={
                key: tuple(map(tuple, ranges)) for key, ranges in row_scope["exclude_pages"].items()
            },
            page_bounds=PageBounds(**bounds) if bounds else None,
        )
    if label:
        mapping_path = Path(library_search.environment["LIBRARY_SEARCH_DATA_DIR"]) / (
            "service-row-ids.sqlite3"
        )
        with sqlite3.connect(mapping_path) as connection:
            migrated = {
                kind: dict(
                    connection.execute(
                        "SELECT old_id, new_id FROM library_id_map "
                        "WHERE library_label=? AND entity_kind=?",
                        (label, kind),
                    )
                )
                for kind in ("document", "passage")
            }
        indexed_corpus = corpus["own" if question.mode == "own" else question.library]
        passage_ids = {
            row["public_chunk_id"]: migrated["passage"][row["public_chunk_id"]]
            for row in indexed_corpus["chunks"]
        }
        if kwargs.get("exclude_chunk_ids") is not None:
            kwargs["exclude_chunk_ids"] = [
                passage_ids[value] for value in kwargs["exclude_chunk_ids"]
            ]

    async def run():
        if question.mode == "own":
            result = await pipeline.search_own_libraries(
                question.query, {label: base / label}, intent=None
            )
            return result["own"].sources
        if question.mode == "attachment":
            from deeptutor.adapters.tm_service.student_content_search import search_student_content
            from deeptutor.services.session import get_session_store
            from tests.adapters.test_tm_search_material_kind import send as send_attachment
            from tests.services.rag.long_attachment import store_attachment

            await get_session_store().create_session(session_id="session-1")
            await send_attachment("session-1", "a1", turn_id="turn-1")
            pages = [
                row["content"]
                for row in corpus["own"]["chunks"]
                if row["document_key"] == "notes.pdf"
            ]
            store_attachment(pages)
            response = await search_student_content("turn-1", question.query, top_k=10)
            return [source.model_dump() for source in response.sources]
        result = await pipeline.search(question.query, label, **kwargs)
        return result["sources"]

    sources = asyncio.run(run())
    if label:
        # Migration deliberately assigns label-scoped UUIDs; compare legacy identities bijectively.
        namespace = UUID("a7d95ea5-8c12-5ae8-a4bc-8fe4b5b6a79c")
        identities = {
            str(
                uuid5(
                    namespace,
                    f"gradus-library-import-v1\0{label}\0passage\0{row['public_chunk_id']}",
                )
            ): row["public_chunk_id"]
            for row in corpus["own" if question.mode == "own" else question.library]["chunks"]
        }
    else:
        identities = {}
    actual = [
        {
            "chunk_id": identities.get(row["chunk_id"], row["chunk_id"]),
            "document_key": row.get("document_key"),
            "page_index": row.get("page_index"),
            "score": row.get("score"),
            "library_ref": (
                "own"
                if question.mode == "own" and row.get("library_ref") == label
                else row.get("library_ref")
            ),
        }
        for row in sources
    ]
    return question, golden, corpus, sent, actual, library_search.models.requests


def test_backend_sends_recorded_plan(golden_run, library_search):
    question, golden, corpus, sent, _sources, model_requests = golden_run
    if question.name == "keyword_library":
        assert not any(
            item["kind"] == "embeddings"
            for item in library_search.startup_model_requests
        )
    if question.mode == "attachment":
        assert [item["path"] for item in sent] == ["/internal/lib/rerank"]
        body = sent[0]["body"]
        recorded = golden["plan"]["rerank_calls"][0]
        assert body["query"] == recorded["query"]
        assert [row["passage"]["text"] for row in body["passages"]] == recorded["documents"]
    else:
        search = [item for item in sent if item["path"] == "/internal/lib/search"]
        assert len(search) == 1
        library = corpus["own" if question.mode == "own" else question.library]
        actual_plan = search[0]["body"]["plan"]
        label = search[0]["body"]["library_ids"][0]
        expected = translate_service_ids(
            expected_plan(golden, library), library_search, label, library["chunks"]
        )
        assert_same(
            actual_plan, expected, question.name + ".plan"
        )
    assert [
        item["body"]["input"] for item in model_requests if item["kind"] == "embeddings"
    ] == golden["plan"]["dense_inputs"]
    assert_same(
        [
            {"query": item["body"]["query"], "documents": item["body"]["documents"]}
            for item in model_requests
            if item["kind"] == "rerank"
        ],
        golden["plan"]["rerank_calls"],
        question.name + ".rerank",
    )


def test_backend_output_matches_golden(golden_run):
    question, golden, _corpus, _sent, sources, _requests = golden_run
    assert_same(sources, golden["sources"], question.name + ".sources")


def test_real_search_entry_preserves_service_figure_availability(
    library_search, explicit_account
):
    figure = next(question for question in QUESTIONS if question.name == "figure_locator")
    golden = json.loads((HERE / "figure_locator.json").read_text(encoding="utf-8"))
    labels = json.loads((library_search.root / "scenarios.json").read_text(encoding="utf-8"))
    label = labels["figure_locator-output"]
    base = library_search.libraries[label].parents[1]
    settings = LibrarySearchConfig(
        max_queries=4,
        max_rounds=1,
        figure_retrieval=False,
        discipline_filter="off",
        trace_enabled=True,
    )
    pipeline = LibrarySearchPipeline(
        str(base),
        config=settings,
        lane_writers={
            language: LLMLaneQueryWriter(language, settings, Model(figure, language))
            for language in ("zh", "en")
        },
    )

    library_search.models.reset()
    result = asyncio.run(pipeline.search(figure.query, label, top_k=10))
    target_id = str(
        uuid5(
            UUID("a7d95ea5-8c12-5ae8-a4bc-8fe4b5b6a79c"),
            f"gradus-library-import-v1\0{label}\0passage\0{golden['sources'][0]['chunk_id']}",
        )
    )
    figure_source = next(row for row in result["sources"] if row["chunk_id"] == target_id)
    assert figure_source["text"]
    assert figure_source["visual_asset_id"] == "synthetic-search-figure"
    without_figure = next(row for row in result["sources"] if row["chunk_id"] != target_id)
    assert "visual_asset_id" not in without_figure
