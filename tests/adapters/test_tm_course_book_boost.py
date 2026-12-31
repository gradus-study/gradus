"""Course-mounted books earn an ordering boost in the retrieval bridge."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import retrieval_service as retrieval_service_module
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrant,
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_service import (
    CourseBookOrdering,
    CourseStoreBookLookup,
    KbSearchPort,
    TmRetrievalService,
)
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.learning.course_store import BindingDraft, CourseStore
from deeptutor.learning.storage import LearningStore
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.intent import RetrievalIntent

SECRET = "synthetic-course-book-secret-0123456789"
TOKEN = "synthetic-course-book-token-0123456789"
NOW = 2_000_000_000
ROUTE = "/internal/tm/retrieval/search"
COURSE_DOC = "course-book.md"
OTHER_DOC = "outside-reading.md"


@pytest.fixture(autouse=True)
def purpose_kb(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    config = {
        "knowledge_bases": {"kb-a": {"purpose": "textbook", "rag_provider": "library_search"}}
    }
    (tmp_path / "kb_config.json").write_text(json.dumps(config), encoding="utf-8")
    resource = KnowledgeResource(
        id="admin:kb:kb-a",
        name="kb-a",
        base_dir=tmp_path,
        source="admin",
    )
    monkeypatch.setattr(
        retrieval_service_module,
        "resolve_for_rag",
        lambda name: resource if name == "kb-a" else None,
    )


class StubSearcher(KbSearchPort):
    def __init__(self, sources: list[dict[str, Any]]) -> None:
        self.result = {
            "provider": "library_search",
            "sources": sources,
            "retrieval": {"degraded": False, "warnings": [], "qgate": {"status": "passed"}},
        }

    async def search(
        self,
        *,
        kb_name: str,
        query: str,
        top_k: int,
        intent: RetrievalIntent | None,
        **options: Any,
    ) -> dict[str, Any]:
        return self.result


def _books(*keys: str) -> list[dict[str, Any]]:
    return [{"kb_name": "kb-a", "document_id": key, "unresolved": False} for key in keys]


class FakeCourseBooks:
    def __init__(self, books: Sequence[str]) -> None:
        self._books = _books(*books)
        self.calls: list[str] = []

    def books_for_turn(self, turn_id: str, session_id: str = "") -> list[dict[str, Any]]:
        self.calls.append(turn_id)
        return list(self._books)


def _source(chunk_id: str, document_key: str, jev: float) -> dict[str, Any]:
    return {
        "chunk_id": chunk_id,
        "document_id": document_key,
        "text": "Synthetic course material.",
        "document_key": document_key,
        "kb_name": "kb-a",
        "score": jev / 3 if jev is not None else None,
    }


def _row(
    chunk_id: str,
    document_key: str,
    jev: float | None,
    *,
    window_of: list[str] | None = None,
    backfill: bool = False,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "chunk_id": chunk_id,
        "document_id": document_key,
        "document_key": document_key,
        "kb_name": "kb-a",
        "score": jev / 3 if jev is not None else None,
    }
    if window_of is not None:
        row["window_of"] = window_of
    if backfill:
        row["backfill"] = True
    return row


def _chunk_ids(sources: Sequence[dict[str, Any]]) -> list[str]:
    return [str(source["chunk_id"]) for source in sources]


def _client(
    searcher: KbSearchPort,
    course_books: FakeCourseBooks | None = None,
) -> TestClient:
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        searcher,
        clock=lambda: NOW,
        **({} if course_books is None else {"course_books": course_books}),
    )
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def _settings() -> TmRetrievalSettings:
    return TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)


def _ticket() -> str:
    return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "test-admin",
        "",
        ["kb-a"],
        "turn-1",
        300,
        session_id="s",
    )


def _body() -> dict[str, Any]:
    return {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": _ticket(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": ["kb-a"],
        "query": "mean value theorem",
        "top_k": 10,
    }


def _search(
    searcher: KbSearchPort,
    course_books: FakeCourseBooks | None = None,
) -> list[str]:
    response = _client(searcher, course_books).post(
        ROUTE,
        headers={"Authorization": f"Bearer {TOKEN}"},
        json=_body(),
    )
    assert response.status_code == 200, response.text
    return [source["document_id"] for source in response.json()["sources"]]


def test_mounted_book_leads_at_equal_relevance() -> None:
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.0),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )
    books = FakeCourseBooks([COURSE_DOC])

    response = _client(searcher, books).post(
        ROUTE,
        headers={"Authorization": f"Bearer {TOKEN}"},
        json=_body(),
    )
    assert response.status_code == 200
    sources = response.json()["sources"]
    assert [source["document_id"] for source in sources] == [COURSE_DOC, OTHER_DOC]
    assert {source["document_id"]: source["source_identity"] for source in sources} == {
        COURSE_DOC: "course_material",
        OTHER_DOC: "public_reference",
    }
    assert books.calls == ["turn-1"]


def test_secondary_label_weight_survives_the_course_reordering() -> None:
    # The course-book re-sort keeps the 0.8 weight of a book in scope only by an extra label.
    secondary = dict(_source("c-secondary", "secondary-label-book.md", 2.7), rank_weight=0.8)
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.4),
            secondary,
            _source("c-course", COURSE_DOC, 0.3),
        ]
    )
    client = _client(searcher, FakeCourseBooks([COURSE_DOC]))
    response = client.post(ROUTE, headers={"Authorization": f"Bearer {TOKEN}"}, json=_body())

    assert response.status_code == 200, response.text
    sources = response.json()["sources"]
    assert [source["document_id"] for source in sources] == [
        OTHER_DOC,
        "secondary-label-book.md",
        COURSE_DOC,
    ]
    assert all("rank_weight" not in source for source in sources)


def test_clearly_more_relevant_unmounted_book_still_leads() -> None:
    searcher = StubSearcher(
        [
            _source("c-course", COURSE_DOC, 2.0),
            _source("c-other", OTHER_DOC, 3.0),
        ]
    )

    assert _search(searcher, FakeCourseBooks([COURSE_DOC])) == [OTHER_DOC, COURSE_DOC]


def test_small_relevance_gap_can_be_outweighed_by_course_boost() -> None:
    # Continuous relevance has no integer tier boundary.
    searcher = StubSearcher(
        [
            _source("c-course", COURSE_DOC, 2.99),
            _source("c-other", OTHER_DOC, 3.0),
        ]
    )

    assert _search(searcher, FakeCourseBooks([COURSE_DOC])) == [COURSE_DOC, OTHER_DOC]


def test_mounted_book_leads_within_small_relevance_gap() -> None:
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.04),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )

    assert _search(searcher, FakeCourseBooks([COURSE_DOC])) == [COURSE_DOC, OTHER_DOC]


def test_large_relevance_gap_is_not_overridden() -> None:
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.99),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )

    assert _search(searcher, FakeCourseBooks([COURSE_DOC])) == [OTHER_DOC, COURSE_DOC]


def test_unbound_turn_keeps_the_existing_order() -> None:
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.0),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )
    books = FakeCourseBooks([])

    assert _search(searcher, books) == [OTHER_DOC, COURSE_DOC]
    assert books.calls == ["turn-1"]


def test_course_without_mounted_books_keeps_the_existing_order() -> None:
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.0),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )

    assert _search(searcher, FakeCourseBooks([])) == [OTHER_DOC, COURSE_DOC]


def test_no_mounted_hit_returns_the_upstream_windows_order_untouched() -> None:
    # ``order_with_windows`` emitted the accepted windows first; nothing here is mounted,
    # so even a JEV re-sort would be a regression.
    sources = [
        _row("w-1", OTHER_DOC, 1.0, window_of=["a"]),
        _row("w-2", "third.md", 1.2, window_of=["b"]),
        _row("r-1", OTHER_DOC, 3.0),
        _row("r-2", "third.md", 2.5),
    ]

    ordered = CourseBookOrdering.order(sources, _books(COURSE_DOC))

    assert ordered == sources


def test_the_boost_stays_inside_the_upstream_window_groups() -> None:
    sources = [
        _row("w-course", COURSE_DOC, 1.0, window_of=["a"]),
        _row("w-other", OTHER_DOC, 2.0, window_of=["b"]),
        _row("r-other", OTHER_DOC, 3.0),
        _row("r-course", COURSE_DOC, 2.5),
    ]

    ordered = CourseBookOrdering.order(sources, _books(COURSE_DOC))

    # The boosted row (tier 2) never jumps ahead of the window group or tier 3, and
    # the windows themselves keep their upstream tier order.
    assert _chunk_ids(ordered) == ["w-other", "w-course", "r-other", "r-course"]


def test_the_boost_never_lifts_a_hit_into_the_in_discipline_layer() -> None:
    sources = [
        _row("p-course", COURSE_DOC, 0.5),
        _row("p-other", OTHER_DOC, 2.0),
        _row("b-course", COURSE_DOC, 2.0, backfill=True),
        _row("b-other", OTHER_DOC, 3.0, backfill=True),
    ]

    ordered = CourseBookOrdering.order(sources, _books(COURSE_DOC))

    assert _chunk_ids(ordered) == ["p-other", "p-course", "b-other", "b-course"]


def test_rows_without_a_rerank_score_stay_last_even_when_mounted() -> None:
    sources = [
        _row("n-course", COURSE_DOC, None),
        _row("j-other", OTHER_DOC, 1.0),
        _row("j-course", COURSE_DOC, 1.0),
    ]

    ordered = CourseBookOrdering.order(sources, _books(COURSE_DOC))

    assert _chunk_ids(ordered) == ["j-course", "j-other", "n-course"]


def test_label_only_book_entry_does_not_match_by_document_key_or_title() -> None:
    # A topic source without a source_id falls back to its human label in course.books.
    # It must not match or boost a hit by document_key or book_title.
    sources = [
        {**_source("c-other", OTHER_DOC, 2.0), "book_title": "Other Book"},
        {**_source("c-labeled", "textbook-a.pdf", 2.0), "book_title": "Linear Algebra"},
    ]

    ordered = CourseBookOrdering.order(sources, ["Linear Algebra"])

    assert ordered == sources


class _Paths:
    def __init__(self, root: Path) -> None:
        self._root = root

    def get_workspace_dir(self) -> Path:
        return self._root


def test_bridge_reads_mounted_books_from_the_default_course_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    workspace = tmp_path / "workspace"
    store = LearningStore(workspace / "learning" / "mastery")
    courses = CourseStore(store)
    course, _binding, _rows_moved = courses.create_course(
        canonical_name="线性代数", discipline="math"
    )
    courses.sync_books(course.path_id, _books(COURSE_DOC))
    courses.commit_turn(
        session_id="session-1",
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=course.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )

    from deeptutor.learning import storage as storage_module

    monkeypatch.setattr(storage_module, "get_path_service", lambda: _Paths(workspace))
    searcher = StubSearcher(
        [
            _source("c-other", OTHER_DOC, 2.0),
            _source("c-course", COURSE_DOC, 2.0),
        ]
    )

    # No injected lookup: the service's production CourseStoreBookLookup resolves the course.
    assert _search(searcher) == [COURSE_DOC, OTHER_DOC]


def test_course_store_lookup_maps_turn_to_mounted_books(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = LearningStore(tmp_path / "learning" / "mastery")
    courses = CourseStore(store)
    course, _binding, _rows_moved = courses.create_course(
        canonical_name="线性代数", discipline="math"
    )
    assert courses.books_for_turn("turn-1") == []
    courses.sync_books(course.path_id, _books(COURSE_DOC, "notes.pdf"))
    courses.commit_turn(
        session_id="session-1",
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=course.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )
    courses.commit_turn(
        session_id="session-2",
        turn_id="turn-unbound",
        mode="study",
        draft=None,
        proposal=None,
        jev=None,
    )

    from deeptutor.learning import storage as storage_module

    monkeypatch.setattr(storage_module, "get_path_service", lambda: _Paths(tmp_path))
    lookup = CourseStoreBookLookup()

    assert courses.books_for_turn("turn-1") == _books(COURSE_DOC, "notes.pdf")
    assert lookup.books_for_turn("turn-1") == _books(COURSE_DOC, "notes.pdf")
    assert lookup.books_for_turn("turn-unbound") == []
    assert lookup.books_for_turn("unknown-turn") == []


def test_lookup_caches_the_books_of_a_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = LearningStore(tmp_path / "learning" / "mastery")
    courses = CourseStore(store)
    course, _binding, _rows_moved = courses.create_course(
        canonical_name="线性代数", discipline="math"
    )
    courses.sync_books(course.path_id, _books(COURSE_DOC))
    courses.commit_turn(
        session_id="session-1",
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=course.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )

    from deeptutor.learning import storage as storage_module

    monkeypatch.setattr(storage_module, "get_path_service", lambda: _Paths(tmp_path))
    lookup = CourseStoreBookLookup(max_entries=4)

    assert lookup.books_for_turn("turn-1") == _books(COURSE_DOC)
    # A turn's books do not change while it runs: the answer is remembered per turn_id,
    # so a later write is not re-read for this turn.
    courses.sync_books(course.path_id, [])
    assert lookup.books_for_turn("turn-1") == _books(COURSE_DOC)


def test_lookup_reads_a_store_failure_as_no_mounted_books(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    LearningStore(tmp_path / "learning" / "mastery")

    from deeptutor.learning import storage as storage_module

    monkeypatch.setattr(storage_module, "get_path_service", lambda: _Paths(tmp_path))

    calls = 0

    def fail(self: CourseStore, turn_id: str, **kwargs: Any) -> list[str]:
        nonlocal calls
        calls += 1
        raise RuntimeError("database is locked")

    monkeypatch.setattr(CourseStore, "books_for_turn", fail)

    lookup = CourseStoreBookLookup()
    # Trade-off: the failed lookup is negative-cached for the whole turn so later
    # retrieval calls in that turn do not re-hit the busy timeout, even if a
    # transient lock clears later in the same turn.
    assert lookup.books_for_turn("turn-1") == []
    assert lookup.books_for_turn("turn-1") == []
    assert calls == 1


def test_lookup_never_calls_v1_to_v2_migration(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.learning import migration as migration_module
    from deeptutor.learning import storage as storage_module

    monkeypatch.setattr(storage_module, "get_path_service", lambda: _Paths(tmp_path))

    def forbid_migration(_root: Path) -> Path:
        raise AssertionError("CourseStoreBookLookup must not run V1->V2 migration")

    monkeypatch.setattr(migration_module, "prepare_mastery_v2_root", forbid_migration)

    # Neither when the DB is absent nor when it exists should migration run.
    assert CourseStoreBookLookup().books_for_turn("turn-1") == []

    store = LearningStore(tmp_path / "learning" / "mastery")
    courses = CourseStore(store)
    course, _binding, _rows = courses.create_course(canonical_name="线性代数", discipline="math")
    courses.sync_books(course.path_id, _books(COURSE_DOC))
    courses.commit_turn(
        session_id="session-1",
        turn_id="turn-1",
        mode="study",
        draft=BindingDraft(
            state="bound", source="user_pick", course_id=course.course_id, confirmed=True
        ),
        proposal=None,
        jev=None,
    )

    assert CourseStoreBookLookup().books_for_turn("turn-1") == _books(COURSE_DOC)


def test_course_preference_distinguishes_equal_document_keys_in_two_libraries():
    sources = [
        {**_source("other-kb", COURSE_DOC, 2.0), "kb_name": "kb-b", "document_id": "different-id"},
        _source("course-kb", COURSE_DOC, 2.0),
    ]
    assert _chunk_ids(CourseBookOrdering.order(sources, _books(COURSE_DOC))) == [
        "course-kb",
        "other-kb",
    ]
    assert (
        CourseBookOrdering.order(
            sources, [{"kb_name": None, "document_id": COURSE_DOC, "unresolved": True}]
        )
        == sources
    )


@pytest.mark.parametrize(
    ("kb_id", "kb_name"),
    [("", "kb-a"), ("admin:kb:kb-a", ""), ("admin:kb:kb-a", "kb-a")],
)
@pytest.mark.parametrize("course_kb", ["kb-a", "admin:kb:kb-a"])
@pytest.mark.parametrize("source_kb", ["kb-b", " kb-b "])
def test_stable_document_preference_survives_library_move(kb_id, kb_name, course_kb, source_kb):
    sources = [
        _source("other", OTHER_DOC, 2.0),
        {**_source("different-kb", COURSE_DOC, 2.0), "kb_name": source_kb},
    ]
    books = [{"kb_name": course_kb, "document_id": COURSE_DOC, "unresolved": False}]

    ordered = CourseBookOrdering.order(sources, books, kb_id=kb_id, kb_name=kb_name)
    assert _chunk_ids(ordered) == ["different-kb", "other"]


@pytest.mark.parametrize("source_kb", ["kb-a", " kb-a ", "", None, "   "])
@pytest.mark.parametrize("course_kb", ["kb-a", "admin:kb:kb-a"])
def test_source_kb_uses_only_matching_fallback_aliases(source_kb, course_kb):
    sources = [
        _source("other", OTHER_DOC, 2.0),
        {**_source("course", COURSE_DOC, 2.0), "kb_name": source_kb},
    ]
    books = [{"kb_name": course_kb, "document_id": COURSE_DOC, "unresolved": False}]

    ordered = CourseBookOrdering.order(sources, books, kb_id="admin:kb:kb-a", kb_name="kb-a")

    assert _chunk_ids(ordered) == ["course", "other"]


def test_learning_store_connect_applies_busy_timeout(tmp_path: Path) -> None:
    store = LearningStore(tmp_path / "learning" / "mastery")
    with store._connect() as conn:
        assert (
            int(conn.execute("PRAGMA busy_timeout").fetchone()[0])
            == LearningStore.DEFAULT_BUSY_TIMEOUT_MS
        )
    with store._connect(busy_timeout_ms=123) as conn:
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == 123


def test_a_web_final_is_never_reordered() -> None:
    from deeptutor.adapters.tm_service.retrieval_search_v6_runtime import (
        classify_kb_search,
        finalize_search_response,
    )
    from deeptutor.services.rag.pipelines.library_search.web_fallback import WebResult

    sources = [
        {
            **_source("c-other", OTHER_DOC, 0.8),
            "text": "Synthetic other material",
            "url": "https://example.edu/a",
            "relevance": 0.8,
        },
        {
            **_source("c-course", COURSE_DOC, 0.8),
            "text": "Synthetic course material",
            "url": "https://example.edu/b",
            "relevance": 0.8,
        },
    ]
    response = finalize_search_response(
        kb_response=classify_kb_search(result={}, sources=[], threshold=0.5),
        web_result=WebResult(status="accepted", reason="qualified", sources=sources),
        web_note=None,
        threshold=0.5,
    )
    assert [source.document_id for source in response.sources] == [OTHER_DOC, COURSE_DOC]
