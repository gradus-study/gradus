"""Stored account identifiers stay lower-case and reject case twins."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json

from deeptutor.multi_user.identity import USERS_FILE  # noqa: F401  (patched by fixture)


def test_creation_lowercases(mu_isolated_root):
    from deeptutor.multi_user import identity
    from deeptutor.services.auth import hash_password

    identity.save_user("Alice@Example.COM", hash_password("secret-pw-1"))
    stored = json.loads(identity.USERS_FILE.read_text())
    assert list(stored) == ["alice@example.com"]


def test_existing_mixed_case_identifier_rejects_case_twin(mu_isolated_root):
    from deeptutor.multi_user import identity
    from deeptutor.services.auth import hash_password

    identity.USERS_FILE.parent.mkdir(parents=True, exist_ok=True)
    identity.USERS_FILE.write_text(
        json.dumps({"LegacyUser": {"id": "u_1", "hash": hash_password("secret-pw-2"), "role": "user"}})
    )
    # A different spelling is refused, never folded onto the existing record.
    import pytest

    with pytest.raises(identity.UsernameConflict):
        identity.save_user("legacyuser", hash_password("secret-pw-3"))
    assert list(json.loads(identity.USERS_FILE.read_text())) == ["LegacyUser"]


def _client(create_client_app):
    import httpx

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=create_client_app), base_url="http://test")


def test_save_user_refuses_to_create_a_case_twin(mu_isolated_root):
    from deeptutor.multi_user import identity

    identity.save_user("first@x.com", "$2b$12$original", role="admin")
    identity.save_user("alice@x.com", "$2b$12$original-alice")
    try:
        identity.save_user("Alice@x.com", "$2b$12$attacker", create_only=True)
    except identity.UsernameConflict:
        pass
    else:
        raise AssertionError("expected UsernameConflict")
    try:
        identity.save_user("ALICE@x.com", "$2b$12$attacker")
    except identity.UsernameConflict:
        pass
    else:
        raise AssertionError("different spelling must not fold onto an existing key")
    assert identity.load_users()["alice@x.com"]["hash"] == "$2b$12$original-alice"
    # Same spelling is a plain update.
    identity.save_user("alice@x.com", "$2b$12$updated")
    assert identity.load_users()["alice@x.com"]["hash"] == "$2b$12$updated"


def test_create_only_refuses_exact_duplicate(mu_isolated_root):
    from deeptutor.multi_user import identity
    identity.save_user("bob@x.com", "$2b$12$bob")
    for name in ("bob@x.com",):
        try:
            identity.save_user(name, "$2b$12$new", create_only=True)
        except identity.UsernameConflict:
            continue
        raise AssertionError(f"create must refuse {name!r}")
    assert identity.load_users()["bob@x.com"]["hash"] == "$2b$12$bob"


def test_bcrypt_2y_hash_verifies():
    import bcrypt

    from deeptutor.services.auth import hash_password, verify_password

    legacy = hash_password("pw-2y-check").replace("$2b$", "$2y$", 1)
    assert verify_password("pw-2y-check", legacy) is True
    assert bcrypt.checkpw(b"pw-2y-check", legacy.encode())
