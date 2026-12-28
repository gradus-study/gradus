# MIT-licensed project file (not derived from DeepTutor sources).
"""What is gone and what stays when a student deletes a conversation."""

from __future__ import annotations

from contextlib import closing
from pathlib import Path
import sqlite3

import pytest

from deeptutor.access.account import account_context
from deeptutor.services.ocr import list_ocr_tasks
from deeptutor.services.rag import search_attachment_chunks
from deeptutor.services.session import get_session_store
from tests._support.conversation_files import Conversation, pdf_of, scan
from tests._support.lessons import Course, Pages

# Long enough to be searched instead of read whole.
NOTES = pdf_of([f"Page {number}: the window is one period long." for number in range(21)])


@pytest.fixture
def pages(explicit_account):
    return Pages(explicit_account.id)


async def study(course: Course, point: str) -> Conversation:
    """A conversation with two files, one of them recognized, in which the point was explained."""
    session_id = await course.conversation()
    with account_context(course.pages.account_id):
        store = get_session_store()
        turn = await store.create_turn(session_id)
        await store.add_message(session_id, "user", f"Explain {point}")
    conversation = Conversation(course.pages.account_id, session_id, turn["id"])
    await conversation.send_file("notes.pdf", NOTES)
    await conversation.send_file("scan.pdf", scan(1), file_id="scan")
    assert [(await conversation.ended(name))["state"] for name in ("doc", "scan")] == ["parsed"] * 2
    course.explain(session_id, turn["id"], point)
    with account_context(course.pages.account_id):
        await store.update_turn_status(turn["id"], "completed")
    return conversation


def quiz(conversation: Conversation, course: Course, question_id: str, answer: str = "") -> None:
    course.pose(conversation.id, conversation.turn_id, question_id, "quizzed")
    if answer:
        course.answer(conversation.id, conversation.turn_id, question_id, answer)


def recognitions(account_id: str) -> int:
    with account_context(account_id):
        return len(list_ocr_tasks())


def searched(conversation: Conversation) -> set[str]:
    """The files in which a search of this conversation finds something."""
    with account_context(conversation.account_id):
        passages = search_attachment_chunks(conversation.id, "window period")
    return {passage["attachment_id"] for passage in passages}


@pytest.mark.asyncio
async def test_only_what_belongs_to_the_deleted_conversation_goes(pages, recognition, tmp_path):
    course = await Course.create(pages, "Signals", ["first", "second", "quizzed"])
    deleted, other = await study(course, "first"), await study(course, "second")
    quiz(deleted, course, "graded", "B")
    quiz(deleted, course, "unanswered")
    mastery, tables = course.mastery(), tables_naming(tmp_path, other.id)
    assert course.explained("first", "second") == {"first": "taught", "second": "taught"}
    assert searched(deleted) == searched(other) == {"doc"} and mastery["quizzed"] > 0
    assert recognitions(pages.account_id) == 2

    answer = await pages.request("DELETE", f"/sessions/{deleted.id}")

    assert answer.json() == {"deleted": True, "session_id": deleted.id}
    assert (await pages.request("GET", f"/sessions/{deleted.id}")).status_code == 404
    listed = (await pages.ok("GET", "/sessions"))["sessions"]
    assert [row["session_id"] for row in listed] == [other.id]
    for name, file_id in (("notes.pdf", "doc"), ("scan.pdf", "scan")):
        assert (await deleted.request("GET", f"{deleted.id}/{file_id}/{name}")).status_code == 404
        assert deleted.record(file_id) is None
        kept = await other.request("GET", f"{other.id}/{file_id}/{name}")
        assert kept.content == other.original(name, file_id).read_bytes()
        assert other.record(file_id)["state"] == "parsed"
    assert not deleted.folder().exists()
    assert (searched(deleted), searched(other)) == (set(), {"doc"})
    assert recognitions(pages.account_id) == 1
    assert course.explained("first", "second") == {"first": "untaught", "second": "taught"}
    assert course.questions() == {"graded": "graded", "unanswered": "abandoned"}
    assert course.mastery() == mastery
    binding = await pages.ok("GET", f"/courses/sessions/{deleted.id}")
    assert binding == {"binding": None, "course": None, "proposals": []}
    assert (await pages.ok("GET", f"/courses/sessions/{other.id}"))["course"][
        "course_id"
    ] == course.id
    assert tables_naming(tmp_path, other.id) == tables


@pytest.mark.asyncio
async def test_a_question_of_another_conversation_still_waits_for_its_answer(pages):
    course = await Course.create(pages, "Signals", ["first"])
    deleted, other = await course.conversation(), await course.conversation()
    course.pose(deleted, "turn", "graded", "first")
    course.answer(deleted, "turn", "graded", "B")
    course.pose(other, "turn", "waiting", "first")
    before = course.questions()

    await pages.ok("DELETE", f"/sessions/{deleted}")

    assert before == course.questions() == {"graded": "graded", "waiting": "registered"}


def tables_naming(folder: Path, text: str) -> set[str]:
    """Every table of the databases below the folder with this text in a row."""
    named = set()
    for path in (path for path in folder.rglob("*") if path.is_file()):
        with path.open("rb") as file:
            if file.read(16) != b"SQLite format 3\0":
                continue
        with closing(sqlite3.connect(path)) as db:
            for (table,) in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall():
                if any(text in str(row) for row in db.execute(f'SELECT * FROM "{table}"')):
                    named.add(table)
    return named


@pytest.mark.asyncio
async def test_a_deleted_conversation_is_named_only_by_results_and_marks(
    pages, recognition, tmp_path
):
    course = await Course.create(pages, "Signals", ["first", "quizzed"])
    conversation = await study(course, "first")
    quiz(conversation, course, "graded", "B")
    quiz(conversation, course, "unanswered")
    assert {"messages", "turns", "attachment_jobs", "tm_turn_records"} <= tables_naming(
        tmp_path, conversation.id
    )

    await pages.ok("DELETE", f"/sessions/{conversation.id}")

    marks = {
        "session_deleted_ids",
        "session_deletion_outbox",
        "deleted_sessions",
        "academic_session_deletions",
        "tm_deleted_sessions",
        "point_learning_record_receipts",
    }
    results = {
        "mastery_paths",
        "mastery_interactions",
        "mastery_events",
        "mastery_learning_evidence",
        "tm_events",
    }
    assert tables_naming(tmp_path, conversation.id) == marks | results
    assert [path for path in tmp_path.rglob("*") if conversation.id in path.name] == []


@pytest.mark.xfail(
    raises=AssertionError,
    strict=True,
    reason="The events of the learning records keep the words of a deleted conversation.",
)
@pytest.mark.asyncio
async def test_no_words_of_a_deleted_conversation_are_kept(pages, tmp_path):
    course = await Course.create(pages, "Signals", ["first"])
    session_id = await course.conversation()
    course.explain(session_id, "turn", "first")
    words = ("A question was asked", "A fact was explained")
    if not all(tables_naming(tmp_path, text) for text in words):
        raise RuntimeError("the words were never kept")

    await pages.ok("DELETE", f"/sessions/{session_id}")

    assert {text: tables_naming(tmp_path, text) for text in words} == {
        text: set() for text in words
    }


@pytest.mark.asyncio
async def test_a_practised_question_stays_in_the_question_bank(pages):
    session_id = await (await Course.create(pages, "Signals", ["first"])).conversation()
    result = {
        "question_id": "q",
        "question": "Which one is right?",
        "question_type": "choice",
        "user_answer": "A",
        "correct_answer": "B",
        "is_correct": False,
    }
    await pages.ok("POST", f"/sessions/{session_id}/quiz-results", json={"answers": [result]})

    await pages.ok("DELETE", f"/sessions/{session_id}")

    with account_context(pages.account_id):
        kept = await get_session_store().list_notebook_entries()
    assert [(row["question"], row["user_answer"], row["session_id"]) for row in kept["items"]] == [
        ("Which one is right?", "A", "")
    ]


@pytest.mark.asyncio
async def test_deleting_a_conversation_removes_task_link_and_loaded_tools(pages):
    from deeptutor.services.mcp.session_state import load_loaded_tools, record_loaded_tools

    course = await Course.create(pages, "Signals", ["first"])
    deleted, other = await course.conversation(), await course.conversation()
    record_loaded_tools(deleted, {"search_web"})
    record_loaded_tools(other, {"search_web"})
    assert load_loaded_tools(deleted) == {"search_web"}
    assert load_loaded_tools(other) == {"search_web"}
    board = await pages.ok("POST", "/task-board/cards", json={"title": "Revise"})
    task = {"task_ids": [board["cards"][0]["id"]]}
    for session_id in (deleted, other):
        await pages.ok("PUT", f"/task-board/sessions/{session_id}", json=task)

    await pages.ok("DELETE", f"/sessions/{deleted}")

    links = (await pages.ok("GET", "/task-board"))["session_links"]
    assert [link["session_id"] for link in links] == [other]
    assert load_loaded_tools(deleted) == set()
    assert load_loaded_tools(other) == {"search_web"}
