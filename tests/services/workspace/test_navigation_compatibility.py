# Modified by the Gradus project, 2026.


"""Navigation reads legacy stores in place; IDs, content and ownership survive."""

from unittest.mock import AsyncMock

import pytest

from deeptutor.api.routers import dashboard
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.workspace.context import current_workspace_id, workspace_context
from tests.services.workspace.test_data_scope import account as account
from tests.services.workspace.test_learning_sources_review import seed_question


@pytest.mark.asyncio
async def test_learning_index_preserves_equal_ids_and_existing_bytes(account):
    other = account.create_workspace("Other")["workspace_id"]
    questions = {}
    for origin in ("", other):
        with workspace_context(origin):
            questions[origin] = await seed_question(origin, f"Question {origin}")
    with workspace_context(other):
        result = await dashboard.get_learning_index()
        assert current_workspace_id() == other
    assert result["failed"] == []
    # Only the request's workspace is read, even when another holds equal ids.
    assert [row["content_workspace_id"] for row in result["sources"]["practice"]] == [other]
    for origin in ("", other):
        with workspace_context(origin):
            current = await get_sqlite_session_store().find_notebook_entry("lesson", "q1")
            assert current == questions[origin]


