"""Shared fixtures of the tm-service adapter tests."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import pytest


@pytest.fixture
def no_turn_attachments(monkeypatch: pytest.MonkeyPatch) -> None:
    """For turns made up by a test: they have no saved message to look files up from."""

    async def nothing_sent(_turn_id: str) -> list[object]:
        return []

    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.capability.collect_turn_attachments", nothing_sent
    )
