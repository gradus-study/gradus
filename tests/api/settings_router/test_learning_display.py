# Modified by the Gradus project, 2026.
"""Text size and line spacing of the learning pages."""

from __future__ import annotations

import json

import pytest

from deeptutor.services.settings.interface_settings import get_ui_settings

pytestmark = pytest.mark.no_account


@pytest.mark.parametrize(
    ("field", "value"),
    [
        *(("content_font_scale", value) for value in (None, True, 100.0, "150", 80, 200, {}, [])),
        *(("content_line_spacing", value) for value in (None, 1.5, "wide", True, {})),
    ],
)
def test_unsupported_size_or_spacing_is_refused_and_not_saved(
    student, interface_file, field, value
):
    response = student.put("/api/settings/ui", json={field: value})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"][:2] == ["body", field]
    assert not interface_file.exists()


def test_display_choices_survive_changes_to_other_settings(student, interface_file, as_user):
    """An old client that knows nothing of these fields must not reset them."""
    interface_file.write_text(
        json.dumps({"language": "zh", "unrelated": {"keep": True}}), encoding="utf-8"
    )
    assert student.get("/api/settings/display").json() == {
        "content_font_scale": 100,
        "content_line_spacing": "normal",
    }

    student.put(
        "/api/settings/ui", json={"content_font_scale": 150, "content_line_spacing": "relaxed"}
    )
    assert student.get("/api/settings/display").json() == {
        "content_font_scale": 150,
        "content_line_spacing": "relaxed",
    }
    student.put("/api/settings/ui", json={"theme": "system"})
    student.put("/api/settings/ui", json={"content_line_spacing": "compact"})

    assert json.loads(interface_file.read_text(encoding="utf-8")) == {
        "language": "zh",
        "unrelated": {"keep": True},
        "theme": "system",
        "content_font_scale": 150,
        "content_line_spacing": "compact",
    }
    with as_user("alice"):
        assert get_ui_settings()["content_font_scale"] == 150


def test_returning_to_the_normal_size_and_spacing_is_saved(student, interface_file):
    interface_file.write_text(
        json.dumps({"content_font_scale": 150, "content_line_spacing": "relaxed"}), encoding="utf-8"
    )
    normal = {"content_font_scale": 100, "content_line_spacing": "normal"}

    student.put("/api/settings/ui", json=normal)

    assert json.loads(interface_file.read_text(encoding="utf-8")) == normal
    assert student.get("/api/settings/display").json() == normal


@pytest.mark.parametrize(
    "saved",
    [
        {},
        {"content_font_scale": "150", "content_line_spacing": "bad"},
        {"content_font_scale": True, "content_line_spacing": None},
        {"content_font_scale": 999, "content_line_spacing": []},
    ],
)
def test_missing_or_damaged_values_read_as_the_defaults(student, interface_file, as_user, saved):
    interface_file.write_text(json.dumps(saved), encoding="utf-8")
    default = {"content_font_scale": 100, "content_line_spacing": "normal"}

    assert student.get("/api/settings/display").json() == default
    page = student.get("/api/settings").json()["ui"]
    with as_user("alice"):
        service = get_ui_settings()
    for settings in (page, service):
        assert {field: settings[field] for field in default} == default


def test_display_settings_need_a_valid_sign_in(visitor, student, interface_file):
    interface_file.write_text(
        json.dumps({"content_font_scale": 125, "sidebar_description": "private"}), encoding="utf-8"
    )
    forged = {"Authorization": "Bearer invalid-display-token"}

    assert visitor.get("/api/settings/display").status_code == 401
    assert visitor.get("/api/settings/display", headers=forged).status_code == 401
    response = student.get("/api/settings/display")
    assert response.status_code == 200
    assert response.json() == {"content_font_scale": 125, "content_line_spacing": "normal"}
