"""Recent academic indexes over real scoped course and conversation stores."""

from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import sqlite3
import threading

import jsonschema
import pytest

from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.recent_conversations import RecentConversation
from deeptutor.learning.storage import LearningStore
from deeptutor.multi_user.paths import user_context, workspace_context
from deeptutor.services.session.sqlite_store import get_sqlite_session_store


def seed_conversation(sessions, session_id, *, title=None, at=0, deleted_at=None, turns=1):
    sessions._create_session_sync(title=title, session_id=session_id)
    for _ in range(turns):
        sessions._add_message_sync(session_id, "user", "Synthetic question")
        sessions._add_message_sync(session_id, "assistant", "Synthetic reply")
    with sessions._connect() as conn:
        conn.execute(
            "UPDATE sessions SET created_at=?,updated_at=?,deleted_at=? WHERE id=?",
            (at - 86400, at, deleted_at, session_id),
        )


@pytest.mark.asyncio
async def test_recent_pages_fill_five_exclude_current_trash_and_foreign_accounts(make_user):
    student = make_user("index-a")
    foreign = make_user("index-b")
    at = datetime(2026, 5, 6, 0, 30, tzinfo=UTC).timestamp()
    with user_context(foreign), workspace_context():
        courses = CourseStore(LearningStore())
        foreign_course, _, _ = courses.create_course(
            canonical_name="Foreign course", discipline="other", session_id="old-1"
        )
        # Matching conversation IDs must not leak either transcripts or course bindings.
        seed_conversation(
            get_sqlite_session_store(), "old-1", title="Foreign chat", at=at + 100, turns=2
        )
    with user_context(student), workspace_context():
        courses = CourseStore(LearningStore())
        course, _, _ = courses.create_course(
            canonical_name="Synthetic Algebra", discipline="math", session_id="old-1"
        )
        # This binding must not manufacture a conversation from academic records.
        courses.create_course(
            canonical_name="Missing conversation", discipline="other", session_id="missing"
        )
        sessions = get_sqlite_session_store()
        seed_conversation(sessions, "current", at=at + 200)
        seed_conversation(sessions, "trash", at=at + 150, deleted_at=at + 150)
        for i in range(6):
            seed_conversation(sessions, f"empty-{i}", at=at + 50 - i, turns=0)
        for i in range(1, 8):
            seed_conversation(sessions, f"old-{i}", title=f"Synthetic chat {i}", at=at - i)
        before = sessions._get_session_summaries_sync(
            ["current", "trash", *(f"old-{i}" for i in range(1, 8))]
        )
        result = await RecentConversation.read_recent_conversations(current_session_id="current")
        assert [asdict(row) for row in result] == [
            {
                "session_id": f"old-{i}",
                "title": f"Synthetic chat {i}",
                "date": "2026-05-06",
                "course_id": course.course_id if i == 1 else None,
                "course_name": "Synthetic Algebra" if i == 1 else None,
                "turn_count": 1,
            }
            for i in range(1, 6)
        ]
        schema = json.loads(
            (
                Path(__file__).resolve().parents[2] / "contracts/deeptutor.learner_record.v1.json"
            ).read_text()
        )
        for row in result:
            value = asdict(row)
            value.pop("session_id")
            value.pop("course_id")
            jsonschema.validate(
                {"ref": "c1", **value},
                {"$ref": "#/$defs/ConversationSummary", "$defs": schema["$defs"]},
            )
        assert (
            sessions._get_session_summaries_sync(
                ["current", "trash", *(f"old-{i}" for i in range(1, 8))]
            )
            == before
        )
    with user_context(foreign), workspace_context():
        assert [
            asdict(row)
            for row in await RecentConversation.read_recent_conversations(
                current_session_id="unused"
            )
        ] == [
            {
                "session_id": "old-1",
                "title": "Foreign chat",
                "date": "2026-05-06",
                "course_id": foreign_course.course_id,
                "course_name": "Foreign course",
                "turn_count": 2,
            }
        ]


@pytest.mark.asyncio
async def test_recent_empty_and_short_indexes_keep_owner_tie_order(make_user):
    with user_context(make_user("short-index")):
        CourseStore(LearningStore())
        assert (
            await RecentConversation.read_recent_conversations(current_session_id="current") == ()
        )
        sessions = get_sqlite_session_store()
        at = datetime(2026, 5, 5, 23, 59, tzinfo=UTC).timestamp()
        seed_conversation(sessions, "z", title="Last by ID", at=at)
        seed_conversation(sessions, "a", title="First by ID", at=at)
        result = await RecentConversation.read_recent_conversations(current_session_id="unused")
        assert [(row.session_id, row.title, row.date, row.course_name) for row in result] == [
            ("a", "First by ID", "2026-05-05", None),
            ("z", "Last by ID", "2026-05-05", None),
        ]


@pytest.mark.asyncio
async def test_recent_continues_after_excluded_pages_and_handles_missing_fields(
    make_user, monkeypatch
):
    class Reader:
        async def list_sessions(self, *, limit, offset, include_deleted):
            assert limit == 5
            assert include_deleted is False
            pages = {
                0: ({"id": "current"}, {"id": "trash", "deleted_at": 0}),
                2: (
                    {"id": "unbound", "title": "", "created_at": 86400},
                    {"id": "missing-course", "updated_at": 172800},
                ),
            }
            return pages.get(offset, ())

        async def get_messages_for_context(self, session_id):
            return ({"role": "user"},)

        async def get_session_summaries(self, session_ids):
            return tuple(
                {"id": sid, "deleted_at": None, "created_at": 86400 if sid == "unbound" else 172800}
                for sid in session_ids
                if sid != "trash"
            )

    with user_context(make_user("fallback-index")):
        courses = CourseStore(LearningStore())
        courses.create_course(
            canonical_name="Available course", discipline="other", session_id="current"
        )
        loop_thread = threading.get_ident()

        def reader():
            assert threading.get_ident() != loop_thread
            return Reader()

        monkeypatch.setattr("deeptutor.learning.recent_conversations.session_reader", reader)
        # A dangling binding is an academic boundary condition, not a conversation source.
        from deeptutor.learning.service import LearningService

        original = LearningService.session_map

        def dangling(service):
            assert threading.get_ident() != loop_thread
            course_rows, bound = original(service)
            return course_rows, bound | {"missing-course": "absent"}

        monkeypatch.setattr(LearningService, "session_map", dangling)
        result = await RecentConversation.read_recent_conversations(current_session_id="current")
        assert [asdict(row) for row in result] == [
            {
                "session_id": "unbound",
                "title": "Untitled",
                "date": "1970-01-02",
                "course_id": None,
                "course_name": None,
                "turn_count": 1,
            },
            {
                "session_id": "missing-course",
                "title": "Untitled",
                "date": "1970-01-03",
                "course_id": None,
                "course_name": None,
                "turn_count": 1,
            },
        ]


@pytest.mark.asyncio
async def test_recent_turn_count_uses_selected_branch_not_all_messages(make_user):
    with user_context(make_user("branch-index")):
        CourseStore(LearningStore())
        sessions = get_sqlite_session_store()
        seed_conversation(sessions, "branch", turns=1)
        original = sessions._get_messages_sync("branch")
        sessions._add_message_sync("branch", "user", "Abandoned branch question")
        sessions._add_message_sync("branch", "assistant", "Abandoned answer")
        # A newer answer branches from the first question, not the abandoned branch.
        sessions._add_message_sync(
            "branch", "assistant", "Replacement answer", parent_message_id=original[0]["id"]
        )
        sessions._add_message_sync("branch", "user", "")
        sessions._add_message_sync("branch", "assistant", "Synthetic attachment response")
        sessions._create_session_sync(session_id="assistant-only")
        sessions._add_message_sync("assistant-only", "assistant", "No student turn")
        result = await RecentConversation.read_recent_conversations(current_session_id="unused")
        assert [(row.session_id, row.turn_count) for row in result] == [("branch", 2)]


@pytest.mark.asyncio
async def test_real_list_fallback_does_not_leak_recycled_rows(make_user, monkeypatch):
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    with user_context(make_user("fallback-deletion")):
        sessions = get_sqlite_session_store()
        seed_conversation(sessions, "trash", at=30, deleted_at=30)
        seed_conversation(sessions, "live", at=20)

        def broken_list(*_args, **_kwargs):
            raise sqlite3.OperationalError("Synthetic list query failure")

        monkeypatch.setattr(SQLiteSessionStore, "_list_session_summaries_sync", broken_list)
        result = await RecentConversation.read_recent_conversations(current_session_id="current")
        assert [row.session_id for row in result] == ["live"]


@pytest.mark.asyncio
async def test_get_session_fallback_is_not_trusted_and_batch_failure_propagates(
    make_user, monkeypatch
):
    from deeptutor.services.session.ports import session_reader
    from deeptutor.services.session.sqlite_store import SQLiteSessionStore

    with user_context(make_user("fallback-batch-error")):
        sessions = get_sqlite_session_store()
        seed_conversation(sessions, "trash", at=30, deleted_at=30)
        seed_conversation(sessions, "live", at=20)

        def broken_batch(*_args, **_kwargs):
            raise sqlite3.OperationalError("Synthetic summary query failure")

        monkeypatch.setattr(SQLiteSessionStore, "_get_session_summaries_sync", broken_batch)
        reader = session_reader()
        # The old single-row fallback really loses the deletion flag; it cannot authorize display.
        unsafe = await reader.get_session("trash")
        assert unsafe is not None and "deleted_at" not in unsafe
        with pytest.raises(sqlite3.OperationalError, match="summary query failure"):
            await RecentConversation.read_recent_conversations(current_session_id="current")


@pytest.mark.asyncio
async def test_changed_offset_pages_are_deduplicated_and_unknown_liveness_is_hidden(
    make_user,
    monkeypatch,
):
    class Reader:
        reads = []

        async def list_sessions(self, *, offset, **_kwargs):
            return {
                0: tuple({"id": sid} for sid in ("current", "a", "unconfirmed", "gone", "trash")),
                5: tuple({"id": sid} for sid in ("a", "b", "b", "imported_hidden")),
            }.get(offset, ())

        async def get_session_summaries(self, session_ids):
            rows = {
                "a": {"id": "a", "deleted_at": None},
                "b": {"id": "b", "deleted_at": None},
                "unconfirmed": {"id": "unconfirmed"},
                "trash": {"id": "trash", "deleted_at": 0},
                "imported_hidden": {"id": "imported_hidden", "deleted_at": None},
            }
            return tuple(rows[sid] for sid in session_ids if sid in rows)

        async def get_messages_for_context(self, sid):
            self.reads.append(sid)
            return ({"role": "user"},)

    reader = Reader()
    monkeypatch.setattr("deeptutor.learning.recent_conversations.session_reader", lambda: reader)
    with user_context(make_user("moving-pages")):
        result = await RecentConversation.read_recent_conversations(current_session_id="current")
        assert [row.session_id for row in result] == ["a", "b"]
        assert reader.reads == ["a", "b"]


@pytest.mark.asyncio
async def test_absent_learning_database_is_empty_mapping_and_is_not_created(make_user):
    from deeptutor.learning.service import LearningService

    with user_context(make_user("no-learning-db")):
        service = LearningService.for_point_learning_reads()
        path = service._store.db_path
        assert not path.exists()
        assert service.session_map() == ([], {})
        seed_conversation(get_sqlite_session_store(), "live", at=20)
        result = await RecentConversation.read_recent_conversations(current_session_id="current")
        assert [(row.session_id, row.course_name) for row in result] == [("live", None)]
        assert not path.exists()
