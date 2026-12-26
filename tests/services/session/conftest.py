# MIT-licensed project file (not derived from DeepTutor sources).
"""Fixtures for tests that run real turns."""

from __future__ import annotations

import pytest


@pytest.fixture
def turns_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turns run without the model that names a conversation and without installed plugins.

    Every turn looks for plugins among all Python packages of the machine, which takes
    longer than the turn itself.
    """

    async def no_title(**_kwargs):
        return
        yield

    monkeypatch.setattr("deeptutor.services.llm.stream", no_title)
    monkeypatch.setattr("deeptutor.plugins.registry.distributions", lambda: ())
