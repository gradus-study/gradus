"""Every conversation-deletion path runs the mastery/course cleanup (detach_session)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

import pytest

from tests.services.session.test_conversation_cleanup import _Sessions
from tests.services.session.test_conversation_cleanup import effects as effects


@pytest.fixture
def detached(effects) -> list[str]:
    return effects["detach"]


class FakeSessions(_Sessions):
    def __init__(self, tmp_path) -> None:
        super().__init__(tmp_path)
        self.deleted: list[str] = []

    async def delete_session(self, session_id: str, *, operation="delete") -> bool:
        self.deleted.append(session_id)
        return await super().delete_session(session_id, operation=operation)

    async def list_active_turns(self, _session_id: str) -> list[dict[str, Any]]:
        return []


def test_application_service_delete_detaches(
    monkeypatch: pytest.MonkeyPatch, detached: list[str], tmp_path
) -> None:
    from deeptutor.app.service import TurnApplicationService

    sessions = FakeSessions(tmp_path)
    service = TurnApplicationService.__new__(TurnApplicationService)
    monkeypatch.setattr(service, "_resolve", lambda: (sessions, None), raising=False)
    assert asyncio.run(service.delete_session("s9")) is True
    assert sessions.deleted == ["s9"] and detached == ["s9"]


def test_sessions_router_purge_runs_the_same_cleanup(
    monkeypatch: pytest.MonkeyPatch, detached: list[str], tmp_path
) -> None:
    from deeptutor.api.routers import sessions as sessions_router

    class PurgeStore(FakeSessions):
        async def hard_delete_session(self, _session_id: str) -> bool:
            self.store._create_session_sync(session_id=_session_id)
            self.store._soft_delete_session_sync(_session_id)
            return await self.store.hard_delete_session(_session_id)

    monkeypatch.setattr(sessions_router, "get_session_store", lambda: PurgeStore(tmp_path))

    async def no_attachments(_sid: str) -> None:
        return None

    monkeypatch.setattr(
        sessions_router,
        "get_attachment_store",
        lambda: SimpleNamespace(delete_session=no_attachments),
    )
    monkeypatch.setattr(
        "deeptutor.services.task_board.get_task_board_store",
        lambda **_kw: SimpleNamespace(remove_session=lambda *_a: None),
    )
    result = asyncio.run(sessions_router.purge_session("s10"))
    assert result["purged"] is True and detached == ["s10"]
