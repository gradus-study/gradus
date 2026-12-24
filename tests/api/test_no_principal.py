"""Entry points without a signed-in account, using the deployed app and real account store."""

from fastapi.testclient import TestClient
import pytest
from starlette.websockets import WebSocketDisconnect

from tests.multi_user.conftest import mu_isolated_root as mu_isolated_root

pytestmark = pytest.mark.no_account


@pytest.fixture
def deployed_client(mu_isolated_root):
    from deeptutor.api.main import app

    yield TestClient(app, raise_server_exceptions=True)


def test_http_without_identity_is_401(deployed_client):
    response = deployed_client.get("/api/sessions")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_optional_identity_returns_none_for_a_deleted_context_account(mu_isolated_root, make_user):
    from deeptutor.access.account import account_context, get_current_user_or_none
    from deeptutor.multi_user.identity import delete_user

    user = make_user("deleted-context-user")
    with account_context(user.id):
        delete_user(user.username)
        assert get_current_user_or_none() is None


def test_deployment_github_token_is_not_lent_without_an_identity(mu_isolated_root, monkeypatch):
    from deeptutor.services.search.sources.github import deployment_credentials

    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-deployment-token")
    assert deployment_credentials() is None


@pytest.mark.parametrize("role", ["admin", "user"])
def test_deployment_github_token_requires_stored_admin(make_user, monkeypatch, role):
    from deeptutor.access.account import account_context
    from deeptutor.services.search.sources.github import deployment_credentials

    user = make_user(f"research-{role}", role=role)
    monkeypatch.setenv("GITHUB_TOKEN", "synthetic-deployment-token")
    with account_context(user.id):
        assert (deployment_credentials() is not None) == (role == "admin")


@pytest.mark.parametrize("path", ["Dockerfile", "deploy/prod/compose.yaml", "web/next.config.js"])
def test_deployment_files_do_not_publish_retired_auth_toggle(path):
    from pathlib import Path

    content = (Path(__file__).resolve().parents[2] / path).read_text()
    assert "AUTH_ENABLED" not in content


def test_sse_without_identity_is_401(deployed_client):
    with deployed_client.stream("GET", "/api/knowledge-bases/tasks/test-task/stream") as response:
        assert response.status_code == 401


@pytest.mark.parametrize("unknown_account", [False, True], ids=["missing", "unknown"])
@pytest.mark.parametrize("origin", [None, "https://attacker.example"])
def test_ws_without_identity_closes_with_auth_code(
    deployed_client, make_user, unknown_account, origin
):
    from deeptutor.multi_user.identity import delete_user
    from deeptutor.services.auth import create_token

    url = "/ws"
    if unknown_account:
        user = make_user("unknown-account", username="missing", role="admin")
        token = create_token(user.username, user.role, user.id)
        delete_user(user.username)
        url += f"?token={token}"
    with pytest.raises(WebSocketDisconnect) as error:
        with deployed_client.websocket_connect(url, headers={"Origin": origin} if origin else {}):
            pass
    assert error.value.code == 4001


@pytest.mark.parametrize("origin", ["https://attacker.example", "null", ""])
def test_ws_authenticated_upgrade_rejects_present_disallowed_origin(
    deployed_client, make_user, origin
):
    from deeptutor.services.auth import issue_session

    token = issue_session(make_user("ws-origin-user").id)
    with pytest.raises(WebSocketDisconnect) as error:
        with deployed_client.websocket_connect(
            "/ws", headers={"Authorization": f"Bearer {token}", "Origin": origin}
        ):
            pass
    assert error.value.code == 4003


@pytest.mark.parametrize(
    ("headers", "expected"),
    [
        ({"Origin": "http://localhost:3000"}, 200),
        ({"Referer": "http://localhost:3000/settings?view=account"}, 200),
        ({"Referer": "http://localhost:3000"}, 200),
        ({}, 403),
        ({"Origin": "null", "Referer": "http://localhost:3000/settings"}, 403),
        ({"Origin": "", "Referer": "http://localhost:3000/settings"}, 403),
        ({"Origin": "https://attacker.example", "Referer": "http://localhost:3000"}, 403),
        ({"Referer": "https://attacker.example/settings"}, 403),
        ({"Referer": "http://localhost:3000.attacker.example/settings"}, 403),
        ({"Referer": "http://attacker@localhost:3000/settings"}, 403),
        ({"Referer": "http://localhost:invalid/settings"}, 403),
        ({"Referer": "/settings"}, 403),
    ],
)
def test_cookie_logout_requires_origin_or_referer_origin(
    deployed_client, make_user, headers, expected
):
    from deeptutor.services.auth import decode_token, issue_session

    token = issue_session(make_user("cookie-origin-user").id)
    deployed_client.cookies.set("dt_token", token)
    response = deployed_client.post("/api/auth/logout", headers=headers)
    assert response.status_code == expected
    assert (decode_token(token) is None) == (expected == 200)


def test_bearer_mutation_skips_origin_check_even_with_cookie(deployed_client, make_user):
    from deeptutor.services.auth import decode_token, issue_session

    token = issue_session(make_user("bearer-origin-user").id)
    deployed_client.cookies.set("dt_token", token)
    response = deployed_client.post(
        "/api/auth/logout",
        headers={"Authorization": f"Bearer {token}", "Origin": "https://attacker.example"},
    )
    assert response.status_code == 200
    assert decode_token(token) is None


def test_http_unknown_account_is_401(deployed_client, make_user):
    from deeptutor.multi_user.identity import delete_user
    from deeptutor.services.auth import create_token

    user = make_user("unknown-account", username="missing", role="admin")
    token = create_token(user.username, user.role, user.id)
    delete_user(user.username)
    assert (
        deployed_client.get(
            "/api/sessions", headers={"Authorization": f"Bearer {token}"}
        ).status_code
        == 401
    )


def test_http_token_role_cannot_promote_stored_account(deployed_client, make_user):
    from deeptutor.services.auth import create_token

    user = make_user("ordinary-user")
    headers = {"Authorization": f"Bearer {create_token(user.username, 'admin', user.id)}"}
    response = deployed_client.get("/api/auth/profile", headers=headers)
    assert response.status_code == 200
    assert response.json()["role"] == "user"
    assert deployed_client.get("/api/auth/users", headers=headers).status_code == 403


@pytest.mark.asyncio
async def test_background_missing_capture_is_denied(mu_isolated_root):
    from deeptutor.access import Unauthenticated
    from deeptutor.api.routers.knowledge import run_upload_processing_task

    with pytest.raises(Unauthenticated):
        await run_upload_processing_task(
            "test-kb", str(mu_isolated_root / "kb"), [], "test-task", owner=None
        )


def test_failed_capture_and_deleted_captured_account_are_denied(mu_isolated_root, make_user):
    from deeptutor.access import Unauthenticated
    from deeptutor.access.account import account_context, capture_user_context
    from deeptutor.multi_user.identity import delete_user

    with pytest.raises(Unauthenticated):
        capture_user_context()
    user = make_user("job-user")
    with account_context(user.id):
        captured = capture_user_context()
    delete_user(user.username)
    with pytest.raises(Unauthenticated):
        with captured():
            pytest.fail("A deleted job owner must never execute.")


@pytest.mark.asyncio
async def test_sdk_requires_account(mu_isolated_root):
    from deeptutor.access import Unauthenticated
    from deeptutor.app import DeepTutorApp

    with pytest.raises(Unauthenticated):
        await DeepTutorApp().start_turn({"content": "hello"})


def test_sdk_does_not_expose_retired_favorites(mu_isolated_root, make_user):
    from deeptutor.app import DeepTutorApp

    user = make_user("sdk-user")
    app = DeepTutorApp(account_id=user.id)
    assert not hasattr(app, "notebooks")
    assert not hasattr(app, "create_notebook")
    assert not hasattr(app, "list_notebooks")
