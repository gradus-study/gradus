"""Practice material comes through evidence with the student's signed turn grant."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from deeptutor.access.account import account_context, get_current_user
from deeptutor.adapters.tm_service import retrieval_endpoint
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Response
from deeptutor.capabilities.academic.practice_material import (
    MAX_RESULT_CHARS,
    FindPracticeMaterialTool,
)
from deeptutor.capabilities.academic.reading import GUIDES, READ_FIRST, AcademicToolRegistry, Guide
from deeptutor.core.context import UnifiedContext
from deeptutor.runtime.agentic.tool_dispatch import PAUSE_LAST_TOOLS
from tests._support.library_seed import seed_library
from tests.adapters.test_tm_retrieval_endpoint import NOW
from tests.adapters.test_tm_retrieval_in_process import bridge as bridge
from tests.capabilities.test_academic_agent import _call, _model, _run, _say, _tool_text

SECRET = "synthetic-practice-signing-secret"
QUERY = "Worked examples and exercises on conditional probability for introductory probability"


@pytest.fixture(autouse=True)
def configured(monkeypatch):
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.capability.time", SimpleNamespace(time=lambda: NOW)
    )
    monkeypatch.setenv("TM_SERVICE_URL", "http://example.invalid")
    monkeypatch.setenv("TM_SERVICE_TOKEN", "synthetic-practice-service-token")
    monkeypatch.setenv("TM_RETRIEVAL_SECRET", SECRET)
    monkeypatch.setenv("TM_RETRIEVAL_TOKEN", "synthetic-practice-retrieval-token")


def _response(outcome="results", reason="retrieved", *, notes=None, sources=None):
    if sources is None:
        sources = [
            {
                "chunk_id": "exercise-2-7",
                "title": "Synthetic probability",
                "page": "iv",
                "page_index": 7,
                "section": "2.3",
                "material_role": "question",
                "source_identity": "public_reference",
                "text": "Exercise 2.7. Of 20 blue tokens, 5 are marked. Find the marked fraction.",
                "score": 0.8,
            }
        ]
    return RetrievalSearchV5Response(
        schema_version="dt.retrieval_search.v5",
        outcome=outcome,
        reason_code=reason,
        notes=notes or [],
        sources=sources,
    )


def _search(monkeypatch, response):
    async def search(request):
        return response

    monkeypatch.setattr(retrieval_endpoint, "search_in_process", search)


async def _facts(**kwargs):
    result = await FindPracticeMaterialTool().execute(
        query=QUERY, _turn_id="turn-synthetic", _session_id="session-synthetic", **kwargs
    )
    assert result.success
    return json.loads(result.content)


@pytest.mark.asyncio
async def test_request_is_signed_for_this_student_turn_and_workspace_without_library_names(
    monkeypatch, libraries
):
    from deeptutor.services.workspace.context import current_workspace_id

    book = libraries.site("synthetic-practice-book", purpose="textbook")
    libraries.grant(get_current_user().id, book.ref)

    async def search(request):
        assert request.schema_version == "dt.retrieval_search.v5"
        assert request.material_kind == "reference"
        assert request.kb_names == []
        assert request.query == QUERY
        assert request.user_id == get_current_user().id
        assert request.turn_id == "turn-synthetic"
        assert request.workspace == current_workspace_id()
        verifier = RetrievalGrantVerifier(SECRET, clock=lambda: NOW)
        grant = verifier.verify(request.grant)
        verifier.authorize(
            grant,
            user_id=request.user_id,
            workspace=request.workspace,
            turn_id=request.turn_id,
            kb_names=[],
        )
        assert grant.user_id == request.user_id
        assert grant.turn_id == "turn-synthetic"
        assert grant.session_id == "session-synthetic"
        assert grant.workspace == request.workspace
        assert "synthetic-practice-book" in grant.kb_names
        return _response()

    monkeypatch.setattr(retrieval_endpoint, "search_in_process", search)
    facts = await _facts(course_id="synthetic-course")
    assert facts["outcome"] == "results", facts
    assert facts["reason_code"] == "retrieved"
    assert facts["notes"] == []
    assert facts["truncated"] is False
    assert facts["sources"] == [
        {
            "number": 1,
            "chunk_id": "exercise-2-7",
            "title": "Synthetic probability",
            "page": "iv",
            "section": "2.3",
            "material_role": "question",
            "source_identity": "public_reference",
            "text": "Exercise 2.7. Of 20 blue tokens, 5 are marked. Find the marked fraction.",
        }
    ]


@pytest.mark.parametrize(
    "outcome,reason,notes",
    [
        ("weak", "no_sources", ["No matching material."]),
        ("unavailable", "index_unavailable", ["Synthetic index is offline."]),
    ],
)
@pytest.mark.asyncio
async def test_empty_search_and_failed_search_remain_distinct(monkeypatch, outcome, reason, notes):
    _search(monkeypatch, _response(outcome, reason, notes=notes, sources=[]))
    facts = await _facts()
    assert (facts["outcome"], facts["reason_code"], facts["notes"]) == (outcome, reason, notes)
    assert facts["sources"] == []


@pytest.mark.parametrize("reason", ["low_match", "match_unmeasured"])
@pytest.mark.asyncio
async def test_weak_candidates_keep_their_material_roles_and_provenance(monkeypatch, reason):
    response = _response("weak", reason, notes=["Match could be weak."])
    _search(monkeypatch, response)
    facts = await _facts()
    assert facts["outcome"] == "weak"
    assert facts["reason_code"] == reason
    assert facts["sources"][0]["material_role"] == "question"


@pytest.mark.asyncio
async def test_boundary_error_is_a_lookup_failure_not_an_empty_search(monkeypatch):
    async def failed(request):
        raise retrieval_endpoint.RetrievalSearchError(503, "retrieval_failed", "synthetic failure")

    monkeypatch.setattr(retrieval_endpoint, "search_in_process", failed)
    facts = await _facts()
    assert facts["outcome"] == "unavailable"
    assert facts["reason_code"] == "dependency_unavailable"
    assert facts["sources"] == []
    assert "whether material exists is unknown" in facts["notes"][0]
    assert "503 retrieval_failed" in facts["notes"][1]


@pytest.mark.parametrize("configuration", ["absent", "incomplete", "service_absent"])
@pytest.mark.asyncio
async def test_unconfigured_lookup_returns_facts_and_the_practice_guide(monkeypatch, configuration):
    if configuration == "absent":
        monkeypatch.delenv("TM_RETRIEVAL_SECRET")
        monkeypatch.delenv("TM_RETRIEVAL_TOKEN")
    elif configuration == "incomplete":
        monkeypatch.delenv("TM_RETRIEVAL_TOKEN")
    else:
        monkeypatch.delenv("TM_SERVICE_URL")
    registry = AcademicToolRegistry()
    registry.register(FindPracticeMaterialTool())
    result = await registry.execute(
        "find_practice_material", query=QUERY, _turn_id="t", _session_id="s"
    )
    assert result.success
    facts = json.loads(result.public_result["content"])
    assert (facts["outcome"], facts["reason_code"]) == ("unavailable", "configuration_unavailable")
    assert facts["sources"] == []
    assert Guide.load("practice").steps in result.content


@pytest.mark.parametrize("query", [None, "", "  ", 42])
@pytest.mark.asyncio
async def test_query_must_describe_material(query):
    result = await FindPracticeMaterialTool().execute(query=query)
    assert result.success is False
    assert result.content == "query must describe the material wanted."


@pytest.mark.parametrize("oversized", ["text", "title", "notes"])
@pytest.mark.asyncio
async def test_long_result_is_bounded_valid_json_and_reports_truncation(monkeypatch, oversized):
    response = _response()
    if oversized == "notes":
        response.notes = ["n" * 1000] * 32
    else:
        setattr(response.sources[0], oversized, "材料" * MAX_RESULT_CHARS)
    _search(monkeypatch, response)
    result = await FindPracticeMaterialTool().execute(query=QUERY, _turn_id="t", _session_id="s")
    assert len(result.content) <= MAX_RESULT_CHARS
    facts = json.loads(result.content)
    assert facts["truncated"] is True
    assert "truncated" in facts["notes"][-1]
    if oversized == "text":
        assert facts["sources"][0]["title"] == "Synthetic probability"
        assert 0 < len(facts["sources"][0]["text"]) < MAX_RESULT_CHARS


@pytest.mark.parametrize(
    "title_field", ["book_title", "book_name", "book", "source", "document_key", "url", None]
)
@pytest.mark.asyncio
async def test_titles_use_available_source_names_without_inventing_a_title(
    monkeypatch, title_field
):
    response = _response()
    response.sources[0].title = None
    if title_field:
        setattr(response.sources[0], title_field, "Synthetic source name")
    _search(monkeypatch, response)
    facts = await _facts()
    assert facts["sources"][0]["title"] == ("Synthetic source name" if title_field else None)


@pytest.mark.parametrize("identity", [{}, {"_turn_id": "t"}, {"_session_id": "s"}])
@pytest.mark.asyncio
async def test_missing_turn_or_conversation_is_reported_as_unavailable(identity):
    result = await FindPracticeMaterialTool().execute(query=QUERY, **identity)
    facts = json.loads(result.content)
    assert facts["outcome"] == "unavailable"
    assert facts["notes"][1] == "Retrieval error: 400 bad_request."


@pytest.mark.asyncio
async def test_course_documents_are_preferences_not_library_restrictions(monkeypatch):
    from deeptutor.learning.storage import LearningStore

    course, _, _ = LearningStore()._application.create_course(
        discipline="math",
        canonical_name="Synthetic probability",
        user_id=get_current_user().id,
        books=[
            {"kb_name": "synthetic-library", "document_key": "synthetic-document"},
            "unresolved-book.txt",
        ],
    )

    async def search(request):
        assert request.prefer_document_keys == ["synthetic-document"]
        assert request.kb_names == []
        assert request.scope is None
        assert request.query == QUERY
        return _response()

    monkeypatch.setattr(retrieval_endpoint, "search_in_process", search)
    facts = await _facts(course_id=course.course_id)
    assert facts["sources"][0]["title"] == "Synthetic probability"


@pytest.mark.parametrize("conversation_course", ["current", "none", "missing"])
@pytest.mark.asyncio
async def test_omitted_course_prefers_conversation_documents_when_available(
    monkeypatch, _model, conversation_course
):
    from deeptutor.learning.storage import LearningStore
    from deeptutor.services.session import get_session_store

    course, _, _ = LearningStore()._application.create_course(
        discipline="math",
        canonical_name="Synthetic probability",
        user_id=get_current_user().id,
        books=[{"kb_name": "synthetic-library", "document_key": "synthetic-document"}],
    )
    metadata = {}
    if conversation_course == "current":
        metadata["mastery_path_id"] = course.path_id
    elif conversation_course == "missing":
        metadata["mastery_path_id"] = "missing-synthetic-path"
    requests = []

    async def search(request):
        requests.append(request)
        return _response()

    monkeypatch.setattr(retrieval_endpoint, "search_in_process", search)
    store = get_session_store()
    session = await store.create_session(title="Synthetic practice")
    turn = await store.create_turn(session["id"], capability="academic_affairs")
    message = "出几道条件概率的题给我练练"
    await store.add_message(session["id"], "user", message, metadata={"turn_id": turn["id"]})
    context = UnifiedContext(
        session_id=session["id"],
        user_message=message,
        metadata=metadata,
    )
    context.runtime.turn_id = turn["id"]
    client, _, _ = await _run(
        monkeypatch,
        [_call("find_practice_material", query=QUERY), _say("练习题如下。")],
        context,
    )
    [request] = requests
    assert request.prefer_document_keys == (
        ["synthetic-document"] if conversation_course == "current" else []
    )
    assert request.kb_names == []
    facts, _ = json.JSONDecoder().raw_decode(_tool_text(client))
    assert facts["sources"][0]["title"] == "Synthetic probability"


@pytest.mark.parametrize(
    "outcome,reason",
    [("results", "retrieved"), ("weak", "no_sources"), ("unavailable", "search_failed")],
)
@pytest.mark.asyncio
async def test_each_agent_lookup_attaches_steps_but_the_page_sees_only_facts(
    monkeypatch, _model, outcome, reason
):
    from deeptutor.services.session import get_session_store

    _search(
        monkeypatch,
        _response(
            outcome,
            reason,
            notes=["Synthetic lookup."],
            sources=None if outcome == "results" else [],
        ),
    )
    store = get_session_store()
    session = await store.create_session(title="Synthetic practice")
    turn = await store.create_turn(session["id"], capability="academic_affairs")
    await store.add_message(
        session["id"], "user", "Synthetic practice request.", metadata={"turn_id": turn["id"]}
    )
    context = UnifiedContext(session_id=session["id"], user_message="出三道难一点的，先别给答案")
    context.runtime.turn_id = turn["id"]
    client, _, events = await _run(
        monkeypatch,
        [
            _call("find_practice_material", "a", query=QUERY),
            _call("find_practice_material", "b", query=QUERY),
            _say("没有依据资料。练习题如下。"),
        ],
        context,
    )
    guide = Guide.load(GUIDES["find_practice_material"])
    for call in ("a", "b"):
        assert _tool_text(client, call).count(guide.render()) == 1
    assert all(guide.steps not in json.dumps(e.to_dict(), ensure_ascii=False) for e in events)
    assert any(reason in str(e.content) for e in events)
    facts, _ = json.JSONDecoder().raw_decode(_tool_text(client, "a"))
    assert facts["outcome"] == outcome
    assert facts["reason_code"] == reason
    if outcome == "results":
        assert any("Synthetic probability" in str(e.content) for e in events)
    assert "find_practice_material" not in READ_FIRST
    assert "find_practice_material" not in PAUSE_LAST_TOOLS
    assert {p.name for p in FindPracticeMaterialTool().get_definition().parameters} == {
        "query",
        "course_id",
    }


def test_real_evidence_service_returns_a_synthetic_textbook_exercise(bridge, library_search):
    seed_library(
        bridge.book.folder,
        library_search.fresh_label(),
        {
            "synthetic-exercises.txt": [
                {
                    "chunk_id": "synthetic-exercise-4",
                    "text": "Exercise 4. Mean value theorem: for f(x)=x*x on [0,2], find c.",
                    "page": 12,
                    "section": "Exercises 4",
                }
            ]
        },
    )
    with account_context(bridge.student.id):
        result = asyncio.run(
            FindPracticeMaterialTool().execute(
                query="mean value theorem exercise",
                _turn_id=bridge.request.turn_id,
                _session_id="s",
            )
        )
    facts = json.loads(result.content)
    assert facts["outcome"] == "results", facts
    [source] = facts["sources"]
    assert source["number"] == 1
    assert source["chunk_id"] == "synthetic-exercise-4"
    assert source["page"] == 12
    assert "Exercise 4." in source["text"]
