# MIT-licensed project file (not derived from DeepTutor sources).
"""References include what the student owns, and only that.

The accounts, libraries, access lists and indexes are real; the policy server, the reranker, the
dense index and the query writer are stand-ins.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations, product
import json
import os
from pathlib import Path
import random
import re
import threading
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service import own_materials
from deeptutor.adapters.tm_service.capability import TurnGrantIssuer
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    CheapFirstKbSearcher,
    FigureRetrievalRequest,
    TmRetrievalService,
)
from deeptutor.core.errors import AccessError
from deeptutor.services.rag.hybrid import own_libraries
from deeptutor.services.rag.hybrid import search as hybrid
from deeptutor.services.rag.pipelines.cheap_first.pipeline import CheapFirstPipeline
from deeptutor.services.rag.pipelines.cheap_first.query_expander import ExpandedQueries
from deeptutor.services.rag.pipelines.cheap_first.web_fallback import FallbackWebSearch, WebResult
from deeptutor.services.rag.pipelines.tm_fts.pipeline import TmFtsPipeline
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_figures_endpoint import FigureChoice, _candidate
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET
from tests.adapters.test_tm_search_material_kind import Reranker
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.contracts.helpers import CONTRACTS, errors
from tests.services.rag.test_cheap_first_pipeline import _config

QUESTION = "spectral leakage"
TEXTBOOK = "Spectral leakage spreads energy when a signal is cut."
LECTURE = "Spectral leakage in our lab: use the Hann window on channel 3."
FAILED = ["Student's own materials could not be searched.", "部分检索不可用:search_failed"]


class Writer:
    """Stands in for the model that writes the queries: the question, and ``extra``."""

    def __init__(self) -> None:
        self.extra: list[str] = []

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        return ExpandedQueries([original, *self.extra], "llm")


class Library:
    """One account's or the administrator's library with a real index."""

    def __init__(self, base: Path, name: str) -> None:
        self.base, self.name = base, name

    @property
    def raw(self) -> Path:
        return self.base / self.name / "raw"

    def index(self, files: dict[str, str], *, not_indexed: dict[str, str] | None = None) -> None:
        for name, text in files.items():
            path = self.raw / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        paths = [str(self.raw / name) for name in files]
        assert asyncio.run(TmFtsPipeline(str(self.base)).initialize(self.name, paths))
        for name, text in (not_indexed or {}).items():
            (self.raw / name).write_text(text, encoding="utf-8")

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

    def __init__(self, shared, service, web, writer, reranker) -> None:
        self.shared, self.service, self.web = shared, service, web
        self.writer, self.reranker = writer, reranker
        self.books: list[dict] = []

    def own(self, user: str, name: str, files: dict[str, str], **kwargs) -> Library:
        self.shared.create(user, name)
        library = Library(self.shared.users[user].scope.root / "knowledge_bases", name)
        library.index(files, **kwargs)
        return library

    def textbook(self, files: dict[str, str], name: str = "textbooks") -> Library:
        from deeptutor.multi_user.paths import get_admin_path_service

        self.shared.publish(name)
        library = Library(get_admin_path_service().get_knowledge_bases_root(), name)
        (library.raw / "public.txt").unlink()
        library.index(files)
        library.configure(purpose="textbook")
        return library

    def ask(self, user: str = "bob", query: str = QUESTION, **overrides) -> dict:
        with account_context(user):
            names = TurnGrantIssuer._expanded_kb_names([])
        grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
            user, "", names, "turn-1", 300
        )
        request = RetrievalSearchV5Request.model_validate(
            {
                "schema_version": "dt.retrieval_search.v5",
                "material_kind": "reference",
                "grant": grant,
                "user_id": user,
                "turn_id": "turn-1",
                "kb_names": [],
                "query": query,
                "top_k": 8,
                **overrides,
            }
        )
        response = asyncio.run(self.service.handle(request))
        payload = response.model_dump(mode="json", exclude_unset=True)
        assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", payload) == []
        if not self.writer.extra:  # The stand-in wrote nothing new.
            payload["notes"] = [n for n in payload["notes"] if n != "Query writer fallback used."]
        return payload


@pytest.fixture
def world(shared, monkeypatch) -> World:
    writer, reranker = Writer(), Reranker(monkeypatch, lambda text: 0.8)
    web = AsyncMock(return_value=WebResult(status="error", reason="web_search_failed"))
    monkeypatch.setattr(FallbackWebSearch, "search", web)
    monkeypatch.setattr(reranker.client, "embed", AsyncMock(return_value=[[0.0]]))
    nothing_dense = SimpleNamespace(search=lambda *_args, **_kwargs: [])
    monkeypatch.setattr(hybrid, "load_index", lambda _directory: nothing_dense)
    monkeypatch.setattr(
        "deeptutor.services.rag.service.get_pipeline",
        lambda name, kb_base_dir: CheapFirstPipeline(
            kb_base_dir, config=_config(figure_retrieval=False), expander=writer
        ),
    )
    reader = SimpleNamespace(get_turn=AsyncMock(return_value={"session_id": "session-1"}))
    monkeypatch.setattr("deeptutor.services.session.ports.session_reader", lambda: reader)
    lookup = SimpleNamespace(books_for_turn=lambda _turn, _session="": world.books)
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        CheapFirstKbSearcher(),
        clock=lambda: NOW,
        course_books=lookup,
    )
    world = World(shared, service, web, writer, reranker)
    return world


def found(response: dict) -> list[tuple[str, str]]:
    return [(row["source_identity"], row["document_key"]) for row in response["sources"]]


def outcome(response: dict) -> tuple[str, str]:
    return response["outcome"], response["reason_code"]


def scores(**values: float) -> Callable[[str], float]:
    """Scores by a word of the passage."""
    return lambda text: next((value for word, value in values.items() if word in text), 0.05)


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
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"book.md": LECTURE})
    response = world.ask(scope={"document_keys": ["book.md"]})
    assert found(response) == [("public_reference", "book.md")]


def test_preferred_books_do_not_hide_own_materials(world):
    world.textbook({"book.md": TEXTBOOK, "other.md": "Nothing about it."})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    response = world.ask(prefer_document_keys=["other.md"])
    assert set(found(response)) == {
        ("public_reference", "book.md"),
        ("own_material", "lecture.md"),
    }
    # The search without the preference does not rank the own passages a second time.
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


def test_a_library_without_any_index_is_reported(world):
    world.textbook({"book.md": TEXTBOOK})
    library = world.own("bob", "notes", {"lecture.md": LECTURE})
    for path in library.raw.parent.glob("version-*/meta.json"):
        path.write_text(json.dumps({**json.loads(path.read_text()), "state": "building"}))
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
    rerank = world.reranker.client.rerank

    async def deleting(query, rows):
        (library.raw / "gone.md").unlink()
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", deleting)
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
    identities = [identity for identity, _ in found(world.ask())]
    assert identities == ["own_material"] * 6 + ["public_reference"] * 2


def test_the_textbook_does_not_push_out_the_best_own_passage(world):
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(8)})
    world.own("bob", "notes", {f"n{i}.md": f"{LECTURE} Part {i}." for i in range(3)})
    world.reranker.scores = scores(Hann=0.6, Spectral=0.8)
    identities = [identity for identity, _ in found(world.ask())]
    assert identities == ["public_reference"] * 7 + ["own_material"]


@pytest.mark.parametrize(
    "ranked,top_k,chosen",
    [
        ("OOOOTTT", 4, "OOTT"),
        ("OOOOT", 4, "OOOT"),
        ("OOOOTt", 4, "OOOT"),  # A weak textbook passage takes no place from a strong own one.
        ("OOOOtt", 4, "OOOO"),
        ("TTTTo", 4, "TTTT"),
        ("TTTTO", 4, "TTTO"),
        ("TOOOT", 4, "TOOT"),
        ("OOOTT", 2, "OT"),
        ("TTO", 1, "T"),
        ("TO", 4, "TO"),
    ],
)
def test_places_of_both_sides(ranked, top_k, chosen):
    """T and O are textbook and own passages that count as found; small letters do not."""
    rows = [
        row(side, 0.8 if side.isupper() else 0.2, library_ref="own" if side in "Oo" else "book")
        for side in ranked
    ]
    result = own_materials.choose_rows(rows, top_k, {"own"}, threshold=0.5)
    assert "".join(item["document_key"] for item in result) == chosen


def orders():
    """Every order of up to three passages on each side, and a fixed sample of up to six."""
    for textbook, mine in product(range(1, 4), repeat=2):
        for places in combinations(range(textbook + mine), mine):
            for kinds in product(
                *("Oo" if index in places else "TtB" for index in range(textbook + mine))
            ):
                yield "".join(kinds)
    draw = random.Random(801)
    for _ in range(5000):
        ranked = draw.choices("TtB", k=draw.randint(1, 6)) + draw.choices(
            "Oo", k=draw.randint(1, 6)
        )
        draw.shuffle(ranked)
        yield "".join(ranked)


@pytest.mark.parametrize("mark", [{"discipline_fallback": True}, {"discipline_match": False}])
def test_places_of_both_sides_hold_in_every_order(mark):
    """B matches well but its book does not fit, so it does not count; a backfilled T does."""
    for ranked in orders():
        rows = [
            row(side, 0.8 if side.isupper() else 0.2, library_ref="own" if side in "Oo" else "book")
            | {"place": place, "backfill": place % 2 == 1}
            | (mark if side == "B" else {})
            for place, side in enumerate(ranked)
        ]
        for top_k in range(1, 9):
            result = own_materials.choose_rows(rows, top_k, {"own"}, threshold=0.5)
            places = [item["place"] for item in result]
            chosen = "".join(item["document_key"] for item in result)
            assert len(result) == min(top_k, len(rows)), (ranked, top_k)
            assert places == sorted(set(places)), (ranked, top_k)
            if top_k > 1 and "T" in ranked and "O" in ranked:
                least = min(2, top_k - 1, ranked.count("T"))
                assert chosen.count("T") >= least and "O" in chosen, (ranked, top_k, chosen)
            else:
                assert chosen == ranked[:top_k]


def row(key, score, **values):
    return {
        "document_key": key,
        "text": key,
        "score": score,
        "source_identity": "public_reference",
        **values,
    }


@pytest.mark.parametrize(
    "textbook,own,order",
    [
        ([("a", 0.9), ("b", 0.6)], [("x", 0.7)], "axb"),
        ([("a", 0.9), ("b", 0.6)], [("x", 0.6)], "abx"),
        # Leading layer a, b; c and d are outside the question's discipline.
        ([("a", 0.6), ("b", 0.2), ("c", 0.9, True), ("d", 0.4, True)], [("x", 0.5)], "axbcd"),
        ([("a", 0.6), ("b", 0.2), ("c", 0.45, True), ("d", 0.3, True)], [("x", 0.4)], "abcxd"),
        ([("a", 0.2), ("b", 0.1)], [("x", 0.4), ("y", 0.15)], "xayb"),
        # The textbook was not measured.
        ([("a", None), ("b", None)], [("x", 0.4), ("y", 0.7)], "yabx"),
        ([], [("x", 0.1), ("y", 0.9)], "yx"),
    ],
)
def test_place_of_own_passages(textbook, own, order):
    rows = [row(key, score, backfill=bool(rest)) for key, score, *rest in textbook]
    mine = [row(key, score, source_identity="own_material") for key, score in own]
    placed = own_materials.place_own_rows(rows, mine, threshold=0.5)
    assert "".join(item["document_key"] for item in placed) == order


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
    assert world.reranker.requests == [[LECTURE]]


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
    assert (source["title"], source["document_key"]) == ("lab guide.md", key)


# Who owns what ---------------------------------------------------------------------------------


def test_another_students_library_is_never_searched(world):
    world.own("owner", "private", {"secret.md": LECTURE})
    response = world.ask("bob")
    assert outcome(response) == ("weak", "no_sources")
    assert found(world.ask("owner")) == [("own_material", "secret.md")]


@pytest.mark.parametrize("access", ["read", "write"])
def test_a_library_that_another_student_shared_is_not_the_students_own(world, access):
    library = Library(world.shared.root.parent, "shared")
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
        (row["library_ref"], row["document_key"], row["source_identity"], row["text"])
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
    monkeypatch.setattr(world.service, "_figure_searcher", SimpleNamespace(select=select))
    with account_context("bob"):
        names = TurnGrantIssuer._expanded_kb_names([])
    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue("bob", "", names, "turn-1", 300)
    body = FigureRetrievalRequest.model_validate(
        {
            "grant": grant,
            "user_id": "bob",
            "turn_id": "turn-1",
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
    assert figure["library_ref"] == ref
    with account_context("bob"):
        assert resolve_kb(figure["library_ref"]).base_dir == textbook.base


def test_an_administrator_has_no_own_library(world):
    """The shared catalog is their storage; a second library in it is not searched as theirs."""
    world.textbook({"book.md": TEXTBOOK})
    world.shared.publish("drafts")
    from deeptutor.multi_user.paths import get_admin_path_service

    base = get_admin_path_service().get_knowledge_bases_root()
    Library(base, "drafts").index({"draft.md": LECTURE})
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


@pytest.mark.parametrize("step", ["listing", "library"])
def test_without_an_answer_about_access_nothing_own_is_searched(world, monkeypatch, step):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "a-notes", {"lecture.md": LECTURE})
    world.own("bob", "z-notes", {"other.md": LECTURE + " Again."})
    import deeptutor.access.knowledge as access

    busy = AccessError(status_code=503, detail="Access check is busy")
    if step == "listing":

        def listing():
            raise busy

        monkeypatch.setattr(access, "list_knowledge_bases_in_scope", listing)
    else:
        resolve = access.resolve_for_rag

        def resolving(ref):
            if ref == "account:kb:z-notes":
                raise busy
            return resolve(ref)

        monkeypatch.setattr(access, "resolve_for_rag", resolving)
    response = world.ask()
    assert found(response) == [("public_reference", "book.md")]
    assert response["notes"] == FAILED
    assert not any("Hann" in text for texts in world.reranker.requests for text in texts)


LIMIT_NOTE = "Student's own materials not searched: 2 libraries over the limit of 5."


def test_the_libraries_with_the_newest_index_are_searched(world):
    """Not the first ones of the listing, which is in order of the name."""
    for index in range(7):
        library = world.own("bob", f"notes{index}", {"lecture.md": f"{LECTURE} Part {index}."})
        for path in library.raw.parent.glob("version-*/tm_fts.sqlite3"):
            os.utime(path, (index, index))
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


def test_a_library_the_resolver_refuses_is_left_out(world, monkeypatch):
    world.own("bob", "a-notes", {"lecture.md": LECTURE})
    world.own("bob", "z-notes", {"other.md": LECTURE + " Again."})
    import deeptutor.access.knowledge as access

    resolve = access.resolve_for_rag

    def refusing(ref):
        if ref == "account:kb:z-notes":
            raise AccessError(status_code=403, detail="Not selected in this workspace")
        return resolve(ref)

    monkeypatch.setattr(access, "resolve_for_rag", refusing)
    assert found(world.ask()) == [("own_material", "lecture.md")]


# Asking again ----------------------------------------------------------------------------------


def test_what_was_given_is_left_out_of_every_library(world):
    world.textbook({"book.md": TEXTBOOK, "copy.md": LECTURE})
    world.own("bob", "notes", {"lecture.md": LECTURE, "again.md": TEXTBOOK})
    world.own("bob", "more", {"third.md": LECTURE})
    first = world.ask()
    assert len(first["sources"]) == 2
    again = world.ask(exclude_chunk_ids=[item["chunk_id"] for item in first["sources"]])
    assert (outcome(again), again["sources"]) == (("weak", "no_more_sources"), [])


def test_own_passages_alone_can_be_exhausted(world):
    world.own("bob", "notes", {"lecture.md": LECTURE, "second.md": LECTURE + " Again."})
    first = world.ask(top_k=1)["sources"]
    second = world.ask(top_k=1, exclude_chunk_ids=[first[0]["chunk_id"]])["sources"]
    assert {first[0]["document_key"], second[0]["document_key"]} == {"lecture.md", "second.md"}
    held = [item["chunk_id"] for item in first + second]
    assert outcome(world.ask(exclude_chunk_ids=held)) == ("weak", "no_more_sources")


def test_a_library_that_failed_is_not_reported_as_exhausted(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    held = [item["chunk_id"] for item in world.ask()["sources"]]

    def broken():
        raise RuntimeError("no listing")

    monkeypatch.setattr(world.service, "_find_own_materials", broken)
    response = world.ask(exclude_chunk_ids=held)
    assert outcome(response) == ("weak", "no_sources")
    assert response["notes"][: len(FAILED)] == FAILED


def test_libraries_over_the_limit_do_not_ask_for_another_search(world):
    """The same libraries are left out all turn, so asking again brings nothing."""
    for index in range(7):
        world.own("bob", f"notes{index}", {"lecture.md": f"{LECTURE} Part {index}."})
    held = [item["chunk_id"] for item in world.ask()["sources"]]
    response = world.ask(exclude_chunk_ids=held)
    assert (outcome(response), LIMIT_NOTE in response["notes"]) == (
        ("weak", "no_more_sources"),
        True,
    )


def test_a_library_without_a_clear_owner_does_not_ask_for_another_search(world):
    world.own("bob", "notes", {"lecture.md": LECTURE})
    world.own("bob", "other", {"other.md": LECTURE + " Again."}).configure(owner_id="carol")
    held = [item["chunk_id"] for item in world.ask()["sources"]]
    assert outcome(world.ask(exclude_chunk_ids=held)) == ("weak", "no_more_sources")


def test_files_not_in_the_index_do_not_ask_for_another_search(world):
    """They cannot be found in this turn; the note says that they exist."""
    world.own("bob", "notes", {"lecture.md": LECTURE}, not_indexed={"new.md": LECTURE})
    held = [item["chunk_id"] for item in world.ask()["sources"]]
    response = world.ask(exclude_chunk_ids=held)
    assert outcome(response) == ("weak", "no_more_sources")
    assert "Student's own materials not searched yet: 1 files." in response["notes"]


# A slow side ----------------------------------------------------------------------------------

TIMED_OUT = [FAILED[0], "部分检索不可用:search_timeout"]


def timed(world, **overrides) -> tuple[dict, float]:
    """The answer and the time to it, without the wait for abandoned threads at the loop's end."""
    taken = []
    handle = world.service.handle

    async def measured(request):
        started = time.monotonic()
        response = await handle(request)
        taken.append(time.monotonic() - started)
        return response

    world.service.handle = measured
    try:
        return world.ask(**overrides), taken[0]
    finally:
        world.service.handle = handle


def slow_reads(monkeypatch, folder: str, seconds: float) -> None:
    read = CheapFirstPipeline._fts_queries

    def slowly(self, directory, **kwargs):
        if folder in directory.parts:
            time.sleep(seconds)
        return read(self, directory, **kwargs)

    monkeypatch.setattr(CheapFirstPipeline, "_fts_queries", slowly)


def test_slow_own_libraries_take_no_thread_from_the_textbook(monkeypatch, tmp_path):
    release = threading.Event()
    monkeypatch.setattr(own_libraries, "_open", lambda ref, folder: release.wait(HANG_GUARD_S))
    monkeypatch.setattr(own_libraries, "_STEP_SECONDS", 0.1)

    async def scenario() -> None:
        asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=2))
        searches = [
            own_libraries.OwnLibraries.open({str(n): tmp_path for n in range(5)}) for _ in range(4)
        ]
        await asyncio.gather(*searches)
        # The libraries are still being opened, and the default threads are free all the same.
        await asyncio.wait_for(asyncio.to_thread(lambda: None), HANG_GUARD_S / 3)

    try:
        asyncio.run(scenario())
    finally:
        release.set()


@pytest.mark.wall_clock
def test_a_slow_library_costs_only_itself(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "slow", {"lost.md": LECTURE + " Again."})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    slow_reads(monkeypatch, "slow", 6)
    response, taken = timed(world)
    assert {key for _, key in found(response)} == {"book.md", "lecture.md"}
    assert response["notes"] == TIMED_OUT
    assert taken < 4


@pytest.mark.wall_clock
@pytest.mark.parametrize("measured", [True, False])
def test_the_textbook_waits_three_seconds_for_the_own_ranking(world, monkeypatch, measured):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    rerank = world.reranker.client.rerank

    async def slowly(query, rows):
        if any("Hann" in row["content"] for row in rows):
            await asyncio.sleep(8)
        elif not measured:
            raise hybrid.HybridUnavailable("hybrid_request_failed")
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", slowly)
    response, taken = timed(world)
    assert taken < 4
    assert [note for note in response["notes"] if note in TIMED_OUT] == TIMED_OUT
    keys = sorted(key for _, key in found(response))
    # What was found stays in the answer where nothing measured stands beside it.
    assert keys == (["book.md"] if measured else ["book.md", "lecture.md"])


@pytest.mark.wall_clock
def test_own_materials_may_take_as_long_as_the_textbook(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    rerank = world.reranker.client.rerank

    async def slowly(query, rows):
        await asyncio.sleep(5 if any("Hann" in row["content"] for row in rows) else 3)
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", slowly)
    response = world.ask()
    assert {key for _, key in found(response)} == {"book.md", "lecture.md"}
    assert response["notes"] == []


@pytest.mark.wall_clock
def test_a_slow_lookup_of_the_owner_leaves_the_textbook_its_time(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    find = world.service._find_own_materials

    def slowly():
        time.sleep(4)
        return find()

    monkeypatch.setattr(world.service, "_find_own_materials", slowly)
    monkeypatch.setenv(world.service._DEADLINE_ENV, "3")
    response, taken = timed(world)
    assert found(response) == [("public_reference", "book.md")]
    assert (response["notes"], taken < 2) == (TIMED_OUT, True)


def test_a_textbook_that_takes_all_the_time_is_a_timeout_for_both(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})

    async def hanging(**_kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(world.service._searcher, "search", hanging)
    monkeypatch.setenv(world.service._DEADLINE_ENV, "1")
    response = world.ask()
    assert outcome(response) == ("unavailable", "search_timeout")
    assert response["notes"][:2] == TIMED_OUT


# One side fails --------------------------------------------------------------------------------


def break_index(library: Library) -> None:
    for path in library.raw.parent.glob("version-*/tm_fts.sqlite3"):
        path.write_bytes(b"not a database" * 100)


def test_a_broken_textbook_index_keeps_what_the_student_has(world):
    break_index(world.textbook({"book.md": TEXTBOOK}))
    world.own("bob", "notes", {"lecture.md": LECTURE})
    response = world.ask()
    assert outcome(response) == ("results", "retrieved")
    assert found(response) == [("own_material", "lecture.md")]
    assert "部分检索不可用:index_unavailable" in response["notes"]
    # Without a match of its own, the failure of the textbook is the answer.
    missed = world.ask("carol")
    assert outcome(missed) == ("unavailable", "index_unavailable")


def test_a_textbook_that_was_not_read_does_not_hide_the_others(world):
    textbook = world.textbook({"book.md": TEXTBOOK})
    (textbook.raw / "not-indexed.md").write_text("new")
    response = world.ask("carol")
    assert outcome(response) == ("results", "retrieved")
    assert found(response) == [("public_reference", "book.md")]
    (note,) = [note for note in response["notes"] if "not read" in note]
    assert "1 file" in note and "not-indexed.md" in note


def test_unreadable_textbook_settings_keep_what_the_student_has(world, monkeypatch):
    from deeptutor.adapters.tm_service import retrieval_search_v5_runtime as runtime

    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})

    def unreadable(_resource):
        raise OSError("unreadable")

    monkeypatch.setattr(runtime, "read_search_purpose", unreadable)
    response = world.ask()
    assert found(response) == [("own_material", "lecture.md")]
    assert "部分检索不可用:configuration_unavailable" in response["notes"]


def test_a_broken_own_index_costs_only_that_library(world):
    world.textbook({"book.md": TEXTBOOK})
    break_index(world.own("bob", "broken", {"lost.md": LECTURE}))
    world.own("bob", "notes", {"lecture.md": LECTURE})
    response = world.ask()
    assert {key for _, key in found(response)} == {"book.md", "lecture.md"}


@pytest.mark.parametrize("failing", ["own", "textbook", "both"])
def test_a_failed_ranking_costs_only_its_own_side(world, monkeypatch, failing):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    rerank = world.reranker.client.rerank

    async def partly(query, rows):
        side = "own" if any("Hann" in row["content"] for row in rows) else "textbook"
        if failing in (side, "both"):
            raise hybrid.HybridUnavailable("hybrid_request_failed")
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", partly)
    response = world.ask()
    keys = [key for _, key in found(response)]
    if failing == "own":
        # Unmeasured passages do not stand beside measured ones.
        assert (outcome(response), keys) == (("results", "retrieved"), ["book.md"])
        assert response["notes"] == FAILED
    elif failing == "textbook":
        assert (outcome(response), keys) == (("results", "retrieved"), ["lecture.md", "book.md"])
        assert "部分检索不可用:dependency_unavailable" in response["notes"]
    else:
        assert outcome(response) == ("weak", "match_unmeasured")
        assert sorted(keys) == ["book.md", "lecture.md"]


@pytest.mark.parametrize("kb_name", ["account:kb:notes", None])
def test_one_text_on_both_sides_is_not_lost_when_the_own_ranking_fails(world, monkeypatch, kb_name):
    world.textbook({"book.md": TEXTBOOK, "other.md": "Other spectral leakage."})
    world.own("bob", "notes", {"copy.md": TEXTBOOK, "lecture.md": LECTURE})
    world.books.append({"kb_name": kb_name, "document_key": "copy.md"})
    world.reranker.scores = scores(spreads=0.9, Other=0.1)
    rerank = world.reranker.client.rerank

    async def partly(query, rows):
        if any("Hann" in row["content"] for row in rows):
            raise hybrid.HybridUnavailable("hybrid_request_failed")
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", partly)
    response = world.ask()
    # The course copy stands for the text and takes the score that the textbook's copy got.
    first = ("course_material", "copy.md") if kb_name else ("public_reference", "book.md")
    assert found(response) == [first, ("public_reference", "other.md")]
    assert [item["score"] for item in response["sources"]] == [0.9, 0.1]
    assert outcome(response) == ("results", "retrieved")


def test_the_own_ranking_has_a_request_of_its_own(world):
    """The textbook keeps its request of 50; own passages, at most 20, are a second one."""
    world.textbook({f"book{i}.md": f"{TEXTBOOK} Part {i}." for i in range(60)})
    world.own("bob", "notes", {f"n{i}.md": f"{LECTURE} Part {i}." for i in range(30)})
    world.ask()
    assert sorted(map(len, world.reranker.requests)) == [20, 50]
    assert all(len({"Hann" in text for text in texts}) == 1 for texts in world.reranker.requests)


# Another language ------------------------------------------------------------------------------


@pytest.mark.parametrize("with_textbook", [True, False])
def test_a_chinese_question_finds_an_english_lecture(world, with_textbook):
    """The query writer turns the question into English, whether the textbook matches or not."""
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
