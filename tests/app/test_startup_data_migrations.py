# Modified by the Gradus project, 2026.
from __future__ import annotations

import pytest

from deeptutor.app.container import ApplicationContainer


@pytest.mark.asyncio
async def test_startup_data_migrations_run_legacy_chats_then_recovery(monkeypatch) -> None:
    container = object.__new__(ApplicationContainer)
    calls: list[str] = []

    async def migrate_legacy() -> list[dict[str, object]]:
        calls.append("legacy")
        return [{"imported": 2}]

    async def recover(*, deletions_only: bool = False) -> None:
        assert deletions_only
        calls.append("recovery")

    container.migrate_all_legacy_chats = migrate_legacy  # type: ignore[method-assign]
    container.recover_once = recover  # type: ignore[method-assign]
    monkeypatch.setattr(container, "_local_users", lambda: [])

    reports = await container.run_startup_data_migrations()

    assert calls == ["legacy", "recovery"]
    assert reports == {
        "legacy_chat": [{"imported": 2}],
    }
