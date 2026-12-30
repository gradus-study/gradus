"""Recent academic indexes over real scoped course and conversation stores."""

from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
import threading

import jsonschema
import pytest

from deeptutor.learning.course_store import CourseStore
from deeptutor.learning.recent_conversations import read_recent_conversations
from deeptutor.learning.storage import LearningStore
from deeptutor.multi_user.paths import user_context
from deeptutor.services.session.sqlite_store import get_sqlite_session_store
from deeptutor.services.workspace import get_content_workspace_service
from deeptutor.services.workspace.context import WorkspaceScope, workspace_context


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
async def test_recent_pages_fill_five_exclude_current_trash_and_foreign_scopes(make_user):
    student = make_user("index-a")
    foreign = make_user("index-b")
    at = datetime(2026, 5, 6, 0, 30, tzinfo=UTC).timestamp()
    with user_context(foreign):
        courses = CourseStore(LearningStore())
        courses.create_course(
            canonical_name="Foreign course", discipline="other", session_id="foreign"
        )
        seed_conversation(get_sqlite_session_store(), "foreign", at=at + 100)
    with user_context(student):
        registered = get_content_workspace_service().create_workspace("Other index")
        binding = get_content_workspace_service().binding_by_id(registered["workspace_id"])
        other_workspace = WorkspaceScope(binding.workspace_id, student.scope.root, binding.root)
        with workspace_context(other_workspace):
            CourseStore(LearningStore()).create_course(
                canonical_name="Other workspace", discipline="other", session_id="workspace-only"
            )
            seed_conversation(get_sqlite_session_store(), "workspace-only", at=at + 100)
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
        result = await read_recent_conversations(current_session_id="current")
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
    with user_context(foreign):
        assert [
            row.session_id for row in await read_recent_conversations(current_session_id="unused")
        ] == ["foreign"]


@pytest.mark.asyncio
async def test_recent_empty_and_short_indexes_keep_owner_tie_order(make_user):
    with user_context(make_user("short-index")):
        CourseStore(LearningStore())
        assert await read_recent_conversations(current_session_id="current") == ()
        sessions = get_sqlite_session_store()
        at = datetime(2026, 5, 5, 23, 59, tzinfo=UTC).timestamp()
        seed_conversation(sessions, "z", title="Last by ID", at=at)
        seed_conversation(sessions, "a", title="First by ID", at=at)
        result = await read_recent_conversations(current_session_id="unused")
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
        result = await read_recent_conversations(current_session_id="current")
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
        result = await read_recent_conversations(current_session_id="unused")
        assert [(row.session_id, row.turn_count) for row in result] == [("branch", 2)]
