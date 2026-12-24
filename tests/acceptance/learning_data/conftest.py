"""Fixtures for the learning data tests. Helpers live in harness.py (assumptions B1-B14)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from deeptutor.multi_user.paths import user_context
from tests.acceptance.course_identity.harness import CourseEnv, build_env


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_user) -> Iterator[CourseEnv]:
    """A fresh course world: temp LearningStore, scripted JEV, turn driver, no external sockets."""
    # Retain the original local harness's admin permissions; model grants are outside these gates.
    user = make_user("student-1", role="admin")
    # Course creation, admission, snapshots and replay must share the learner's identity.
    with user_context(user):
        yield build_env(monkeypatch, tmp_path)
