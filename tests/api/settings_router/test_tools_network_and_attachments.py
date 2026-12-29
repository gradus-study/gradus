# Modified by the Gradus project, 2026.
"""Tools of the tutor, network addresses and attachment limits, from the form to the saved file."""

from __future__ import annotations

import asyncio
import json

import pytest

from deeptutor.services.config import get_runtime_settings_service
from deeptutor.services.settings.interface_settings import (
    aget_enabled_optional_tools,
    get_enabled_optional_tools,
)

pytestmark = pytest.mark.no_account

MB = 1024 * 1024


@pytest.fixture
def server_settings(admin_settings, monkeypatch):
    """Saved ports and sign-in options, which no variable of this machine overrides."""
    monkeypatch.setenv("DEEPTUTOR_IGNORE_PROCESS_ENV_OVERRIDES", "1")
    service = get_runtime_settings_service()
    service.save_system({"backend_port": 8123, "frontend_port": 3999})
    service.path_for("auth").write_text(
        json.dumps({"cookie_secure": True}),
        encoding="utf-8",
    )
    return admin_settings / "system.json"


def test_chosen_tools_are_the_ones_the_tutor_gets(admin, as_user, admin_settings):
    everything = admin.get("/api/settings").json()["ui"]["enabled_optional_tools"]
    assert sorted(everything) == ["brainstorm", "paper_search", "reason", "web_search"]
    with as_user("boss", role="admin"):
        assert get_enabled_optional_tools() == everything

    for asked, kept in [
        (["web_search", "reason", "web_search"], ["web_search", "reason"]),
        ([], []),
    ]:
        response = admin.put("/api/settings/enabled-tools", json={"enabled_tools": asked})
        assert response.json() == {"enabled_optional_tools": kept}
        saved = json.loads((admin_settings / "interface.json").read_text(encoding="utf-8"))
        assert saved == {"enabled_optional_tools": kept}
        with as_user("boss", role="admin"):
            assert get_enabled_optional_tools() == kept


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (["web_search", "not_a_real_tool"], "not_a_real_tool"),
        (["imagegen", "videogen"], "imagegen"),
        (["read_memory", "write_memory"], "read_memory"),
        ([7], "7"),
        ("web_search", "enabled_optional_tools must be a list"),
        (None, "enabled_optional_tools must be a list"),
    ],
)
def test_invalid_saved_tools_raise_without_rewriting_settings(
    student, interface_file, value, message, as_user
):
    interface_file.write_text(json.dumps({"enabled_optional_tools": value}), encoding="utf-8")
    original = interface_file.read_bytes()
    with pytest.raises(ValueError, match=message):
        student.get("/api/settings")
    with as_user("alice"), pytest.raises(ValueError, match=message):
        get_enabled_optional_tools()
    with as_user("alice"), pytest.raises(ValueError, match=message):
        asyncio.run(aget_enabled_optional_tools())
    assert interface_file.read_bytes() == original


def test_unknown_tool_update_is_rejected_before_writing(admin, admin_settings):
    response = admin.put("/api/settings/enabled-tools", json={"enabled_tools": ["not_a_real_tool"]})
    assert response.status_code == 422
    assert "not_a_real_tool" in response.json()["detail"]
    assert not (admin_settings / "interface.json").exists()


def test_network_addresses_are_cleaned_up_and_saved(admin, server_settings):
    response = admin.put(
        "/api/settings/network",
        json={
            "backend_port": 8101,
            "frontend_port": 3882,
            "public_api_base": " https://api.example.com/deeptutor ",
            "cors_origins": ["app.example.com; https://learn.example.com/path"],
        },
    )

    origins = ["http://app.example.com", "https://learn.example.com"]
    body = response.json()
    assert body["settings"] == {
        "backend_port": 8101,
        "frontend_port": 3882,
        "public_api_base": "https://api.example.com/deeptutor",
        "cors_origins": origins,
    }
    assert body["effective"]["cors_mode"] == "explicit"
    assert body["effective"]["cors_origins"] == origins
    assert body["effective"]["browser_api_base"] == "https://api.example.com/deeptutor"
    assert body["auth"]["cross_site_cookie_ready"] is True
    assert admin.get("/api/settings/network").json() == body
    saved = json.loads(server_settings.read_text(encoding="utf-8"))
    assert (saved["backend_port"], saved["frontend_port"]) == (8101, 3882)
    assert saved["cors_origins"] == origins


def test_attachment_limits_apply_to_students_and_keep_other_settings(
    admin, student, server_settings
):
    initial = student.get("/api/settings/chat-attachments").json()
    assert (initial["settings"]["max_file_mb"], initial["settings"]["max_total_mb"]) == (80, 100)
    assert initial["effective"]["max_file_bytes"] == 80 * MB
    assert initial["effective"]["max_total_bytes"] == 100 * MB
    limits = {
        "max_file_mb": 100,
        "max_total_mb": 200,
        "max_chars_per_doc": 400_000,
        "max_chars_total": 300_000,
    }

    response = admin.put("/api/settings/chat-attachments", json=limits)

    assert response.json()["settings"] == limits
    seen = student.get("/api/settings/chat-attachments").json()
    assert seen["settings"] == limits
    assert seen["effective"]["max_total_bytes"] == 200 * MB
    saved = json.loads(server_settings.read_text(encoding="utf-8"))
    assert (saved["backend_port"], saved["frontend_port"]) == (8123, 3999)
    assert saved["chat_attachment_max_chars_per_doc"] == 400_000
