"""Optional display name on admin-created accounts (POST /api/auth/users)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from fastapi import FastAPI
import httpx
import pytest


@pytest.fixture
def create_client(mu_isolated_root, seed_user, monkeypatch):
    """Auth router with an admin token, an ordinary-user token, and ASGI transport."""
    import deeptutor.api.routers.auth as auth_router
    from deeptutor.services.auth import TokenPayload

    admin = seed_user("root", role="admin")
    user = seed_user("alice", role="user")
    tokens = {
        "admin-token": TokenPayload(username="root", role="admin", user_id=admin["id"]),
        "user-token": TokenPayload(username="alice", role="user", user_id=user["id"]),
    }
    monkeypatch.setattr(auth_router, "decode_token", lambda token: tokens.get(token))

    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/auth")
    return app, {
        "admin": {"Authorization": "Bearer admin-token"},
        "user": {"Authorization": "Bearer user-token"},
    }


async def _usernames(app: FastAPI, headers: dict[str, str]) -> set[str]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/api/auth/users", headers=headers)
    return {row["username"] for row in response.json()}


def _stored_users() -> dict:
    from deeptutor.multi_user import identity

    return json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))


@pytest.mark.asyncio
async def test_create_with_display_name_stores_returns_and_lists_it(create_client):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={
                "username": "bob",
                "password": "bob-password-123",
                "display_name": "  Bob   Builder  ",
            },
        )

        assert response.status_code == 201
        created = response.json()
        assert created["username"] == "bob"
        assert created["display_name"] == "Bob Builder"

        assert _stored_users()["bob"]["display_name"] == "Bob Builder"

        users = {
            row["username"]: row
            for row in (await client.get("/api/auth/users", headers=headers["admin"])).json()
        }
    assert users["bob"]["display_name"] == "Bob Builder"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"display_name": None},
        {"display_name": ""},
    ],
)
async def test_create_without_display_name_leaves_the_field_unset(create_client, payload):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "carol", "password": "carol-password-123", **payload},
        )

    assert response.status_code == 201
    assert response.json()["display_name"] is None
    assert "display_name" not in _stored_users()["carol"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "x" * 41,
        "bad\x00name",
        "bad\nname",
        "bad\u200bname",
        "   ",
        "\u00a0",
        "\u2800",
        "\u3164",
        "x" * 201,
    ],
)
async def test_invalid_display_name_is_422_and_creates_nothing(create_client, value):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "dave", "password": "dave-password-123", "display_name": value},
        )

    assert response.status_code == 422
    assert response.json()["detail"]
    assert await _usernames(app, headers["admin"]) == {"root", "alice"}


@pytest.mark.asyncio
async def test_display_name_length_boundary(create_client):
    """Exactly 40 characters is stored; 41 is rejected before creation."""
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        ok = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "forty", "password": "forty-password-123", "display_name": "x" * 40},
        )
        too_long = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "forty1", "password": "forty-password-123", "display_name": "x" * 41},
        )

    assert ok.status_code == 201
    assert ok.json()["display_name"] == "x" * 40
    assert _stored_users()["forty"]["display_name"] == "x" * 40
    assert too_long.status_code == 422
    assert await _usernames(app, headers["admin"]) == {"root", "alice", "forty"}


@pytest.mark.asyncio
@pytest.mark.asyncio
async def test_vanished_record_reports_404_instead_of_silent_success(create_client, monkeypatch):
    """If the record disappears before the name is stored, the create errors."""
    app, headers = create_client
    from deeptutor.multi_user import identity

    monkeypatch.setattr(identity, "set_display_name", lambda *args, **kwargs: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "ghost", "password": "ghost-password-123", "display_name": "Ghost"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "User not found"


@pytest.mark.asyncio
async def test_create_requires_admin(create_client):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["user"],
            json={"username": "dave", "password": "dave-password-123", "display_name": "Dave"},
        )

    assert response.status_code == 403
    assert await _usernames(app, headers["admin"]) == {"root", "alice"}


@pytest.mark.asyncio
async def test_csv_import_creates_users_without_a_display_name(create_client):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users/import",
            headers=headers["admin"],
            files={
                "file": (
                    "users.csv",
                    b"username,password\nfrank,frank-password-123\n",
                    "text/csv",
                )
            },
        )

    assert response.status_code == 200
    assert response.json()["results"][0]["user"]["display_name"] is None
    assert await _usernames(app, headers["admin"]) == {"root", "alice", "frank"}


@pytest.mark.asyncio
async def test_admin_create_rejects_case_twin_and_keeps_hash(create_client):
    app, headers = create_client
    before = _stored_users()["alice"]["hash"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "ALICE", "password": "another-pass-1"},
        )
    assert response.status_code == 409
    assert _stored_users()["alice"]["hash"] == before
    assert set(_stored_users()) == {"root", "alice"}


@pytest.mark.asyncio
async def test_admin_create_stores_lowercase_identifier(create_client):
    app, headers = create_client
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/auth/users",
            headers=headers["admin"],
            json={"username": "Carol@Example.com", "password": "carol-pass-1"},
        )
    assert response.status_code == 201
    assert response.json()["username"] == "carol@example.com"
    assert "carol@example.com" in _stored_users()


