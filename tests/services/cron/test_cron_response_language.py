"""Scheduled turns read current account settings inside their owner's scope."""

from types import SimpleNamespace

import pytest

from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.multi_user.paths import user_context
from deeptutor.services.cron.executor import execute_job
from deeptutor.services.cron.service import CronJob, CronOwner, CronSchedule
from deeptutor.services.path_service import get_path_service
from deeptutor.services.session import get_sqlite_session_store
from deeptutor.services.settings import interface_settings


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("saved", "expected"),
    [
        ("zh", "zh"),
        ("en", "en"),
        (None, "en"),
    ],
)
async def test_scheduled_reply_uses_owners_current_setting(monkeypatch, make_user, saved, expected):
    async def granted(selection):  # the grant itself: tests/api/test_model_grant.py
        return None

    monkeypatch.setattr(
        "deeptutor.services.model_selection.granted.agranted_llm_selection", granted
    )
    user = make_user("scheduled-student")
    with user_context(user):
        if saved:
            interface_settings.replace_ui_settings({"response_language": saved})
        store = get_sqlite_session_store()
        session = await store.ensure_session(None)
        retired_key = "_".join(("reply", "language", "override"))
        await store.update_session_preferences(session["id"], {retired_key: "en"})
    captured = []

    async def execute(context):
        captured.append((get_path_service().workspace_root, context.language))
        yield StreamEvent(type=StreamEventType.RESULT, source="chat", metadata={"response": "Done"})

    monkeypatch.setattr(
        "deeptutor.runtime.turn_engine.get_turn_engine", lambda: SimpleNamespace(execute=execute)
    )
    job = CronJob(
        id="scheduled",
        name="Reminder",
        message="Make a study plan",
        schedule=CronSchedule(kind="every", every_seconds=60),
        owner=CronOwner(kind="chat", user_id=user.id, session_id=session["id"], language="fr"),
    )
    assert await execute_job(job) == ("ok", None)
    assert captured == [(user.scope.root, expected)]
