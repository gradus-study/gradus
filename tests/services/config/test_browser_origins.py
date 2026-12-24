"""The operator origin list reaches the browser-origin allowlist."""

from __future__ import annotations

from deeptutor.services.config.origins import allowed_browser_origins

_SETTINGS = {"frontend_port": 3782, "cors_origin": "", "cors_origins": []}


def test_operator_origins_are_allowed(monkeypatch) -> None:
    monkeypatch.setenv("GRADUS_BROWSER_ORIGINS", "https://gradus.example, http://127.0.0.1:13782/")
    origins = allowed_browser_origins(_SETTINGS)
    assert "https://gradus.example" in origins
    assert "http://127.0.0.1:13782" in origins


def test_unset_operator_origins_keep_the_local_defaults(monkeypatch) -> None:
    monkeypatch.delenv("GRADUS_BROWSER_ORIGINS", raising=False)
    assert allowed_browser_origins(_SETTINGS) == [
        "http://localhost:3782",
        "http://127.0.0.1:3782",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


def test_wildcard_operator_origin_is_dropped(monkeypatch) -> None:
    monkeypatch.setenv("GRADUS_BROWSER_ORIGINS", "*,null,https://gradus.example")
    origins = allowed_browser_origins(_SETTINGS)
    assert "*" not in origins
    assert "null" not in origins
    assert "https://gradus.example" in origins


def test_wildcard_settings_origin_is_dropped(monkeypatch) -> None:
    monkeypatch.delenv("GRADUS_BROWSER_ORIGINS", raising=False)
    settings = {
        "frontend_port": 3782,
        "cors_origin": "*",
        "cors_origins": ["null", "https://a.example"],
    }
    origins = allowed_browser_origins(settings)
    assert "*" not in origins
    assert "null" not in origins
    assert "https://a.example" in origins
