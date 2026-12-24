# Modified by the Gradus project, 2026.
"""Session deletion cookies retain the issuance security attributes."""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_logout_sets_secure_for_https(monkeypatch) -> None:
    from deeptutor.api.routers import auth as auth_router

    monkeypatch.setattr(auth_router, "_SECURE", False)

    app = FastAPI()
    app.add_api_route("/logout", auth_router.logout, methods=["POST"])

    with TestClient(app, base_url="https://testserver") as client:
        resp = client.post("/logout")

    assert resp.status_code == 200
    set_cookie = resp.headers.get("set-cookie", "")
    assert "Max-Age=0" in set_cookie
    assert "samesite=lax" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
    assert "httponly" in set_cookie.lower()
    assert "domain=" not in set_cookie.lower()


def test_logout_keeps_secure_when_cookie_secure_disabled(monkeypatch) -> None:
    """Casdoor sessions require Secure even if the obsolete local setting is false."""
    from deeptutor.api.routers import auth as auth_router

    monkeypatch.setattr(auth_router, "_SECURE", False)

    app = FastAPI()
    app.add_api_route("/logout", auth_router.logout, methods=["POST"])

    with TestClient(app) as client:
        resp = client.post("/logout")

    set_cookie = resp.headers.get("set-cookie", "")
    assert "Max-Age=0" in set_cookie
    assert "samesite=lax" in set_cookie.lower()
    assert "secure" in set_cookie.lower()
