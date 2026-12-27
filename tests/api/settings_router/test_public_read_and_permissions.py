# Modified by the Gradus project, 2026.
"""What visitors, students and administrators may read and change in the settings."""

from __future__ import annotations

import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers.settings import router

pytestmark = pytest.mark.no_account

DEPLOYMENT = {
    "theme": "dark",
    "language": "ja",
    "enabled_optional_tools": ["rag", "web_search"],
    "chat_response_timeout": 900,
}


def test_sign_in_page_reads_its_language_before_anyone_signed_in(visitor, admin):
    response = visitor.get("/api/settings/ui", headers={"Accept-Language": "zh-CN"})

    assert response.status_code == 200
    assert response.json()["language"] == "zh"


def test_visitor_gets_the_browser_language_and_nothing_about_the_deployment(
    visitor, admin_settings, as_user
):
    """An administrator's saved interface cannot affect an anonymous request."""
    (admin_settings / "interface.json").write_text(json.dumps(DEPLOYMENT), encoding="utf-8")

    with as_user("boss", role="admin"):
        response = visitor.get("/api/settings/ui", headers={"Accept-Language": "zh-CN"})

    assert response.status_code == 200
    assert response.json() == {
        "theme": "system",
        "language": "zh",
        "response_language": "zh",
        "authenticated": False,
        "language_configured": False,
    }


def test_visitor_without_accept_language_gets_product_language_and_system_theme(
    visitor, admin_settings
):
    (admin_settings / "interface.json").write_text(json.dumps(DEPLOYMENT), encoding="utf-8")

    response = visitor.get("/api/settings/ui")

    assert response.status_code == 200
    assert response.json() == {
        "theme": "system",
        "language": "en",
        "response_language": "en",
        "authenticated": False,
        "language_configured": False,
    }


def test_public_read_tells_an_account_only_its_theme_and_languages(admin, admin_settings):
    (admin_settings / "interface.json").write_text(json.dumps(DEPLOYMENT), encoding="utf-8")

    assert admin.get("/api/settings/ui").json() == {
        "theme": "dark",
        "language": "ja",
        "response_language": "ja",
        "authenticated": True,
        "language_configured": True,
    }
    private = admin.get("/api/settings").json()["ui"]
    assert private["chat_response_timeout"] == 900
    assert private["enabled_optional_tools"] == ["web_search"]
    assert "sidebar_nav_order" in private


def test_protected_router_has_no_second_public_read():
    """A copy behind the sign-in check would answer 401 wherever it is mounted first."""
    app = FastAPI()
    app.include_router(router, prefix="/api/settings")

    response = TestClient(app).get("/api/settings/ui")

    assert response.status_code == 405
    assert response.headers["allow"] == "PUT"


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "", None),
        ("GET", "/catalog", None),
        ("GET", "/llm-options", None),
        ("GET", "/network", None),
        ("GET", "/chat-attachments", None),
        ("PUT", "/ui", {"theme": "light"}),
        ("PUT", "/theme", {"theme": "light"}),
        ("PUT", "/catalog", {"catalog": {}}),
    ],
)
def test_visitor_reaches_nothing_else(visitor, admin_settings, method, path, body):
    response = visitor.request(method, f"/api/settings{path}", json=body)

    assert response.status_code == 401
    assert response.json() == {"detail": "Not authenticated"}
    assert not (admin_settings / "interface.json").exists()


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/catalog", None),
        ("PUT", "/catalog", {"catalog": {"version": 1}}),
        ("POST", "/apply/service", {"service": "llm", "config": {"profiles": []}}),
        ("POST", "/apply/provider", {"service": "llm", "profile": {"id": "llm-profile"}}),
        ("POST", "/apply/registry", {"kind": "model", "delete": True}),
        ("POST", "/tour/complete", {"catalog": {"version": 1}}),
        ("POST", "/fetch-models", {"base_url": "http://x.example/v1"}),
        ("GET", "/network", None),
        ("PUT", "/network", {"backend_port": 8101, "frontend_port": 3882}),
        (
            "PUT",
            "/chat-attachments",
            {
                "max_file_mb": 100,
                "max_total_mb": 200,
                "max_chars_per_doc": 400_000,
                "max_chars_total": 300_000,
            },
        ),
    ],
)
def test_student_cannot_manage_the_deployment(
    student, catalog_file, provider_network, method, path, body
):
    before = {file.name: file.read_bytes() for file in catalog_file.parent.iterdir()}

    response = student.request(method, f"/api/settings{path}", json=body)

    assert response.status_code == 403
    assert response.json() == {"detail": "Model configuration is managed by an administrator."}
    after = {file.name: file.read_bytes() for file in catalog_file.parent.iterdir()}
    assert after == before
    assert provider_network.requests == []


def test_student_sees_only_personal_settings(student, catalog_file):
    response = student.get("/api/settings")

    assert set(response.json()) == {"ui"}
    assert "old-llm" not in response.text
