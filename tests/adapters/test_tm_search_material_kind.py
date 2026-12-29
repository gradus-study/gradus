# MIT-licensed project file (not derived from DeepTutor sources).
"""A search asks for what the student sent or for references, and never mixes the two."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import re
import shutil
import threading
from types import SimpleNamespace

import pytest

from deeptutor.access import knowledge as access
from deeptutor.access.account import account_context
from deeptutor.adapters.tm_service import retrieval_service, student_content_search
from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services.path_service import get_path_service
from deeptutor.services.rag import attachments
from deeptutor.services.rag.hybrid import search as hybrid
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.web_fallback import WebResult
from deeptutor.services.session import get_session_store
from tests._support.library_seed import seed_library
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_retrieval_endpoint import _ticket
from tests.adapters.test_tm_retrieval_search_v5_runtime import harness as harness
from tests.contracts.helpers import CONTRACTS, errors
from tests.services.rag.long_attachment import CROSS_QUESTIONS, store_attachment

QUESTION = "什么是频谱泄漏"
OFF_TOPIC = "光合作用是怎么进行的"
_MODEL_SERVER = None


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


class _AsyncioWithSelectedImmediateTimeouts:
    """Keep asyncio intact while firing selected reranker request deadlines on demand."""

    def __init__(self, immediate_calls: set[int], *, exhaust_budget: bool = False) -> None:
        self._immediate_calls = immediate_calls
        self._calls = 0
        self._exhaust_budget = exhaust_budget
        self._now = 1000.0

    def __getattr__(self, name):
        return getattr(asyncio, name)

    def get_running_loop(self):
        if self._exhaust_budget:
            return SimpleNamespace(time=lambda: self._now)
        return asyncio.get_running_loop()

    def timeout_at(self, deadline):
        self._calls += 1
        if self._calls in self._immediate_calls:
            if self._exhaust_budget:
                self._now += student_content_search.RANKING_SECONDS
            return _ImmediateTimeout()
        if self._exhaust_budget:
            deadline = asyncio.get_running_loop().time() + deadline - self._now
        return asyncio.timeout_at(deadline)


async def send(session_id, *names, turn_id=None, parent=None):
    """One message with these files, and its finished turn."""
    store = get_session_store()
    turn = await store.begin_turn(session_id, "chat", turn_id=turn_id)
    message = await store.add_message(
        session_id,
        "user",
        "q",
        attachments=[{"id": name, "type": "pdf", "filename": f"{name}.pdf"} for name in names],
        metadata={"turn_id": turn["id"]},
        parent_message_id=parent,
    )
    await store.update_turn_status(turn["id"], "completed")
    return turn["id"], message


def begin_conversation(*names, turn_id="turn-1"):
    """The conversation of the current account, with one message."""

    async def begin():
        await get_session_store().create_session(session_id="session-1")
        await send("session-1", *names, turn_id=turn_id)

    asyncio.run(begin())


def in_turn(turn_id, user_id="test-admin"):
    """What the tutor service sends for another turn or student: the grant names it too."""
    grant = _ticket(user_id=user_id, turn_id=turn_id)
    return {"user_id": user_id, "turn_id": turn_id, "grant": grant}


@pytest.fixture
def conversation(harness):
    """A conversation with one 30-page file: 15 Chinese pages, then 15 English ones."""
    begin_conversation("a1", "a2", "a3")
    store_attachment()
    return harness


class Reranker:
    """Controls and records the real search service's synthetic model boundary."""

    @classmethod
    def bind_models(cls, models):
        global _MODEL_SERVER
        _MODEL_SERVER = models

    def __init__(self, monkeypatch, scores=None, status=200):
        del monkeypatch
        self.models = _MODEL_SERVER
        assert self.models is not None
        self.requests.clear()
        self.scores = scores or (lambda text: 0.8 if "频谱泄漏" in text else 0.1)
        self.status = status

        async def unused_model_call(*_args, **_kwargs):
            raise AssertionError("the real library search service owns model requests")

        self.client = SimpleNamespace(embed=unused_model_call, rerank=unused_model_call)
        self.models.score = lambda _query, text: self.scores(text)
        if status != 200:
            self.models.failure = "rerank"

    @property
    def requests(self) -> list[list[str]]:
        return [row["body"]["documents"] for row in self.models.requests if row["kind"] == "rerank"]

    @requests.setter
    def requests(self, value):
        if not value:
            self.models.requests.clear()


@pytest.fixture(autouse=True)
def use_real_library_search_models(library_search):
    global _MODEL_SERVER
    _MODEL_SERVER = library_search.models
    yield
    _MODEL_SERVER = None


@pytest.fixture
def nothing_else(conversation, monkeypatch):
    """Fail on the first use of anything but the conversation's files and the reranker."""

    def used(*_args, **_kwargs):
        raise AssertionError("only what the student sent may be searched")

    for name in ("search", "_lane_writer_map", "_judge_client", "_retrieve_figures"):
        monkeypatch.setattr(LibrarySearchPipeline, name, used)
    monkeypatch.setattr(hybrid, "search_kb", used)
    conversation.search.side_effect = used
    yield conversation
    conversation.search.assert_not_awaited()
    conversation.web.assert_not_awaited()


def ask(harness, kind="from_student", **overrides):
    body = {
        **harness.request.model_dump(),
        "query": QUESTION,
        "material_kind": kind,
        **overrides,
    }
    response = asyncio.run(
        harness.service.handle(RetrievalSearchV5Request.model_validate(body))
    ).model_dump(exclude_none=True)
    assert errors(CONTRACTS / "dt.retrieval_search.v5.json", "response", response) == []
    return response


def outcome(response):
    return response["outcome"], response["reason_code"]


# What the student sent ------------------------------------------------------------------------


def test_a_match_is_returned_without_any_other_search(nothing_else, monkeypatch):
    reranker = Reranker(monkeypatch)
    response = ask(nothing_else)
    assert outcome(response) == ("results", "retrieved")
    first = response["sources"][0]
    assert (first["page"], first["score"], first["file_name"]) == (1, 0.8, "attachment:a1")
    assert {row["source_identity"] for row in response["sources"]} == {"from_student"}
    assert (response["query"], response["requested_top_k"]) == (QUESTION, 10)
    assert response["returned_count"] == len(response["sources"]) == 10
    assert (response["figures"], response["scope_applied"]) == ([], False)
    assert len(reranker.requests) == 1
    # What the student sent has no knowledge base, and a row does not tell where it is stored.
    assert "kb_name" not in response
    assert not {"origin", "source_type", "kb_name"} & set(first)


def test_a_weak_match_is_reported_as_it_is(nothing_else, monkeypatch):
    Reranker(monkeypatch, lambda text: 0.3 if "频谱泄漏" in text else 0.1)
    response = ask(nothing_else)
    assert outcome(response) == ("weak", "low_match")
    assert response["sources"][0]["score"] == 0.3
    assert "web" not in str(response["notes"]).lower()


def test_the_configured_threshold_separates_a_match_from_a_weak_one(nothing_else, monkeypatch):
    Reranker(monkeypatch, lambda _text: 0.49)
    assert outcome(ask(nothing_else)) == ("weak", "low_match")
    monkeypatch.setenv("DEEPTUTOR_KB_HYBRID_WEB_THRESHOLD", "0.49")
    assert outcome(ask(nothing_else)) == ("results", "retrieved")


def test_no_matching_passage_is_a_miss(nothing_else, monkeypatch):
    reranker = Reranker(monkeypatch)
    with attachments._database() as db:
        db.execute("DELETE FROM attachment_chunks WHERE page_index >= 15")
    response = ask(nothing_else, query=OFF_TOPIC)
    assert outcome(response) == ("weak", "no_sources")
    assert response["notes"] == ["Student files searched: no matching passage."]
    assert reranker.requests == []


def test_a_conversation_without_long_files_is_a_miss_that_says_so(nothing_else, monkeypatch):
    with attachments._database() as db:
        db.execute("DELETE FROM attachment_chunks")
    response = ask(nothing_else)
    assert outcome(response) == ("weak", "no_sources")
    assert response["notes"] == [
        "Student files: none in this conversation is long enough to be searched."
    ]


def test_files_that_were_not_searched_are_named(nothing_else, monkeypatch):
    Reranker(monkeypatch)
    store_attachment(attachment_id="a2", state="failed")
    store_attachment(attachment_id="a3", state="pending")
    assert ask(nothing_else)["notes"] == [
        "Student files not read yet: 1.",
        "Student files unreadable: 1.",
    ]


@pytest.mark.parametrize("query,result", [(QUESTION, "results"), (OFF_TOPIC, "weak")])
def test_pages_that_were_not_read_are_counted(nothing_else, monkeypatch, query, result):
    """The answer may be on a scanned page that OCR could not read."""
    Reranker(monkeypatch)
    pages = ["频谱泄漏来自截断。"] + [f"第 {i} 节讲信号。" for i in range(28)]
    replace_file(pages, page_count=31, unread_pages=[29, 30])
    # A short file is not searched: the tutor reads it whole and learns there what is missing.
    store_attachment([], attachment_id="a2", page_count=3, unread_pages=[1])
    # Not on the branch of this turn.
    store_attachment([], attachment_id="other", page_count=40, unread_pages=[5])
    response = ask(nothing_else, query=query)
    assert response["outcome"] == result
    missed = ["Student files searched: no matching passage."] * (result == "weak")
    assert response["notes"] == [
        *missed,
        "Student files with pages that could not be read: 2 pages.",
    ]


def damage_conversations():
    get_path_service().get_chat_history_db().write_bytes(b"not a database" * 100)


def lose_file_records():
    """Opening them now fails with a message that names the folder on the server."""
    folder = get_path_service().get_parse_cache_root()
    shutil.rmtree(folder)
    folder.write_text("in the way")


def damage_one_passage():
    """The files are still counted; only reading their text fails."""
    with attachments._database() as db:
        db.execute("UPDATE attachment_chunks SET text=x'ff00' WHERE page_index=3")


@pytest.mark.parametrize("damage", [damage_conversations, lose_file_records, damage_one_passage])
def test_a_search_that_could_not_run_is_not_a_miss(nothing_else, monkeypatch, tmp_path, damage):
    Reranker(monkeypatch)
    assert outcome(ask(nothing_else)) == ("results", "retrieved")
    damage()
    response = ask(nothing_else)
    assert outcome(response) == ("unavailable", "search_failed")
    assert response["notes"] == [
        "Text search unavailable: search_failed; no automatic web supplement attempted."
    ]
    assert response["sources"] == [] and str(tmp_path) not in str(response)


@pytest.mark.parametrize("begun_by_another", [True, False])
def test_a_turn_that_is_not_the_students_shows_no_files(
    nothing_else, monkeypatch, make_user, begun_by_another
):
    """That is a failure, not "no files": the student's own files were not searched."""
    reranker = Reranker(monkeypatch)
    if begun_by_another:
        with account_context(make_user("other").id):
            begin_conversation("a1", turn_id="turn-2")
            store_attachment(["频谱泄漏：别人的讲义。"])
    response = ask(nothing_else, **in_turn("turn-2"))
    assert outcome(response) == ("unavailable", "search_failed")
    assert response["sources"] == [] and response["notes"]
    assert reranker.requests == []


def test_files_of_the_same_conversation_id_stay_with_their_account(
    nothing_else, monkeypatch, make_user
):
    """Conversation, turn and file ids are unique only within one account."""
    Reranker(monkeypatch)
    student = make_user("other").id
    with account_context(student):
        begin_conversation("a1")
        store_attachment(["频谱泄漏：别人的讲义。"])
    mine = ask(nothing_else)
    assert mine["sources"] and "别人的讲义" not in str(mine)
    theirs = ask(nothing_else, **in_turn("turn-1", student))
    assert [row["text"] for row in theirs["sources"]] == ["频谱泄漏：别人的讲义。"]


def test_only_files_on_the_branch_of_the_turn_are_searched(nothing_else, monkeypatch):
    """A file of a reworded or deleted message stays indexed; the student no longer sees it."""

    async def talk():
        store = get_session_store()
        session = (await store.create_session(title="t"))["id"]
        await send(session, "replaced", "replaced-unread")
        _, first = await send(session, "new")
        turn, _ = await send(session, parent=first)
        gone, message = await send(session, "deleted", parent=first)
        await store.delete_turn_by_message(session, message)
        return session, turn, gone

    session, turn, gone = asyncio.run(talk())
    for name in ("replaced", "new", "deleted"):
        text = f"频谱泄漏来自{name}。"
        store_attachment([text], session_id=session, attachment_id=name, name=f"{name}.pdf")
    store_attachment(session_id=session, attachment_id="replaced-unread", state="pending")
    Reranker(monkeypatch)

    response = ask(nothing_else, **in_turn(turn))
    assert [row["file_name"] for row in response["sources"]] == ["attachment:new"]
    assert response["notes"] == []
    given = [response["sources"][0]["chunk_id"]]
    again = ask(nothing_else, **in_turn(turn), exclude_chunk_ids=given)
    assert outcome(again) == ("weak", "no_more_sources")
    # A deleted turn has no branch: that is a failure, not "no files".
    assert outcome(ask(nothing_else, **in_turn(gone))) == ("unavailable", "search_failed")


@pytest.mark.parametrize("problem,code", [("error", "search_failed"), ("slow", "search_timeout")])
def test_without_the_reranker_the_passages_are_unmeasured(nothing_else, monkeypatch, problem, code):
    reranker = Reranker(monkeypatch, status=400)
    if problem == "slow":

        async def slow(*_args):
            await asyncio.Event().wait()

        monkeypatch.setattr(reranker.client, "rerank", slow)
        monkeypatch.setattr(
            hybrid,
            "asyncio",
            _AsyncioWithSelectedImmediateTimeouts({1}),
        )
    response = ask(nothing_else)
    assert outcome(response) == ("weak", "match_unmeasured")
    assert response["sources"][0]["page"] == 1
    assert response["sources"][0].get("score") is None
    assert response["notes"] == [
        "Returned candidates have no eligible measured match or Q-GATE is unavailable."
    ]


def test_held_passages_are_excluded_and_further_matches_counted(nothing_else, monkeypatch):
    Reranker(monkeypatch, lambda _text: 0.7)
    held = "attachment:a1:0:0"
    response = ask(nothing_else, top_k=1, exclude_chunk_ids=[held])
    assert response["returned_count"] == 1
    assert response["sources"][0]["chunk_id"] != held
    (note,) = response["notes"]
    assert re.fullmatch(r"Student files left out: \d+ matching passages\.", note)


def replace_file(pages, **status):
    with attachments._database() as db:
        for table in ("attachment_chunks", "attachment_jobs", "attachment_parses"):
            db.execute(f"DELETE FROM {table}")
    store_attachment(pages, **status)


def test_the_match_is_judged_on_what_the_tutor_does_not_hold(nothing_else, monkeypatch):
    replace_file(["频谱泄漏来自截断。"] + [f"第 {i} 节讲频谱的其他性质。" for i in range(5)])
    Reranker(monkeypatch)
    first = ask(nothing_else)
    assert outcome(first) == ("results", "retrieved")
    again = ask(nothing_else, exclude_chunk_ids=[first["sources"][0]["chunk_id"]])
    assert outcome(again) == ("weak", "low_match")
    assert not any("泄漏" in row["text"] for row in again["sources"])


@pytest.mark.parametrize("copy", ["频谱泄漏来自截断。", " 频谱泄漏\n来自截断。 "])
def test_when_all_that_matches_was_given_there_is_no_more(nothing_else, monkeypatch, copy):
    """The file holds the passage twice; the copy does not come back under its own id."""
    replace_file(["频谱泄漏来自截断。", copy, "光合作用在叶绿体中进行。"])
    reranker = Reranker(monkeypatch)
    response = ask(nothing_else, exclude_chunk_ids=["attachment:a1:0:0"])
    assert outcome(response) == ("weak", "no_more_sources")
    assert (response["sources"], response["notes"]) == ([], [])
    assert reranker.requests == []
    # What was given for another question does not make a miss look like the end of the file.
    missed = ask(nothing_else, query="量子计算", exclude_chunk_ids=["attachment:a1:0:0"])
    assert outcome(missed) == ("weak", "no_sources")


def test_a_picture_stays_with_the_text_of_its_page(nothing_else, monkeypatch):
    """No figure is selected; a page keeps the links that OCR put into its text."""
    picture = "![Fig. 3](/files/attachments/session-1/a2/r-3.png)"
    store_attachment([f"频谱泄漏的例子：{picture}"], attachment_id="a2", name="slides.pdf")
    Reranker(monkeypatch)
    assert any(picture in row["text"] for row in ask(nothing_else)["sources"])


@pytest.mark.parametrize("question,page", [(q, page) for q, (page, _) in CROSS_QUESTIONS.items()])
def test_a_question_reaches_a_small_file_in_the_other_language(
    nothing_else, monkeypatch, question, page
):
    """They share no word; the reranker, which reads both languages, gets every page."""
    from tests.services.rag.long_attachment import PAGES

    reranker = Reranker(monkeypatch, lambda text: 0.9 if text == PAGES[page] else 0.1)
    assert ask(nothing_else, query=question)["sources"][0]["page_index"] == page
    assert len(reranker.requests) == 1 and len(reranker.requests[0]) <= hybrid.RERANK_POOL


CROSS = "怎样把预测和测量结合起来"


def manual(pages, target):
    """An English manual with one page that answers ``CROSS``."""
    texts = [f"Section {i} treats filler topic {i}." for i in range(pages)]
    texts[target] = "The Kalman filter alternates a prediction with a correction."
    replace_file(texts)


def kalman(text):
    return 0.9 if "Kalman" in text else 0.1


def test_a_longer_file_in_the_other_language_is_ranked_in_several_requests(
    nothing_else, monkeypatch
):
    """59 English passages and a Chinese question that shares one word with another page."""
    manual(59, target=55)
    reranker = Reranker(monkeypatch, kalman)
    response = ask(nothing_else, query=CROSS + "，见 Section 3")
    assert outcome(response) == ("results", "retrieved")
    first = response["sources"][0]
    assert (first["page"], first["score"]) == (56, 0.9)
    assert (response["returned_count"], response["notes"]) == (10, [])
    assert sorted(map(len, reranker.requests)) == [9, 50]


def test_passages_beyond_the_ranking_limit_are_counted(nothing_else, monkeypatch):
    manual(330, target=320)
    reranker = Reranker(monkeypatch, kalman)
    missed = ask(nothing_else, query=CROSS)
    assert outcome(missed) == ("weak", "low_match")
    assert missed["notes"] == [
        "Student files in another language searched by shared words only: 30 passages."
    ]
    assert [len(documents) for documents in reranker.requests] == [50] * 6
    # The file's own words in the request are enough, and nothing needs saying then.
    found = ask(nothing_else, query=CROSS + " Kalman filter prediction")
    assert (found["sources"][0]["page"], found["notes"]) == (321, [])


@pytest.mark.parametrize("problem,code", [("error", "search_failed"), ("slow", "search_timeout")])
@pytest.mark.parametrize("target,result", [(5, "results"), (70, "weak")])
def test_a_failed_request_costs_only_its_own_passages(
    nothing_else, monkeypatch, problem, code, target, result
):
    manual(120, target=target)
    reranker = Reranker(monkeypatch, kalman)
    rerank = reranker.client.rerank

    async def second_fails(query, rows):
        if any("Section 60 " in row["text"] for row in rows):
            if problem == "slow":
                await asyncio.Event().wait()
            raise hybrid.HybridUnavailable("hybrid_request_failed")
        return await rerank(query, rows)

    monkeypatch.setattr(reranker.client, "rerank", second_fails)
    if problem == "slow":
        monkeypatch.setattr(
            hybrid,
            "asyncio",
            _AsyncioWithSelectedImmediateTimeouts({2}),
        )
    response = ask(nothing_else, query=CROSS)
    assert response["outcome"] == result
    assert all(row["score"] is not None for row in response["sources"])
    # The tutor service knows this sentence from its own searches.
    assert response["notes"] == [f"部分检索不可用:{code}"]


def test_a_file_that_no_request_could_rank_is_not_passed_off_as_searched(nothing_else, monkeypatch):
    """Its first pages come back unmeasured; the note is all that says the rest was not compared."""
    manual(120, target=70)
    Reranker(monkeypatch, status=400)
    response = ask(nothing_else, query=CROSS)
    assert outcome(response) == ("weak", "match_unmeasured")
    assert all(row.get("score") is None for row in response["sources"])
    assert response["notes"] == [
        "Returned candidates have no eligible measured match or Q-GATE is unavailable."
    ]


def test_requests_for_one_question_run_one_at_a_time(nothing_else, monkeypatch):
    """All students share the two places of the client; one long file must not take both."""
    manual(300, target=290)
    reranker = Reranker(monkeypatch, kalman)
    rerank, running, most = reranker.client.rerank, 0, 0
    started, release = threading.Event(), threading.Event()

    async def counted(query, rows):
        nonlocal running, most
        running += 1
        most = max(most, running)
        asyncio.get_running_loop().call_soon(started.set)
        # The shared harness replaces asyncio.to_thread with an inline stand-in.
        assert await asyncio.threads.to_thread(release.wait, HANG_GUARD_S)
        running -= 1
        return await rerank(query, rows)

    monkeypatch.setattr(reranker.client, "rerank", counted)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(ask, nothing_else, query=CROSS)
        assert started.wait(HANG_GUARD_S)
        release.set()
        assert pending.result()["outcome"] == "results"
    assert (len(reranker.requests), most) == (6, 1)


def hang(monkeypatch, reranker, *sections):
    """Requests with one of these sections never answer."""
    rerank = reranker.client.rerank
    attempted = []

    async def hanging(query, rows):
        attempted.append(rows)
        if any(f"Section {i} " in row["text"] for i in sections for row in rows):
            await asyncio.Event().wait()
        return await rerank(query, rows)

    monkeypatch.setattr(reranker.client, "rerank", hanging)
    return attempted


def test_a_request_that_hangs_leaves_the_next_ones_their_time(nothing_else, monkeypatch):
    manual(120, target=70)
    reranker = Reranker(monkeypatch, kalman)
    hang(monkeypatch, reranker, 0)
    monkeypatch.setattr(
        hybrid,
        "asyncio",
        _AsyncioWithSelectedImmediateTimeouts({1}),
    )
    response = ask(nothing_else, query=CROSS)
    assert (outcome(response), response["sources"][0]["page"]) == (("results", "retrieved"), 71)
    assert response["notes"] == ["部分检索不可用:search_timeout"]


def test_scores_from_before_the_time_limit_are_kept(nothing_else, monkeypatch):
    """Every later request hangs. The step ends in time and says that not all was compared."""
    manual(200, target=5)
    reranker = Reranker(monkeypatch, kalman)
    attempted = hang(monkeypatch, reranker, 60, 110, 160)
    monkeypatch.setattr(
        hybrid,
        "asyncio",
        _AsyncioWithSelectedImmediateTimeouts({2, 3, 4}, exhaust_budget=True),
    )
    response = ask(nothing_else, query=CROSS)
    assert (outcome(response), response["sources"][0]["page"]) == (("results", "retrieved"), 6)
    assert response["notes"] == ["部分检索不可用:search_timeout"]
    assert len(attempted) == 2


def test_a_long_file_in_the_question_language_takes_one_request(nothing_else, monkeypatch):
    replace_file([f"第 {i} 节讲频谱泄漏的性质 {i}。" for i in range(120)])
    reranker = Reranker(monkeypatch)
    assert ask(nothing_else)["outcome"] == "results"
    assert [len(documents) for documents in reranker.requests] == [hybrid.RERANK_POOL]


def test_the_tutor_service_recognizes_these_notes_word_for_word(monkeypatch):
    """The tutor service matches the wording; a change here needs a change there."""
    monkeypatch.setattr("deeptutor.services.rag.MAX_SEARCHED_PASSAGES", 3000)
    state = attachments.AttachmentSearchState(4000, unfinished=2, unreadable=3, unread_pages=4)
    assert student_content_search._notes(state, found=False) == [
        "Student files searched: no matching passage.",
        "Student files not read yet: 2.",
        "Student files unreadable: 3.",
        "Student files with pages that could not be read: 4 pages.",
        "Student files partly searched: 3000 of 4000 passages "
        "(newest files first, from their first page).",
    ]


# References -----------------------------------------------------------------------------------


def library(scores):
    return {
        "sources": [
            {"chunk_id": f"book-{i}", "text": f"Book passage {i}.", "score": score}
            for i, score in enumerate(scores)
        ],
        "retrieval": {"qgate": {"status": "passed"}},
    }


def web_result(*relevances):
    return WebResult(
        status="accepted",
        reason="qualified",
        sources=[
            {
                "chunk_id": f"web-{i}",
                "text": "web",
                "url": f"https://example.edu/{i}",
                "relevance": value,
                "origin": "web",
                "source_type": "web",
            }
            for i, value in enumerate(relevances)
        ],
    )


def ids(response):
    return [row["chunk_id"].split("-")[0] for row in response["sources"]]


@pytest.mark.parametrize("scores,web", [([0.9], False), ([0.2], True), ([], True)])
def test_references_never_include_or_read_what_the_student_sent(
    conversation, monkeypatch, scores, web
):
    # Even a look at the files would fail; the answer alone would not show one.
    for name in ("student_files_state", "search_attachment_chunks"):
        monkeypatch.setattr(f"deeptutor.services.rag.{name}", None)
    reranker = Reranker(monkeypatch)
    conversation.search.return_value = library(scores)
    conversation.web.return_value = web_result(0.9)
    response = ask(conversation, "reference")
    assert conversation.web.await_count == int(web)
    assert outcome(response) == ("results", "retrieved")
    assert [row["source_identity"] for row in response["sources"]] == (
        ["web"] * web + ["public_reference"] * len(scores)
    )
    assert not any({"origin", "source_type"} & set(row) for row in response["sources"])
    assert reranker.requests == [] and not any("Student" in note for note in response["notes"])


def test_a_failed_library_is_not_replaced_by_what_the_student_sent(conversation, monkeypatch):
    Reranker(monkeypatch)
    conversation.search.side_effect = RuntimeError("private")
    response = ask(conversation, "reference")
    assert outcome(response) == ("unavailable", "search_failed")
    assert conversation.search.await_count == 1


def test_only_references_need_an_accessible_library(
    conversation, monkeypatch, casdoor_kbs, make_user
):
    Reranker(monkeypatch)
    monkeypatch.setattr(retrieval_service, "resolve_for_rag", access.resolve_for_rag)
    casdoor_kbs("kb-a")  # The administrator may read it, and nobody published it.
    catalog = get_admin_path_service().get_knowledge_bases_root() / "kb_config.json"
    config = json.loads(catalog.read_text(encoding="utf-8"))
    config["knowledge_bases"]["kb-a"] |= {"purpose": "textbook", "rag_provider": "library_search"}
    catalog.write_text(json.dumps(config), encoding="utf-8")
    student = make_user("student").id
    with account_context(student):
        begin_conversation("a1")
        store_attachment()
    assert outcome(ask(conversation, "reference")) == ("results", "retrieved")
    with pytest.raises(retrieval_service.RetrievalHttpError) as refused:
        ask(conversation, "reference", **in_turn("turn-1", student))
    assert (refused.value.status, refused.value.code) == (403, "kb_forbidden")
    assert conversation.search.await_count == 1  # Only for the administrator.
    assert outcome(ask(conversation, **in_turn("turn-1", student))) == ("results", "retrieved")


@pytest.mark.parametrize(
    "books,web,top_k,expected",
    [
        ([0.3, 0.1], [0.9], 10, ["web", "book", "book"]),
        ([0.3] * 10, [0.9] * 2, 10, ["web"] * 2 + ["book"] * 8),
        ([0.1] * 10, [0.2, 0.9, 0.9], 3, ["web"] * 3),
        ([0.3] * 10, [0.9] * 3, 1, ["web"]),
    ],
)
def test_matching_web_results_go_first_within_the_requested_number(
    harness, books, web, top_k, expected
):
    harness.search.return_value = library(books)
    harness.web.return_value = web_result(*web)
    response = ask(harness, "reference", top_k=top_k)
    assert ids(response) == expected
    assert (response["outcome"], response["returned_count"]) == ("results", len(expected))
    assert response["sources"][0]["score"] == 0.9


def test_a_match_cut_by_the_limit_still_asks_the_web(harness):
    harness.search.return_value = library([0.2, 0.9])
    assert ids(ask(harness, "reference", top_k=1)) == ["book"]
    harness.web.assert_awaited_once()


def test_only_new_library_passages_decide_whether_the_web_is_asked(harness):
    harness.search.return_value = library([0.9, 0.2])
    harness.web.return_value = web_result(0.9)
    assert ids(ask(harness, "reference")) == ["book", "book"]
    harness.web.assert_not_awaited()
    response = ask(harness, "reference", exclude_chunk_ids=["book-0", "web-old-one"])
    assert [row["chunk_id"] for row in response["sources"]] == ["web-0", "book-1"]
    assert harness.web.await_args.kwargs["exclude_chunk_ids"] == ["book-0", "web-old-one"]


@pytest.mark.parametrize("where", ["pipeline", "row", "web"])
def test_no_new_reference_is_not_a_miss(harness, where):
    empty = {"sources": [], "retrieval": {"held_passages": 2 if where == "pipeline" else 0}}
    harness.search.return_value = library([0.9]) if where == "row" else empty
    harness.web.return_value = WebResult(
        status="rejected", reason="no_results", held=3 if where == "web" else 0
    )
    response = ask(harness, "reference", exclude_chunk_ids=["book-0"])
    assert outcome(response) == ("weak", "no_more_sources")
    harness.search.return_value = {"sources": [], "retrieval": {}}
    harness.web.return_value = WebResult(status="rejected", reason="no_results")
    missed = ask(harness, "reference", exclude_chunk_ids=["book-0"])
    # Any non-empty exclude_chunk_ids marks the turn as having held sources from an earlier round.
    assert outcome(missed) == ("weak", "no_more_sources")
    plain_miss = ask(harness, "reference", exclude_chunk_ids=[])
    assert outcome(plain_miss) == ("weak", "no_sources")


def test_a_possible_repetition_is_told(harness):
    harness.search.return_value = library([0.9])
    assert ask(harness, "reference", exclude_chunk_ids=["x"])["notes"] == []
    harness.search.return_value["retrieval"]["held_text_unread"] = True
    assert ask(harness, "reference", exclude_chunk_ids=["x"])["notes"] == [
        "Given passages could not be compared by text; the same text may come back under another id."
    ]


def test_a_given_figure_is_not_returned_again(harness):
    result = library([0.9])
    result["figures"] = [{"asset_id": "given"}, {"asset_id": "new"}]
    harness.search.return_value = result
    response = ask(harness, "reference", exclude_asset_ids=["given"])
    assert [figure["asset_id"] for figure in response["figures"]] == ["new"]
    assert harness.search.await_args.kwargs["exclude_asset_ids"] == ["given"]


def test_the_exclusion_lists_hold_more_than_a_turn_can_gather(harness):
    """Three searches of at most 20 passages, each possibly a question joined with its answer."""
    harness.search.return_value = library([0.9])
    given = [f"{i:0>32}" for i in range(3 * 20 * 2)]
    ask(harness, "reference", exclude_chunk_ids=given, exclude_asset_ids=given)
