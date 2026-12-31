"""Registered roles and paired candidates over a real, synthetic question-bank database."""

import asyncio
import json
import sqlite3

import pytest

from deeptutor.learning.qbank import material_roles
from deeptutor.learning.qbank.material_roles import MaterialRoles
from deeptutor.learning.qbank.store import QuestionBankStore
from tests.adapters.test_tm_retrieval_endpoint import purpose_kb  # noqa: F401
from tests.adapters.test_tm_retrieval_search_v6_runtime import harness  # noqa: F401


@pytest.fixture
def registrations(tmp_path, monkeypatch):
    path = tmp_path / "qb.sqlite3"
    store = QuestionBankStore(path)
    store.add_source(
        source_id="s",
        name="Questions",
        kind="textbook",
        kb_name="kb-a",
        document_key="questions.pdf",
        solution_kb_name="kb-a",
        solution_document_key="answers.pdf",
        answer_page_index_ranges=[[90, 99]],
        enabled=True,
    )
    # Indexes built before the exercise cards were retired are still read for page roles.
    with sqlite3.connect(path) as conn:
        conn.execute(
            "INSERT INTO qb_exercise_index (source_id, status, updated_at) VALUES ('s', 'ready', 0)"
        )
        conn.execute(
            "INSERT INTO qb_exercise_chapters (source_id, chapter_key, page_start, page_end, status) "
            "VALUES ('s', '1', 1, 20, 'ok')"
        )
        conn.execute(
            "INSERT INTO qb_exercise_problems (source_id, chapter_key, ordinal, number, page_start, "
            "page_end, chunk_ids_json, stem, answer_page) "
            "VALUES ('s', '1', 1, '1', 3, 3, '[\"q\"]', 'Question', 7)"
        )
    monkeypatch.setattr(material_roles, "default_db_path", lambda: path)
    return MaterialRoles.load("kb-a")


@pytest.mark.parametrize(
    "document,page,expected",
    [
        ("answers.pdf", 1, "answer"),
        ("questions.pdf", 90, "answer"),
        ("questions.pdf", 99, "answer"),
        ("questions.pdf", 3, "question"),
        ("questions.pdf", 89, "none"),
        ("unregistered.pdf", 3, "none"),
    ],
)
def test_registered_roles(registrations, document, page, expected):
    assert (
        registrations.classify({"document_key": document, "page_index": page}, "kb-a") == expected
    )


def test_no_database_is_read_only_and_unregistered_is_none(tmp_path):
    path = tmp_path / "absent.sqlite3"
    roles = MaterialRoles.load("kb-a", path)
    assert roles.classify({"document_key": "answers.pdf", "page_index": 7}, "kb-a") == "none"
    assert not path.exists()


def test_registered_question_page_is_labelled_without_exercise_pair(registrations):
    from tests.acceptance.question_bank.harness import item

    store = QuestionBankStore(material_roles.default_db_path())
    store.upsert_batch("s", [item("2", document_key="questions.pdf", page_index=15)], [])
    roles = MaterialRoles.load("kb-a")
    assert roles.classify({"document_key": "questions.pdf", "page_index": 15}, "kb-a") == "question"


def test_malformed_chunk_ids_registration_is_skipped(registrations, caplog):
    with sqlite3.connect(material_roles.default_db_path()) as conn:
        conn.execute(
            "UPDATE qb_exercise_problems SET chunk_ids_json=? WHERE source_id=?",
            ("{bad", "s"),
        )
    with caplog.at_level("WARNING", logger=material_roles.__name__):
        roles = MaterialRoles.load("kb-a")

    assert roles.problems == []
    assert (
        roles.classify({"document_key": "questions.pdf", "page_index": 3, "chunk_id": "q"}, "kb-a")
        == "none"
    )
    assert "Skipping malformed exercise problem" in caplog.text


@pytest.mark.parametrize("origin", ["attachment", "web"])
def test_other_origins_do_not_inherit_book_roles(registrations, origin):
    assert (
        registrations.classify(
            {"document_key": "answers.pdf", "page_index": 7, "origin": origin}, "kb-a"
        )
        == "none"
    )


def test_window_containing_registered_question_and_answer(registrations):
    # Same-document answer registration, rather than the separate manual.
    registrations.sources[0].update(solution_kb_name="", solution_document_key="")
    assert (
        registrations.classify(
            {"document_key": "questions.pdf", "page_index": 3, "pages": [4, 8]}, "kb-a"
        )
        == "question_with_answer"
    )


@pytest.mark.parametrize("answer_first", [False, True])
def test_registered_pair_consumes_one_final_slot(harness, registrations, answer_first):
    question = {
        "chunk_id": "q",
        "document_id": "id-question",
        "document_key": "questions.pdf",
        "page_index": 3,
        "text": "Question body",
        "score": 0.9,
    }
    answer = {
        "chunk_id": "a",
        "document_id": "id-answer",
        "document_key": "answers.pdf",
        "page_index": 7,
        "text": "Answer body",
        "score": 0.8,
    }
    other = {"chunk_id": "o", "text": "Other theorem", "score": 0.7}
    harness.search.return_value = {
        "sources": [answer, question, other] if answer_first else [question, answer, other],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    response = asyncio.run(harness.service.handle(harness.request.model_copy(update={"top_k": 2})))
    merged, remaining = response.sources
    assert response.returned_count == 2
    assert merged.material_role == "question_with_answer"
    assert "Question body" in merged.text and "Answer body" in merged.text
    assert "questions.pdf" not in merged.text
    assert "chunk_id" not in merged.text
    assert "[题目]" in merged.text and "[答案]" in merged.text
    assert {row["chunk_id"] for row in merged.model_extra["members"]} == {"q", "a"}
    assert not any({"origin", "source_type"} & set(row) for row in merged.model_extra["members"])
    assert remaining.chunk_id == "o"


def test_unregistered_correspondence_is_not_merged(harness, registrations):
    harness.search.return_value = {
        "sources": [
            {
                "chunk_id": "q",
                "document_id": "id-question",
                "document_key": "questions.pdf",
                "page_index": 3,
                "text": "Similar text",
                "score": 0.9,
            },
            {
                "chunk_id": "a",
                "document_id": "id-answer",
                "document_key": "answers.pdf",
                "page_index": 8,
                "text": "Similar text",
                "score": 0.8,
            },
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    response = asyncio.run(harness.service.handle(harness.request))
    assert [row.material_role for row in response.sources] == ["question", "answer"]


def test_all_fragments_of_registered_pair_share_one_candidate(registrations):
    rows = [
        {
            "chunk_id": "q",
            "document_id": "id-question",
            "document_key": "questions.pdf",
            "page_index": 3,
            "text": "Question",
            "material_role": "question",
        },
        {
            "chunk_id": "a1",
            "document_id": "id-answer",
            "document_key": "answers.pdf",
            "page_index": 7,
            "text": "Answer first half",
            "material_role": "answer",
        },
        {
            "chunk_id": "a2",
            "document_id": "id-answer",
            "document_key": "answers.pdf",
            "page_index": 7,
            "text": "Answer second half",
            "material_role": "answer",
        },
    ]
    (merged,) = registrations.merge(rows, "kb-a")
    assert [row["chunk_id"] for row in merged["members"]] == ["q", "a1", "a2"]
    assert merged["material_role"] == "question_with_answer"


def test_premerged_provider_candidate_keeps_both_roles(harness, registrations):
    harness.search.return_value = {
        "sources": [
            {
                "chunk_id": "q",
                "document_id": "id-question",
                "document_key": "questions.pdf",
                "page_index": 3,
                "text": "Question and its already merged answer",
                "material_role": "question_with_answer",
                "score": 0.9,
            }
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    response = asyncio.run(harness.service.handle(harness.request))
    assert response.sources[0].material_role == "question_with_answer"


def test_scope_does_not_pull_registered_answer_outside_results(harness, registrations):
    from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request

    metadata_path = harness.resource.base_dir / "kb-a" / "metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata["library_search_documents"].update(
        {
            "id-question": {"document_id": "id-question", "path": "questions.pdf"},
            "id-answer": {"document_id": "id-answer", "path": "answers.pdf"},
        }
    )
    metadata_path.write_text(json.dumps(metadata))
    harness.search.return_value = {
        "sources": [
            {
                "chunk_id": "q",
                "document_id": "id-question",
                "document_key": "questions.pdf",
                "page_index": 3,
                "text": "Question",
                "score": 0.9,
            },
            {
                "chunk_id": "a",
                "document_id": "id-answer",
                "document_key": "answers.pdf",
                "page_index": 7,
                "text": "Private answer",
                "score": 0.8,
            },
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }
    request = RetrievalSearchV6Request.model_validate(
        {
            **harness.request.model_dump(),
            "scope": {"document_ids": ["id-question"]},
        }
    )
    response = asyncio.run(harness.service.handle(request))
    assert len(response.sources) == 1
    assert response.sources[0].material_role == "question"
    assert "Private answer" not in response.sources[0].text


def test_figures_endpoint_response_validates_v3_schema(registrations):
    from tests.adapters.test_tm_figures_endpoint import (
        ROUTE,
        StubFigureSearcher,
        _body,
        _client,
        _headers,
        _ticket,
    )
    from tests.contracts.helpers import CONTRACTS, errors

    searcher = StubFigureSearcher()
    # The production projection must use physical page_index=3, not display page=4.
    registrations.sources[0]["answer_page_index_ranges"] = [[3, 3]]
    # Persist the registration consumed by the endpoint's real loader.
    store = QuestionBankStore(material_roles.default_db_path())
    store.add_source(
        "s",
        name="Questions",
        kind="textbook",
        document_key="doc-a",
        answer_page_index_ranges=[[3, 3]],
    )
    response = _client(searcher).post(ROUTE, headers=_headers(), json=_body(_ticket()))
    assert response.status_code == 200
    payload = response.json()
    assert payload["figures"][0]["material_role"] == "answer"
    assert payload["figures"][1]["material_role"] == "none"
    assert errors(CONTRACTS / "dt.retrieval_figures.v4.json", "response", payload) == []


def test_search_figures_use_source_document_key_for_material_role(harness, registrations):
    harness.search.return_value = {
        "sources": [
            {
                "chunk_id": "q",
                "document_key": "questions.pdf",
                "page_index": 3,
                "text": "Question",
                "score": 0.9,
            }
        ],
        "figures": [
            {
                "asset_id": "answer-figure",
                "source_document_key": "answers.pdf",
                "page_index": 7,
                "page": 8,
                "origin": "kb",
            }
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }

    response = asyncio.run(harness.service.handle(harness.request))

    assert response.figures[0]["material_role"] == "answer"
