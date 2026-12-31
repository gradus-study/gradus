# MIT-licensed project file (not derived from DeepTutor sources).
"""What the student has is searched where they sent it first, then in their own libraries."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import threading

import pytest

from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service import student_content_search
from deeptutor.adapters.tm_service.capability import TurnGrantIssuer
from deeptutor.adapters.tm_service.given_passages import UNREAD_NOTE
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.adapters.tm_service.retrieval_service import RetrievalHttpError
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag.pipelines.library_search import own_libraries
from deeptutor.services.rag.pipelines.library_search import search as search_orchestration
from tests._support.library_seed import seed_library
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_own_materials import (
    FAILED,
    LECTURE,
    LIMIT_NOTE,
    TEXTBOOK,
    TIMED_OUT,
    Library,
    World,
    found,
    lists_unanswered,
    outcome,
    scores,
)
from tests.adapters.test_tm_own_materials import (  # noqa: F401
    generous_search_deadline as generous_search_deadline,
)
from tests.adapters.test_tm_own_materials import (  # noqa: F401
    real_search_deadline as real_search_deadline,
)
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET
from tests.adapters.test_tm_search_material_kind import Reranker
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.services.rag.long_attachment import store_attachment

# Every test here runs the own-library search under its real two-second step limit,
# which a loaded CI worker can miss; CI runs them one at a time.
pytestmark = pytest.mark.wall_clock

SENT = "Spectral leakage is on page two of the sheet you sent."
SAVED = ("own_material", "lecture.md")


@pytest.fixture(autouse=True)
def use_real_library_search_for_owned_libraries(library_search, monkeypatch):
    Reranker.bind_models(library_search.models)
    labels = {}

    def index(library, files, *, not_indexed=None, vector_enabled=False):
        del not_indexed
        root = library.base / library.name
        label = labels.setdefault(str(root), library_search.fresh_label())
        library.label = label
        seed_library(
            root,
            label,
            files,
            vector_enabled=vector_enabled,
        )

    monkeypatch.setattr(Library, "index", index)


def break_index(library: Library) -> None:
    """Make the real service store unreadable for this synthetic library."""
    store = library.search_service.root / "stores" / f"{library.label}.sqlite3"
    corrupt = store.with_suffix(".sqlite3.corrupt")
    corrupt.write_bytes(b"not a database" * 100)
    os.replace(corrupt, store)


class _ImmediateTimeout:
    async def __aenter__(self):
        self.task = asyncio.current_task()
        asyncio.get_running_loop().call_soon(self.task.cancel)
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        if exc_type is asyncio.CancelledError:
            self.task.uncancel()
            raise TimeoutError from exc
        return False


class _AsyncioWithControlledTimeouts:
    """Keep the real asyncio API while firing selected production deadlines immediately."""

    def __init__(self, *, timeout_at_mode: str | None = None, timeout_mode: bool = False) -> None:
        self._timeout_at_mode = timeout_at_mode
        self._timeout_mode = timeout_mode
        self._timeout_at_calls = 0

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    def timeout(self, delay):
        return _ImmediateTimeout() if self._timeout_mode else asyncio.timeout(delay)

    def timeout_at(self, when):
        self._timeout_at_calls += 1
        if self._timeout_at_mode == "first":
            immediate = self._timeout_at_calls == 1
        elif self._timeout_at_mode == "after_first":
            immediate = self._timeout_at_calls > 1
        else:
            immediate = False
        return _ImmediateTimeout() if immediate else asyncio.timeout_at(when)


class _AsyncioWithImmediateTimeout:
    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    def timeout(self, _delay):
        return _ImmediateTimeout()


@pytest.fixture
def chat(world) -> World:  # noqa: F811
    """A conversation without files, beside a textbook that would match."""
    world.textbook_library = world.textbook({"book.md": TEXTBOOK})
    return world


def send(chat: World, *pages: str, name: str = "a1", user: str = "bob", **status) -> None:
    with account_context(user):
        store_attachment(list(pages), attachment_id=name, **status)
    chat.converse(user, name)


def lose_sent_files() -> None:
    """Opening the records of the sent files fails, with a message that names the folder."""
    with account_context("bob"):
        folder = get_path_service().get_parse_cache_root()
    shutil.rmtree(folder, ignore_errors=True)
    folder.parent.mkdir(parents=True, exist_ok=True)
    folder.write_text("in the way")


def ask(chat: World, user: str = "bob", **overrides) -> dict:
    response = chat.ask(user, material_kind="from_student", **overrides)
    chat.web.assert_not_awaited()
    assert not {"public_reference", "web"} & {row[0] for row in found(response)}
    return response


def test_a_file_saved_earlier_is_found_when_nothing_was_sent(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    response = ask(chat)
    assert (outcome(response), found(response)) == (("results", "retrieved"), [SAVED])
    assert response["sources"][0]["library_ref"] == "account:kb:notes"
    assert response["notes"] == []


@pytest.mark.parametrize("sent", [False, True])
def test_excluding_a_valid_textbook_passage_does_not_read_or_search_textbooks(
    chat, monkeypatch, sent
):
    from deeptutor.services.rag.library_search_client import LibrarySearchClient

    given = ids(chat.ask(material_kind="reference"))
    assert given
    if sent:
        send(chat, SENT)
    else:
        chat.own("bob", "notes", {"lecture.md": LECTURE})
    accesses = []
    post = LibrarySearchClient._post

    async def record(self, operation, payload):
        if operation in {"read", "search"}:
            accesses.append((operation, payload))
        return await post(self, operation, payload)

    monkeypatch.setattr(LibrarySearchClient, "_post", record)
    response = ask(chat, exclude_chunk_ids=given)
    assert outcome(response) == ("results", "retrieved")
    assert {row["source_identity"] for row in response["sources"]} == {
        "from_student" if sent else "own_material"
    }
    assert not set(given) & set(ids(response))
    assert accesses
    assert [
        operation
        for operation, payload in accesses
        if payload.get("library_id") == chat.textbook_library.label
        or chat.textbook_library.label in payload.get("library_ids", [])
    ] == []


def test_a_chinese_question_finds_a_saved_english_lecture(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    chat.writer.extra = ["spectral leakage Hann window"]
    assert found(ask(chat, query="频谱泄漏该用什么窗")) == [SAVED]


def test_a_match_in_what_was_sent_is_enough(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, "Cover.", SENT)
    response = ask(chat)
    assert outcome(response) == ("results", "retrieved")
    assert {row[0] for row in found(response)} == {"from_student"}
    # Nothing saved was even ranked.
    assert LECTURE not in {text for texts in chat.reranker.requests for text in texts}


@pytest.mark.parametrize(
    "own_score, result", [(0.9, ("results", "retrieved")), (0.3, ("weak", "low_match"))]
)
def test_after_a_weak_match_both_come_back_the_sent_file_first(chat, own_score, result):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, SENT)
    chat.reranker.scores = scores(Hann=own_score, sheet=0.2)
    response = ask(chat)
    assert outcome(response) == result
    assert [row[0] for row in found(response)] == ["from_student", "own_material"]


def test_weak_passages_of_a_sent_file_leave_room_for_the_match(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, *(f"Spectral leakage, exercise {n}." for n in range(12)))
    chat.reranker.scores = scores(Hann=0.9, exercise=0.2)
    identities = [row[0] for row in found(ask(chat, top_k=4))]
    assert identities == ["from_student"] * 3 + ["own_material"]


def test_many_own_passages_leave_room_for_the_sent_file(chat):
    chat.own("bob", "notes", {f"{n}.md": f"{LECTURE} Part {n}." for n in range(8)})
    send(chat, *(f"Spectral leakage, exercise {n}." for n in range(8)))
    chat.reranker.scores = scores(Hann=0.9, exercise=0.2)
    identities = [row[0] for row in found(ask(chat, top_k=4))]
    assert identities == ["from_student"] * 2 + ["own_material"] * 2


def test_a_match_in_neither_is_a_miss(chat):
    chat.own("bob", "notes", {"other.md": "Something else."})
    assert outcome(ask(chat)) == ("weak", "no_sources")


def test_without_own_libraries_nothing_more_is_asked(chat):
    response = ask(chat)
    # A search without any library would fail, and the note would say so.
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), [])
    assert chat.reranker.requests == []


def test_files_too_short_to_search_are_still_named(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat)
    response = ask(chat)
    assert found(response) == [SAVED]
    assert response["notes"] == [
        "Student files: none in this conversation is long enough to be searched."
    ]


def test_an_own_file_of_the_course_is_course_material(chat):
    library = chat.own("bob", "notes", {"lecture.md": LECTURE})
    chat.books.append(
        {"kb_name": "account:kb:notes", "document_id": library.document_id("lecture.md")}
    )
    assert found(ask(chat)) == [("course_material", "lecture.md")]


@pytest.mark.parametrize("kind", ["from_student", "reference"])
def test_a_course_book_of_the_textbook_library_is_not_the_own_file_of_that_name(chat, kind):
    chat.own("bob", "textbooks", {"book.md": LECTURE})
    chat.books.append(
        {"kb_name": "textbooks", "document_id": chat.textbook_library.document_id("book.md")}
    )
    own = [row for row in chat.ask(material_kind=kind)["sources"] if row["text"] == LECTURE]
    assert [row["source_identity"] for row in own] == ["own_material"]


def test_a_failed_search_of_the_sent_files_keeps_what_was_saved(chat, tmp_path):
    send(chat, SENT)
    lose_sent_files()
    failed = ask(chat)
    assert outcome(failed) == ("unavailable", "search_failed")
    assert failed["notes"] and str(tmp_path) not in str(failed)
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    response = ask(chat)
    assert (outcome(response), found(response)) == (("results", "retrieved"), [SAVED])
    assert "部分检索不可用:search_failed" in response["notes"]
    assert str(tmp_path) not in str(response)


# An English handout and Chinese questions -------------------------------------------------------

ASKED = "交波形图要交几张？阶跃响应那张横轴标什么 t/ms"
ANSWER = "Hand in exactly 6 traces per pair. The step response shows the sample number."
OTHER_NOTE = (
    "Student's own materials in another language searched by shared words only: {} passages."
)


def handout(pages: int, target: int) -> dict[str, str]:
    """The answer shares no word with the question; many other pages share its unit."""
    files = {f"unit{n:03d}.md": f"Unit {n}. Checking the probes for {n} ms." for n in range(pages)}
    return files | {f"unit{target:03d}.md": ANSWER}


def reads_both_languages(text: str) -> float:
    return 0.9 if text == ANSWER else 0.02


# Reading the other-language passages of the 60 pages must finish within the 2-second step limit
# of the own-library search; on a busy runner it may not, and the answer then has no sources.
@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize("written", ["", "交波形图 张数 t/ms"], ids=["nothing", "chinese"])
def test_an_english_handout_is_found_without_an_english_query(chat, kind, written):
    """The query writer often answers a Chinese request in Chinese."""
    chat.own("bob", "notes", handout(60, target=45))
    chat.writer.extra = [written] if written else []
    chat.reranker.scores = reads_both_languages
    response = chat.ask(material_kind=kind, query=ASKED)
    assert outcome(response) == ("results", "retrieved")
    assert found(response)[0] == ("own_material", "unit045.md")
    assert not [note for note in response["notes"] if "Student" in note]


def test_what_was_not_ranked_keeps_the_question_open(chat):
    chat.own("bob", "notes", handout(330, target=325))
    chat.reranker.scores = reads_both_languages
    first = ask(chat, query=ASKED)
    assert outcome(first) == ("weak", "low_match")
    assert OTHER_NOTE.format(30) in first["notes"]
    assert sum(map(len, chat.reranker.requests)) == 300
    # Words of the handout find the page, and nothing needs saying then.
    chat.writer.extra = ["hand in traces per pair"]
    second = ask(chat, query=ASKED, exclude_chunk_ids=ids(first))
    assert found(second)[0] == ("own_material", "unit325.md")
    assert not [note for note in second["notes"] if "another language" in note]


def test_unread_pages_in_the_language_of_the_question_were_searched(chat, monkeypatch):
    """Only the first pages are read for ranking; the words of the question search all of them."""
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.library_search.own_libraries._MAX_READ", 5
    )
    chat.own("bob", "notes", {f"{n:02d}.md": f"第{n}条笔记讲采样定理。" for n in range(12)})
    miss = ask(chat, query="线性代数特征值")
    assert (outcome(miss), miss["notes"]) == (("weak", "no_sources"), [])
    given = ids(ask(chat, query="采样定理", top_k=20))
    rest = ask(chat, query="采样定理", exclude_chunk_ids=given)
    assert (len(given), outcome(rest)) == (12, ("weak", "no_more_sources"))
    assert rest["notes"] == []


def test_unread_pages_in_another_language_are_counted(chat, monkeypatch):
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.library_search.own_libraries._MAX_READ", 5
    )
    chinese = {f"a{n}.md": f"第{n}条笔记讲采样定理。" for n in range(6)}
    chat.own("bob", "notes", chinese | handout(8, target=2))
    chat.reranker.scores = lambda text: 0.02
    assert OTHER_NOTE.format(3) in ask(chat, query=ASKED)["notes"]


def test_nothing_more_is_said_only_after_every_page_was_ranked(chat, monkeypatch):
    from deeptutor.services.rag.pipelines.library_search import other_language

    chat.own("bob", "notes", handout(3, target=1))
    given = ids(ask(chat, query=ASKED))
    assert len(given) == 3
    assert outcome(ask(chat, query=ASKED, exclude_chunk_ids=given)) == ("weak", "no_more_sources")
    monkeypatch.setattr(other_language, "MAX_RANKED_PASSAGES", 0)
    response = ask(chat, query="交几张", exclude_chunk_ids=given[:1])
    assert outcome(response) == ("weak", "no_sources")
    assert OTHER_NOTE.format(2) in response["notes"]


@pytest.mark.parametrize("kind", ["from_student", "reference"])
def test_scores_that_arrived_in_time_are_kept(chat, monkeypatch, kind, real_search_deadline):
    """A slow batch hangs at the model boundary. Completed scores are kept and failure is noted."""
    chat.own("bob", "notes", handout(80, target=10))
    chat.reranker.scores = reads_both_languages
    score = chat.reranker.models.score
    release = threading.Event()

    def slow(query, text):
        if text.startswith("Unit 60."):
            release.wait(HANG_GUARD_S)
        return score(query, text)

    monkeypatch.setattr(chat.reranker.models, "score", slow)
    if kind == "reference":
        break_index(chat.textbook_library)
    try:
        response = chat.ask(material_kind=kind, query=ASKED)
    finally:
        release.set()
    own = [row for row in response["sources"] if row["source_identity"] == "own_material"]
    assert own[0]["file_name"] == "unit010.md"
    assert all(row["score"] is not None for row in own)
    assert any(note.startswith("部分检索不可用:") for note in response["notes"])


def test_a_request_that_hangs_leaves_the_next_ones_their_time(
    chat, monkeypatch, real_search_deadline
):
    chat.own("bob", "notes", handout(120, target=100))
    chat.reranker.scores = reads_both_languages
    score = chat.reranker.models.score
    release = threading.Event()

    def first_hangs(query, text):
        if text.startswith("Unit 0."):
            release.wait(HANG_GUARD_S)
        return score(query, text)

    monkeypatch.setattr(chat.reranker.models, "score", first_hangs)
    try:
        response = ask(chat, query=ASKED)
    finally:
        release.set()
    assert found(response)[0] == ("own_material", "unit100.md")
    assert any(note.startswith("部分检索不可用:") for note in response["notes"])


def test_a_handout_does_not_crowd_the_textbook_out_of_the_ranking(chat, monkeypatch):
    """Its pages are ranked in bounded batches via the real search service."""
    chat.own("bob", "notes", handout(120, target=100))
    chat.reranker.scores = reads_both_languages
    assert ("own_material", "unit100.md") in found(chat.ask(material_kind="reference", query=ASKED))
    assert ("own_material", "unit100.md") in found(
        chat.ask(material_kind="from_student", query=ASKED)
    )
    chat.reranker.requests = []
    chat.writer.extra = ["hand in traces per pair"]
    assert ("own_material", "unit100.md") in found(chat.ask(query=ASKED))
    assert max(map(len, chat.reranker.requests)) <= 20


# Asking again ----------------------------------------------------------------------------------


def ids(response: dict) -> list[str]:
    return [row["chunk_id"] for row in response["sources"]]


def test_the_next_request_goes_on_from_the_sent_file_to_the_saved_ones(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, SENT)
    first = ask(chat)
    second = ask(chat, exclude_chunk_ids=ids(first))
    assert [found(first)[0][0], *found(second)] == ["from_student", SAVED]
    third = ask(chat, exclude_chunk_ids=ids(first) + ids(second))
    assert (outcome(third), third["sources"]) == (("weak", "no_more_sources"), [])


def test_references_do_not_repeat_what_the_student_has(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    given = ids(ask(chat))
    response = chat.ask(exclude_chunk_ids=given)
    assert found(response) == [("public_reference", "book.md")]
    # Nor the other way round.
    given = [row["chunk_id"] for row in chat.ask()["sources"]]
    assert outcome(ask(chat, exclude_chunk_ids=given)) == ("weak", "no_more_sources")


@pytest.mark.parametrize("given", [False, True])
def test_a_saved_copy_of_a_sent_passage_is_not_repeated(chat, given):
    chat.own("bob", "notes", {"copy.md": SENT})
    send(chat, SENT)
    if not given:
        chat.reranker.scores = scores(sheet=0.2)
        assert [row[0] for row in found(ask(chat))] == ["from_student"]
        return
    response = ask(chat, exclude_chunk_ids=ids(ask(chat)))
    assert outcome(response) == ("weak", "no_more_sources")


def test_copies_of_given_passages_take_no_place_in_the_search(chat):
    """A file that was sent and saved must not hide what else is saved."""
    pages = [f"Spectral leakage spectral leakage sheet {n}." for n in range(25)]
    send(chat, *pages)
    remark = "Another remark, less direct, on what a longer text says about spectral leakage: {}."
    chat.own(
        "bob",
        "notes",
        {f"copy{n}.md": page for n, page in enumerate(pages)}
        | {f"remark{n}.md": remark.format(n) for n in range(3)},
    )
    held: list[str] = []
    while (response := ask(chat, exclude_chunk_ids=held))["sources"]:
        if "own_material" in {row[0] for row in found(response)}:
            break
        held += ids(response)
    assert {row[1][:6] for row in found(response) if row[0] == "own_material"} == {"remark"}


@pytest.mark.parametrize("first", ["from_student", "reference"])
@pytest.mark.parametrize("saved", [False, True])
def test_the_same_text_does_not_come_back_from_another_place(chat, first, saved):
    """The textbook page is also in a sent file or in a saved one."""
    if saved:
        chat.own("bob", "notes", {"copy.md": TEXTBOOK})
    else:
        send(chat, TEXTBOOK)
    second = "reference" if first == "from_student" else "from_student"
    given = chat.ask(material_kind=first)
    assert TEXTBOOK in {row["text"] for row in given["sources"]}
    response = chat.ask(material_kind=second, exclude_chunk_ids=ids(given))
    assert TEXTBOOK not in {row["text"] for row in response["sources"]}


def test_a_saved_copy_does_not_come_back_as_a_reference(chat):
    send(chat, LECTURE)
    chat.own("bob", "notes", {"copy.md": LECTURE})
    response = chat.ask(exclude_chunk_ids=ids(ask(chat)))
    assert found(response) == [("public_reference", "book.md")]


@pytest.mark.parametrize("broken", ["textbook", "own library", "sent files"])
def test_given_passages_that_cannot_be_read_are_reported(chat, tmp_path, broken):
    """Any of the three places may hold a copy of a given passage."""
    lost = chat.own("bob", "notes", {"lecture.md": LECTURE, "other.md": f"{LECTURE} More."})
    if broken == "own library":
        chat.own("bob", "more", {"third.md": f"{LECTURE} Third."})
    if broken == "sent files":
        send(chat, SENT)
        document_id = "a1"
    elif broken == "textbook":
        document_id = chat.textbook_library.document_id("book.md")
    else:
        document_id = lost.document_id("lecture.md")
    initial = chat.ask(material_kind="reference") if broken == "textbook" else ask(chat)
    given = [row["chunk_id"] for row in initial["sources"] if row["document_id"] == document_id]
    assert len(given) == 1
    if broken == "textbook":
        break_index(chat.textbook_library)
    elif broken == "own library":
        break_index(lost)
    else:
        lose_sent_files()
    response = (
        chat.ask(material_kind="reference", exclude_chunk_ids=given)
        if broken == "textbook"
        else ask(chat, exclude_chunk_ids=given)
    )
    assert response["sources"] and not set(given) & set(ids(response))
    assert UNREAD_NOTE in response["notes"] or FAILED[0] in response["notes"]
    assert str(tmp_path) not in str(response)


def test_given_text_from_an_unavailable_shared_library_is_reported(chat):
    chat.textbook_library.index({"lecture.md": LECTURE})
    given = ids(chat.ask(material_kind="reference"))
    break_index(chat.textbook_library)
    response = chat.ask(material_kind="reference", exclude_chunk_ids=given)
    assert response["notes"] == [
        "Text search unavailable: index_unavailable; no automatic web supplement attempted.",
        "Search diagnostic: fts_index_missing.",
    ]
    assert response["sources"] == []


def test_a_failed_lookup_of_the_libraries_leaves_the_question_open(chat, monkeypatch):
    send(chat, SENT)
    given = ids(ask(chat))
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    grant = chat.grant()
    with lists_unanswered(monkeypatch):
        response = ask(chat, exclude_chunk_ids=given, grant=grant)
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), FAILED)


def test_a_broken_own_index_leaves_the_question_open(chat):
    send(chat, SENT)
    given = ids(ask(chat))
    break_index(chat.own("bob", "notes", {"lecture.md": LECTURE}))
    response = ask(chat, exclude_chunk_ids=given)
    assert (outcome(response), response["sources"]) == (("unavailable", "search_failed"), [])
    assert response["notes"] == [
        "Text search unavailable: search_failed; no automatic web supplement attempted."
    ]


def test_what_cannot_be_reached_this_turn_does_not_keep_it_open(chat):
    for index in range(7):
        chat.own("bob", f"notes{index}", {"lecture.md": f"{LECTURE} Part {index}."})
    response = ask(chat, exclude_chunk_ids=ids(ask(chat)))
    assert outcome(response) == ("weak", "no_more_sources")
    assert LIMIT_NOTE in response["notes"]


def test_slow_own_libraries_end_with_the_time_of_the_search(
    chat, monkeypatch, real_search_deadline
):
    from deeptutor.services.rag.library_search_client import LibrarySearchClient

    chat.own("bob", "notes", {"lecture.md": LECTURE})
    never = asyncio.Event()

    async def hang_search(self, payload):
        del self, payload
        await never.wait()

    monkeypatch.setattr(LibrarySearchClient, "search", hang_search)
    response = chat.ask(material_kind="from_student")
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), TIMED_OUT)


@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize("slow", ["ranking", "queries"])
def test_what_was_found_survives_a_slow_model(chat, monkeypatch, kind, slow, real_search_deadline):
    """``reference`` without its textbook takes the same way."""
    chat.own("bob", "notes", {"lecture.md": LECTURE})

    async def hang(*_args, **_kwargs):
        await asyncio.Event().wait()

    if slow == "ranking":
        release = threading.Event()
        score = chat.reranker.models.score

        def slow_score(query, text):
            if "Hann" in text:
                release.wait(HANG_GUARD_S)
            return score(query, text)

        monkeypatch.setattr(chat.reranker.models, "score", slow_score)
    else:
        release = None
        monkeypatch.setattr(search_orchestration, "_run_queries", hang)
        monkeypatch.setattr(
            search_orchestration, "asyncio", _AsyncioWithControlledTimeouts(timeout_mode=True)
        )
    if kind == "reference":
        break_index(chat.textbook_library)
    try:
        response = chat.ask(material_kind=kind)
    finally:
        if release is not None:
            release.set()
    assert [row for row in found(response) if row[0] == "own_material"] == [SAVED]
    if slow == "ranking":
        assert response["sources"][0]["score"] is None
        assert any(note.startswith("部分检索不可用:") for note in response["notes"])


def test_a_slow_search_of_the_sent_files_leaves_time_for_the_saved_ones(
    chat, monkeypatch, real_search_deadline
):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, SENT)
    release = threading.Event()

    def slow_chunks(*_args, **_kwargs):
        assert release.wait(HANG_GUARD_S)
        return []

    # The index of a conversation is built in memory, so no file or service can be slow instead.
    monkeypatch.setattr("deeptutor.services.rag.search_attachment_chunks", slow_chunks)
    monkeypatch.setattr(
        student_content_search,
        "asyncio",
        _AsyncioWithImmediateTimeout(),
    )
    try:
        response = chat.ask(material_kind="from_student")
    finally:
        release.set()
    assert (outcome(response), found(response)) == (("results", "retrieved"), [SAVED])
    assert "部分检索不可用:search_timeout" in response["notes"]


# Who owns what ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize("shared_with_bob", [False, True])
def test_another_students_file_is_never_found(chat, kind, shared_with_bob):
    chat.own("owner", "private", {"secret.md": LECTURE})
    if shared_with_bob:
        Library(chat.shared.root.parent, "shared", chat.search_service).index(
            {"theirs.md": LECTURE}
        )
        chat.shared.grant("bob", "read")
    response = chat.ask("bob", material_kind=kind)
    assert "own_material" not in {row[0] for row in found(response)}
    assert LECTURE not in str(response)
    assert LECTURE in str(chat.ask("owner", material_kind=kind))


def test_what_another_student_sent_is_never_found(chat):
    """Both conversations and both files have the same ids, each in its own account."""
    send(chat, SENT, user="owner")
    send(chat, "Cover.")
    response = ask(chat)
    assert (outcome(response), found(response)) == (("weak", "no_sources"), [])
    assert SENT not in str(chat.reranker.requests)
    assert [row["text"] for row in ask(chat, "owner")["sources"]] == [SENT]


@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize(
    "forged",
    [
        {"user_id": "owner"},
        {"kb_names": ["private"]},
        {"kb_names": ["account:owner:kb:private"]},
        {"kb_names": ["account:kb:private"]},
        {"turn_id": "turn-of-owner"},
    ],
)
def test_no_forged_name_reaches_another_students_file(chat, kind, forged):
    """The grant is the student's own; the request claims something else."""
    chat.own("owner", "private", {"secret.md": LECTURE})
    with pytest.raises(RetrievalHttpError) as refused:
        chat.ask("bob", material_kind=kind, grant=chat.grant(), **forged)
    assert refused.value.status == 403


def test_a_given_passage_id_of_another_student_reveals_nothing(chat):
    chat.own("owner", "private", {"secret.md": LECTURE})
    chat.own("bob", "notes", {"other.md": "Something else."})
    secret = [row["chunk_id"] for row in ask(chat, "owner")["sources"]]
    assert secret and outcome(ask(chat, exclude_chunk_ids=secret)) == ("weak", "no_sources")
