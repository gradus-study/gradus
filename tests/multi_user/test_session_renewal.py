# MIT-licensed project file (not derived from DeepTutor sources).
"""Use keeps a browser signed in, and nothing that ends a login is undone by it."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import sqlite3
import threading
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Response
from fastapi.testclient import TestClient
from jose import jwt
import pytest

from deeptutor.access import streams
from deeptutor.api import session_renewal
from deeptutor.api.routers import auth as routes
from deeptutor.api.session_renewal import SessionRenewalMiddleware
from deeptutor.api.stream_guard import StreamGuardMiddleware
from deeptutor.multi_user import application_sessions as sessions
from deeptutor.multi_user import device_credentials, identity
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services import auth

ORIGIN = "https://app.example"
DAY = 86400
NOW = 4_100_000_000


@pytest.fixture
def account(make_user, monkeypatch):
    monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(sessions, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setenv("CORS_ORIGIN", ORIGIN)
    monkeypatch.setenv("CORS_ORIGINS", "")
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", str(30 * DAY))
    return make_user("renewing-user", username="alice")


@pytest.fixture
def later(monkeypatch):
    """Move the clock forward from a fixed test instant."""
    start = NOW

    def move(seconds: float) -> None:
        monkeypatch.setattr(auth, "time", SimpleNamespace(time=lambda: start + seconds))
        monkeypatch.setattr(sessions, "time", SimpleNamespace(time=lambda: start + seconds))

    return move


@pytest.fixture
def client(account):
    app = FastAPI()
    app.add_middleware(SessionRenewalMiddleware)
    app.add_middleware(StreamGuardMiddleware)
    app.include_router(routes.router, prefix="/api/auth")

    @app.get("/protected")
    async def protected(_payload=Depends(routes.require_auth)):
        return {"ok": True}

    @app.get("/optional")
    async def optional(payload=Depends(routes.optional_auth)):
        return {"authenticated": payload is not None}

    @app.get("/shared", dependencies=[Depends(routes.require_auth)])
    async def shared():
        return Response("x", headers={"Cache-Control": "public, max-age=60"})

    @app.get("/avatar", dependencies=[Depends(routes.require_auth)])
    async def avatar():
        return Response("x", headers={"Cache-Control": "private, max-age=86400"})

    @app.get("/ends-its-own-session", dependencies=[Depends(routes.require_auth)])
    async def ends_its_own_session():
        identity.set_disabled(account.id, True)
        return {"ok": True}

    with TestClient(app, base_url=ORIGIN) as result:
        yield result


def sign_in(client, token):
    client.cookies.clear()
    client.cookies.set("dt_token", token, domain="app.example", path="/")


def expiry(token):
    return jwt.get_unverified_claims(token)["exp"]


def rows():
    with closing(sqlite3.connect(get_admin_path_service().get_application_sessions_db())) as conn:
        return conn.execute("SELECT count(*) FROM sessions").fetchone()[0]


def test_use_past_half_the_lifetime_brings_a_full_new_one(client, account, later):
    token = auth.issue_session(account.id)
    sign_in(client, token)
    later(14 * DAY)
    assert "set-cookie" not in client.get("/protected").headers
    later(16 * DAY)
    cookie = client.get("/protected").headers["set-cookie"].lower()
    for part in ("max-age=2592000", "httponly", "secure", "samesite=lax", "path=/"):
        assert part in cookie
    renewed = client.cookies.get("dt_token")
    assert expiry(renewed) - expiry(token) == pytest.approx(16 * DAY, abs=5)
    # The renewed session is not half used, and outlives the first one.
    assert "set-cookie" not in client.get("/protected").headers
    later(31 * DAY)
    assert auth.decode_token(token) is None
    assert client.get("/protected").status_code == 200
    later(80 * DAY)
    assert client.get("/protected").status_code == 401


def test_only_a_browser_cookie_is_renewed_and_never_into_a_cache(client, account, later):
    token = auth.issue_session(account.id)
    later(16 * DAY)
    bearer = {"Authorization": f"Bearer {token}"}
    assert "set-cookie" not in client.get("/protected", headers=bearer).headers
    sign_in(client, token)
    assert "set-cookie" not in client.get("/protected", headers=bearer).headers
    assert "set-cookie" not in client.get("/shared").headers
    assert "set-cookie" not in client.get("/avatar").headers
    assert rows() == 1
    assert "set-cookie" in client.get("/optional").headers


def test_requests_at_the_same_time_all_pass_and_share_one_renewal(client, account, later):
    token = auth.issue_session(account.id)
    later(16 * DAY)
    with ThreadPoolExecutor(max_workers=8) as pool:
        renewed = [value for value in pool.map(auth.renew_session, [token] * 8) if value]
    assert len(renewed) == 1 and rows() == 2
    assert auth.decode_token(token) and auth.decode_token(renewed[0])
    # An answer that got lost costs a few minutes, not the login.
    assert auth.renew_session(token) is None
    later(16 * DAY + sessions.RENEWAL_RETRY_SECONDS + 1)
    assert auth.renew_session(token)


@pytest.mark.parametrize("presented", [0, 1, 2])
def test_signing_out_with_any_token_ends_the_login_and_no_other(client, account, later, presented):
    chain = [auth.issue_session(account.id, encrypted_id_token=b"sealed")]
    elsewhere = auth.issue_session(account.id)
    for days in (16, 32):
        # The first token has run out by the second renewal.
        later(days * DAY)
        chain.append(auth.renew_session(chain[-1]))
    assert sessions.revoke_and_take_id_token(chain[presented]) == (account.id, b"sealed")
    assert sessions.revoke_and_take_id_token(chain[-1]) is None
    later(20 * DAY)
    assert [auth.decode_token(token) for token in chain] == [None] * 3
    assert [auth.renew_session(token) for token in chain] == [None] * 3
    assert auth.decode_token(elsewhere)


def test_signing_out_clears_the_cookie_even_when_renewal_was_due(client, account, later):
    token = auth.issue_session(account.id)
    sign_in(client, token)
    later(16 * DAY)
    response = client.post("/api/auth/logout", headers={"Origin": ORIGIN})
    assert response.headers.get_list("set-cookie")[0].startswith('dt_token=""')
    assert "dt_token" not in client.cookies and rows() == 1


def test_disabling_the_account_ends_renewed_sessions(client, account, later):
    token = auth.issue_session(account.id)
    later(16 * DAY)
    renewed = auth.renew_session(token)
    identity.set_disabled(account.id, True)
    identity.set_disabled(account.id, False)
    assert auth.decode_token(token) is None and auth.decode_token(renewed) is None
    assert auth.renew_session(token) is None and auth.renew_session(renewed) is None


def test_a_request_that_ends_the_session_is_not_answered_with_a_new_one(client, account, later):
    sign_in(client, auth.issue_session(account.id))
    later(16 * DAY)
    response = client.get("/ends-its-own-session")
    assert response.status_code == 200 and "set-cookie" not in response.headers
    assert rows() == 1


@pytest.mark.parametrize("change", ["generation", "revoked"])
def test_a_change_during_renewal_wins(account, later, monkeypatch, change):
    token = auth.issue_session(account.id)
    later(16 * DAY)
    register = sessions.register_session
    issued = []

    def change_first(successor, **kwargs):
        if change == "revoked":
            sessions.revoke_session(token)
            issued.append(successor)
            return register(successor, **kwargs)
        # The account's sessions end just after the successor was stored.
        register(successor, **kwargs)
        issued.append(successor)
        users = identity.load_users()
        users["alice"]["session_generation"] = 9
        identity._write_users(users)

    with monkeypatch.context() as patch:
        patch.setattr(sessions, "register_session", change_first)
        assert auth.renew_session(token) is None
    assert len(issued) == 1
    assert sessions.active_session(sessions.token_digest(token)) is None
    assert sessions.active_session(sessions.token_digest(issued[0])) is None


def test_the_device_binding_is_kept_and_its_revocation_ends_both(account, later, monkeypatch):
    later(16 * DAY)
    now = datetime.fromtimestamp(NOW + 16 * DAY, timezone.utc)
    monkeypatch.setattr(device_credentials, "utc_now", lambda: now)
    nonce = "synthetic-device-nonce"
    device_credentials._write_records(
        [
            {
                "id": "dc_test",
                "user_id": account.id,
                "device_name": "Tablet",
                "pairing_code_hash": "unused",
                "pin_hash": "unused",
                "created_at": now.isoformat(),
                "expires_at": (now + timedelta(days=90)).isoformat(),
                "daily_limit_minutes": 60,
                "last_heartbeat_at": now.isoformat(),
                "session_nonce_hash": hashlib.sha256(nonce.encode()).hexdigest(),
            }
        ]
    )
    later(0)
    token = auth.issue_session(
        account.id, device_credential_id="dc_test", device_session_nonce=nonce
    )
    later(16 * DAY)
    renewed = auth.renew_session(token)
    payload = auth.decode_token(renewed)
    assert payload.device_credential_id == "dc_test"
    assert payload.device_session_nonce_hash == hashlib.sha256(nonce.encode()).hexdigest()
    device_credentials.revoke_device_credential("dc_test", revoked_by="admin")
    assert json.loads(device_credentials.DEVICE_CREDENTIALS_FILE.read_text())[0]["revoked_at"]
    assert auth.decode_token(token) is None and auth.decode_token(renewed) is None
    later(16 * DAY + sessions.RENEWAL_RETRY_SECONDS + 1)
    assert auth.renew_session(token) is None


@pytest.mark.asyncio
async def test_an_open_stream_survives_renewal_and_closes_on_sign_out(account, later):
    token = auth.issue_session(account.id)
    scope = {}
    streams.bind_session(scope, token, account.id)
    stopped = asyncio.Event()
    later(16 * DAY)
    lease = streams.registry.register(scope["state"]["stream_identity"], stopped)
    try:
        renewed = auth.renew_session(token)
        assert renewed and streams._validate_local(lease.identity)
        assert not stopped.is_set()
        # Signing out presents the new token; the stream was opened with the old one.
        sessions.revoke_session(renewed)
        await asyncio.wait_for(stopped.wait(), 3)
        assert not streams._validate_local(lease.identity)
    finally:
        await streams.registry.unregister(lease)


def test_an_older_database_is_upgraded_and_a_failing_one_does_not_break_requests(
    client, account, later, monkeypatch
):
    token = auth.issue_session(account.id)
    with closing(sqlite3.connect(get_admin_path_service().get_application_sessions_db())) as conn:
        with conn:
            conn.execute("ALTER TABLE sessions DROP COLUMN login_digest")
            conn.execute("ALTER TABLE sessions DROP COLUMN renewed_at")
    sign_in(client, token)
    later(16 * DAY)

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError("synthetic failure")

    with monkeypatch.context() as patch:
        patch.setattr(sessions, "register_session", fail)
        assert client.get("/protected").status_code == 200
    assert "set-cookie" in client.get("/protected").headers
    old = auth.issue_session(account.id)
    with closing(sqlite3.connect(get_admin_path_service().get_application_sessions_db())) as conn:
        with conn:
            conn.execute("ALTER TABLE sessions DROP COLUMN login_digest")
    assert sessions.revoke_session(old) == 1


def test_one_login_lasts_at_most_180_days_from_signing_in(client, account, later):
    first = auth.issue_session(account.id)
    sign_in(client, first)
    for day in range(16, 180, 8):
        later(day * DAY)
        response = client.get("/protected")
        assert response.status_code == 200
    last = client.cookies.get("dt_token")
    assert expiry(last) == expiry(first) + 150 * DAY
    later(179 * DAY)
    assert client.get("/protected").status_code == 200
    assert client.cookies.get("dt_token") == last
    later(180 * DAY + 1)
    assert client.get("/protected").status_code == 401


def test_the_cookie_ends_with_its_capped_session(client, account, later, monkeypatch):
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", str(170 * DAY))
    sign_in(client, auth.issue_session(account.id))
    later(100 * DAY)
    cookie = client.get("/protected").headers["set-cookie"]
    max_age = int(cookie.split("Max-Age=")[1].split(";")[0])
    assert max_age == pytest.approx(80 * DAY, abs=5)
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", str(400 * DAY))
    assert auth.session_ttl_seconds() == 180 * DAY


def test_an_empty_lifetime_setting_counts_as_unset(monkeypatch):
    monkeypatch.setattr(auth, "TOKEN_EXPIRE_HOURS", 5)
    for value in ("", " "):
        monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", value)
        assert auth.session_ttl_seconds() == 5 * 3600


@pytest.mark.asyncio
async def test_a_busy_database_holds_up_only_the_answer_being_renewed(monkeypatch):
    others_went_on = threading.Event()
    sent = []

    async def answer(scope, _receive, send):
        scope["state"] = {"renewable_session": ("token", {"key": "dt_token"})}
        await send({"type": "http.response.start", "status": 200, "headers": []})

    async def send(message):
        sent.append((message["type"], others_went_on.is_set()))

    monkeypatch.setattr(
        session_renewal, "renew_session", lambda _token: others_went_on.wait(3) and None
    )
    asyncio.get_running_loop().call_later(0.05, others_went_on.set)
    await SessionRenewalMiddleware(answer)({"type": "http"}, None, send)
    assert sent == [("http.response.start", True)]


def test_the_running_app_renews_inside_the_stream_guard():
    from deeptutor.api.main import app

    order = [middleware.cls for middleware in app.user_middleware]
    assert order.index(StreamGuardMiddleware) < order.index(SessionRenewalMiddleware)
