# Modified by the Gradus project, 2026.
"""Language codes must survive parsing.

``parse_language`` used to be a binary zh/en classifier whose final statement
was ``return "zh"``, so a Japanese book came back with Chinese quizzes — the
prose path normalized the code correctly while quiz, Deep Research and Mastery
Path all ran through this one (issue #712).
"""

from __future__ import annotations

import pytest

from deeptutor.services.config import parse_language
from deeptutor.services.prompt import get_prompt_manager


def _write_prompt_ui(path, label: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'labels:\n  locale: "{label}"\n', encoding="utf-8")


@pytest.mark.parametrize("code", ["ja", "ko", "fr", "de", "es", "ru", "ar", "pt", "it"])
def test_a_requested_language_is_not_rewritten_to_chinese(code: str) -> None:
    assert parse_language(code) == code


@pytest.mark.parametrize("value", ["en", "EN", "English", "english"])
def test_english_aliases_resolve_to_en(value: str) -> None:
    assert parse_language(value) == "en"


@pytest.mark.parametrize("value", ["zh", "ZH", "cn", "Chinese", "chinese"])
def test_chinese_aliases_resolve_to_zh(value: str) -> None:
    assert parse_language(value) == "zh"


def test_regional_codes_keep_their_region() -> None:
    assert parse_language("zh-tw") == "zh-tw"
    assert parse_language("pt-BR") == "pt-br"


@pytest.mark.parametrize("value", [None, "", "   ", 0, 5, ["ja"]])
def test_an_unconfigured_language_still_defaults_to_chinese(value: object) -> None:
    """Deployments that never set a language keep the behaviour they shipped with."""
    assert parse_language(value) == "zh"


def test_prompt_ui_strings_fall_back_to_english_not_chinese(tmp_path, monkeypatch):
    """A language without a UI file uses English labels instead of Chinese ones."""
    manager = get_prompt_manager()
    _write_prompt_ui(tmp_path / "en" / "fixture.yaml", "English")
    _write_prompt_ui(tmp_path / "zh" / "fixture.yaml", "Chinese")
    monkeypatch.setattr(manager, "_candidate_prompt_dirs", lambda _module: [tmp_path])

    assert manager._load_ui_strings_with_fallback("fixture", "fixture", "ja", None) == {
        "labels": {"locale": "English"}
    }
    assert manager._load_ui_strings_with_fallback("fixture", "fixture", "ko", None) == {
        "labels": {"locale": "English"}
    }


def test_prompt_ui_strings_reuse_the_base_locale_for_a_regional_code(tmp_path, monkeypatch):
    manager = get_prompt_manager()
    _write_prompt_ui(tmp_path / "zh" / "fixture.yaml", "Chinese")
    _write_prompt_ui(tmp_path / "en" / "fixture.yaml", "English")
    monkeypatch.setattr(manager, "_candidate_prompt_dirs", lambda _module: [tmp_path])

    assert manager._load_ui_strings_with_fallback("fixture", "fixture", "zh-tw", None) == {
        "labels": {"locale": "Chinese"}
    }


def test_prompt_ui_strings_use_the_requested_shipped_locale(tmp_path, monkeypatch):
    manager = get_prompt_manager()
    _write_prompt_ui(tmp_path / "zh" / "fixture.yaml", "Chinese")
    _write_prompt_ui(tmp_path / "en" / "fixture.yaml", "English")
    monkeypatch.setattr(manager, "_candidate_prompt_dirs", lambda _module: [tmp_path])

    assert manager._load_ui_strings_with_fallback("fixture", "fixture", "zh", None) == {
        "labels": {"locale": "Chinese"}
    }
    assert manager._load_ui_strings_with_fallback("fixture", "fixture", "en", None) == {
        "labels": {"locale": "English"}
    }
