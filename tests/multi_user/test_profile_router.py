# Modified by the Gradus project, 2026.
"""Router-level tests for the self-service profile/avatar endpoints.

These mount the real auth router on a throwaway FastAPI app with
``AUTH_ENABLED`` forced on and ``decode_token`` stubbed, so the full
dependency chain (``require_auth`` → contextvar install → handler) runs
against the isolated user store from ``mu_isolated_root``.
"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP_BYTES = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 64
GIF_BYTES = b"GIF89a" + b"\x00" * 64
SVG_BYTES = b"<svg xmlns='http://www.w3.org/2000/svg'></svg>"


def _auth(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


@pytest.fixture
def profile_client(mu_isolated_root, monkeypatch):
    """TestClient over the auth router with two seeded users and stub tokens.

    Returns ``(client, users)`` where ``users`` maps username → stored record.
    Valid bearer tokens: ``admin-token`` (alice), ``user-token`` (bob), and
    ``ghost-token`` (a valid JWT whose user is absent from the local store,
    exercising missing local accounts).
    """
    import deeptutor.api.routers.auth as auth_router
    from deeptutor.multi_user.identity import save_user
    from deeptutor.services.auth import TokenPayload

    alice = save_user("alice", "$2b$12$placeholder", role="admin")
    bob = save_user("bob", "$2b$12$placeholder", role="user")
    standard = save_user("sam", "$2b$12$placeholder", role="user")

    tokens = {
        "admin-token": TokenPayload(username="alice", role="admin", user_id=alice["id"]),
        "user-token": TokenPayload(username="bob", role="user", user_id=bob["id"]),
        "standard-token": TokenPayload(username="sam", role="user", user_id=standard["id"]),
        "ghost-token": TokenPayload(username="ghost", role="user", user_id="u_ghost"),
    }
    monkeypatch.setattr(auth_router, "decode_token", lambda token: tokens.get(token))

    app = FastAPI()
    app.include_router(auth_router.router, prefix="/api/auth")
    return TestClient(app), {"alice": alice, "bob": bob, "sam": standard}


def test_profile_endpoints_require_auth(profile_client):
    client, users = profile_client
    requests = [
        ("get", "/api/auth/profile", {}),
        ("put", "/api/auth/profile", {"json": {"avatar": ""}}),
        ("put", "/api/auth/profile/avatar", {"files": {"file": ("a.png", PNG_BYTES)}}),
        ("delete", "/api/auth/profile/avatar", {}),
        ("get", f"/api/auth/avatar/{users['bob']['id']}", {}),
    ]
    for method, url, kwargs in requests:
        response = getattr(client, method)(url, **kwargs)
        assert response.status_code == 401, f"{method.upper()} {url}"


def test_get_profile_returns_own_record(profile_client):
    client, users = profile_client
    body = client.get("/api/auth/profile", headers=_auth("user-token")).json()
    assert body["username"] == "bob"
    assert body["role"] == "user"
    assert body["id"] == users["bob"]["id"]
    assert body["avatar"] == ""


def test_get_profile_denies_unknown_token_identity(profile_client):
    client, _ = profile_client
    response = client.get("/api/auth/profile", headers=_auth("ghost-token"))
    assert response.status_code == 401


def test_put_profile_sets_marker_on_own_record_only(profile_client):
    from deeptutor.multi_user.identity import load_users

    client, _ = profile_client
    response = client.put(
        "/api/auth/profile",
        headers=_auth("user-token"),
        json={"avatar": "icon:leaf:teal"},
    )
    assert response.status_code == 200
    users = load_users()
    assert users["bob"]["avatar"] == "icon:leaf:teal"
    assert users["alice"]["avatar"] == ""


def test_about_me_endpoints_are_self_service(profile_client):
    from deeptutor.multi_user.identity import load_users

    client, _ = profile_client
    url = "/api/auth/profile/about_me"
    empty = {"address": "", "free_text": ""}

    assert client.get(url).status_code == 401
    assert client.put(url, json=empty).status_code == 401
    assert client.get(url, headers=_auth("user-token")).json() == empty
    assert client.get(url, headers=_auth("admin-token")).json() == empty
    assert client.get(url, headers=_auth("standard-token")).json() == empty
    assert client.get(url, headers=_auth("ghost-token")).status_code == 401

    response = client.put(
        url,
        headers=_auth("user-token"),
        json={"address": "小林", "free_text": "  我学数学。\n喜欢先看定义。  "},
    )
    assert response.status_code == 200
    assert response.json() == {"address": "小林", "free_text": "  我学数学。\n喜欢先看定义。  "}
    assert client.get(url, headers=_auth("user-token")).json() == response.json()
    users = load_users()
    assert users["bob"]["about_me"] == response.json()
    assert users["alice"].get("about_me") is None
    assert users["sam"].get("about_me") is None

    cleared = client.put(url, headers=_auth("user-token"), json=empty)
    assert cleared.status_code == 200
    assert cleared.json() == empty

    invalid = client.put(
        url, headers=_auth("user-token"), json={"address": " padded", "free_text": ""}
    )
    assert invalid.status_code == 422


def test_about_me_has_no_admin_write_route_or_retired_routes(profile_client):
    client, _ = profile_client
    for url in (
        "/api/auth/users/bob/about_me",
        "/api/auth/users/bob/learner-profile",
        "/api/auth/profile/learner-profile",
    ):
        assert client.get(url, headers=_auth("admin-token")).status_code == 404
        assert client.put(url, headers=_auth("admin-token"), json={}).status_code == 404


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"address": "only one field"},
        {"address": "", "free_text": None},
        {"address": "", "free_text": "", "user_id": "alice"},
        {"address": "a\nb", "free_text": ""},
        {"address": "x" * 41, "free_text": ""},
        {"address": "", "free_text": "x" * 2001},
    ],
)
def test_about_me_rejects_invalid_replacements(profile_client, value):
    client, _ = profile_client
    response = client.put("/api/auth/profile/about_me", headers=_auth("user-token"), json=value)
    assert response.status_code == 422
    assert client.get("/api/auth/profile/about_me", headers=_auth("user-token")).json() == {
        "address": "",
        "free_text": "",
    }


def test_about_me_logs_only_lengths(profile_client, mu_isolated_root):
    client, _ = profile_client
    value = {"address": "SYNTHETIC-PRIVATE-NAME", "free_text": "SYNTHETIC-PRIVATE-TEXT"}
    response = client.put("/api/auth/profile/about_me", headers=_auth("user-token"), json=value)
    assert response.status_code == 200
    audit = (mu_isolated_root / "data/system/audit/usage.jsonl").read_text()
    assert "address_length" in audit and "free_text_length" in audit
    assert value["address"] not in audit and value["free_text"] not in audit


def test_put_profile_rejects_img_and_malformed_markers(profile_client):
    client, _ = profile_client
    for bad in ("img:1", "icon:Leaf:teal", "icon:a:b:c", "../etc/passwd"):
        response = client.put(
            "/api/auth/profile",
            headers=_auth("user-token"),
            json={"avatar": bad},
        )
        assert response.status_code == 422, bad


def test_upload_avatar_stores_file_and_bumps_version(profile_client):
    from deeptutor.multi_user.identity import get_avatar_file, load_users

    client, users = profile_client
    bob_id = users["bob"]["id"]

    first = client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.png", PNG_BYTES, "image/png")},
    )
    assert first.status_code == 200
    assert first.json()["avatar"] == "img:1"
    stored = get_avatar_file(bob_id)
    assert stored is not None and stored.suffix == ".png"

    # Re-upload in another format: version bumps, stale extension is removed.
    second = client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.webp", WEBP_BYTES, "image/webp")},
    )
    assert second.status_code == 200
    assert second.json()["avatar"] == "img:2"
    stored = get_avatar_file(bob_id)
    assert stored is not None and stored.suffix == ".webp"
    assert load_users()["bob"]["avatar"] == "img:2"


def test_upload_avatar_validates_by_magic_bytes_not_filename(profile_client):
    client, _ = profile_client
    # Claimed PNG name/content-type, but GIF and SVG bytes must be rejected.
    for payload in (GIF_BYTES, SVG_BYTES):
        response = client.put(
            "/api/auth/profile/avatar",
            headers=_auth("user-token"),
            files={"file": ("totally-a.png", payload, "image/png")},
        )
        assert response.status_code == 415


def test_upload_avatar_enforces_size_cap(profile_client):
    client, _ = profile_client
    oversized = PNG_BYTES + b"\x00" * (1024 * 1024)
    response = client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("big.png", oversized, "image/png")},
    )
    assert response.status_code == 413


def test_delete_avatar_removes_file_and_resets_marker(profile_client):
    from deeptutor.multi_user.identity import get_avatar_file, load_users

    client, users = profile_client
    client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.png", PNG_BYTES, "image/png")},
    )

    response = client.delete("/api/auth/profile/avatar", headers=_auth("user-token"))
    assert response.status_code == 200
    assert get_avatar_file(users["bob"]["id"]) is None
    assert load_users()["bob"]["avatar"] == ""


def test_picking_icon_after_upload_drops_the_image_file(profile_client):
    from deeptutor.multi_user.identity import get_avatar_file

    client, users = profile_client
    client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.png", PNG_BYTES, "image/png")},
    )
    client.put(
        "/api/auth/profile",
        headers=_auth("user-token"),
        json={"avatar": "icon:leaf:teal"},
    )
    assert get_avatar_file(users["bob"]["id"]) is None


def test_avatar_serving_headers_and_visibility(profile_client):
    client, users = profile_client
    client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.png", PNG_BYTES, "image/png")},
    )

    # Any authenticated user may view (admin table shows all avatars).
    response = client.get(f"/api/auth/avatar/{users['bob']['id']}", headers=_auth("admin-token"))
    assert response.status_code == 200
    assert response.content == PNG_BYTES
    assert response.headers["content-type"] == "image/png"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "private" in response.headers["cache-control"]


def test_admin_user_deletion_removes_avatar_file(profile_client):
    """Deleting an account must not leave its avatar image orphaned on disk."""
    from deeptutor.multi_user.identity import get_avatar_file

    client, users = profile_client
    client.put(
        "/api/auth/profile/avatar",
        headers=_auth("user-token"),
        files={"file": ("photo.png", PNG_BYTES, "image/png")},
    )
    assert get_avatar_file(users["bob"]["id"]) is not None

    response = client.delete("/api/auth/users/bob", headers=_auth("admin-token"))
    assert response.status_code == 200
    assert get_avatar_file(users["bob"]["id"]) is None


def test_avatar_serving_rejects_missing_and_malformed_ids(profile_client):
    client, users = profile_client
    # No avatar stored for alice yet.
    missing = client.get(f"/api/auth/avatar/{users['alice']['id']}", headers=_auth("user-token"))
    assert missing.status_code == 404
    # Traversal-shaped ids never reach the filesystem layer.
    for bad in ("..%2F..%2Fauth_secret", ".."):
        response = client.get(f"/api/auth/avatar/{bad}", headers=_auth("user-token"))
        assert response.status_code == 404, bad


def test_auth_status_exposes_avatar_marker(profile_client):
    client, _ = profile_client
    client.put(
        "/api/auth/profile",
        headers=_auth("user-token"),
        json={"avatar": "icon:star:rose"},
    )
    body = client.get("/api/auth/status", headers=_auth("user-token")).json()
    assert body["authenticated"] is True
    assert body["avatar"] == "icon:star:rose"

    anonymous = client.get("/api/auth/status").json()
    assert anonymous["authenticated"] is False
    assert anonymous["avatar"] == ""
