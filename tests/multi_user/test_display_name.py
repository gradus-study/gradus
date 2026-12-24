"""Display-name storage, validation and self-service API behaviour."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from fastapi import FastAPI
import httpx
import pytest

from deeptutor.multi_user.display_name import DisplayNameField, InvalidDisplayName


def _auth(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


@pytest.fixture
def display_name_app(mu_isolated_root, monkeypatch):
    """Auth router with two local accounts plus a token that has no record."""
    from deeptutor.api.routers import auth as auth_router
    from deeptutor.multi_user.identity import save_user
    from deeptutor.services.auth import TokenPayload

    alice = save_user("alice", "$2b$12$placeholder", role="admin")
    bob = save_user("bob", "$2b$12$placeholder", role="user")
    tokens = {
        "admin-token": TokenPayload(username="alice", role="admin", user_id=alice["id"]),
        "user-token": TokenPayload(username="bob", role="user", user_id=bob["id"]),
        "ghost-token": TokenPayload(username="ghost", role="user", user_id="u_ghost"),
    }
    monkeypatch.setattr(auth_router, "decode_token", lambda token: tokens.get(token))

    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/auth")
    return app, {"alice": alice, "bob": bob}


@pytest.mark.asyncio
async def test_display_name_set_get_clear_and_persist(display_name_app):
    from deeptutor.multi_user import identity

    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "  Alice   Wonderland  "},
        )
        assert response.status_code == 200
        assert response.json() == {"ok": True, "display_name": "Alice Wonderland"}

        profile = (await client.get("/api/auth/profile", headers=_auth("user-token"))).json()
        assert profile["display_name"] == "Alice Wonderland"
        status = (await client.get("/api/auth/status", headers=_auth("user-token"))).json()
        assert status["display_name"] == "Alice Wonderland"
        on_disk = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
        assert on_disk["bob"]["display_name"] == "Alice Wonderland"

        cleared = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": ""},
        )
        assert cleared.status_code == 200
        assert cleared.json() == {"ok": True, "display_name": None}
        profile = (await client.get("/api/auth/profile", headers=_auth("user-token"))).json()
        assert profile["display_name"] is None
    on_disk = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
    assert "display_name" not in on_disk["bob"]


def test_display_name_is_trimmed_collapsed_and_nfc_normalised():
    assert DisplayNameField.normalize("  alpha    beta  ") == "alpha beta"
    assert DisplayNameField.normalize("  Jose\u0301   Mari\u0301a  ") == "José María"
    assert DisplayNameField.normalize("\u00a0alpha\u00a0\u00a0beta\u00a0") == "alpha beta"
    assert DisplayNameField.normalize("") is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    [
        "x" * 41,
        "bad\x00name",
        "bad\nname",
        "bad\tname",
        "bad\u200bname",
        "   \t  ",
        "\u3164",
        "\u2800",
    ],
)
async def test_display_name_rejects_invalid_values(display_name_app, value):
    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": value},
        )
        assert response.status_code == 422
        assert response.json()["detail"]
        profile = (await client.get("/api/auth/profile", headers=_auth("user-token"))).json()
        assert profile["display_name"] is None


def test_display_name_validation_unit_rejects_invalid_values():
    for value in ("x" * 41, "bad\x00name", "bad\nname", "   \t  ", "bad\u200bname"):
        with pytest.raises(InvalidDisplayName):
            DisplayNameField.normalize(value)


@pytest.mark.parametrize(
    "value",
    [
        "\u3164",  # Hangul filler
        "\u2800",  # blank Braille pattern
        "\u115f",  # Hangul choseong filler
        "\u1160",  # Hangul jungseong filler
        "\uffa0",  # halfwidth Hangul filler
        "\u00a0",  # no-break space (str.isspace())
        " \u3164 ",
        "\u2800\u3164",
    ],
)
def test_visually_blank_names_are_rejected(value):
    with pytest.raises(InvalidDisplayName):
        DisplayNameField.normalize(value)


@pytest.mark.asyncio
async def test_display_name_raw_input_is_capped_before_scanning(display_name_app):
    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "x" * 201},
        )
    assert response.status_code == 422





def test_other_writers_preserve_display_name(mu_isolated_root):
    from deeptutor.multi_user import identity

    identity.save_user("alice", "$2b$12$placeholder", role="admin")
    identity.save_user("bob", "$2b$12$placeholder", role="user")
    assert identity.set_display_name("bob", "Bobby") is not None

    assert identity.set_role("bob", "teacher")
    assert identity.set_avatar("bob", "icon:leaf:teal")
    assert identity.set_password("bob", "$2b$12$newhash") is not None
    # load_users() rewrites records through _canonical_record; the field must
    # survive that round-trip as well as the public listing.
    assert identity.load_users()["bob"]["display_name"] == "Bobby"
    users = {user["username"]: user for user in identity.list_user_info()}
    assert users["bob"]["display_name"] == "Bobby"


def test_set_role_writes_under_the_users_lock(mu_isolated_root, monkeypatch):
    from deeptutor.multi_user import identity

    identity.save_user("alice", "$2b$12$placeholder", role="admin")
    identity.save_user("bob", "$2b$12$placeholder", role="user")

    seen: list[bool] = []
    real_load = identity.load_users

    def spy(*args, **kwargs):
        seen.append(identity._USERS_WRITE_LOCK.locked())
        return real_load(*args, **kwargs)

    monkeypatch.setattr(identity, "load_users", spy)
    assert identity.set_role("bob", "teacher")
    assert seen == [True]


def test_legacy_records_leave_file_bytes_unchanged(mu_isolated_root):
    from deeptutor.multi_user import identity

    legacy = {
        name: {
            "id": f"u_{name}",
            "hash": "$2b$12$placeholder",
            "role": role,
            "created_at": "2026-01-01T00:00:00+00:00",
            "disabled": False,
            "avatar": "",
            "must_change_password": False,
        }
        for name, role in (("alice", "admin"), ("bob", "user"))
    }
    identity.USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    identity.USERS_FILE.write_text(
        json.dumps(legacy, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    before = identity.USERS_FILE.read_bytes()

    loaded = identity.load_users()
    assert "display_name" not in loaded["bob"]
    users = {user["username"]: user for user in identity.list_user_info()}
    assert users["bob"]["display_name"] is None
    assert identity.USERS_FILE.read_bytes() == before


@pytest.mark.parametrize("stored", ["x" * 41, "bad\x00name", "\u3164"])
def test_invalid_stored_display_name_reads_as_unset_without_rewrite(mu_isolated_root, stored):
    from deeptutor.multi_user import identity

    identity.save_user("alice", "$2b$12$placeholder", role="admin")
    identity.save_user("bob", "$2b$12$placeholder", role="user")
    # Normalise once so the base records are canonical (save_user omits
    # must_change_password, which load_users adds on first read).
    identity.load_users()
    on_disk = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
    on_disk["bob"]["display_name"] = stored
    identity.USERS_FILE.write_text(
        json.dumps(on_disk, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    before = identity.USERS_FILE.read_bytes()

    # Canonicalisation keeps the raw value (no rewrite), but responses see None.
    assert identity.load_users()["bob"]["display_name"] == stored
    users = {user["username"]: user for user in identity.list_user_info()}
    assert users["bob"]["display_name"] is None
    assert identity.USERS_FILE.read_bytes() == before


def test_save_user_preserves_existing_display_name(mu_isolated_root):
    from deeptutor.multi_user.identity import load_users, save_user, set_display_name

    save_user("alice", "$2b$12$placeholder", role="admin")
    assert set_display_name("alice", "Alice") is not None

    # A password re-save rebuilds the record; the display name must survive.
    save_user("alice", "$2b$12$newhash", role="admin")
    assert load_users()["alice"]["display_name"] == "Alice"


@pytest.mark.asyncio
async def test_display_name_only_changes_the_callers_record(display_name_app):
    from deeptutor.multi_user.identity import list_user_info

    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "Bob's label"},
        )
        assert response.status_code == 200
    users = {user["username"]: user for user in list_user_info()}
    assert users["bob"]["display_name"] == "Bob's label"
    assert users["alice"]["display_name"] is None


@pytest.mark.asyncio
async def test_status_and_profile_include_display_name(display_name_app):
    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "Bobby"},
        )

        profile = (await client.get("/api/auth/profile", headers=_auth("user-token"))).json()
        assert profile["display_name"] == "Bobby"
        assert profile["username"] == "bob"

        status = (await client.get("/api/auth/status", headers=_auth("user-token"))).json()
        assert status["display_name"] == "Bobby"
        assert status["username"] == "bob"

        anonymous = (await client.get("/api/auth/status")).json()
        assert anonymous["authenticated"] is False
        assert anonymous["display_name"] is None


@pytest.mark.asyncio
async def test_admin_user_list_includes_display_name_and_username(display_name_app):
    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "Bobby"},
        )
        response = await client.get("/api/auth/users", headers=_auth("admin-token"))
        assert response.status_code == 200
        rows = {row["username"]: row for row in response.json()}
        assert rows["bob"]["display_name"] == "Bobby"
        assert rows["alice"]["display_name"] is None


@pytest.mark.asyncio
async def test_existing_records_without_display_name_still_load(display_name_app):
    from deeptutor.multi_user import identity

    app, _ = display_name_app
    before = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
    assert "display_name" not in before["alice"]
    assert "display_name" not in before["bob"]

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        profile = (await client.get("/api/auth/profile", headers=_auth("admin-token"))).json()
        assert profile["display_name"] is None

        await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("user-token"),
            json={"display_name": "Bobby"},
        )
    after = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
    assert "display_name" not in after["alice"]
    assert after["bob"]["display_name"] == "Bobby"


@pytest.mark.asyncio
async def test_display_name_update_requires_authentication(display_name_app):
    app, _ = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.put(
            "/api/auth/profile/display-name",
            json={"display_name": "Anonymous"},
        )
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_display_name_ghost_identity_is_unauthenticated(
    display_name_app
):
    app, users = display_name_app
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        ghost = await client.put(
            "/api/auth/profile/display-name",
            headers=_auth("ghost-token"),
            json={"display_name": "Ghost"},
        )
        assert ghost.status_code == 401


    from deeptutor.multi_user.identity import load_users

    assert load_users()["bob"]["id"] == users["bob"]["id"]
    assert "display_name" not in load_users()["bob"]
