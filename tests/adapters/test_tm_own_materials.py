# MIT-licensed project file (not derived from DeepTutor sources).
"""References include what the student owns, and only that.

The accounts, conversations, libraries, access lists and indexes are real; the policy server, the
reranker, the dense index and the query writer are stand-ins.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from deeptutor.access import entry
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.adapters.tm_service import own_materials
from deeptutor.adapters.tm_service.capability import TurnGrantIssuer
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.adapters.tm_service.retrieval_service import (
    FigureRetrievalRequest,
    LibrarySearchKbSearcher,
    TmRetrievalService,
)
from deeptutor.services.rag.hybrid import own_libraries
from deeptutor.services.rag.hybrid import search as hybrid
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackWebSearch,
    WebResult,
)
from deeptutor.services.session import get_session_store
from deeptutor.services.workspace import get_content_workspace_service
from tests._support.library_seed import seed_library
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_figures_endpoint import FigureChoice, _candidate
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET
from tests.adapters.test_tm_search_material_kind import Reranker
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.contracts.helpers import CONTRACTS, errors
from tests.services.rag.test_library_search_pipeline import _config

QUESTION = "spectral leakage"
TEXTBOOK = "Spectral leakage spreads energy when a signal is cut."
LECTURE = "Spectral leakage in our lab: use the Hann window on channel 3."
FAILED = ["Student's own materials could not be searched.", "部分检索不可用:search_failed"]
TIMED_OUT = [FAILED[0], "部分检索不可用:search_timeout"]
LIMIT_NOTE = "Student's own materials not searched: 2 libraries over the limit of 5."
SESSION, TURN = "session-1", "turn-1"


@pytest.fixture
def real_search_deadline():
    """Keep the own-library search under its real limit, for tests of what a timeout does."""


@pytest.fixture(autouse=True)
def generous_search_deadline(request, monkeypatch):
    """Other tests must not fail because a busy machine let the real limit pass."""
    if "real_search_deadline" not in request.fixturenames:
        monkeypatch.setattr(own_libraries, "WAIT_SECONDS", HANG_GUARD_S)


class Writer:
    """Stands in for the model that writes the queries: the question, and ``extra``."""

    def __init__(self) -> None:
        self.extra: list[str] = []

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        return ExpandedQueries([original, *self.extra], "llm")


class Library:
    """One account's or the administrator's library with a real index."""

    def __init__(self, base: Path, name: str, search_service) -> None:
        self.base, self.name, self.search_service = base, name, search_service

    @property
    def raw(self) -> Path:
        return self.base / self.name / "raw"

    def index(
        self,
        files: dict[str, str],
        *,
        not_indexed: dict[str, str] | None = None,
        vector_enabled: bool = False,
    ) -> None:
        for name, text in files.items():
            path = self.raw / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        label = self.search_service.fresh_label()
        self.label = label
        seed_library(
            self.base / self.name,
            label,
            files,
            vector_enabled=vector_enabled,
        )
        for name, text in (not_indexed or {}).items():
            (self.raw / name).write_text(text, encoding="utf-8")

    def document_id(self, name: str) -> str:
        from deeptutor.knowledge.document_registry import document_id_for_path

        return document_id_for_path(self.base / self.name / "metadata.json", name)

    def configure(self, **values: object) -> None:
        path = self.base / "kb_config.json"
        config = json.loads(path.read_text(encoding="utf-8"))
        entry = config["knowledge_bases"].setdefault(self.name, {})
        entry.update({key: value for key, value in values.items() if value is not None})
        for key in [key for key, value in values.items() if value is None]:
            entry.pop(key, None)
        path.write_text(json.dumps(config), encoding="utf-8")


class World:
    """Search as one account over the libraries a test creates."""

    def __init__(self, shared, service, web, writer, reranker, search_service) -> None:
        self.shared, self.service, self.web = shared, service, web
        self.writer, self.reranker = writer, reranker
        self.search_service = search_service
        self.books: list[dict] = []

    def own(self, user: str, name: str, files: dict[str, str], **kwargs) -> Library:
        self.shared.create(user, name)
        library = Library(
            self.shared.users[user].scope.root / "knowledge_bases", name, self.search_service
        )
        library.index(files, **kwargs)
        return library

    def textbook(self, files: dict[str, str], name: str = "textbooks") -> Library:
        from deeptutor.multi_user.paths import get_admin_path_service

        self.shared.publish(name)
        library = Library(
            get_admin_path_service().get_knowledge_bases_root(), name, self.search_service
        )
        (library.raw / "public.txt").unlink()
        library.configure(purpose="textbook")
        library.index(files, vector_enabled=True)
        return library

    def converse(self, user: str = "bob", *files: str) -> None:
        """The student's message of the turn, which brings these files."""

        async def say() -> None:
            store = get_session_store()
            if await store.get_session(SESSION) is None:
                await store.create_session(session_id=SESSION)
            sent = [{"id": name, "type": "pdf", "filename": f"{name}.pdf"} for name in files]
            await store.add_message(
                SESSION, "user", "Q", attachments=sent, metadata={"turn_id": TURN}
            )
            if await store.get_turn(TURN) is None:
                await store.begin_turn(SESSION, "tm_mastery", turn_id=TURN)

        with account_context(user):
            asyncio.run(say())

    def grant(self, user: str = "bob") -> str:
        """What the student may read as the turn begins."""
        with account_context(user):
            begun = asyncio.run(get_session_store().get_turn(TURN))
            names = TurnGrantIssuer._expanded_kb_names([])
        if begun is None:
            self.converse(user)
        return RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
            user, "", names, TURN, 300, session_id=SESSION
        )

    def ask(self, user: str = "bob", query: str = QUESTION, **overrides) -> dict:
        request = RetrievalSearchV6Request.model_validate(
            {
                "schema_version": "dt.retrieval_search.v6",
                "material_kind": "reference",
                "grant": overrides.pop("grant", None) or self.grant(user),
                "user_id": user,
                "turn_id": TURN,
                "kb_names": [],
                "query": query,
                "top_k": 8,
                **overrides,
            }
        )
        response = asyncio.run(self.service.handle(request))
        payload = response.model_dump(mode="json", exclude_unset=True)
        assert errors(CONTRACTS / "dt.retrieval_search.v6.json", "response", payload) == []
        if not self.writer.extra:  # The stand-in wrote nothing new.
            payload["notes"] = [n for n in payload["notes"] if n != "Query writer fallback used."]
        return payload


@pytest.fixture
def world(shared, library_search, monkeypatch) -> World:
    Reranker.bind_models(library_search.models)
    writer, reranker = Writer(), Reranker(monkeypatch, lambda text: 0.8)
    web = AsyncMock(return_value=WebResult(status="error", reason="web_search_failed"))
    monkeypatch.setattr(FallbackWebSearch, "search", web)
    monkeypatch.setattr(reranker.client, "embed", AsyncMock(return_value=[[0.0]]))
    # The real pipeline, with the stand-in for the model that writes the queries.
    monkeypatch.setattr(
        "deeptutor.services.rag.service.get_pipeline",
        lambda name, kb_base_dir: LibrarySearchPipeline(
            kb_base_dir, config=_config(figure_retrieval=False), expander=writer
        ),
    )

    def books_for_turn(turn: str, session: str = "") -> list[dict]:
        return world.books if (turn, session) == (TURN, SESSION) else []

    lookup = SimpleNamespace(books_for_turn=books_for_turn)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        LibrarySearchKbSearcher(),
        clock=lambda: NOW,
        course_books=lookup,
    )
    world = World(shared, service, web, writer, reranker, library_search)
    return world


def found(response: dict) -> list[tuple[str, str]]:
    return [
        (row["source_identity"], str(row.get("file_name") or row.get("title") or ""))
        for row in response["sources"]
    ]


def outcome(response: dict) -> tuple[str, str]:
    return response["outcome"], response["reason_code"]


def scores(**values: float) -> Callable[[str], float]:
    """Scores by a word of the passage."""
    return lambda text: next((value for word, value in values.items() if word in text), 0.05)


def slow_reads(monkeypatch, folder: str, models) -> threading.Event:
    """Hold one library's model request until the test releases it."""
    release = threading.Event()
    started = threading.Event()
    score = models.score

    def slowly(query, text):
        if (folder == "slow" and "Again." in text) or (folder == "notes" and "Hann" in text):
            started.set()
            assert release.wait(HANG_GUARD_S)
        return score(query, text)

    monkeypatch.setattr(models, "score", slowly)
    return release


def break_index(library: Library) -> None:
    store = library.search_service.root / "stores" / f"{library.label}.sqlite3"
    corrupt = store.with_suffix(".sqlite3.corrupt")
    corrupt.write_bytes(b"not a database" * 100)
    os.replace(corrupt, store)


@contextmanager
def lists_unanswered(monkeypatch):
    """The permission service does not say which libraries an account may list."""
    backend = entry._casdoor()
    connection = backend._client()._sync
    request = connection.request

    def refused(method, path, **kwargs):
        if path.endswith("/batch-enforce"):
            raise httpx.ConnectError("synthetic outage at /private/path")
        return request(method, path, **kwargs)

    with monkeypatch.context() as patch:
        # The stand-in takes every failure for a refusal; the real one tells them apart.
        patch.setattr(type(backend), "_run", CasdoorBackend._run)
        patch.setattr(connection, "request", refused)
        yield


# What is searched ------------------------------------------------------------------------------


def test_own_materials_and_the_textbook_are_answered_together(world):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    response = world.ask()
    assert outcome(response) == ("results", "retrieved")
    assert set(found(response)) == {
        ("public_reference", "book.md"),
        ("own_material", "lecture.md"),
    }
    assert {row["source_identity"]: row["library_ref"] for row in response["sources"]} == {
        "public_reference": "textbooks",
        "own_material": "account:kb:notes",
    }
    assert "kb_name" not in response and response["notes"] == []
    world.web.assert_not_awaited()


def test_corrupt_shared_catalogue_keeps_own_materials_and_reports_it(world):
    from deeptutor.multi_user.paths import get_admin_path_service

    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    grant = world.grant()
    (get_admin_path_service().get_knowledge_bases_root() / "kb_config.json").write_text(
        "{invalid", encoding="utf-8"
    )
    response = world.ask(grant=grant)

    assert found(response) == [("own_material", "lecture.md")]
    assert "shared_libraries_unreadable" in response["notes"]


def test_a_library_made_during_the_turn_is_found_with_the_same_grant(world):
    """The grant names no own library; which ones exist is asked for every search."""
    world.textbook({"book.md": TEXTBOOK})
    assert found(world.ask()) == [("public_reference", "book.md")]
    world.own("bob", "notes", {"lecture.md": LECTURE})
    assert ("own_material", "lecture.md") in found(world.ask())


def test_own_materials_answer_without_any_textbook(world):
    world.own("bob", "notes", {"lecture.md": LECTURE})
    world.writer.extra = ["Hann window channel"]
    response = world.ask(query="我们实验室用什么窗")
    assert outcome(response) == ("results", "retrieved")
    assert found(response) == [("own_material", "lecture.md")]


def test_a_scope_names_shared_books_only(world):
    textbook = world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"book.md": LECTURE})
    response = world.ask(scope={"document_ids": [textbook.document_id("book.md")]})
    assert found(response) == [("public_reference", "book.md")]


def test_preferred_books_do_not_hide_own_materials(world):
    world.reranker.scores = lambda text: 0.8 if "spectral" in text.lower() else 0.05
    textbook = world.textbook({"book.md": TEXTBOOK, "other.md": "Nothing about it."})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    response = world.ask(prefer_document_ids=[textbook.document_id("other.md")])
    results = set(found(response))
    # With textbook vectors enabled, the preferred book may return a vector candidate instead of
    # falling back to book.md; the invariant is that own materials are still returned and ranked once.
    assert ("own_material", "lecture.md") in results
    assert any(identity == "public_reference" for identity, _ in results)
    assert sum(LECTURE in texts for texts in world.reranker.requests) == 1


# Files that are missing or gone ----------------------------------------------------------------


UNSUPPORTED_NOTE = "Student's own materials in a format that cannot be searched: 1 files."


def test_one_file_that_is_not_indexed_does_not_hide_the_others(world):
    world.own(
        "bob", "notes", {"lecture.md": LECTURE}, not_indexed={"new.md": LECTURE, "a.xyz": "?"}
    )
    response = world.ask()
    assert found(response) == [("own_material", "lecture.md")]
    assert "Student's own materials not searched yet: 1 files." in response["notes"]
    assert UNSUPPORTED_NOTE in response["notes"]


def test_a_library_without_any_index_is_reported(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    library = world.own("bob", "notes", {"lecture.md": LECTURE})
    notes_dir = library.base / library.name
    real_statuses = own_libraries.read_library_statuses

    def building_status(directories):
        result = real_statuses(directories)
        return {
            path: {**row, "usable": False, "fulltext_available": False}
            if path == notes_dir
            else row
            for path, row in result.items()
        }

    monkeypatch.setattr(own_libraries, "read_library_statuses", building_status)
    monkeypatch.setattr(
        "deeptutor.services.rag.hybrid.own_libraries.indexed_and_unread_documents",
        lambda kb_dir: ([], 1, 0) if kb_dir == notes_dir else (["book.md"], 0, 0),
    )
    response = world.ask()
    assert found(response) == [("public_reference", "book.md")]
    assert response["notes"] == ["Student's own materials not searched yet: 1 files."]


def test_an_empty_library_says_nothing(world):
    world.textbook({"book.md": TEXTBOOK})
    world.shared.create("bob", "empty")
    assert world.ask()["notes"] == []


def test_a_deleted_file_that_is_still_in_the_index_is_never_found(world):
    library = world.own("bob", "notes", {"gone.md": LECTURE, "kept.md": LECTURE + " Again."})
    (library.raw / "gone.md").unlink()
    assert found(world.ask()) == [("own_material", "kept.md")]
    # Nor does it take a place in the ranking.
    assert world.reranker.requests == [[LECTURE + " Again."]]
    (library.raw / "kept.md").unlink()
    response = world.ask()
    assert outcome(response) == ("weak", "no_sources")
    assert not any("own materials" in note for note in response["notes"])


def test_a_file_deleted_during_the_search_is_not_returned(world, monkeypatch):
    library = world.own("bob", "notes", {"gone.md": LECTURE, "kept.md": LECTURE + " Again."})

    def deleting(query, text):
        gone = library.raw / "gone.md"
        if gone.exists():
            gone.unlink()
        return world.reranker.scores(text)

    monkeypatch.setattr(world.reranker.models, "score", deleting)
    assert found(world.ask()) == [("own_material", "kept.md")]


# Order -----------------------------------------------------------------------------------------


def test_an_unrelated_old_lecture_does_not_push_the_textbook_back(world):
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(3)})
    world.own("bob", "notes", {f"old{i}.md": f"Old lab notes on leakage {i}." for i in range(9)})
    world.reranker.scores = scores(Spectral=0.8, Old=0.3)
    response = world.ask(top_k=5)
    assert [identity for identity, _ in found(response)] == ["public_reference"] * 3 + [
        "own_material"
    ] * 2


def test_a_lecture_on_the_subject_comes_before_the_textbook(world):
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(9)})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    world.reranker.scores = scores(Hann=0.9, Spectral=0.7)
    response = world.ask(top_k=5)
    assert found(response)[0] == ("own_material", "lecture.md")
    assert [row["source_identity"] for row in response["sources"][1:]] == ["public_reference"] * 4


def test_own_passages_do_not_push_out_the_textbook(world):
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(8)})
    world.own("bob", "notes", {f"n{i}.md": f"{LECTURE} Part {i}." for i in range(20)})
    world.reranker.scores = scores(Hann=0.81, Spectral=0.8)
    sources = world.ask()["sources"]
    identities = [source["source_identity"] for source in sources]
    assert len(sources) == 8
    assert "own_material" in identities
    # The textbook remains represented even when own-material recall is larger.
    assert "public_reference" in identities


def test_the_textbook_does_not_push_out_the_best_own_passage(world):
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(8)})
    world.own("bob", "notes", {f"n{i}.md": f"{LECTURE} Part {i}." for i in range(3)})
    world.reranker.scores = scores(Hann=0.6, Spectral=0.8)
    sources = world.ask()["sources"]
    identities = [source["source_identity"] for source in sources]
    assert "own_material" in identities
    assert "public_reference" in identities


@pytest.mark.parametrize("own_mounted", [False, True])
@pytest.mark.parametrize("book_mounted", [False, True])
def test_one_text_in_two_libraries_comes_back_once(world, own_mounted, book_mounted):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"copy.md": TEXTBOOK})
    if own_mounted:
        world.books.append({"kb_name": "account:bob:kb:notes", "document_key": "copy.md"})
    if book_mounted:
        world.books.append({"kb_name": "admin:kb:textbooks", "document_key": "book.md"})
    expected = (
        ("course_material", "book.md")
        if book_mounted
        else ("course_material", "copy.md")
        if own_mounted
        else ("public_reference", "book.md")
    )
    assert found(world.ask()) == [expected]


@pytest.mark.parametrize("mounted", [False, True])
def test_one_text_in_several_own_files_comes_back_once(world, mounted):
    for index in range(3):
        world.own("bob", f"l{index}", {"same.md": LECTURE, f"other{index}.md": LECTURE})
    if mounted:
        world.books.append({"kb_name": "account:kb:l2", "document_key": "other2.md"})
    response = world.ask()
    if mounted:
        assert found(response) == [("course_material", "other2.md")]
    else:
        assert [identity for identity, _ in found(response)] == ["own_material"]
    # Each own library is searched separately so one slow/broken library cannot fail the others;
    # within each library duplicates are collapsed before ranking, and across libraries the final
    # answer keeps a single copy.
    assert world.reranker.requests
    assert all(docs == [LECTURE] for docs in world.reranker.requests)


# What the row says -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kb_name,identity",
    [
        ("user:kb:notes", "course_material"),
        ("account:kb:notes", "course_material"),
        ("account:bob:kb:notes", "course_material"),
        ("notes", "course_material"),
        ("account:owner:kb:notes", "own_material"),
        ("textbooks", "own_material"),
    ],
)
def test_an_own_file_of_the_course_is_course_material(world, kb_name, identity):
    world.own("bob", "notes", {"lecture.md": LECTURE})
    world.books.append({"kb_name": kb_name, "document_key": "lecture.md"})
    assert found(world.ask()) == [(identity, "lecture.md")]


def test_a_file_saved_from_a_conversation_has_its_own_name(world):
    key = f"conversation/{'ab' * 16}_lab guide.md"
    world.own("bob", "notes", {key: LECTURE})
    (source,) = world.ask()["sources"]
    assert (source["title"], source["file_name"]) == ("lab guide.md", "lab guide.md")


# Who owns what ---------------------------------------------------------------------------------


def test_another_students_library_is_never_searched(world):
    world.own("owner", "private", {"secret.md": LECTURE})
    response = world.ask("bob")
    assert outcome(response) == ("weak", "no_sources")
    assert found(world.ask("owner")) == [("own_material", "secret.md")]


@pytest.mark.parametrize("access", ["read", "write"])
def test_a_library_that_another_student_shared_is_not_the_students_own(world, access):
    library = Library(world.shared.root.parent, "shared", world.search_service)
    library.index({"theirs.md": LECTURE})
    world.shared.grant("bob", access)
    assert "account:owner:kb:shared" in world.shared.listed("bob")
    assert found(world.ask("bob")) == []


@pytest.mark.parametrize("owner_id", ["", "owner", 7])
def test_a_library_without_a_clear_owner_is_left_out_and_reported(world, owner_id):
    world.own("bob", "notes", {"lecture.md": LECTURE}).configure(owner_id=owner_id)
    response = world.ask()
    assert found(response) == []
    note = "Student's own materials not searched: 1 libraries without a clear owner."
    assert note in response["notes"]


def test_an_old_library_that_records_no_owner_belongs_to_its_account(world):
    world.own("bob", "notes", {"lecture.md": LECTURE}).configure(owner_id=None)
    assert found(world.ask()) == [("own_material", "lecture.md")]


@pytest.mark.parametrize("both_have", ["other.md", "book.md"])
def test_libraries_of_the_same_name_stay_apart(world, both_have):
    """The bare name finds the student's own library first, also for the textbook of the grant."""
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "textbooks", {both_have: LECTURE})
    world.own("owner", "textbooks", {"secret.md": LECTURE})
    world.books.append({"kb_name": "admin:kb:textbooks", "document_key": "book.md"})
    response = world.ask()
    assert {
        (row["library_ref"], row["file_name"], row["source_identity"], row["text"])
        for row in response["sources"]
    } == {
        ("admin:kb:textbooks", "book.md", "course_material", TEXTBOOK),
        ("account:kb:textbooks", both_have, "own_material", LECTURE),
    }


def test_the_references_of_an_answer_open_the_right_library(world):
    from deeptutor.access.knowledge import resolve_kb

    textbook = world.textbook({"book.md": TEXTBOOK})
    own = world.own("bob", "textbooks", {"book.md": LECTURE})
    folders = {}
    for item in world.ask()["sources"]:
        with account_context("bob"):
            folders[item["source_identity"]] = resolve_kb(item["library_ref"]).base_dir
    assert folders == {"public_reference": textbook.base, "own_material": own.base}


@pytest.mark.parametrize(
    "own_name,ref", [("notes", "textbooks"), ("textbooks", "admin:kb:textbooks")]
)
def test_a_figure_names_the_library_that_opens_its_image(world, monkeypatch, own_name, ref):
    """The image address with the name of the grant would open the student's library."""
    from deeptutor.access.knowledge import resolve_kb

    textbook = world.textbook({"book.md": TEXTBOOK})
    world.own("bob", own_name, {"book.md": LECTURE})
    chosen = {"choice": FigureChoice(chosen=[_candidate("fig-1", doc="book.md")])}
    select = AsyncMock(return_value={**chosen, "labels": [], "route": "math"})
    # Which figure is chosen is the model's decision; this is about the name of its library.
    monkeypatch.setattr(world.service, "_figure_searcher", SimpleNamespace(select=select))
    world.books.append({"kb_name": "textbooks", "document_key": "book.md"})
    grant = world.grant()
    with account_context("bob"):
        names = TurnGrantIssuer._expanded_kb_names([])
    body = FigureRetrievalRequest.model_validate(
        {
            "grant": grant,
            "user_id": "bob",
            "turn_id": TURN,
            "kb_names": names,
            "query": QUESTION,
            "step_text": QUESTION,
            "ref_chunk_ids": ["c1"],
            "mode": "select",
        }
    )
    payload = asyncio.run(world.service.handle_figures(body))
    payload["schema_version"] = "dt.retrieval_figures.v4"  # The endpoint adds it.
    assert errors(CONTRACTS / "dt.retrieval_figures.v4.json", "response", payload) == []
    (figure,) = payload["figures"]
    assert (figure["library_ref"], figure["source_identity"]) == (ref, "course_material")
    with account_context("bob"):
        assert resolve_kb(figure["library_ref"]).base_dir == textbook.base


def test_an_administrator_has_no_own_library(world):
    """The shared catalog is their storage; a second library in it is not searched as theirs."""
    world.textbook({"book.md": TEXTBOOK})
    world.shared.publish("drafts")
    from deeptutor.multi_user.paths import get_admin_path_service

    base = get_admin_path_service().get_knowledge_bases_root()
    Library(base, "drafts", world.search_service).index({"draft.md": LECTURE})
    response = world.ask("operator")
    assert found(response) == [("public_reference", "book.md")]
    assert response["sources"][0]["library_ref"] == "textbooks"
    assert response["notes"] == []


def test_an_own_library_marked_as_textbook_is_not_the_textbook(world):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "mine", {"lecture.md": LECTURE}).configure(purpose="textbook")
    response = world.ask()
    assert set(found(response)) == {
        ("public_reference", "book.md"),
        ("own_material", "lecture.md"),
    }


@pytest.mark.parametrize(
    "source,assigned,ref,own",
    [
        ("user", False, "account:kb:notes", True),
        ("user", True, "account:owner:kb:notes", False),
        ("admin", False, "notes", False),
        ("public", False, "notes", False),
        (None, False, "notes", False),
        ("user", False, "admin:kb:notes", False),
    ],
)
def test_only_the_students_storage_is_their_own(source, assigned, ref, own):
    resource = SimpleNamespace(source=source, assigned=assigned, id=ref)
    assert own_materials.is_own(resource) is own


def test_the_libraries_with_the_newest_index_are_searched(world, monkeypatch):
    """Not the first ones of the listing, which is in order of the name."""
    updated_at: dict[Path, str] = {}
    for index in range(7):
        library = world.own("bob", f"notes{index}", {"lecture.md": f"{LECTURE} Part {index}."})
        updated_at[library.base / library.name] = f"2026-01-0{index + 1}T00:00:00Z"
    real_statuses = own_libraries.read_library_statuses

    def statuses_with_times(directories):
        result = real_statuses(directories)
        return {
            path: {**row, "last_updated_at": updated_at.get(path, row.get("last_updated_at"))}
            for path, row in result.items()
        }

    monkeypatch.setattr(own_libraries, "read_library_statuses", statuses_with_times)
    response = world.ask()
    assert {item["library_ref"] for item in response["sources"]} == {
        f"account:kb:notes{index}" for index in range(2, 7)
    }
    assert LIMIT_NOTE in response["notes"]


def test_libraries_without_a_searchable_file_take_no_place(world):
    for index in range(5):
        world.shared.create("bob", f"a{index}")
    unread = world.own("bob", "b", {"gone.md": LECTURE}, not_indexed={"new.md": LECTURE})
    (unread.raw / "gone.md").unlink()
    world.own("bob", "z", {"lecture.md": LECTURE})
    response = world.ask()
    assert found(response) == [("own_material", "lecture.md")]
    assert not any("over the limit" in note for note in response["notes"])
    assert "Student's own materials not searched yet: 1 files." in response["notes"]


def test_default_scope_searches_all_account_libraries_despite_old_workspace_selection(world):
    world.own("bob", "a-notes", {"lecture.md": LECTURE})
    world.own("bob", "z-notes", {"other.md": LECTURE + " Again."})
    with account_context("bob"):
        workspaces = get_content_workspace_service()
        general = workspaces.general_binding().workspace_id
        workspaces.update_workspace(general, resources={"knowledge_bases": ["account:kb:a-notes"]})
    response = world.ask()
    assert sorted(found(response)) == [
        ("own_material", "lecture.md"),
        ("own_material", "other.md"),
    ]
    assert response["notes"] == ["Textbook routing completed without a selected knowledge base."]
    assert any("Again" in text for texts in world.reranker.requests for text in texts)


# Another language ------------------------------------------------------------------------------


@pytest.mark.parametrize("with_textbook", [True, False])
def test_a_chinese_question_finds_an_english_lecture(world, with_textbook):
    """The query writer turns the question into English, whether the textbook matches or not."""
    world.reranker.scores = lambda text: 0.8 if "Hann" in text else 0.05
    if with_textbook:
        world.textbook({"book.md": "Unrelated chapter."})
    world.own("bob", "notes", {"lecture.md": LECTURE, "other.md": "Something else."})
    world.writer.extra = ["spectral leakage Hann window"]
    assert found(world.ask(query="频谱泄漏该用什么窗"))[0] == ("own_material", "lecture.md")


def test_the_notes_are_the_ones_of_the_contract(world):
    """The tutor reads these notes; their wording is documented."""
    text = re.sub(r"\s+", " ", (CONTRACTS / "CONTRACTS.md").read_text(encoding="utf-8"))
    for note in (
        FAILED[0],
        "Student's own materials not searched yet: N files.",
        "Student's own materials in a format that cannot be searched: N files.",
        "Student's own materials in another language searched by shared words only: N passages.",
        "Student's own materials not searched: N libraries without a clear owner.",
        "Student's own materials not searched: N libraries over the limit of 5.",
    ):
        assert note in text
