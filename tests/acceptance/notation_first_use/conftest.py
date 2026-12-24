"""Fixtures for the notation first-use gates. Helpers live in harness.py (interfaces G1-G10)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.acceptance.notation_first_use.harness import NotationEnv, build_env


@pytest.fixture
def notation_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[NotationEnv]:
    """A fresh offline world: temp ``mastery.sqlite3``, a course store and no external socket."""
    yield build_env(monkeypatch, tmp_path)
