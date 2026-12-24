"""Fixtures for the course identity tests. The helpers live in harness.py (see its docstring for A1-A12)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    """A fresh, empty course world: temp LearningStore, session DB, scripted JEV and namer, REST client."""
    env = build_env(monkeypatch, tmp_path)
    from deeptutor.learning.course_binding import CourseBindingService

    # The running-turn guard reads the session's live turns from this store.
    monkeypatch.setattr(
        CourseBindingService, "session_store_provider", staticmethod(lambda: env.turns.store)
    )
    yield env


@pytest.fixture
def tm_stub() -> Iterator[object]:
    """The localhost tm-service NDJSON stub used by tests/adapters (loopback only)."""
    from tests.adapters.tm_service_stub import TmServiceStub

    with TmServiceStub() as server:
        yield server
