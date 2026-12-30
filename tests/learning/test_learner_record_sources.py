"""Summary tools and detail routes share real owner-scoped, live source checks."""

import json

import pytest

from deeptutor.adapters.tm_service.retrieval_scope import InternalUserScope
from deeptutor.learning.teaching_repository import TeachingRepository
from deeptutor.learning.trait_summary import TraitSummarizer
from deeptutor.services.session import get_session_store
from deeptutor.services.session.sqlite_reader import SQLiteSessionReader
from deeptutor.services.session.turn_changes import TranscriptMutation, voided_event
from tests.adapters.test_tm_learner_record_detail import (
    NOT_FOUND,
    NOW,
    QUOTE,
    register,
    request,
)
from tests.adapters.test_tm_learner_record_detail import (
    harness as harness,
)
from tests.learning.test_trait_summary_turns import summary_evidence, unavailable_session_database


async def open_turn(summarizer, session="old", turn="old-1", *, allowed=None, seen=None):
    return await summarizer._read_call(
        {
            "id": "synthetic-call",
            "name": "read_earlier_turn",
            "arguments": json.dumps({"session_id": session, "turn_id": turn}),
        },
        {(session, turn)} if allowed is None else allowed,
        {} if seen is None else seen,
    )


@pytest.mark.asyncio
async def test_index_authorization_and_actually_opened_evidence(harness):
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        seen = {}
        assert (await open_turn(summarizer, allowed=set(), seen=seen))["content"] == "unavailable"
        evidence = [summary_evidence("old", "old-1", learner_quote=QUOTE)]
        assert summarizer._evidence(evidence, seen, counterexample=False) == []
        reply = await open_turn(summarizer, seen=seen)
        assert f"<student>{QUOTE}</student>" in reply["content"]
        assert "<tutor>Private tutor answer 1</tutor>" in reply["content"]
        assert (
            summarizer._evidence(evidence, seen, counterexample=False)[0]["learner_quote"] == QUOTE
        )


@pytest.mark.parametrize(
    "failure", ["recycled", "deleted", "turn_revoked", "message_revoked", "branch", "rewrite"]
)
@pytest.mark.asyncio
async def test_open_rechecks_sources_even_when_previously_seen(harness, failure):
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        seen = {}
        assert (await open_turn(summarizer, seen=seen))["content"] != "unavailable"
        opened = dict(seen)
        sessions = get_session_store()
        messages = await sessions.get_messages("old")
        if failure in {"recycled", "deleted"}:
            with sessions._connect() as conn:
                if failure == "recycled":
                    conn.execute("UPDATE sessions SET deleted_at=? WHERE id='old'", (NOW,))
                else:
                    conn.execute("DELETE FROM sessions WHERE id='old'")
        elif failure == "rewrite":
            with sessions._connect() as conn:
                conn.execute(
                    "UPDATE messages SET content='Changed synthetic source' WHERE id=?",
                    (messages[0]["id"],),
                )
        elif failure == "branch":
            await sessions.begin_turn("old", "tm_mastery", turn_id="replacement-b")
            await sessions.add_message(
                "old",
                "assistant",
                "New synthetic reply",
                metadata={"turn_id": "replacement-b"},
                parent_message_id=messages[0]["id"],
            )
            await sessions.transition_turn("replacement-b", "completed")
        else:
            with harness.store._db.transaction() as conn:
                TeachingRepository(conn).revoke_points(
                    user_id="student-a",
                    workspace_id="",
                    session_id="old",
                    turn_ids=["old-1"] if failure == "turn_revoked" else [],
                    message_ids=[str(messages[0]["id"])] if failure == "message_revoked" else [],
                    now=NOW,
                )
        assert (await open_turn(summarizer, seen=seen))["content"] == "unavailable"
        assert seen == opened
        if failure == "branch":
            reply = await open_turn(summarizer, turn="replacement-b")
            assert f"<student>{QUOTE}</student>" in reply["content"]
            assert "<tutor>New synthetic reply</tutor>" in reply["content"]
            assert (await request(harness, "c1"))["detail"]["turns"][0]["learner_quote"] == QUOTE


@pytest.mark.parametrize("method", ["get_session_summaries", "get_messages", "get_turn"])
@pytest.mark.asyncio
async def test_source_exceptions_become_unavailable_without_private_logs(
    harness, monkeypatch, caplog, method
):
    def fail(*args, **kwargs):
        raise RuntimeError("SYNTHETIC-PRIVATE-SOURCE")

    monkeypatch.setattr(SQLiteSessionReader, method, fail)
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        assert (await open_turn(summarizer))["content"] == "unavailable"
    assert "SYNTHETIC-PRIVATE-SOURCE" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_file", [False, True], ids=["io_error", "missing_file"])
async def test_temporary_tool_failure_retains_complete_opened_history(harness, missing_file):
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        seen = {}
        assert QUOTE in (await open_turn(summarizer, seen=seen))["content"]
        opened = dict(seen)
        with unavailable_session_database(get_session_store(), missing_file=missing_file):
            assert (await open_turn(summarizer, seen=seen))["content"] == "unavailable"
            assert seen == opened
        assert QUOTE in (await open_turn(summarizer, seen=seen))["content"]
        assert seen == opened


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get_messages_for_context", "get_messages", "get_turn"])
async def test_tool_source_file_disappears_after_summary_is_unavailable(
    harness, monkeypatch, method
):
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        seen = {}
        assert QUOTE in (await open_turn(summarizer, seen=seen))["content"]
        opened = dict(seen)
        outage = unavailable_session_database(get_session_store(), missing_file=True)
        original = getattr(SQLiteSessionReader, method)
        state = {"entered": False}

        def read(reader, *args, **kwargs):
            if not state["entered"]:
                outage.__enter__()
                state["entered"] = True
            return original(reader, *args, **kwargs)

        monkeypatch.setattr(SQLiteSessionReader, method, read)
        try:
            assert (await open_turn(summarizer, seen=seen))["content"] == "unavailable"
            assert state["entered"] and seen == opened
        finally:
            if state["entered"]:
                outage.__exit__(None, None, None)
        assert QUOTE in (await open_turn(summarizer, seen=seen))["content"]
        assert seen == opened


@pytest.mark.asyncio
async def test_foreign_sources_and_foreign_summary_identity_are_unavailable(harness):
    with InternalUserScope("student-b", ""):
        sessions = get_session_store()
        await sessions.create_session(session_id="foreign-only")
        await sessions.begin_turn("foreign-only", "tm_mastery", turn_id="foreign-turn")
        await sessions.add_message(
            "foreign-only", "user", "Foreign private question", metadata={"turn_id": "foreign-turn"}
        )
        await sessions.add_message(
            "foreign-only",
            "assistant",
            "Foreign private reply",
            metadata={"turn_id": "foreign-turn"},
        )
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        assert (await open_turn(summarizer))["content"] == "unavailable"
    with InternalUserScope("student-a", ""):
        assert (await open_turn(summarizer, session="foreign-only", turn="foreign-turn"))[
            "content"
        ] == "unavailable"


@pytest.mark.asyncio
async def test_committed_replace_answer_before_new_answer_and_academic_delivery(harness):
    with InternalUserScope("student-a", ""):
        summarizer = TraitSummarizer(harness.store._db, user_id="student-a")
        seen = {}
        assert QUOTE in (await open_turn(summarizer, seen=seen))["content"]
        opened = dict(seen)
        sessions = get_session_store()
        messages = await sessions.get_messages("old")
        question, answer = messages[:2]
        # Regenerate the last answer: no later descendant can hide the reused question.
        with sessions._connect() as conn:
            conn.execute("DELETE FROM messages WHERE session_id='old' AND id>?", (answer["id"],))
        await sessions.begin_turn("old", "tm_mastery", turn_id="replacement-b")
        change = voided_event(
            sessions.deletions.scope,
            "old",
            turn_ids=("old-1",),
            message_ids=(str(answer["id"]),),
            replacement_turn_id="replacement-b",
        )
        sessions.apply_turn_void(
            change,
            TranscriptMutation(
                "replace_answer", str(answer["id"]), (str(answer["id"]),), str(question["id"])
            ),
        )
        # Stop at the real committed owner mutation, before academic outbox delivery.
        surviving = await sessions.get_messages("old")
        assert question["id"] in {row["id"] for row in surviving}
        assert answer["id"] not in {row["id"] for row in surviving}
        context = await sessions.get_messages_for_context("old")
        assert [(row["id"], row["role"]) for row in context] == [(question["id"], "user")]
        assert (await sessions.get_turn("old-1"))["status"] == "completed"
        assert not any(
            (row.get("metadata") or {}).get("turn_id") == "replacement-b" for row in surviving
        )
        with harness.store._db.connect() as conn:
            assert not TeachingRepository(conn).point_revoked(
                "student-a", "", "old", "old-1", str(answer["id"])
            )
        assert (await open_turn(summarizer, seen=seen))["content"] == "unavailable"
        assert seen == opened
    conditions = (await request(harness))["detail"]["conditions"]
    assert conditions[0]["attainment"] == "no_evidence"
    assert conditions[0]["evidence"] == []
    assert await request(harness, "t1") == NOT_FOUND
    assert QUOTE not in str((await request(harness, "c1"))["detail"]["turns"])
    with InternalUserScope("student-a", ""):
        await sessions.add_message(
            "old",
            "assistant",
            "Replacement answer",
            metadata={"turn_id": "replacement-b"},
            parent_message_id=question["id"],
        )
        await sessions.transition_turn("replacement-b", "completed")
        assert (await open_turn(summarizer))["content"] == "unavailable"
        replacement = (await open_turn(summarizer, turn="replacement-b"))["content"]
        assert f"<student>{QUOTE}</student>" in replacement
        assert "<tutor>Replacement answer</tutor>" in replacement
    assert QUOTE in str((await request(harness, "c1"))["detail"]["turns"])
    assert await request(harness, "t1") == NOT_FOUND


@pytest.mark.parametrize("role", ["user", "assistant"])
@pytest.mark.asyncio
async def test_legacy_message_receipt_blocks_only_revoked_group(harness, role):
    from deeptutor.learning.turn_record_repository import TurnRecordRef

    with InternalUserScope("student-a", ""):
        sessions = get_session_store()
        await sessions.create_session(session_id="legacy")
        await sessions.add_message("legacy", "user", "Revocable legacy question")
        await sessions.add_message("legacy", "assistant", "Legacy answer")
        await sessions.add_message("legacy", "user", "Live legacy question")
        await sessions.add_message("legacy", "assistant", "Live legacy answer")
        messages = await sessions.get_messages("legacy")
    register(
        harness.store,
        [
            TurnRecordRef(ref="c1", kind="conversation", source_session_id="legacy"),
        ],
    )
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert [row["learner_quote"] for row in rows] == [
        "Revocable legacy question",
        "Live legacy question",
    ]
    with harness.store._db.transaction() as conn:
        TeachingRepository(conn).revoke_points(
            user_id="student-a",
            workspace_id="",
            session_id="legacy",
            message_ids=[str(messages[0 if role == "user" else 1]["id"])],
            now=NOW,
        )
    rows = (await request(harness, "c1"))["detail"]["turns"]
    assert [row["learner_quote"] for row in rows] == ["Live legacy question"]
