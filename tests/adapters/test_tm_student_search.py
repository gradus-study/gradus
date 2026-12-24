# MIT-licensed project file (not derived from DeepTutor sources).
"""What the student has is searched where they sent it first, then in their own libraries."""

from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service import student_content_search
from deeptutor.adapters.tm_service.capability import TurnGrantIssuer
from deeptutor.adapters.tm_service.given_passages import UNREAD_NOTE
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
from deeptutor.adapters.tm_service.retrieval_service import RetrievalHttpError
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import attachments
from deeptutor.services.rag.hybrid import search as hybrid
from tests.adapters.test_tm_own_materials import (
    FAILED,
    LECTURE,
    LIMIT_NOTE,
    TEXTBOOK,
    TIMED_OUT,
    Library,
    World,
    found,
    outcome,
    scores,
    slow_reads,
    timed,
)
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared
from tests.services.rag.long_attachment import store_attachment

SENT = "Spectral leakage is on page two of the sheet you sent."
SAVED = ("own_material", "lecture.md")


@pytest.fixture
def chat(world, monkeypatch, tmp_path) -> World:  # noqa: F811
    """A conversation without files, beside a textbook that would match."""
    paths = PathService(workspace_root=tmp_path / "chat")
    monkeypatch.setattr(attachments, "get_path_service", lambda: paths)
    world.files = []
    reader = SimpleNamespace(
        get_turn=AsyncMock(return_value={"session_id": "session-1"}),
        list_turn_attachments=AsyncMock(
            side_effect=lambda _turn: tuple(
                {"session_id": "session-1", "attachment_id": name} for name in world.files
            )
        ),
    )
    monkeypatch.setattr("deeptutor.services.session.ports.session_reader", lambda: reader)
    world.textbook({"book.md": TEXTBOOK})
    return world


def send(chat: World, *pages: str, name: str = "a1", **status) -> None:
    store_attachment(list(pages), attachment_id=name, **status)
    chat.files.append(name)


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


def test_a_chinese_question_finds_a_saved_english_lecture(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    chat.writer.extra = ["spectral leakage Hann window"]
    assert found(ask(chat, query="频谱泄漏该用什么窗")) == [SAVED]


def test_a_match_in_what_was_sent_is_enough(chat, monkeypatch):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, "Cover.", SENT)
    lookup = AsyncMock(side_effect=AssertionError("own libraries are not looked up"))
    monkeypatch.setattr(student_content_search, "look_up_own_materials", lookup)
    response = ask(chat)
    assert outcome(response) == ("results", "retrieved")
    assert {row[0] for row in found(response)} == {"from_student"}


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


def test_without_own_libraries_nothing_more_is_asked(chat, monkeypatch):
    searched = AsyncMock(side_effect=AssertionError("there is nothing to search"))
    monkeypatch.setattr(chat.service._searcher, "search_own", searched)
    response = ask(chat)
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), [])


def test_files_too_short_to_search_are_still_named(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat)
    response = ask(chat)
    assert found(response) == [SAVED]
    assert response["notes"] == [
        "Student files: none in this conversation is long enough to be searched."
    ]


def test_an_own_file_of_the_course_is_course_material(chat):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    chat.books.append({"kb_name": "account:kb:notes", "document_key": "lecture.md"})
    assert found(ask(chat)) == [("course_material", "lecture.md")]


@pytest.mark.parametrize("kind", ["from_student", "reference"])
def test_a_course_book_of_the_textbook_library_is_not_the_own_file_of_that_name(chat, kind):
    chat.own("bob", "textbooks", {"book.md": LECTURE})
    chat.books.append({"kb_name": "textbooks", "document_key": "book.md"})
    own = [row for row in chat.ask(material_kind=kind)["sources"] if row["text"] == LECTURE]
    assert [row["source_identity"] for row in own] == ["own_material"]


def test_a_failed_search_of_the_sent_files_keeps_what_was_saved(chat, monkeypatch):
    def broken(*_args, **_kwargs):
        raise OSError("private path")

    monkeypatch.setattr("deeptutor.services.rag.student_files_state", broken)
    send(chat, SENT)
    assert outcome(ask(chat)) == ("unavailable", "search_failed")
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    response = ask(chat)
    assert (outcome(response), found(response)) == (("results", "retrieved"), [SAVED])
    assert "部分检索不可用:search_failed" in response["notes"]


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
    monkeypatch.setattr("deeptutor.services.rag.hybrid.own_libraries._MAX_READ", 5)
    chat.own("bob", "notes", {f"{n:02d}.md": f"第{n}条笔记讲采样定理。" for n in range(12)})
    miss = ask(chat, query="线性代数特征值")
    assert (outcome(miss), miss["notes"]) == (("weak", "no_sources"), [])
    given = ids(ask(chat, query="采样定理", top_k=20))
    rest = ask(chat, query="采样定理", exclude_chunk_ids=given)
    assert (len(given), outcome(rest)) == (12, ("weak", "no_more_sources"))
    assert rest["notes"] == []


def test_unread_pages_in_another_language_are_counted(chat, monkeypatch):
    monkeypatch.setattr("deeptutor.services.rag.hybrid.own_libraries._MAX_READ", 5)
    chinese = {f"a{n}.md": f"第{n}条笔记讲采样定理。" for n in range(6)}
    chat.own("bob", "notes", chinese | handout(8, target=2))
    chat.reranker.scores = lambda text: 0.02
    assert OTHER_NOTE.format(3) in ask(chat, query=ASKED)["notes"]


def test_nothing_more_is_said_only_after_every_page_was_ranked(chat, monkeypatch):
    from deeptutor.services.rag.hybrid import other_language

    chat.own("bob", "notes", handout(3, target=1))
    given = ids(ask(chat, query=ASKED))
    assert len(given) == 3
    assert outcome(ask(chat, query=ASKED, exclude_chunk_ids=given)) == ("weak", "no_more_sources")
    monkeypatch.setattr(other_language, "MAX_RANKED_PASSAGES", 0)
    response = ask(chat, query="交几张", exclude_chunk_ids=given[:1])
    assert outcome(response) == ("weak", "no_sources")
    assert OTHER_NOTE.format(2) in response["notes"]


@pytest.mark.parametrize("kind", ["from_student", "reference"])
def test_scores_that_arrived_in_time_are_kept(chat, monkeypatch, kind):
    """The second request hangs. Pages without a score were matched by nothing and stay out."""
    chat.own("bob", "notes", handout(80, target=10))
    chat.reranker.scores = reads_both_languages
    rerank = chat.reranker.client.rerank

    async def slow(query, rows):
        if ANSWER not in {row["text"] for row in rows}:
            await asyncio.sleep(30)
        return await rerank(query, rows)

    monkeypatch.setattr(chat.reranker.client, "rerank", slow)
    monkeypatch.setattr(student_content_search, "TOTAL_SECONDS", 4.0)
    if kind == "reference":
        monkeypatch.setattr(chat.service, "_fallback_deadlines", lambda: (4.0, 1.0))
        monkeypatch.setattr(chat.service, "_search_selected", AsyncMock(side_effect=OSError))
    response, seconds = timed(chat, material_kind=kind, query=ASKED)
    own = [row for row in response["sources"] if row["source_identity"] == "own_material"]
    assert own[0]["document_key"] == "unit010.md" and seconds < 4.2
    assert all(row["score"] is not None for row in own)
    assert "部分检索不可用:search_timeout" in response["notes"]


def test_a_request_that_hangs_leaves_the_next_ones_their_time(chat, monkeypatch):
    chat.own("bob", "notes", handout(120, target=100))
    chat.reranker.scores = reads_both_languages
    rerank = chat.reranker.client.rerank

    async def first_hangs(query, rows):
        if any(row["text"].startswith("Unit 0.") for row in rows):
            await asyncio.sleep(30)
        return await rerank(query, rows)

    monkeypatch.setattr(chat.reranker.client, "rerank", first_hangs)
    monkeypatch.setattr(hybrid, "REQUEST_SECONDS", 0.1, raising=False)
    monkeypatch.setattr(student_content_search, "TOTAL_SECONDS", 4.0)
    response = ask(chat, query=ASKED)
    assert found(response)[0] == ("own_material", "unit100.md")
    assert "部分检索不可用:search_timeout" in response["notes"]


def test_a_handout_does_not_crowd_the_textbook_out_of_the_ranking(chat):
    """Its pages are ranked one request at a time, beside the textbook only if needed.

    All students share the few places of the ranking service.
    """
    chat.own("bob", "notes", handout(120, target=100))
    running, most = 0, 0
    rerank = chat.reranker.client.rerank

    async def counted(query, rows):
        nonlocal running, most
        if any("Unit" in row["text"] for row in rows):
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.05)
            running -= 1
        return await rerank(query, rows)

    chat.reranker.client.rerank = counted
    chat.reranker.scores = reads_both_languages
    for kind in ("reference", "from_student"):
        response = chat.ask(material_kind=kind, query=ASKED)
        assert ("own_material", "unit100.md") in found(response)
        assert most == 1
    chat.reranker.requests.clear()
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


@pytest.mark.parametrize("from_library", [False, True])
def test_given_passages_that_cannot_be_read_are_reported(chat, monkeypatch, from_library):
    chat.own("bob", "notes", {"lecture.md": LECTURE, "other.md": f"{LECTURE} More."})
    if from_library:
        given = [ids(ask(chat))[0]]

        async def unread(*_args, **_kwargs):
            return None

        monkeypatch.setattr(hybrid, "_held_contents", unread)
    else:
        send(chat, SENT)
        given = ids(ask(chat))

        def broken(*_args):
            raise OSError("private path")

        monkeypatch.setattr("deeptutor.services.rag.attachment_passage_texts", broken)
    response = ask(chat, exclude_chunk_ids=given)
    assert response["sources"] and not set(given) & set(ids(response))
    assert UNREAD_NOTE in response["notes"]


@pytest.mark.parametrize("step", ["lookup", "search"])
def test_a_failure_leaves_the_question_open(chat, monkeypatch, step):
    def broken(*_args, **_kwargs):
        raise RuntimeError("private path")

    send(chat, SENT)
    given = ids(ask(chat))
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    if step == "lookup":
        monkeypatch.setattr(chat.service, "_find_own_materials", broken)
    else:
        monkeypatch.setattr(chat.service._searcher, "search_own", broken)
    response = ask(chat, exclude_chunk_ids=given)
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), FAILED)


def test_what_cannot_be_reached_this_turn_does_not_keep_it_open(chat):
    for index in range(7):
        chat.own("bob", f"notes{index}", {"lecture.md": f"{LECTURE} Part {index}."})
    response = ask(chat, exclude_chunk_ids=ids(ask(chat)))
    assert outcome(response) == ("weak", "no_more_sources")
    assert LIMIT_NOTE in response["notes"]


def test_slow_own_libraries_end_with_the_time_of_the_search(chat, monkeypatch):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    monkeypatch.setattr(student_content_search, "TOTAL_SECONDS", 0.5)
    slow_reads(monkeypatch, "notes", 1.5)
    response, seconds = timed(chat, material_kind="from_student")
    assert (outcome(response), response["notes"]) == (("weak", "no_sources"), TIMED_OUT)
    assert seconds < 1.2


@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize("slow", ["ranking", "queries"])
def test_what_was_found_survives_a_slow_model(chat, monkeypatch, kind, slow):
    """``reference`` without its textbook takes the same way."""
    chat.own("bob", "notes", {"lecture.md": LECTURE})

    async def hang(*_args, **_kwargs):
        await asyncio.sleep(30)

    if slow == "ranking":
        monkeypatch.setattr(chat.reranker.client, "rerank", hang)
    else:
        monkeypatch.setattr(hybrid, "_run_queries", hang)
    monkeypatch.setattr(student_content_search, "TOTAL_SECONDS", 3.0)
    if kind == "reference":
        monkeypatch.setattr(chat.service, "_fallback_deadlines", lambda: (3.0, 1.0))
        monkeypatch.setattr(chat.service, "_search_selected", AsyncMock(side_effect=OSError))
    response, seconds = timed(chat, material_kind=kind)
    assert [row for row in found(response) if row[0] == "own_material"] == [SAVED]
    assert seconds < 3.2
    if slow == "ranking":
        assert response["sources"][0]["score"] is None
        assert "部分检索不可用:search_timeout" in response["notes"]


def test_a_slow_search_of_the_sent_files_leaves_time_for_the_saved_ones(chat, monkeypatch):
    chat.own("bob", "notes", {"lecture.md": LECTURE})
    send(chat, SENT)
    monkeypatch.setattr(student_content_search, "TOTAL_SECONDS", 4.0)
    monkeypatch.setattr(
        "deeptutor.services.rag.search_attachment_chunks", lambda *_a, **_k: time.sleep(5) or []
    )
    response, seconds = timed(chat, material_kind="from_student")
    assert (outcome(response), found(response)) == (("results", "retrieved"), [SAVED])
    assert "部分检索不可用:search_timeout" in response["notes"]
    assert seconds < 4.2


# Who owns what ---------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["from_student", "reference"])
@pytest.mark.parametrize("shared_with_bob", [False, True])
def test_another_students_file_is_never_found(chat, kind, shared_with_bob):
    chat.own("owner", "private", {"secret.md": LECTURE})
    if shared_with_bob:
        Library(chat.shared.root.parent, "shared").index({"theirs.md": LECTURE})
        chat.shared.grant("bob", "read")
    response = chat.ask("bob", material_kind=kind)
    assert "own_material" not in {row[0] for row in found(response)}
    assert LECTURE not in str(response)
    assert LECTURE in str(chat.ask("owner", material_kind=kind))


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
    with account_context("bob"):
        names = TurnGrantIssuer._expanded_kb_names([])
    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue("bob", "", names, "turn-1", 300)
    with pytest.raises(RetrievalHttpError) as refused:
        chat.ask("bob", material_kind=kind, grant=grant, **forged)
    assert refused.value.status == 403


def test_a_given_passage_id_of_another_student_reveals_nothing(chat):
    chat.own("owner", "private", {"secret.md": LECTURE})
    chat.own("bob", "notes", {"other.md": "Something else."})
    secret = [row["chunk_id"] for row in ask(chat, "owner")["sources"]]
    assert secret and outcome(ask(chat, exclude_chunk_ids=secret)) == ("weak", "no_sources")
