# Modified by the Gradus project, 2026.
"""M1 regression — interface_settings.py must resolve per-user, not at import."""

from __future__ import annotations

import json

import httpx
import pytest

from deeptutor.api.routers.auth import optional_auth
from deeptutor.multi_user.context import reset_current_user, set_current_user
from deeptutor.services.settings.interface_settings import (
    DEFAULT_UI_SETTINGS,
    get_response_language,
    get_ui_language,
    get_ui_settings,
    has_explicit_language_preference,
    language_defaults_from_request,
    preferred_languages_for_locale,
    reset_request_accept_language,
    resolve_languages,
    set_request_accept_language,
)


def test_get_ui_language_reads_per_user_interface_json(mu_isolated_root, as_user):
    # Admin's interface.json says English…
    admin_settings = mu_isolated_root / "data" / "user" / "settings" / "interface.json"
    admin_settings.parent.mkdir(parents=True, exist_ok=True)
    admin_settings.write_text(json.dumps({"theme": "light", "language": "en"}))

    # …while alice has chosen Chinese in her own scope.
    alice_settings = (
        mu_isolated_root / "data" / "users" / "u_alice" / "user" / "settings" / "interface.json"
    )
    alice_settings.parent.mkdir(parents=True, exist_ok=True)
    alice_settings.write_text(json.dumps({"theme": "dark", "language": "zh"}))

    with as_user("u_admin", role="admin"):
        assert get_ui_language() == "en"
        assert get_ui_settings()["theme"] == "light"

    with as_user("u_alice", role="user"):
        assert get_ui_language() == "zh"
        assert get_ui_settings()["theme"] == "dark"


def test_unreadable_interface_json_falls_back_to_defaults(mu_isolated_root, as_user):
    alice_settings = (
        mu_isolated_root / "data" / "users" / "u_alice" / "user" / "settings" / "interface.json"
    )
    alice_settings.parent.mkdir(parents=True, exist_ok=True)
    alice_settings.write_text("{not json", encoding="utf-8")

    with as_user("u_alice", role="user"):
        settings = get_ui_settings(accept_language="en-US")

    assert settings == {**DEFAULT_UI_SETTINGS, **language_defaults_from_request("en-US")}


def test_get_ui_language_defaults_when_no_file(mu_isolated_root, as_user):
    with as_user("u_alice", role="user"):
        # Bob has nothing on disk yet — falls back to the default "en".
        assert get_ui_language() == "en"


def test_response_language_is_scoped_independently_per_user(mu_isolated_root, as_user):
    admin_settings = mu_isolated_root / "data" / "user" / "settings" / "interface.json"
    admin_settings.parent.mkdir(parents=True, exist_ok=True)
    admin_settings.write_text(json.dumps({"language": "en", "response_language": "zh"}))

    alice_settings = (
        mu_isolated_root / "data" / "users" / "u_alice" / "user" / "settings" / "interface.json"
    )
    alice_settings.parent.mkdir(parents=True, exist_ok=True)
    alice_settings.write_text(json.dumps({"language": "zh", "response_language": "en"}))

    with as_user("u_admin", role="admin"):
        assert get_ui_language() == "en"
        assert get_response_language() == "zh"

    with as_user("u_alice", role="user"):
        assert get_ui_language() == "zh"
        assert get_response_language() == "en"


def test_response_language_normalizes_supported_labels_and_variants():
    assert (
        resolve_languages({"language": "en", "response_language": "japanese"})["response_language"]
        == "ja"
    )
    assert (
        resolve_languages({"language": "en", "response_language": "zh-cn"})["response_language"]
        == "zh"
    )
    assert (
        resolve_languages({"language": "en", "response_language": "pt-BR"})["response_language"]
        == "pt"
    )
    assert resolve_languages({"response_language": "ja-JP"})["response_language"] == "ja"
    assert resolve_languages({"response_language": "zh-TW"})["response_language"] == "zh-tw"
    assert resolve_languages({"response_language": "ms-MY"})["response_language"] == "ms"
    assert resolve_languages({"response_language": "Malay"})["response_language"] == "ms"
    assert resolve_languages({"response_language": "vi-VN"})["response_language"] == "vi"
    assert resolve_languages({"response_language": "Vietnamese"})["response_language"] == "vi"
    assert resolve_languages({"language": "ja", "response_language": "en"}) == {
        "language": "ja",
        "response_language": "en",
    }


def test_response_language_falls_back_when_unsupported():
    assert resolve_languages({"language": "zh", "response_language": "klingon"}) == {
        "language": "zh",
        "response_language": "zh",
    }


def test_locale_defaults_match_the_product_language_rule() -> None:
    assert preferred_languages_for_locale("zh-CN") == {
        "language": "zh",
        "response_language": "zh",
    }
    assert preferred_languages_for_locale("zh-TW") == {
        "language": "zh",
        "response_language": "zh",
    }
    assert preferred_languages_for_locale("en-US") == {
        "language": "en",
        "response_language": "en",
    }
    assert preferred_languages_for_locale("ja-JP") == {
        "language": "ja",
        "response_language": "ja",
    }
    assert preferred_languages_for_locale("ko-KR") is None
    assert language_defaults_from_request("ko-KR, ja;q=0.8, en;q=0.5") == {
        "language": "ja",
        "response_language": "ja",
    }
    assert language_defaults_from_request("ko-KR, es;q=0.9") == {
        "language": "en",
        "response_language": "en",
    }
    assert language_defaults_from_request("") == {
        "language": "en",
        "response_language": "en",
    }


def test_imported_account_without_settings_follows_accept_language(
    mu_isolated_root, as_user
) -> None:
    with as_user("u_imported", role="user"):
        chinese = get_ui_settings(accept_language="zh-CN")
        assert chinese["language"] == "zh"
        assert chinese["response_language"] == "zh"

        traditional = get_ui_settings(accept_language="zh-TW")
        assert traditional["language"] == "zh"
        assert traditional["response_language"] == "zh"

        english = get_ui_settings(accept_language="en-US")
        assert english["language"] == "en"
        assert english["response_language"] == "en"

        japanese = get_ui_settings(accept_language="ja-JP")
        assert japanese["language"] == "ja"
        assert japanese["response_language"] == "ja"

        unsupported = get_ui_settings(accept_language="ko-KR")
        assert unsupported["language"] == "en"
        assert unsupported["response_language"] == "en"


def test_request_accept_language_context_drives_turn_language_reads(
    mu_isolated_root, as_user
) -> None:
    with as_user("u_imported", role="user"):
        token = set_request_accept_language("ko-KR, ja;q=0.8, en;q=0.5")
        try:
            assert get_ui_language() == "ja"
            assert get_response_language() == "ja"
        finally:
            reset_request_accept_language(token)


def test_locale_defaults_ignore_the_legacy_chinese_fallback() -> None:
    """A locale with no shipped bundle must not silently become Chinese."""
    assert preferred_languages_for_locale("ko-KR") is None
    assert language_defaults_from_request("es-ES, it;q=0.8") == {
        "language": "en",
        "response_language": "en",
    }


@pytest.mark.asyncio
async def test_websocket_upgrade_accept_language_drives_turn_language_reads(
    mu_isolated_root, monkeypatch, make_user
) -> None:
    """The HTTP middleware never runs for a websocket scope.

    A browser that has just logged in may submit its first turn before the
    bootstrap ``PUT /api/settings/ui`` lands, so the socket has to install the
    upgrade request's ``Accept-Language`` itself.
    """
    from deeptutor.api.routers import auth as auth_router
    from deeptutor.multi_user.context import reset_current_user

    class _FakeWebSocket:
        def __init__(self, accept_language: str) -> None:
            self.headers = {
                "accept-language": accept_language,
                "origin": "http://localhost:3000",
            }
            self.query_params: dict[str, str] = {"token": "language-token"}
            self.cookies: dict[str, str] = {}

    monkeypatch.setattr(auth_router, "_install_request_workspace", lambda _ws: None)
    from deeptutor.services.auth import TokenPayload

    user = make_user("language-user")
    monkeypatch.setattr(
        auth_router,
        "decode_token",
        lambda _token: TokenPayload(user_id=user.id, username=user.username, role="user"),
    )

    user_token = await auth_router.ws_require_auth(_FakeWebSocket("zh-TW, en;q=0.8"))
    assert user_token is not auth_router.ws_auth_failed
    try:
        assert get_ui_language() == "zh"
        assert get_response_language() == "zh"
    finally:
        reset_current_user(user_token)
        # The socket task owns this context; reset anyway so a shared test
        # context cannot leak this locale into a later test.
        set_request_accept_language(None)


def test_existing_language_choice_is_not_replaced_by_accept_language(
    mu_isolated_root, as_user
) -> None:
    alice_settings = (
        mu_isolated_root / "data" / "users" / "u_alice" / "user" / "settings" / "interface.json"
    )
    alice_settings.parent.mkdir(parents=True, exist_ok=True)
    alice_settings.write_text(
        json.dumps({"language": "en", "response_language": "fr"}),
        encoding="utf-8",
    )

    with as_user("u_alice", role="user"):
        settings = get_ui_settings(accept_language="zh-TW")

    assert settings["language"] == "en"
    assert settings["response_language"] == "fr"


def test_only_a_language_value_counts_as_configured() -> None:
    assert has_explicit_language_preference({}) is False
    assert has_explicit_language_preference({"theme": "dark"}) is False
    assert has_explicit_language_preference({"language": ""}) is False
    assert has_explicit_language_preference({"language": "en"}) is True
    assert has_explicit_language_preference({"response_language": "zh"}) is True


@pytest.mark.asyncio
async def test_public_ui_http_bootstraps_an_imported_account_from_accept_language(
    mu_isolated_root, make_user
) -> None:
    from fastapi import FastAPI

    from deeptutor.api.routers import settings as settings_router
    from deeptutor.services.settings.interface_settings import update_ui_settings

    user = make_user("u_imported", role="user", username="imported")

    async def install_user():
        token = set_current_user(user)
        try:
            yield object()
        finally:
            reset_current_user(token)

    app = FastAPI()
    app.include_router(settings_router.public_router, prefix="/api/settings")
    app.dependency_overrides[optional_auth] = install_user

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        unconfigured = await client.get(
            "/api/settings/ui",
            headers={"Accept-Language": "zh-TW"},
        )
        assert unconfigured.status_code == 200
        assert unconfigured.json()["authenticated"] is True
        assert unconfigured.json()["language_configured"] is False
        assert unconfigured.json()["language"] == "zh"
        assert unconfigured.json()["response_language"] == "zh"

        token = set_current_user(user)
        try:
            update_ui_settings({"language": "en", "response_language": "fr"})
        finally:
            reset_current_user(token)

        configured = await client.get(
            "/api/settings/ui",
            headers={"Accept-Language": "zh-TW"},
        )

    assert configured.json()["language_configured"] is True
    assert configured.json()["language"] == "en"
    assert configured.json()["response_language"] == "fr"


def test_learning_display_uses_existing_user_and_shared_admin_scopes(mu_isolated_root, as_user):
    """Normal users are isolated; admin identities retain the existing shared scope."""
    from deeptutor.api.routers.settings import load_ui_settings
    from deeptutor.services.settings.interface_settings import update_ui_settings

    with as_user("u_alice"):
        update_ui_settings({"content_font_scale": 150, "content_line_spacing": "relaxed"})
    with as_user("u_bob"):
        assert get_ui_settings()["content_font_scale"] == 100
        update_ui_settings({"content_font_scale": 90, "content_line_spacing": "compact"})
    with as_user("u_admin", role="admin"):
        update_ui_settings({"content_font_scale": 125, "content_line_spacing": "normal"})
    for uid, role, scale, spacing in [
        ("u_alice", "user", 150, "relaxed"),
        ("u_bob", "user", 90, "compact"),
        ("u_admin", "admin", 125, "normal"),
        ("u_other_admin", "admin", 125, "normal"),
    ]:
        with as_user(uid, role=role):
            for settings in (get_ui_settings(), load_ui_settings()):
                assert settings["content_font_scale"] == scale
                assert settings["content_line_spacing"] == spacing
