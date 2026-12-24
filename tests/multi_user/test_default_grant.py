"""Default grant inheritance, reset, and admin HTTP behavior."""

from __future__ import annotations

import json

from fastapi import FastAPI
import httpx
import pytest


def test_user_registry_cache_hits_invalidates_and_guards_stale_put(
    mu_isolated_root, seed_user, monkeypatch
):
    from deeptutor.multi_user import identity

    admin = seed_user("admin", role="admin")
    alice = seed_user("alice")
    identity.UserRegistryCache.invalidate()
    reads = 0
    read_json = identity._read_json

    def counting_read(path):
        nonlocal reads
        reads += 1
        return read_json(path)

    monkeypatch.setattr(identity, "_read_json", counting_read)
    assert identity.get_user_by_id(alice["id"])[0] == "alice"
    assert identity.get_user_by_id(alice["id"])[0] == "alice"
    assert identity.get_user_by_id(admin["id"])[0] == "admin"
    assert reads == 1
    bob = seed_user("bob")
    assert identity.get_user_by_id(bob["id"])[0] == "bob"
    assert reads > 1
    identity.UserRegistryCache.invalidate()
    identity.UserRegistryCache.put(
        {"stale": {"id": "u_stale"}}, expected_key=(identity.USERS_FILE, 0, 0, 0, 0)
    )
    assert identity.UserRegistryCache.get() is None


@pytest.mark.parametrize(
    "legacy_fields",
    [
        {"preset": "learner"},
        {"learning_policy": {"age_band": "9-12"}},
        {"preset": "learner", "learning_policy": {"age_band": "9-12"}},
    ],
    ids=["preset", "learning-policy", "both"],
)
def test_user_registry_silently_drops_retired_fields_on_load_and_save(
    mu_isolated_root, seed_user, caplog, legacy_fields
):
    from deeptutor.multi_user import identity

    seed_user("admin", role="admin")
    seed_user("alice")
    users = identity.load_users()
    alice = dict(users["alice"])
    users["alice"].update(legacy_fields)
    identity.USERS_FILE.write_text(json.dumps(users), encoding="utf-8")
    identity.UserRegistryCache.invalidate()

    with caplog.at_level("WARNING", logger="deeptutor.multi_user.identity"):
        loaded = identity.load_users()
        assert loaded["alice"] == alice
        identity.save_user("bob", "unused-fixture-hash")

    saved = json.loads(identity.USERS_FILE.read_text(encoding="utf-8"))
    assert saved["alice"] == alice
    assert "bob" in saved
    assert not caplog.records















