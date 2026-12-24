"""Fixtures for the course topic tests. Reuses the course identity harness by import (read-only)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.course_identity.harness import CourseEnv, build_env


@pytest.fixture
def course_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[CourseEnv]:
    """A fresh, empty course world: temp LearningStore and the course REST client."""
    yield build_env(monkeypatch, tmp_path)
