# Modified by the Gradus project, 2026.
"""Japanese UI locale integration tests."""

from __future__ import annotations

import json
import pathlib
import re
from collections import Counter

import pytest

from deeptutor.core.response_languages import SUPPORTED_RESPONSE_LANGUAGES
from deeptutor.services.config.launch_settings import load_launch_settings
from deeptutor.services.config.settings_spec import get_setting_spec
from deeptutor.services.i18n import messages, t
from deeptutor.services.prompt.language import language_directive, language_label

WEB = pathlib.Path(__file__).resolve().parents[2] / "web"


def _catalog(locale: str) -> dict[str, str]:
    return json.loads((WEB / f"locales/{locale}/app.json").read_text(encoding="utf-8"))


SPELLINGS = ["ja", "JA", " ja ", "jp", "japanese", "Japanese", "ja-JP", "ja_JP"]


@pytest.mark.parametrize("raw", SPELLINGS)
def test_launch_settings_accepts_japanese_spellings(raw: str, tmp_path: pathlib.Path) -> None:
    settings = tmp_path / "data" / "user" / "settings"
    settings.mkdir(parents=True)
    (settings / "interface.json").write_text(json.dumps({"language": raw}), encoding="utf-8")
    assert load_launch_settings(tmp_path).language == "ja"


@pytest.mark.parametrize("raw", SPELLINGS)
def test_backend_messages_accept_japanese_spellings(raw: str) -> None:
    assert t("api.persona_not_found", language=raw, name="test") == (
        "ペルソナが見つかりません：test"
    )


@pytest.mark.parametrize("raw", SPELLINGS)
def test_interface_settings_entry_normalizes_japanese(
    raw: str, tmp_path: pathlib.Path, monkeypatch
):
    from deeptutor.services.path_service import PathService
    from deeptutor.services.settings import interface_settings

    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr(interface_settings, "get_path_service", lambda: paths)
    interface_settings.set_ui_setting("language", raw)
    assert interface_settings.get_ui_settings()["language"] == "ja"


def test_backend_messages_cover_only_the_supported_locales() -> None:
    counts = Counter(key for key, _text in messages())
    assert counts
    assert set(counts.values()) == {3}
    assert {"en", "zh", "ja"} < set(SUPPORTED_RESPONSE_LANGUAGES)
    assert t("api.persona_not_found", language="ja", name="test") == (
        "ペルソナが見つかりません：test"
    )
    assert t("api.content_required", language="unknown") == "content is required"


def test_settings_offers_japanese() -> None:
    assert any(choice.value == "ja" for choice in get_setting_spec("interface.language").choices())


def test_language_directive_names_japanese() -> None:
    assert language_label("ja") == "日本語"
    assert "日本語" in language_directive("ja")


def test_web_locale_covers_every_english_key() -> None:
    en = _catalog("en")
    ja = _catalog("ja")

    # Japanese has no plural forms beyond the English ones, so the key sets match.
    assert set(en) == set(ja)


def test_web_locale_keeps_interpolation_placeholders() -> None:
    en = _catalog("en")
    ja = _catalog("ja")

    pattern = re.compile(r"\{\{[^}]+\}\}")

    mismatches = [
        key
        for key in set(en) & set(ja)
        if set(pattern.findall(en[key])) != set(pattern.findall(ja[key]))
    ]

    assert mismatches == []


def test_every_locale_can_name_japanese() -> None:
    for locale in ("en", "zh", "ja"):
        assert "language.japanese" in _catalog(locale)


def test_frontend_registers_japanese() -> None:
    languages = (WEB / "i18n/languages.ts").read_text(encoding="utf-8")
    assert '{ code: "ja", labelKey: "language.japanese" }' in languages

    init = (WEB / "i18n/init.ts").read_text(encoding="utf-8")
    assert "@/locales/ja/app.json" in init
