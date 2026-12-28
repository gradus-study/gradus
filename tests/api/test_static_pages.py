# MIT-licensed project file (not derived from DeepTutor sources).
"""The static interface: who gets a page, what is never a page, and off by default."""

import os
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient
from jose import jwt
import pytest

from deeptutor.api import static_pages
from deeptutor.api.routers import auth as auth_router
from deeptutor.api.static_pages import STATIC_DIR_ENV, is_backend_path, mount_static_pages
from deeptutor.multi_user.application_sessions import revoke_session
from deeptutor.multi_user.identity import UserStoreUnavailable
from deeptutor.services import auth
from tests.api.route_introspection import iter_effective_route_paths

ORIGIN = "https://app.example"
PAGE = "<!doctype html><title>page</title>"
FASTAPI_PAGES = {"/", "/docs", "/docs/oauth2-redirect", "/openapi.json", "/redoc"}


def build_app() -> FastAPI:
    app = FastAPI(redirect_slashes=False)
    app.include_router(auth_router.router, prefix="/api/auth")

    @app.get("/")
    async def root():
        return {"message": "api"}

    @app.get("/health/ready")
    async def ready():
        return {"status": "ready"}

    @app.post("/api/things")
    async def things():
        return {}

    @app.get("/files/outputs/{path:path}")
    async def output(path: str):
        return {"output": path}

    return app


@pytest.fixture
def site(tmp_path):
    root = tmp_path / "site"
    (root / "assets").mkdir(parents=True)
    (root / "index.html").write_text(PAGE)
    (root / "build-id.json").write_text('{"build": "abc"}')
    (root / "logo.svg").write_text("<svg/>")
    (root / "assets" / "app-1a2b3c4d.js").write_text("run()")
    (tmp_path / "secret.txt").write_text("secret")
    (root / "leak.txt").symlink_to(tmp_path / "secret.txt")
    return root


@pytest.fixture
def client(site, monkeypatch, mu_isolated_root):
    monkeypatch.setenv(STATIC_DIR_ENV, str(site))
    app = build_app()
    assert mount_static_pages(app)
    with TestClient(app, base_url=ORIGIN, follow_redirects=False) as result:
        yield result


@pytest.fixture
def token(make_user):
    return auth.issue_session(make_user("page-reader", username="alice").id)


def sign_in(client, token):
    client.cookies.clear()
    client.cookies.set("dt_token", token, domain="app.example", path="/")


def next_of(response, path="/api/auth/oidc/login"):
    assert response.status_code == 302
    location = urlsplit(response.headers["location"])
    assert (location.scheme, location.netloc, location.path) == ("", "", path)
    return parse_qs(location.query)["next"][0]


def raw_get(client, target):
    """Send *target* as it is; the client would otherwise resolve the dots itself."""
    url = client.base_url.copy_with(raw_path=target.encode())
    assert url.raw_path == target.encode()
    return client.get(url)


def test_off_by_default(monkeypatch):
    monkeypatch.delenv(STATIC_DIR_ENV, raising=False)
    app = build_app()
    before = list(app.router.routes)
    assert not mount_static_pages(app)
    assert list(app.router.routes) == before
    client = TestClient(app)
    assert client.get("/").json() == {"message": "api"}
    assert client.get("/chat").status_code == 404
    assert client.get("/auth/callback").status_code == 404


def test_a_wrong_directory_stops_the_start(tmp_path, monkeypatch):
    monkeypatch.setenv(STATIC_DIR_ENV, str(tmp_path / "absent"))
    with pytest.raises(RuntimeError, match="not a directory.*absent"):
        mount_static_pages(build_app())
    monkeypatch.setenv(STATIC_DIR_ENV, str(tmp_path))
    with pytest.raises(RuntimeError, match="no index.html"):
        mount_static_pages(build_app())


def test_every_backend_route_stays_with_the_backend():
    from deeptutor.adapters.tm_service.retrieval_endpoint import _ROUTE_PATH
    from deeptutor.api.main import app

    paths = {*iter_effective_route_paths(app), _ROUTE_PATH} - FASTAPI_PAGES
    assert {path for path in paths if not is_backend_path(path)} == set()


@pytest.mark.parametrize("path", ["/api", "/api/none", "/ws/none", "/files/none", "/internal/x"])
def test_an_unknown_backend_path_is_not_a_page(client, token, path):
    sign_in(client, token)
    response = client.get(path)
    assert response.status_code == 404
    assert response.json() == {"detail": "Not Found"}


def test_backend_answers_are_unchanged(client):
    assert client.get("/health/ready").json() == {"status": "ready"}
    assert client.get("/files/outputs/a.js").json() == {"output": "a.js"}
    assert client.get("/api/things").status_code == 405
    assert client.get("/api/auth/status").json()["authenticated"] is False
    assert "x-frame-options" not in client.get("/health/ready").headers


def test_a_signed_in_browser_gets_the_page_uncached(client, token):
    sign_in(client, token)
    for path in ("/chat", "/chat/abc", "/knowledge-bases/signals.v2", "/index.html", "/docs"):
        response = client.get(path)
        assert (response.status_code, response.text) == (200, PAGE), path
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["x-frame-options"] == "SAMEORIGIN"
        assert response.headers["referrer-policy"] == "same-origin"
    head = client.head("/chat")
    assert head.status_code == 200 and head.content == b""
    assert client.post("/chat").status_code == 405


def test_a_signed_out_browser_goes_straight_to_the_unified_login(client):
    response = client.get("/chat/abc?m=1&q=%E4%BF%A1")
    assert next_of(response) == "/chat/abc?m=1&q=%E4%BF%A1"
    assert response.headers["cache-control"] == "no-store"
    # A browser drops a __Host- cookie without these, and then nothing stops a login loop.
    cookie = response.headers["set-cookie"].lower()
    for attribute in (
        "__host-gradus_login_started=1",
        "secure",
        "httponly",
        "path=/",
        "max-age=15",
    ):
        assert attribute in cookie


def test_a_forged_session_is_signed_out(client, token):
    claims = jwt.get_unverified_claims(token)
    sign_in(client, jwt.encode(claims, "another-key", algorithm="HS256"))
    assert next_of(client.get("/chat")) == "/chat"


def test_an_expired_session_is_signed_out(client, token, monkeypatch):
    sign_in(client, token)
    assert client.get("/chat").status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(
            auth, "time", SimpleNamespace(time=lambda: jwt.get_unverified_claims(token)["exp"])
        )
        assert next_of(client.get("/chat")) == "/chat"


def test_a_revoked_session_is_signed_out(client, token):
    sign_in(client, token)
    revoke_session(token)
    assert next_of(client.get("/chat")) == "/chat"


@pytest.mark.parametrize(
    "target",
    [
        "//evil",
        "/%2Fevil/x",
        "/%5Cevil/x",
        "/https:%2F%2Fevil",
        "/index.html",
        "/unknown",
    ],
)
def test_the_return_address_stays_on_known_pages(client, target):
    assert next_of(raw_get(client, target)) == "/"


def test_a_session_that_is_never_accepted_ends_at_the_login_page(client):
    assert next_of(client.get("/chat")) == "/chat"
    assert next_of(client.get("/chat"), "/login") == "/chat"


@pytest.mark.parametrize("path", ["/login", "/login?sso=may_remain", "/login?next=%2Fchat"])
def test_the_login_page_opens_without_a_session(client, path):
    # Signing out ends here and must not start another sign-in by itself.
    response = client.get(path)
    assert (response.status_code, response.text) == (200, PAGE)
    assert "set-cookie" not in response.headers


def test_an_unreadable_account_store_is_not_a_sign_out(client, token, monkeypatch):
    def unavailable(_token):
        raise UserStoreUnavailable

    monkeypatch.setattr(static_pages, "decode_token", unavailable)
    sign_in(client, token)
    # The application answers this one with 503.
    with pytest.raises(UserStoreUnavailable):
        client.get("/chat")


def test_files_need_no_session_and_only_hashed_ones_are_kept(client):
    script = client.get("/assets/app-1a2b3c4d.js")
    assert script.text == "run()"
    assert script.headers["content-type"].startswith("text/javascript")
    assert script.headers["cache-control"] == "public, max-age=31536000, immutable"
    logo = client.get("/logo.svg")
    assert logo.headers["cache-control"] == "no-cache"
    assert logo.headers["x-content-type-options"] == "nosniff"
    again = client.get("/logo.svg", headers={"If-None-Match": logo.headers["etag"]})
    assert again.status_code == 304


@pytest.mark.parametrize("path", ["/assets/gone-1a2b3c4d.js", "/_next/static/old.css", "/.env"])
def test_a_missing_file_is_not_a_page(client, token, path):
    sign_in(client, token)
    response = client.get(path)
    assert response.status_code == 404 and PAGE not in response.text


@pytest.mark.parametrize(
    "target",
    [
        "/assets/%2e%2e/%2e%2e/secret.txt",
        "/%2e%2e/secret.txt",
        "/assets/..%2f..%2fsecret.txt",
        "/..%5csecret.txt",
        "/leak.txt",
        "/leak.txt%00.js",
        "//etc/hosts.txt",
    ],
)
def test_nothing_outside_the_directory_is_served(client, token, target):
    sign_in(client, token)
    response = raw_get(client, target)
    assert response.status_code == 404 and "secret" not in response.text


@pytest.mark.parametrize("target", ["/%2e/index.html", "/assets/%2e%2e/index.html", "//index.html"])
def test_no_spelling_of_the_index_skips_the_sign_in_check(client, target):
    response = raw_get(client, target)
    assert response.status_code in {302, 404} and PAGE not in response.text


def test_old_addresses(client):
    root = client.get("/?q=1")
    assert (root.status_code, root.headers["location"]) == (307, "/chat?q=1")
    for old in ("/books", "/mastery/topic%201"):
        moved = client.get(old + "?r=2")
        assert (moved.status_code, moved.headers["location"]) == (301, f"/learning{old}?r=2")
    assert client.get("/partners/groups").status_code == 404
    assert client.get("/bookshelf").status_code == 302


def test_build_id_is_for_signed_in_pages(client, token, site):
    assert client.get("/build-id").status_code == 401
    sign_in(client, token)
    response = client.get("/build-id")
    assert response.json() == {"build": "abc"}
    assert response.headers["cache-control"] == "no-store"
    (site / "build-id.json").unlink()
    assert client.get("/build-id").status_code == 404


def test_the_codex_callback_keeps_its_short_address(client, monkeypatch):
    received = []

    async def deliver(*args):
        received.append(args)

    monkeypatch.setattr(auth_router, "deliver_codex_oauth_callback", deliver)
    assert client.get("/auth/callback?code=c&state=s").status_code == 200
    assert received == [("c", "s", None)]


@pytest.mark.parametrize("engine", ["", "typescript-native"])
def test_the_real_application_with_the_switch_on(site, tmp_path, engine):
    """In a fresh process: the switch is read once, while the application is assembled."""
    code = (
        "from fastapi.testclient import TestClient\n"
        "from deeptutor.api.main import app\n"
        "c = TestClient(app, base_url='https://app.example', follow_redirects=False)\n"
        "for p in ('/', '/chat', '/openapi.json', '/api/none', '/api/sessions', '/health/live'):\n"
        "    print('GOT', p, c.get(p).status_code)\n"
    )
    env = {
        **os.environ,
        STATIC_DIR_ENV: str(site),
        "DEEPTUTOR_HOME": str(tmp_path / "home"),
        "DEEPTUTOR_CHAT_ENGINE": engine,
    }
    done = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=120
    )
    got = [line.split()[1:] for line in done.stdout.splitlines() if line.startswith("GOT")]
    assert got == [
        ["/", "307"],
        ["/chat", "302"],
        ["/openapi.json", "404"],
        ["/api/none", "404"],
        ["/api/sessions", "401"],
        ["/health/live", "200"],
    ], done.stderr[-2000:]
