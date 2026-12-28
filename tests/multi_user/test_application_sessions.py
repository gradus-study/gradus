"""Identity-only JWTs require active account-owned session state at every entry."""

from contextlib import closing
import sqlite3
from types import SimpleNamespace

from fastapi import Depends, FastAPI, WebSocket
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient
from jose import jwt
import pytest
from starlette.websockets import WebSocketDisconnect

from deeptutor.access.account import Unauthenticated
from deeptutor.api.routers import auth as router
from deeptutor.multi_user import application_sessions as sessions
from deeptutor.multi_user import identity
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services import auth

ORIGIN = "https://app.example"
NOW = 4_100_000_000


@pytest.fixture
def account(make_user, monkeypatch):
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(sessions, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setenv("CORS_ORIGIN", ORIGIN)
    monkeypatch.setenv("CORS_ORIGINS", "")
    return make_user("session-user", username="alice")


@pytest.fixture
def client(account):
    app = FastAPI()
    app.include_router(router.router, prefix="/api/auth")

    @app.api_route("/protected", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def protected(payload=Depends(router.require_auth)):
        return {"user_id": payload.user_id, "username": payload.username, "role": payload.role}

    @app.get("/optional")
    async def optional(payload=Depends(router.optional_auth)):
        return {"authenticated": payload is not None}

    @app.get("/events")
    async def events(_payload=Depends(router.require_auth)):
        return StreamingResponse(iter(["data: protected\n\n"]), media_type="text/event-stream")

    @app.websocket("/socket")
    async def socket(ws: WebSocket):
        user_token = await router.ws_require_auth(ws)
        if user_token is router.ws_auth_failed:
            return
        try:
            await ws.accept()
            await ws.send_text("authenticated")
            await ws.close()
        finally:
            router.reset_current_user(user_token)

    with TestClient(app, base_url=ORIGIN) as result:
        yield result


def _headers(token):
    return {"Authorization": f"Bearer {token}"}


def _claims(token):
    return jwt.get_unverified_claims(token)


def _db():
    return get_admin_path_service().get_application_sessions_db()


def test_identity_only_issue_verify_and_current_account(account):
    token = auth.issue_session(account.id)
    claims = _claims(token)
    assert set(claims) == {"sub", "iss", "aud", "iat", "exp", "jti"}
    assert (claims["sub"], claims["iss"], claims["aud"]) == (account.id, "gradus", "gradus-app")
    assert claims["exp"] - claims["iat"] == 30 * 86400
    assert _claims(auth.issue_session(account.id))["jti"] != claims["jti"]
    assert jwt.get_unverified_header(token)["alg"] == "HS256"
    assert auth.decode_token(token).username == "alice"
    assert auth.decode_token(token).role == "user"
    identity.set_role("alice", "admin")
    assert auth.decode_token(token).role == "admin"
    with closing(sqlite3.connect(_db())) as conn:
        row = conn.execute(
            "SELECT token_digest, user_id, encrypted_id_token, revoked_at FROM sessions"
        ).fetchone()
    assert row == (sessions.token_digest(token), account.id, None, None)
    assert token.encode() not in _db().read_bytes()


def test_fixed_expiry_and_session_expiry(account, monkeypatch):
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", "60")
    token = auth.issue_session(account.id)
    claims = _claims(token)
    assert claims["exp"] - claims["iat"] == 60
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: claims["exp"] - 1))
    assert auth.decode_token(token) is not None
    assert _claims(token)["exp"] == claims["exp"]
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: claims["exp"]))
    assert auth.decode_token(token) is None


def test_session_state_expiry_and_missing_state_deny(account):
    token = auth.issue_session(account.id)
    with closing(sqlite3.connect(_db())) as conn, conn:
        conn.execute("UPDATE sessions SET expires_at = ?", (1,))
    assert auth.decode_token(token) is None
    with closing(sqlite3.connect(_db())) as conn, conn:
        conn.execute("DELETE FROM sessions")
    assert auth.decode_token(token) is None
    _db().unlink()
    assert auth.decode_token(token) is None
    assert not _db().exists()


@pytest.mark.parametrize(
    "change",
    [
        {"role": "admin"},
        {"username": "alice"},
        {"groups": ["admin"]},
        {"permissions": ["*"]},
        {"jti": None},
        {"iss": "other"},
        {"aud": "other"},
        {"sub": ""},
        {"iat": "invalid"},
        {"exp": 1},
    ],
)
def test_old_or_malformed_claims_denied_even_with_session_row(account, monkeypatch, change):
    claims = _claims(auth.issue_session(account.id))
    claims.update(change)
    if claims.get("jti") is None:
        claims.pop("jti")
    token = jwt.encode(claims, "synthetic-application-session-test-key", algorithm="HS256")
    sessions.register_session(
        token,
        user_id=account.id,
        created_at=NOW,
        expires_at=NOW + auth.session_ttl_seconds(),
    )
    assert auth.decode_token(token) is None


def test_signature_and_unregistered_tokens_deny(account):
    claims = _claims(auth.issue_session(account.id))
    assert auth.decode_token(jwt.encode(claims, "wrong-key", algorithm="HS256")) is None
    claims["jti"] = "unregistered-session"
    token = jwt.encode(claims, "synthetic-application-session-test-key", algorithm="HS256")
    assert auth.decode_token(token) is None


def test_signing_key_rotation_rejects_previous_sessions(account, monkeypatch):
    token = auth.issue_session(account.id)
    monkeypatch.setenv("GRADUS_SESSION_SIGNING_KEY", "synthetic-replacement-signing-key")
    assert auth.decode_token(token) is None
    assert auth.decode_token(auth.issue_session(account.id)) is not None


def test_existing_hours_setting_is_ttl_fallback(account, monkeypatch):
    monkeypatch.setattr(auth, "TOKEN_EXPIRE_HOURS", 2)
    claims = _claims(auth.issue_session(account.id))
    assert claims["exp"] - claims["iat"] == 7200


def test_key_required_without_legacy_fallback(account, monkeypatch):
    token = auth.issue_session(account.id)
    monkeypatch.delenv("GRADUS_SESSION_SIGNING_KEY")
    assert auth.decode_token(token) is None
    with pytest.raises(RuntimeError, match="GRADUS_SESSION_SIGNING_KEY"):
        auth.issue_session(account.id)


def test_generation_zero_stays_implicit_until_revocation(account):
    created = identity.save_user("implicit-generation", "unused-fixture-hash", role="user")
    assert "session_generation" not in created
    saved = identity.save_user("alice", "unused-fixture-hash", role="user")
    assert "session_generation" not in saved
    assert "session_generation" not in identity.get_user_by_id(account.id)[1]
    original = identity.USERS_FILE.read_bytes()
    assert identity.get_session_generation(account.id) == 0
    token = auth.issue_session(account.id)
    assert auth.decode_token(token) is not None
    assert identity.USERS_FILE.read_bytes() == original
    assert identity.set_disabled(account.id, False)
    assert "session_generation" not in identity.get_user_by_id(account.id)[1]
    assert identity.set_disabled(account.id, True)
    assert identity.get_user_by_id(account.id)[1]["session_generation"] == 1


def test_disable_revokes_all_and_enable_does_not_restore(account):
    tokens = [auth.issue_session(account.id), auth.issue_session(account.id)]
    assert identity.set_disabled(account.id, True)
    assert all(auth.decode_token(token) is None for token in tokens)
    with closing(sqlite3.connect(_db())) as conn:
        assert conn.execute(
            "SELECT count(*) FROM sessions WHERE revoked_at IS NULL"
        ).fetchone() == (0,)
    with pytest.raises(Unauthenticated):
        auth.issue_session(account.id)
    assert identity.set_disabled(account.id, False)
    assert all(auth.decode_token(token) is None for token in tokens)
    assert auth.decode_token(auth.issue_session(account.id)) is not None


@pytest.mark.parametrize("operation", ["disable", "delete"])
def test_account_generation_survives_revoke_failure_and_reenable(account, monkeypatch, operation):
    token = auth.issue_session(account.id)

    def fail_revoke(_user_id, **_kwargs):
        raise sqlite3.OperationalError("synthetic failure")

    monkeypatch.setattr(sessions, "revoke_user_sessions", fail_revoke)
    with pytest.raises(sqlite3.OperationalError):
        if operation == "disable":
            identity.set_disabled(account.id, True)
        else:
            identity.delete_user("alice")
    assert identity.get_user_by_id(account.id)[1]["disabled"] is True
    assert auth.decode_token(token) is None
    assert sessions.active_session(sessions.token_digest(token)) is not None
    assert identity.set_disabled(account.id, False)
    # Updating credentials and reloading the registry must preserve the cutoff.
    identity.save_user("alice", "unused-replacement-fixture-hash", role="user")
    identity.UserRegistryCache.invalidate()
    assert identity.get_session_generation(account.id) == 1
    assert auth.decode_token(token) is None
    replacement = auth.issue_session(account.id)
    assert auth.decode_token(replacement) is not None
    assert sessions.active_session(sessions.token_digest(replacement)).session_generation == 1


def test_disable_and_reenable_during_issuance_does_not_return_stale_token(account, monkeypatch):
    register = sessions.register_session
    issued = []

    def fail_revoke(_user_id, **_kwargs):
        raise sqlite3.OperationalError("synthetic failure")

    def disable_before_insert(token, **kwargs):
        with pytest.raises(sqlite3.OperationalError):
            identity.set_disabled(account.id, True)
        identity.set_disabled(account.id, False)
        issued.append(token)
        register(token, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(sessions, "revoke_user_sessions", fail_revoke)
        patch.setattr(sessions, "register_session", disable_before_insert)
        with pytest.raises(Unauthenticated):
            auth.issue_session(account.id)
    assert len(issued) == 1
    assert auth.decode_token(issued[0]) is None
    assert auth.decode_token(auth.issue_session(account.id)) is not None


def test_existing_sessions_migrate_to_generation_zero(account):
    token = auth.issue_session(account.id)
    with closing(sqlite3.connect(_db())) as conn, conn:
        conn.execute("ALTER TABLE sessions DROP COLUMN session_generation")
    assert auth.decode_token(token) is not None
    replacement = auth.issue_session(account.id)
    assert auth.decode_token(token) is not None
    assert auth.decode_token(replacement) is not None
    with closing(sqlite3.connect(_db())) as conn:
        assert conn.execute("SELECT DISTINCT session_generation FROM sessions").fetchall() == [(0,)]


def test_delete_revokes_sessions(account):
    token = auth.issue_session(account.id)
    assert identity.delete_user("alice")
    assert auth.decode_token(token) is None
    with closing(sqlite3.connect(_db())) as conn:
        assert conn.execute("SELECT revoked_at FROM sessions").fetchone()[0] is not None


def test_logout_rejects_copied_token_and_preserves_other_sessions(client, account):
    token = auth.issue_session(account.id)
    other = auth.issue_session(account.id)
    client.cookies.set("dt_token", token, domain="app.example", path="/")
    response = client.post("/api/auth/logout", headers={"Origin": ORIGIN})
    assert response.status_code == 200
    assert "Max-Age=0" in response.headers["set-cookie"]
    assert "dt_token" not in client.cookies
    assert client.get("/protected", headers=_headers(token)).status_code == 401
    assert auth.decode_token(other) is not None
    assert client.post("/api/auth/logout", headers=_headers(token)).status_code == 200


@pytest.mark.parametrize("origin", [None, "null", "https://attacker.example", ORIGIN + "/path"])
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_cookie_mutations_require_allowed_origin(client, account, origin, method):
    token = auth.issue_session(account.id)
    client.cookies.set("dt_token", token)
    headers = {"Origin": origin} if origin else {}
    assert client.request(method, "/protected", headers=headers).status_code == 403
    assert client.request(method, "/protected", headers={"Origin": ORIGIN}).status_code == 200
    assert client.request(method, "/protected", headers=_headers(token)).status_code == 200
    assert client.get("/protected").status_code == 200


def test_logout_origin_rejection_does_not_revoke(client, account):
    token = auth.issue_session(account.id)
    client.cookies.set("dt_token", token)
    assert client.post("/api/auth/logout").status_code == 403
    assert auth.decode_token(token) is not None


def test_session_cookie_and_logout_attributes_match(client, account, monkeypatch):
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", "120")
    from fastapi import Request, Response

    response = Response()
    response.set_cookie(
        value=auth.issue_session(account.id),
        max_age=auth.session_ttl_seconds(),
        **router._cookie_attrs(Request({"type": "http", "scheme": "https", "headers": []})),
    )
    issued = response.headers["set-cookie"].lower()
    assert "max-age=120" in issued
    from http.cookies import SimpleCookie

    cookie = SimpleCookie(response.headers["set-cookie"])
    token = cookie["dt_token"].value
    client.cookies.set("dt_token", token, domain="app.example", path="/")
    assert auth.decode_token(token) is not None
    logout = client.post("/api/auth/logout", headers={"Origin": ORIGIN})
    assert logout.status_code == 200
    deleted = logout.headers["set-cookie"].lower()
    for attribute in ("httponly", "secure", "samesite=lax", "path=/"):
        assert attribute in issued and attribute in deleted
    assert "domain=" not in issued and "domain=" not in deleted
    assert "dt_token" not in client.cookies
    assert auth.decode_token(token) is None


@pytest.mark.parametrize("origin", ["null", "https://attacker.example"])
def test_ws_origin_rejection(client, account, origin):
    token = auth.issue_session(account.id)
    headers = {"Origin": origin} if origin else {}
    headers.update(_headers(token))
    with pytest.raises(WebSocketDisconnect) as rejected:
        with client.websocket_connect("/socket", headers=headers):
            pass
    assert rejected.value.code == 4003


@pytest.mark.parametrize("transport", ["bearer", "cookie", "query"])
def test_ws_checks_session_state(client, account, transport):
    token = auth.issue_session(account.id)
    headers = {"Origin": ORIGIN}
    url = "/socket"
    if transport == "bearer":
        headers.update(_headers(token))
    elif transport == "cookie":
        client.cookies.set("dt_token", token)
    else:
        url += f"?token={token}"
    with client.websocket_connect(url, headers=headers) as ws:
        assert ws.receive_text() == "authenticated"
    sessions.revoke_session(token)
    with pytest.raises(WebSocketDisconnect) as rejected:
        with client.websocket_connect(url, headers=headers):
            pass
    assert rejected.value.code == 4001


def test_sse_entry_checks_active_session(client, account):
    token = auth.issue_session(account.id)
    response = client.get("/events", headers=_headers(token))
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    sessions.revoke_session(token)
    assert client.get("/events", headers=_headers(token)).status_code == 401


@pytest.fixture
def mounted_client(account, monkeypatch):
    from deeptutor.api.module_routes import mount_module_routes
    from deeptutor.api.router_loader import RouterLoader
    from deeptutor.modules import catalog

    monkeypatch.setattr(catalog, "selection", lambda: {})
    app = FastAPI()
    mount_module_routes(app, RouterLoader(app, lazy=True))
    with TestClient(app, base_url=ORIGIN) as result:
        yield result


@pytest.mark.parametrize(
    "path",
    [
        "/ws",
        "/ws/mastery-paths",
        "/ws/questions/judge",
        "/ws/knowledge-bases/example/progress",
    ],
)
def test_all_six_production_ws_upgrades_use_session_and_origin_guard(
    mounted_client,
    account,
    path,
):
    token = auth.issue_session(account.id)
    headers = {"Origin": "https://attacker.example", **_headers(token)}
    with pytest.raises(WebSocketDisconnect) as rejected:
        with mounted_client.websocket_connect(path, headers=headers):
            pass
    assert rejected.value.code == 4003
    sessions.revoke_session(token)
    headers["Origin"] = ORIGIN
    with pytest.raises(WebSocketDisconnect) as rejected:
        with mounted_client.websocket_connect(path, headers=headers):
            pass
    assert rejected.value.code == 4001


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/calendar/stream"),
        ("GET", "/api/task-board/events"),
        ("GET", "/api/knowledge-bases/tasks/example/stream"),
        ("GET", "/api/settings/tests/llm/example/events"),
    ],
)
def test_all_production_sse_entries_reject_revoked_sessions(
    mounted_client,
    account,
    method,
    path,
):
    token = auth.issue_session(account.id)
    sessions.revoke_session(token)
    response = mounted_client.request(method, path, headers=_headers(token))
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_status_rejects_revoked_session(mounted_client, account):
    token = auth.issue_session(account.id)
    sessions.revoke_session(token)
    status = mounted_client.get("/api/auth/status", headers=_headers(token))
    assert status.status_code == 200
    assert status.json()["authenticated"] is False


def test_optional_auth_rejects_revoked_session(client, account):
    token = auth.issue_session(account.id)
    assert client.get("/optional", headers=_headers(token)).json() == {"authenticated": True}
    sessions.revoke_session(token)
    assert client.get("/optional", headers=_headers(token)).json() == {"authenticated": False}
