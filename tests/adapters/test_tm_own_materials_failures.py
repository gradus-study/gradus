# MIT-licensed project file (not derived from DeepTutor sources).
"""References when a part of the search is slow, broken or already given.

The accounts, libraries and indexes are those of ``test_tm_own_materials``.
"""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import threading
from types import SimpleNamespace

import pytest

from deeptutor.access import entry
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import LOCAL_READS, Denied
from deeptutor.adapters.tm_service import retrieval_search_v5_runtime as runtime
from deeptutor.services.rag.hybrid import own_libraries
from deeptutor.services.rag.hybrid import search as hybrid
from tests._support.timing import HANG_GUARD_S
from tests.adapters.test_tm_own_materials import (
    FAILED,
    LECTURE,
    LIMIT_NOTE,
    TEXTBOOK,
    TIMED_OUT,
    break_index,
    found,
    lists_unanswered,
    outcome,
    scores,
    slow_reads,
)
from tests.adapters.test_tm_own_materials import world as world  # noqa: F401
from tests.api.test_library_access import library_api as library_api  # noqa: F401
from tests.api.test_library_sharing import shared as shared


class _AsyncioWithImmediateWaitFor:
    """Start the blocking lookup, then fire its asyncio deadline under test control."""

    def __init__(self, started: threading.Event) -> None:
        self._started = started
        self._calls = 0

    def __getattr__(self, name: str):
        return getattr(asyncio, name)

    async def wait_for(self, awaitable, timeout):
        self._calls += 1
        if self._calls != 1:
            return await asyncio.wait_for(awaitable, timeout)
        task = asyncio.ensure_future(awaitable)
        assert await asyncio.to_thread(self._started.wait, HANG_GUARD_S)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise TimeoutError


@contextmanager
def one_library_undecided(monkeypatch):
    """The queue for access checks is full when the last library, z-notes, is looked up."""
    run = LOCAL_READS.run

    def crowded(deadline, function, *args):
        if any(getattr(value, "id", "") == "user:kb:z-notes" for value in args):
            raise Denied("saturated")
        return run(deadline, function, *args)

    with monkeypatch.context() as patch:
        # The stand-in takes every failure for a refusal; the real one tells them apart.
        patch.setattr(type(entry._casdoor()), "_run", CasdoorBackend._run)
        # An own library needs no request to the service, so only this queue can fail then.
        patch.setattr(LOCAL_READS, "run", crowded)
        yield


@pytest.mark.parametrize("failure", [lists_unanswered, one_library_undecided])
def test_without_an_answer_about_access_nothing_own_is_searched(world, monkeypatch, failure):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "a-notes", {"lecture.md": LECTURE})
    world.own("bob", "z-notes", {"other.md": LECTURE + " Again."})
    grant = world.grant()
    with failure(monkeypatch):
        response = world.ask(grant=grant)
    assert found(response) == [("public_reference", "book.md")]
    assert response["notes"] == FAILED
    assert not any("Hann" in text for texts in world.reranker.requests for text in texts)
    # It was the check: with an answer both libraries are searched.
    assert len(found(world.ask())) == 3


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
    grant = world.grant()
    with lists_unanswered(monkeypatch):
        response = world.ask(exclude_chunk_ids=held, grant=grant)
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


def test_slow_own_libraries_take_no_thread_from_the_textbook(monkeypatch, tmp_path):
    release = threading.Event()
    # A disk that hangs until the test ends cannot be had from a real file.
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


def test_a_slow_library_costs_only_itself(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "slow", {"lost.md": LECTURE + " Again."})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    release = slow_reads(monkeypatch, "slow")
    try:
        response = world.ask()
    finally:
        release.set()
    assert {key for _, key in found(response)} == {"book.md", "lecture.md"}
    assert response["notes"] == TIMED_OUT


@pytest.mark.parametrize("measured", [True, False])
def test_the_textbook_waits_three_seconds_for_the_own_ranking(world, monkeypatch, measured):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    rerank = world.reranker.client.rerank
    started = threading.Event()

    class AsyncioWithOwnRankingDeadline:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def sleep(self, delay):
            assert delay == own_libraries.WAIT_SECONDS - own_libraries._SOURCES_SECONDS
            assert await asyncio.to_thread(started.wait, HANG_GUARD_S)

    monkeypatch.setattr(own_libraries, "asyncio", AsyncioWithOwnRankingDeadline())

    async def slowly(query, rows):
        if any("Hann" in row["content"] for row in rows):
            started.set()
            await asyncio.Event().wait()
        elif not measured:
            raise hybrid.HybridUnavailable("hybrid_request_failed")
        return await rerank(query, rows)

    monkeypatch.setattr(world.reranker.client, "rerank", slowly)
    response = world.ask()
    assert [note for note in response["notes"] if note in TIMED_OUT] == TIMED_OUT
    keys = sorted(key for _, key in found(response))
    # What was found stays in the answer where nothing measured stands beside it.
    assert keys == (["book.md"] if measured else ["book.md", "lecture.md"])


def test_own_materials_may_take_as_long_as_the_textbook(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    rerank = world.reranker.client.rerank
    started, release, textbook_finished = threading.Event(), threading.Event(), threading.Event()

    async def slowly(query, rows):
        if any("Hann" in row["content"] for row in rows):
            started.set()
            assert await asyncio.to_thread(release.wait, HANG_GUARD_S)
        result = await rerank(query, rows)
        if not any("Hann" in row["content"] for row in rows):
            textbook_finished.set()
        return result

    monkeypatch.setattr(world.reranker.client, "rerank", slowly)
    with ThreadPoolExecutor(1) as pool:
        pending = pool.submit(world.ask)
        assert started.wait(HANG_GUARD_S)
        assert textbook_finished.wait(HANG_GUARD_S)
        release.set()
        response = pending.result()
    assert {key for _, key in found(response)} == {"book.md", "lecture.md"}
    assert response["notes"] == []


def test_a_slow_lookup_of_the_owner_leaves_the_textbook_its_time(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    # The lookup asks the same service as the textbook's; only here can one of them be slow.
    find = world.service._find_own_materials
    started, release = threading.Event(), threading.Event()

    def slowly():
        started.set()
        assert release.wait(HANG_GUARD_S)
        return find()

    monkeypatch.setattr(world.service, "_find_own_materials", slowly)
    monkeypatch.setattr(runtime, "asyncio", _AsyncioWithImmediateWaitFor(started))
    try:
        response = world.ask()
    finally:
        release.set()
    assert found(response) == [("public_reference", "book.md")]
    assert response["notes"] == TIMED_OUT


def test_a_textbook_that_takes_all_the_time_is_a_timeout_for_both(world, monkeypatch):
    world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})

    now = [1000.0]
    monkeypatch.setattr(runtime, "time", SimpleNamespace(monotonic=lambda: now[0]))

    class AsyncioWithTextbookDeadline:
        def __getattr__(self, name):
            return getattr(asyncio, name)

        async def wait_for(self, awaitable, timeout):
            if now[0] == 1000.0 and timeout > own_libraries.WAIT_SECONDS:
                task = asyncio.ensure_future(awaitable)
                assert await asyncio.to_thread(started.wait, HANG_GUARD_S)
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise TimeoutError
            return await asyncio.wait_for(awaitable, timeout)

    started = threading.Event()

    async def hanging(**_kwargs):
        now[0] += 1000.0
        started.set()
        await asyncio.Event().wait()

    # Every part of the textbook search has a shorter limit of its own.
    monkeypatch.setattr(world.service._searcher, "search", hanging)
    monkeypatch.setattr(runtime, "asyncio", AsyncioWithTextbookDeadline())
    response = world.ask()
    assert outcome(response) == ("unavailable", "search_timeout")
    assert response["notes"][:2] == TIMED_OUT


# One side fails --------------------------------------------------------------------------------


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


def test_unreadable_textbook_settings_keep_what_the_student_has(world):
    textbook = world.textbook({"book.md": TEXTBOOK})
    world.own("bob", "notes", {"lecture.md": LECTURE})
    textbook.configure(rag_provider=123)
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
