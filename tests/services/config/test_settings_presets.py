# Modified by the Gradus project, 2026.
from __future__ import annotations

from deeptutor.services.config.settings_presets import (
    SETTINGS_PRESETS_SCHEMA_VERSION,
    get_settings_preset,
    list_settings_presets,
)


def test_the_settings_preset_catalog_is_stable_and_value_free() -> None:
    presets = list_settings_presets()

    assert [preset["id"] for preset in presets] == [
        "basic_text",
        "local_multimodal",
        "university_study",
    ]
    forbidden = ("api_key", "base_url", "password", "secret", "localhost")
    for preset in presets:
        rendered = repr(preset).lower()
        assert not any(value in rendered for value in forbidden)
    assert all(preset["parser"] for preset in presets)


def test_unknown_presets_are_rejected_without_inventing_a_default() -> None:
    assert get_settings_preset("do-everything") is None
    assert SETTINGS_PRESETS_SCHEMA_VERSION == "deeptutor.settings-presets/v1"
