"""Default-persona preference: per user, one slug, never fatal."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from deeptutor.services.settings import persona_default


class _FakePathService:
    def __init__(self, root: Path) -> None:
        self._root = root

    def get_settings_file(self, name: str) -> Path:
        return self._root / f"{name}.json"


@pytest.fixture(autouse=True)
def scoped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(persona_default, "get_path_service", lambda: _FakePathService(tmp_path))
    return tmp_path


def test_no_file_means_no_default() -> None:
    assert persona_default.persona_default_settings.get() == {
        "version": 1,
        "default_persona": "",
    }
    assert persona_default.persona_default_settings.default_persona() == ""


def test_round_trip_and_clear(scoped: Path) -> None:
    saved = persona_default.persona_default_settings.save("persona-1a2b3c4d5e")

    assert saved["default_persona"] == "persona-1a2b3c4d5e"
    assert (
        json.loads((scoped / "persona.json").read_text(encoding="utf-8"))["default_persona"]
        == "persona-1a2b3c4d5e"
    )
    assert persona_default.persona_default_settings.default_persona() == "persona-1a2b3c4d5e"

    persona_default.persona_default_settings.save("")
    assert persona_default.persona_default_settings.default_persona() == ""


def test_a_corrupt_file_falls_back_to_no_default(scoped: Path) -> None:
    (scoped / "persona.json").write_text("{not json", encoding="utf-8")

    assert persona_default.persona_default_settings.default_persona() == ""
