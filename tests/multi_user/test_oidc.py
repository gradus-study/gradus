"""OIDC protocol and local revocation against an in-process provider, without sockets."""

import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import sqlite3
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import httpx
from jose import jwt
import pytest

from deeptutor.api.routers import auth as routes
from deeptutor.api.session_renewal import SessionRenewalMiddleware
from deeptutor.multi_user import identity, oidc, oidc_state
from deeptutor.multi_user.application_sessions import active_session, token_digest
from deeptutor.multi_user.paths import get_admin_path_service
from deeptutor.services import auth

APP = "https://app.example"
ISSUER = "https://auth.example"
CALLBACK = "/api/auth/oidc/callback"


def _integer(value):
    return (
        base64.urlsafe_b64encode(value.to_bytes((value.bit_length() + 7) // 8, "big"))
        .rstrip(b"=")
        .decode()
    )


class Provider:
    def __init__(self, user_id):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        numbers = self.key.public_key().public_numbers()
        self.jwk = {
            "kty": "RSA",
            "use": "sig",
            "alg": "RS256",
            "kid": "synthetic",
            "n": _integer(numbers.n),
            "e": _integer(numbers.e),
        }
        self.user_id = user_id
        self.account = {
            "id": user_id,
            "owner": "gradus",
            "displayName": "  新名字  ",
            "isForbidden": False,
            "isDeleted": False,
        }
        self.claims = {}
        self.alg = "RS256"
        self.now = lambda: 4_100_000_000
        self.calls = []
        self.code_exchanges = 0
        self.down = False
        self.last_id_token = ""
        self.metadata_override = {}
        self.token_error = None
        self.bad_signature = False

    def handle(self, request):
        assert request.url.host == "casdoor.internal"
        self.calls.append(request.url.path)
        if self.down:
            raise httpx.ConnectError("Synthetic provider unavailable")
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": ISSUER + "/login/oauth/authorize",
                    "token_endpoint": ISSUER + "/api/login/oauth/access_token",
                    "jwks_uri": ISSUER + "/.well-known/jwks",
                    "token_endpoint_auth_methods_supported": [
                        "client_secret_post",
                        "client_secret_basic",
                    ],
                    **self.metadata_override,
                },
            )
        if path == "/.well-known/jwks":
            return httpx.Response(200, json={"keys": [self.jwk]})
        if path == "/api/get-user":
            assert request.headers["authorization"].startswith("Basic ")
            assert request.url.params["userId"] == self.user_id
            assert request.url.params["owner"] == "gradus"
            return httpx.Response(200, json={"status": "ok", "data": self.account})
        assert path == "/api/login/oauth/access_token"
        assert request.method == "POST"
        body = parse_qs(request.content.decode())
        assert body["grant_type"] == ["authorization_code"]
        assert body["redirect_uri"] == [APP + CALLBACK]
        if "client_id" in body:
            assert body["client_id"] == ["synthetic-client"]
            assert body["client_secret"] == ["synthetic-client-secret"]
            assert "authorization" not in request.headers
        else:
            assert request.headers["authorization"].startswith("Basic ")
            assert "client_secret" not in body
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(body["code_verifier"][0].encode()).digest())
            .rstrip(b"=")
            .decode()
        )
        assert challenge == self.challenge
        self.code_exchanges += 1
        if self.token_error:
            return httpx.Response(400, json={"error": "invalid_grant"})
        now = int(self.now())
        claims = {
            "iss": ISSUER,
            "sub": self.user_id,
            "aud": "synthetic-client",
            "iat": now,
            "exp": now + 300,
            "nonce": self.nonce,
            **self.claims,
        }
        key = (
            self.key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            if self.alg == "RS256"
            else "synthetic-hmac-key"
        )
        self.last_id_token = jwt.encode(
            claims, key, algorithm=self.alg, headers={"kid": "synthetic"}
        )
        if self.bad_signature:
            pieces = self.last_id_token.split(".")
            pieces[2] = ("A" if pieces[2][0] != "A" else "B") + pieces[2][1:]
            self.last_id_token = ".".join(pieces)
        return httpx.Response(
            200,
            json={
                "id_token": self.last_id_token,
                "access_token": "synthetic-access-must-be-discarded",
            },
        )


@pytest.fixture
def setup(make_user, monkeypatch):
    account = make_user("existing-gradus-id", username="alice")
    identity.set_display_name("alice", "Stored display")
    values = {
        "CASDOOR_PUBLIC_URL": ISSUER,
        "CASDOOR_INTERNAL_URL": "http://casdoor.internal",
        "CASDOOR_ORGANIZATION": "gradus",
        "CASDOOR_APPLICATION": "app-gradus",
        "CASDOOR_CLIENT_ID": "synthetic-client",
        "CASDOOR_CLIENT_SECRET": "synthetic-client-secret",
        "CASDOOR_MODEL_ID": "gradus/model-gradus",
        "GRADUS_OIDC_REDIRECT_URI": APP + CALLBACK,
        "GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI": APP + "/api/auth/oidc/logout/callback",
        "GRADUS_OIDC_STATE_KEY": base64.urlsafe_b64encode(b"x" * 32).decode(),
        "CORS_ORIGIN": APP,
        "CORS_ORIGINS": "",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    provider = Provider(account.id)
    clock = SimpleNamespace(time=lambda: provider.now())
    from deeptutor.multi_user import application_sessions

    for module in (auth, oidc, oidc_state, application_sessions):
        monkeypatch.setattr(module, "time", clock)

    class TokenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromtimestamp(provider.now(), tz)

    monkeypatch.setattr(jwt, "datetime", TokenDateTime)
    transport = httpx.MockTransport(provider.handle)
    monkeypatch.setattr(
        oidc, "client", lambda: oidc.OIDCClient(oidc.OIDCConfig.from_env(), transport=transport)
    )
    app = FastAPI()
    app.add_middleware(SessionRenewalMiddleware)
    app.include_router(routes.router, prefix="/api/auth")

    @app.get("/slow", dependencies=[Depends(routes.require_auth)])
    def slow():
        app.state.meanwhile()

    with TestClient(app, base_url=APP, follow_redirects=False) as client:
        yield client, provider, account


def begin(client, provider, target="/chat?course=one#message"):
    response = client.get("/api/auth/oidc/login", params={"next": target})
    assert response.status_code == 303
    parameters = parse_qs(urlsplit(response.headers["location"]).query)
    assert parameters["response_type"] == ["code"]
    assert parameters["code_challenge_method"] == ["S256"]
    assert parameters["redirect_uri"] == [APP + CALLBACK]
    provider.nonce = parameters["nonce"][0]
    provider.challenge = parameters["code_challenge"][0]
    return parameters["state"][0], response


def complete(client, provider):
    state, _ = begin(client, provider)
    return client.get(CALLBACK, params={"state": state, "code": "synthetic-code"})


@pytest.mark.parametrize("host", ["localhost", "127.0.0.1", "[::1]"])
def test_plain_http_is_accepted_for_this_machine_only(setup, monkeypatch, host):
    web = f"http://{host}:3782"
    monkeypatch.setenv("CASDOOR_PUBLIC_URL", f"http://{host}:8002")
    monkeypatch.setenv("GRADUS_OIDC_REDIRECT_URI", web + CALLBACK)
    monkeypatch.setenv(
        "GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI", web + "/api/auth/oidc/logout/callback"
    )
    assert oidc.OIDCConfig.from_env().issuer == f"http://{host}:8002"


@pytest.mark.parametrize(
    "host",
    [
        "auth.example",
        "192.168.1.20",
        "10.0.0.1",
        "0.0.0.0",
        "127.0.0.2",
        "localhost.example",
        "127.0.0.1.example",
        "localhost@auth.example",
    ],
)
@pytest.mark.parametrize("name", ["CASDOOR_PUBLIC_URL", "GRADUS_OIDC_REDIRECT_URI"])
def test_plain_http_is_refused_for_any_other_host(setup, monkeypatch, name, host):
    path = CALLBACK if name == "GRADUS_OIDC_REDIRECT_URI" else ""
    monkeypatch.setenv(name, f"http://{host}{path}")
    if path:
        monkeypatch.setenv(
            "GRADUS_OIDC_POST_LOGOUT_REDIRECT_URI", f"http://{host}/api/auth/oidc/logout/callback"
        )
    with pytest.raises(oidc.OIDCRejected):
        oidc.OIDCConfig.from_env()


def test_happy_path_uses_3a_session_and_encrypted_id_token(setup):
    client, provider, account = setup
    state, started = begin(client, provider)
    cookie = started.headers["set-cookie"].lower()
    assert all(
        attr in cookie for attr in ("secure", "httponly", "samesite=lax", "max-age=600", "path=/")
    )
    assert "domain=" not in cookie
    assert started.headers["referrer-policy"] == "no-referrer"
    assert started.headers["cache-control"] == "no-store"
    response = client.get(CALLBACK, params={"state": state, "code": "synthetic-code"})
    assert response.status_code == 303
    assert response.headers["location"] == "/chat?course=one#message"
    token = client.cookies.get("dt_token")
    assert auth.decode_token(token).user_id == account.id
    assert set(jwt.get_unverified_claims(token)) == {"iss", "aud", "sub", "iat", "exp", "jti"}
    assert identity.get_user_by_id(account.id)[1]["display_name"] == "新名字"
    with closing(sqlite3.connect(get_admin_path_service().get_application_sessions_db())) as db:
        blob = db.execute("SELECT encrypted_id_token FROM sessions").fetchone()[0]
        assert isinstance(blob, bytes)
        assert oidc_state.decrypt(blob, "id_token:" + account.id) == provider.last_id_token
        raw = b"".join(bytes(row[0]) for row in db.execute("SELECT payload FROM oidc_transactions"))
        assert b"synthetic-access-must-be-discarded" not in raw
    assert provider.last_id_token not in response.text
    assert provider.last_id_token not in response.headers.get("set-cookie", "")
    assert (
        client.get(CALLBACK, params={"state": state, "code": "synthetic-code"}).status_code == 400
    )
    assert provider.code_exchanges == 1


def test_signing_in_as_someone_else_is_not_undone_by_a_late_answer(setup, make_user, monkeypatch):
    client, provider, first = setup
    monkeypatch.setenv("GRADUS_SESSION_TTL_SECONDS", str(30 * 86400))
    assert complete(client, provider).status_code == 303
    first_token = client.cookies.get("dt_token")
    second = make_user("second-gradus-id", username="bob")
    start = jwt.get_unverified_claims(first_token)["iat"]
    now = [start + 16 * 86400]
    fake_clock = SimpleNamespace(time=lambda: now[0])
    monkeypatch.setattr(auth, "time", fake_clock)
    monkeypatch.setattr(oidc, "time", fake_clock)
    monkeypatch.setattr(oidc_state, "time", fake_clock)
    provider.now = lambda: now[0]
    from deeptutor.multi_user import application_sessions

    monkeypatch.setattr(application_sessions, "time", fake_clock)

    def sign_in_from_another_tab():
        provider.user_id = provider.account["id"] = second.id
        with TestClient(client.app, base_url=APP, follow_redirects=False) as tab:
            tab.cookies.set("dt_token", first_token, domain="app.example", path="/")
            assert complete(tab, provider).status_code == 303
            client.app.state.second_token = tab.cookies.get("dt_token")

    client.app.state.meanwhile = sign_in_from_another_tab
    late = client.get("/slow")
    assert late.status_code == 200 and "set-cookie" not in late.headers
    assert auth.decode_token(client.app.state.second_token).user_id == second.id
    assert auth.decode_token(first_token) is None


def test_a_rejected_sign_in_leaves_the_earlier_login_alone(setup):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    token = client.cookies.get("dt_token")
    provider.token_error = True
    assert complete(client, provider).status_code == 400
    assert client.get(CALLBACK, params={"state": "unknown", "code": "x"}).status_code == 400
    assert client.cookies.get("dt_token") == token and auth.decode_token(token)


def test_single_element_audience_list_accepted(setup):
    # Casdoor 4.34 issues the ID token audience as a one-element list.
    client, provider, account = setup
    provider.claims = {"aud": ["synthetic-client"]}
    assert complete(client, provider).status_code == 303
    assert auth.decode_token(client.cookies.get("dt_token")).user_id == account.id


@pytest.mark.parametrize(
    "claims,alg",
    [
        ({"nonce": "wrong"}, "RS256"),
        ({"iss": "https://other.example"}, "RS256"),
        ({"aud": "other-client"}, "RS256"),
        ({"aud": ["synthetic-client", "other"]}, "RS256"),
        ({"azp": "other-client"}, "RS256"),
        ({"exp": 1}, "RS256"),
        ({"iat": 9999999999}, "RS256"),
        ({"iat": "1"}, "RS256"),
        ({"exp": "9999999999"}, "RS256"),
        ({"nonce": None}, "RS256"),
        ({"sub": ""}, "RS256"),
        ({}, "HS256"),
    ],
)
def test_invalid_id_token_denied(setup, claims, alg):
    client, provider, _ = setup
    provider.claims = claims
    provider.alg = alg
    assert complete(client, provider).status_code == 400
    assert client.cookies.get("dt_token") is None


@pytest.mark.parametrize(
    "kind", ["forbidden", "deleted", "null", "wrong_owner", "wrong_id", "unknown", "disabled"]
)
def test_account_eligibility_denies(setup, kind):
    client, provider, account = setup
    if kind == "forbidden":
        provider.account["isForbidden"] = True
    if kind == "deleted":
        provider.account["isDeleted"] = True
    if kind == "null":
        provider.account = None
    if kind == "wrong_owner":
        provider.account["owner"] = "another-org"
    if kind == "wrong_id":
        provider.account["id"] = "another-id"
    if kind == "unknown":
        users = identity.load_users()
        users.pop("alice")
        identity._write_users(users)
    if kind == "disabled":
        identity.set_disabled(account.id, True, sync_provider=False)
    assert complete(client, provider).status_code == 400
    assert client.cookies.get("dt_token") is None


@pytest.mark.parametrize("name", [None, "", " " * 2, "too long" * 20, "bad\x00name", 23])
def test_invalid_display_name_keeps_local_display_name(setup, name):
    client, provider, account = setup
    provider.account["displayName"] = name
    assert complete(client, provider).status_code == 303
    assert identity.get_user_by_id(account.id)[1]["display_name"] == "Stored display"


def test_callback_reports_an_unreadable_account_store_as_unavailable(setup):
    client, provider, _ = setup
    state, _ = begin(client, provider)
    identity.USERS_FILE.write_bytes(b"{truncated")
    response = client.get(CALLBACK, params={"state": state, "code": "synthetic-code"})
    assert response.status_code == 503
    assert "dt_token" not in client.cookies
    assert identity.USERS_FILE.read_bytes() == b"{truncated"


def test_bad_state_and_browser_binding(setup):
    client, provider, _ = setup
    state, _ = begin(client, provider)
    binding = client.cookies.get(oidc.LOGIN_COOKIE)
    assert (
        client.get(CALLBACK, params={"state": "wrong", "code": "synthetic-code"}).status_code == 400
    )
    client.cookies.clear()
    assert (
        client.get(CALLBACK, params={"state": state, "code": "synthetic-code"}).status_code == 400
    )
    client.cookies.set(oidc.LOGIN_COOKIE, binding, domain="app.example", path="/")
    assert (
        client.get(
            CALLBACK, params={"state": state, "state2": "x", "code": "synthetic-code"}
        ).status_code
        == 303
    )


def test_duplicate_state_or_code_rejected_before_exchange(setup):
    client, provider, _ = setup
    state, _ = begin(client, provider)
    assert (
        client.get(
            CALLBACK
            + "?"
            + urlencode([("state", state), ("state", state), ("code", "synthetic-code")])
        ).status_code
        == 400
    )
    assert provider.code_exchanges == 0


@pytest.mark.parametrize(
    "target",
    [
        "https://evil.example",
        "//evil.example",
        "/\\evil.example",
        "/%2fevil.example",
        "/%252fevil.example",
        "/api/auth/oidc/login",
        "/chat/../../api/redirect",
        "/chat\n//evil.example",
        "/chat%3f/../api/auth/oidc/login",
        "/chat%3F/../api/auth/oidc/login",
        "/chat%253f/../api/auth/oidc/login",
        "/chat%23/../api/auth/oidc/login",
        "/chat%2523/../api/auth/oidc/login",
        "/chat%2f../api/auth/oidc/login",
        "/chat%2F../api/auth/oidc/login",
        "/chat%252f../api/auth/oidc/login",
        "/chat%5c../api/auth/oidc/login",
        "/chat%5C../api/auth/oidc/login",
        "/chat%255c../api/auth/oidc/login",
        "/chat/%2e%2e/api/auth/oidc/login",
        "/chat/.%2E/api/auth/oidc/login",
        "/chat/%252e%252e/api/auth/oidc/login",
        "/chat/..//evil.example",
        "/chat/%00",
        "/chat/%0a/api/auth/oidc/login",
        "/chat/%7f",
    ],
)
def test_open_redirect_targets_rejected(setup, target):
    client, provider, _ = setup
    assert client.get("/api/auth/oidc/login", params={"next": target}).status_code == 400
    assert provider.calls == []


@pytest.mark.parametrize(
    "target,expected",
    [
        ("/", "/"),
        ("/chat", "/chat"),
        ("/chat/./course/../", "/chat/"),
        ("/chat/course/..", "/chat/"),
        ("/settings/../chat/%2e", "/chat/"),
        ("/settings/%2e%2E/%63hat", "/chat"),
        ("/chat//course/../", "/chat//"),
        ("/chat/课程", "/chat/%E8%AF%BE%E7%A8%8B"),
        ("/chat/./?course=one%2Ftwo#message", "/chat/?course=one%2Ftwo#message"),
    ],
)
def test_return_target_is_normalized_before_allowlisting(target, expected):
    assert oidc.return_target(target) == expected
    assert oidc.return_target(expected) == expected


def test_login_callback_returns_normalized_target(setup):
    client, provider, _ = setup
    state, _ = begin(client, provider, "/settings/../chat/%2e?course=one#message")
    response = client.get(CALLBACK, params={"state": state, "code": "synthetic-code"})
    assert response.status_code == 303
    assert response.headers["location"] == "/chat/?course=one#message"


def test_transaction_expiry_and_single_consumer(setup):
    _, _, _ = setup
    handle = oidc_state.create("test", "binding", {"value": 1}, ttl=-1)
    with pytest.raises(oidc.OIDCRejected):
        oidc_state.consume("test", handle, "binding")
    handle = oidc_state.create("test", "binding", {"value": 1})

    def consume(_):
        try:
            return oidc_state.consume("test", handle, "binding") == {"value": 1}
        except oidc.OIDCRejected:
            return False

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sum(pool.map(consume, range(4))) == 1


def test_logout_revokes_before_continuation_and_is_one_time(setup, caplog):
    client, provider, account = setup
    assert complete(client, provider).status_code == 303
    token = client.cookies.get("dt_token")
    with caplog.at_level(logging.INFO):
        response = client.post("/api/auth/logout", headers={"Origin": APP})
        assert response.status_code == 200
        assert response.json()["sso_cookie_may_remain"] is True
        assert client.cookies.get("dt_token") is None
        assert auth.decode_token(token) is None
        assert active_session(token_digest(token)) is None
        continuation = response.json()["continuation_url"]
        assert continuation.startswith("/api/auth/oidc/logout/continue?")
        assert provider.last_id_token not in response.text
        redirect = client.get(continuation)
        assert redirect.status_code == 303
        assert redirect.headers["cache-control"] == "no-store"
        assert redirect.headers["referrer-policy"] == "no-referrer"
        location = urlsplit(redirect.headers["location"])
        assert location.scheme + "://" + location.netloc + location.path == ISSUER + "/api/logout"
        params = parse_qs(location.query)
        assert params["id_token_hint"] == [provider.last_id_token]
        assert params["post_logout_redirect_uri"] == [APP + "/api/auth/oidc/logout/callback"]
        logging.getLogger("uvicorn.access").info("GET %s", redirect.headers["location"])
        assert client.get(continuation).status_code == 400
    assert provider.last_id_token not in caplog.text
    assert params["state"][0] not in caplog.text


def test_logout_return_state_is_bound_and_single_use(setup):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    result = client.post("/api/auth/logout", headers={"Origin": APP}).json()
    redirect = client.get(result["continuation_url"])
    state = parse_qs(urlsplit(redirect.headers["location"]).query)["state"][0]
    callback = "/api/auth/oidc/logout/callback?" + urlencode({"state": state})
    assert client.get(callback).status_code == 303
    assert client.get(callback).status_code == 400


def test_local_logout_survives_provider_outage_and_bad_state_key(setup, monkeypatch):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    token = client.cookies.get("dt_token")
    provider.down = True
    monkeypatch.setenv("GRADUS_OIDC_STATE_KEY", "invalid")
    result = client.post("/api/auth/logout", headers={"Origin": APP})
    assert result.status_code == 200
    assert result.json() == {"ok": True, "continuation_url": None, "sso_cookie_may_remain": True}
    assert auth.decode_token(token) is None
    assert client.cookies.get("dt_token") is None


def test_legacy_routes_disabled_and_bootstrap_not_materialized(setup, monkeypatch):
    client, _, account = setup
    monkeypatch.setenv("AUTH_USERNAME", "operator")
    monkeypatch.setenv("AUTH_PASSWORD_HASH", "synthetic-bootstrap-hash")
    assert identity.get_user_by_id("env-admin") is None
    assert client.get("/api/auth/config").json() == {
        "account_backend": "casdoor",
        "oidc_enabled": True,
    }
    for path, body in [
        ("login", {"username": "alice", "password": "synthetic"}),
        ("register", {"username": "new-user", "password": "synthetic-password"}),
        ("device-login", {"pairing_code": "synthetic-pairing", "pin": "123456"}),
        ("session-handoff/exchange", {"code": "synthetic-code-long-enough"}),
        ("session-handoff/complete", {"ticket": "synthetic-ticket-long-enough-123456789"}),
    ]:
        assert client.post("/api/auth/" + path, json=body).status_code == 404
    assert client.get("/api/auth/is_first_user").status_code == 404
    token = auth.issue_session(account.id)
    response = client.post(
        "/api/auth/devices",
        headers={"Authorization": "Bearer " + token},
        json={
            "user_id": account.id,
            "device_name": "Device",
            "expires_in_days": 1,
            "daily_limit_minutes": 30,
        },
    )
    assert response.status_code == 405


def test_wrong_signature_and_failed_exchange_consume_transaction(setup):
    client, provider, _ = setup
    provider.bad_signature = True
    state, _ = begin(client, provider)
    assert (
        client.get(CALLBACK, params={"state": state, "code": "synthetic-code"}).status_code == 400
    )
    assert client.cookies.get("dt_token") is None
    assert (
        client.get(CALLBACK, params={"state": state, "code": "synthetic-code"}).status_code == 400
    )
    provider.bad_signature = False
    provider.token_error = True
    assert complete(client, provider).status_code == 400
    assert client.cookies.get("dt_token") is None


def test_same_login_and_email_do_not_link_a_new_subject(setup):
    client, provider, account = setup
    provider.claims = {"sub": "unprovisioned-id", "name": "alice", "email": "alice@example.test"}
    assert complete(client, provider).status_code == 400
    assert identity.get_user_by_id(account.id) is not None
    assert identity.get_user_by_id("unprovisioned-id") is None
    assert client.cookies.get("dt_token") is None


def test_logout_continuation_is_browser_bound_and_expires(setup):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    result = client.post("/api/auth/logout", headers={"Origin": APP}).json()
    continuation = result["continuation_url"]
    binding = client.cookies.get(oidc.LOGOUT_COOKIE)
    client.cookies.clear()
    assert client.get(continuation).status_code == 400
    client.cookies.set(oidc.LOGOUT_COOKIE, binding, domain="app.example", path="/")
    with closing(sqlite3.connect(get_admin_path_service().get_application_sessions_db())) as db, db:
        db.execute("UPDATE oidc_transactions SET expires_at = 0")
    assert client.get(continuation).status_code == 400


def test_logout_survives_provider_outage_with_continuation(setup):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    token = client.cookies.get("dt_token")
    calls = len(provider.calls)
    provider.down = True
    result = client.post("/api/auth/logout", headers={"Origin": APP})
    assert result.status_code == 200
    assert result.json()["sso_cookie_may_remain"] is True
    assert auth.decode_token(token) is None
    assert client.cookies.get("dt_token") is None
    assert client.get(result.json()["continuation_url"]).status_code == 303
    assert len(provider.calls) == calls


def test_logout_with_cookie_requires_origin(setup):
    client, provider, _ = setup
    assert complete(client, provider).status_code == 303
    token = client.cookies.get("dt_token")
    assert client.post("/api/auth/logout").status_code == 403
    assert (
        client.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code
        == 403
    )
    assert auth.decode_token(token) is not None


def test_untrusted_metadata_and_jwks_rejected(setup):
    client, provider, _ = setup
    provider.metadata_override = {"jwks_uri": "https://evil.example/keys"}
    assert client.get("/api/auth/oidc/login").status_code == 400
    provider.metadata_override = {}
    provider.jwk["kid"] = "different-key"
    assert complete(client, provider).status_code == 400


def test_wrong_state_key_and_purpose_cannot_decrypt(setup, monkeypatch):
    setup
    encrypted = oidc_state.encrypt("synthetic-id-token", "id_token:user-one")
    with pytest.raises(oidc.OIDCRejected):
        oidc_state.decrypt(encrypted, "id_token:user-two")
    monkeypatch.setenv("GRADUS_OIDC_STATE_KEY", base64.urlsafe_b64encode(b"y" * 32).decode())
    with pytest.raises(oidc.OIDCRejected):
        oidc_state.decrypt(encrypted, "id_token:user-one")


@pytest.mark.parametrize("methods,status", [(["client_secret_basic"], 303), (["none"], 400)])
def test_confidential_token_endpoint_authentication(setup, methods, status):
    client, provider, _ = setup
    provider.metadata_override = {"token_endpoint_auth_methods_supported": methods}
    assert complete(client, provider).status_code == status
