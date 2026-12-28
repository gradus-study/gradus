# MIT-licensed project file (not derived from DeepTutor sources).
"""A deleted account loses its credentials at once and its data after 30 days.

Most cases here are about what has to stay: when anything does not match, nothing is removed.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import quote

from fastapi import FastAPI
import httpx
import pytest

from deeptutor.access import casdoor_grants, library
from deeptutor.access.account import account_context
from deeptutor.access.provisioning import ProvisioningError
from deeptutor.api import main as api_main
from deeptutor.multi_user import application_sessions, deleted_accounts, identity, paths
from deeptutor.multi_user.models import LOCAL_ADMIN_ID
from deeptutor.services.ocr_incremental import service as ocr_service
from deeptutor.services.workspace.ownership import shared_content_root
from tests.access.test_account_deletion import (
    delete,
    people,  # noqa: F401
    provider,  # noqa: F401
)
from tests.access.test_casdoor_grants import permission
from tests.api.test_main_catalog_prebuild_lifespan import (
    FakeContainer,
    _patch_lifespan_dependencies,
)
from tests.multi_user.test_ocr_queue_delete import write_queue

DAY = timedelta(days=1)
FIXED_NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


class FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        return FIXED_NOW if tz is None else FIXED_NOW.astimezone(tz)


@pytest.fixture
def casdoor(provider):  # noqa: F811
    default = permission("default", "tool:brainstorm", groups=["gradus/default-standard"])
    provider.permissions = [default]
    return provider


@pytest.fixture
def ids(casdoor, people, monkeypatch):  # noqa: F811
    """Two students with data, and a third whose id only begins like that of the first."""
    people["near"] = identity.save_user("near", "hash", user_id=people["alice"] + "0")["id"]
    casdoor.add_user(people["near"], "near")
    for name in ("alice", "alice-b", "near"):
        write(home(people[name]) / "user" / "chat_history.db", "chat of " + name)
        library_of(people[name], "notes")
    monkeypatch.setattr(deleted_accounts, "datetime", FixedDateTime)
    return people


def home(user_id: str) -> Path:
    return paths.USERS_ROOT / user_id


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def library_of(user_id: str, name: str, root: Path | None = None, **entry) -> Path:
    root = root or home(user_id) / "knowledge_bases"
    config = root / "kb_config.json"
    stored = json.loads(config.read_text()) if config.exists() else {"knowledge_bases": {}}
    stored["knowledge_bases"][name] = {"path": name, **entry}
    write(config, json.dumps(stored))
    return write(root / name / "raw" / "book.txt", f"{name} of {user_id}").parents[1]


def share(casdoor, user_id, reference="kb:notes", **who):
    encoded = "knowledge_base:account%3A" + user_id + "%3A" + reference.replace(":", "%3A")
    casdoor.permissions.append(permission("share", encoded, **(who or {"users": ["gradus/bob"]})))


def tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(
            encoding="utf-8", errors="backslashreplace"
        )
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.suffix != ".lock"
    }


def record() -> dict:
    return json.loads(deleted_accounts._record_file().read_text(encoding="utf-8"))


def expire(user_id: str) -> None:
    """Set the deletion back to 31 days ago, and the check that found the time up to yesterday."""
    now = FIXED_NOW
    rewrite(user_id, (now - 31 * DAY).isoformat(), due_since=(now - DAY).isoformat())


def rewrite(user_id: str, deleted_at, **more) -> None:
    write(
        deleted_accounts._record_file(),
        json.dumps(record() | {user_id: {"deleted_at": deleted_at, **more}}),
    )


def check(*cleaners, now=None) -> None:
    deleted_accounts.remove_expired(cleaners, now=now)


# --- credentials ---------------------------------------------------------------------------------


def device(user_id: str) -> dict:
    return {
        "id": "device-" + user_id,
        "user_id": user_id,
        "pairing_code_hash": "a",
        "pin_hash": "b",
        "expires_at": "2099-01-01T00:00:00+00:00",
        "daily_limit_minutes": 60,
    }


def give_credentials(*user_ids: str) -> None:
    for user_id in user_ids:
        write(paths.SYSTEM_ROOT / "user-secrets" / user_id / "private" / "oauth.json", "token")
        write(paths.SYSTEM_ROOT / "user-mcp" / f"{user_id}.json", "servers")
        application_sessions.register_session(
            "session-" + user_id,
            user_id=user_id,
            created_at=int(FIXED_NOW.timestamp()),
            expires_at=int(FIXED_NOW.timestamp()) + 3600,
            encrypted_id_token=b"provider token",
        )
        library_of(user_id, "server", type="lightrag_server", api_key="key", server_url="http://x")
    write(
        paths.SYSTEM_ROOT / "auth" / "device_credentials.json",
        json.dumps([device(user_id) for user_id in user_ids]),
    )


def credentials(user_id: str) -> list[str]:
    """The kinds of credentials the disk still holds for this account."""
    found = []
    if (paths.SYSTEM_ROOT / "user-secrets" / user_id).exists():
        found.append("secrets")
    if (paths.SYSTEM_ROOT / "user-mcp" / f"{user_id}.json").exists():
        found.append("mcp")
    devices = json.loads((paths.SYSTEM_ROOT / "auth" / "device_credentials.json").read_text())
    if any(row["user_id"] == user_id for row in devices):
        found.append("device")
    with closing(sqlite3.connect(paths.SYSTEM_ROOT / "account" / "sessions.db")) as db:
        rows = db.execute("SELECT encrypted_id_token FROM sessions WHERE user_id = ?", (user_id,))
        if any(token is not None for (token,) in rows):
            found.append("session")
    config = json.loads((home(user_id) / "knowledge_bases" / "kb_config.json").read_text())
    if "api_key" in config["knowledge_bases"]["server"]:
        found.append("library")
    return found


ALL = ["secrets", "mcp", "device", "session", "library"]


def test_a_deletion_removes_the_credentials_and_keeps_the_rest(ids):
    give_credentials(ids["alice"], ids["alice-b"], ids["near"])
    before = tree(home(ids["alice"]))
    assert credentials(ids["alice"]) == ALL

    assert delete(ids)

    assert credentials(ids["alice"]) == []
    assert credentials(ids["alice-b"]) == credentials(ids["near"]) == ALL
    after = tree(home(ids["alice"]))
    entry = json.loads(after.pop("knowledge_bases/kb_config.json"))["knowledge_bases"]["server"]
    assert entry == {"path": "server", "type": "lightrag_server", "server_url": "http://x"}
    del before["knowledge_bases/kb_config.json"]
    assert after == before


def test_a_library_key_in_a_workspace_is_removed_too(ids):
    from deeptutor.services.workspace import get_content_workspace_service

    with account_context(ids["alice"]):
        folder = Path(get_content_workspace_service().create_workspace("mine")["path"])
    root = folder / ".deeptutor" / "data" / "knowledge_bases"
    library_of(ids["alice"], "server", root, api_key="key")
    assert delete(ids)
    assert json.loads((root / "kb_config.json").read_text()) == {
        "knowledge_bases": {"server": {"path": "server"}}
    }


def test_deleting_an_administrator_keeps_what_the_administrators_share(ids, casdoor):
    ids["second"] = identity.save_user("second", "hash", role="admin")["id"]
    casdoor.add_user(ids["second"], "second")
    secret = write(paths.SYSTEM_ROOT / "user-secrets" / LOCAL_ADMIN_ID / "oauth.json", "shared")
    chat = write(paths.ADMIN_WORKSPACE_ROOT / "user" / "chat_history.db", "shared chat")
    assert delete(ids, "second")
    expire(ids["second"])
    check()
    assert record() == {}
    assert (secret.read_text(), chat.read_text()) == ("shared", "shared chat")


def test_an_account_whose_credentials_stay_is_deleted_by_repeating(ids):
    from deeptutor.api.routers.auth import _delete_admin_user

    give_credentials(ids["alice"])
    locked = paths.SYSTEM_ROOT / "user-secrets" / ids["alice"] / "private"
    locked.chmod(0o500)
    try:
        with account_context(ids["boss"]):
            assert _delete_admin_user("alice", None) == (
                503,
                "The account is disabled but not deleted; delete it again",
            )
    finally:
        locked.chmod(0o700)
    assert identity.get_user("alice")["disabled"] is True
    assert not deleted_accounts._record_file().exists()

    with account_context(ids["boss"]):
        assert _delete_admin_user("alice", None) == (200, "")
    assert credentials(ids["alice"]) == []
    assert list(record()) == [ids["alice"]]


@pytest.mark.parametrize("name", ["device_credentials.json", "deleted_accounts.json"])
@pytest.mark.parametrize("content", ["not json", '{"a": 1}'])
def test_a_damaged_file_stops_the_deletion_and_is_left_as_it_is(ids, name, content):
    damaged = write(paths.SYSTEM_ROOT / "auth" / name, content)
    with pytest.raises(ProvisioningError, match="disabled but not deleted") as caught:
        delete(ids)
    assert caught.value.category == "retry_required"
    assert identity.get_user("alice")["disabled"] is True
    assert damaged.read_text() == content


def test_a_link_among_the_secrets_is_removed_but_not_followed(ids):
    other = write(paths.SYSTEM_ROOT / "user-secrets" / ids["alice-b"] / "oauth.json", "token")
    link = paths.SYSTEM_ROOT / "user-secrets" / ids["alice"]
    link.symlink_to(other.parent)
    assert delete(ids)
    assert not link.is_symlink()
    assert other.read_text() == "token"


@pytest.mark.parametrize("store", ["user-secrets", "user-mcp"])
def test_credentials_behind_a_linked_folder_stay_and_stop_the_deletion(ids, tmp_path, store):
    give_credentials(ids["alice"])
    folder = paths.SYSTEM_ROOT / store
    target = folder.rename(tmp_path / "elsewhere")
    folder.symlink_to(target)
    before = [tree(paths.SYSTEM_ROOT / name) for name in ("user-secrets", "user-mcp")]
    assert all(before)

    with pytest.raises(ProvisioningError, match="disabled but not deleted") as caught:
        delete(ids)

    assert caught.value.category == "retry_required"
    assert [tree(paths.SYSTEM_ROOT / name) for name in ("user-secrets", "user-mcp")] == before
    assert identity.get_user("alice")["disabled"] is True
    assert not deleted_accounts._record_file().exists()

    folder.unlink()
    target.rename(folder)
    assert delete(ids)
    assert credentials(ids["alice"]) == []


@pytest.mark.parametrize("part", ["", "knowledge_bases"])
def test_the_keys_of_another_account_stay_behind_a_link(ids, part):
    give_credentials(ids["alice"], ids["alice-b"])
    linked = home(ids["alice"]) / part
    shutil.rmtree(linked)
    linked.symlink_to(home(ids["alice-b"]) / part)
    assert delete(ids)
    assert credentials(ids["alice-b"]) == ALL


@pytest.mark.parametrize("linked", ["kb_config.json", ""], ids=["the list", "the folder"])
@pytest.mark.parametrize("owner", ["administrators", "chosen folder"])
def test_the_keys_outside_the_accounts_stay_behind_a_link(ids, tmp_path, caplog, owner, linked):
    root = {
        "administrators": paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases",
        "chosen folder": tmp_path / "chosen" / ".deeptutor" / "data" / "knowledge_bases",
    }[owner]
    library_of(LOCAL_ADMIN_ID, "server", root, api_key="their key")
    link = home(ids["alice"]) / "knowledge_bases" / linked
    link.unlink() if linked else shutil.rmtree(link)
    link.symlink_to(root / linked)

    assert delete(ids)

    assert json.loads((root / "kb_config.json").read_text()) == {
        "knowledge_bases": {"server": {"path": "server", "api_key": "their key"}}
    }
    assert link.is_symlink()
    assert f"left alone user_id={ids['alice']}" in caplog.text


def test_a_linked_list_of_libraries_is_never_rewritten(ids, caplog):
    """Writing would put a file in place of the link and leave the keys where they are."""
    give_credentials(ids["alice"])
    link = home(ids["alice"]) / "knowledge_bases" / "kb_config.json"
    target = link.rename(home(ids["alice"]) / "moved.json")
    link.symlink_to(target)
    before = target.read_text()
    assert delete(ids)
    assert link.is_symlink()
    assert target.read_text() == before
    assert f"left alone user_id={ids['alice']}" in caplog.text


def test_the_keys_in_a_workspace_registered_inside_another_account_stay(ids, caplog):
    from deeptutor.services.workspace import get_content_workspace_service

    with account_context(ids["alice"]):
        created = get_content_workspace_service().create_workspace("mine")
    theirs = home(ids["alice-b"]) / "theirs"
    root = theirs / ".deeptutor" / "data" / "knowledge_bases"
    library_of(ids["alice-b"], "server", root, api_key="their key")
    [catalog] = home(ids["alice"]).rglob("workspaces.sqlite3")
    with closing(sqlite3.connect(catalog)) as db, db:
        changed = db.execute(
            "UPDATE workspaces SET payload = replace(payload, ?, ?) WHERE instr(payload, ?)",
            (created["path"], str(theirs), created["path"]),
        )
        assert changed.rowcount == 1
    before = (root / "kb_config.json").read_text()
    assert delete(ids)
    assert (root / "kb_config.json").read_text() == before
    assert f"left alone user_id={ids['alice']}" in caplog.text


def test_the_keys_of_the_administrators_stay_behind_a_linked_workspace(ids, caplog):
    from deeptutor.services.workspace import get_content_workspace_service

    def workspace(user_id: str, key: str) -> tuple[Path, Path]:
        with account_context(user_id):
            folder = Path(get_content_workspace_service().create_workspace("mine")["path"])
        root = folder / ".deeptutor" / "data" / "knowledge_bases"
        library_of(user_id, "server", root, api_key=key)
        return folder, root / "kb_config.json"

    theirs, their_list = workspace(ids["boss"], "their key")
    assert not theirs.is_relative_to(paths.USERS_ROOT)
    ours, _ = workspace(ids["alice"], "key")
    shutil.rmtree(ours)
    ours.symlink_to(theirs)

    assert delete(ids)

    assert json.loads(their_list.read_text())["knowledge_bases"]["server"] == {
        "path": "server",
        "api_key": "their key",
    }
    assert f"left alone user_id={ids['alice']}" in caplog.text


def test_a_credential_saved_after_the_deletion_goes_with_the_next_check(ids):
    give_credentials(ids["alice"], ids["alice-b"])
    assert delete(ids)
    write(paths.SYSTEM_ROOT / "user-secrets" / ids["alice"] / "late.json", "token")
    check()
    assert credentials(ids["alice"]) == []
    assert credentials(ids["alice-b"]) == ALL
    assert (home(ids["alice"]) / "user" / "chat_history.db").read_text() == "chat of alice"


# --- when the data goes --------------------------------------------------------------------------


def test_after_30_days_only_the_data_of_the_deleted_account_goes(ids, caplog):
    caplog.set_level(logging.INFO)
    write(paths.ADMIN_WORKSPACE_ROOT / "user" / "chat_history.db", "administrators")
    others = {name: tree(home(ids[name])) for name in ("alice-b", "near")}
    assert delete(ids)
    deleted_at = datetime.fromisoformat(record()[ids["alice"]]["deleted_at"])
    assert deleted_at == FIXED_NOW

    check(now=deleted_at + 30 * DAY - timedelta(seconds=1))
    assert (home(ids["alice"]) / "user" / "chat_history.db").read_text() == "chat of alice"

    caplog.clear()
    due = deleted_at + 30 * DAY
    check(now=due)
    assert record()[ids["alice"]]["due_since"] == due.isoformat()
    check(now=due + timedelta(hours=20))
    assert not home(ids["alice"]).exists()
    assert {name: tree(home(ids[name])) for name in others} == others
    assert (paths.ADMIN_WORKSPACE_ROOT / "user" / "chat_history.db").read_text() == "administrators"
    assert record() == {}
    ours = [row for row in caplog.records if row.name == deleted_accounts.__name__]
    assert [row.getMessage() for row in ours] == [
        f"Data of deleted account removed user_id={ids['alice']} files=4 records=0 permissions=0"
    ]
    caplog.clear()
    check(now=deleted_at + 60 * DAY)
    assert caplog.records == []


def test_checks_shortly_after_one_another_remove_nothing(ids):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    due = datetime.fromisoformat(record()[ids["alice"]]["deleted_at"]) + 30 * DAY
    for minutes in (0, 1, 2, 20 * 60 - 1):
        check(now=due + timedelta(minutes=minutes))
        assert tree(home(ids["alice"])) == before
        assert record()[ids["alice"]]["due_since"] == due.isoformat()


@pytest.mark.parametrize("back", [DAY, -DAY], ids=["before it is due", "before the deletion"])
def test_a_clock_that_was_ahead_for_a_while_removes_nothing(ids, back):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    deleted_at = datetime.fromisoformat(record()[ids["alice"]]["deleted_at"])
    check(now=deleted_at + 365 * DAY)
    check(now=deleted_at + back)
    assert record() == {ids["alice"]: {"deleted_at": deleted_at.isoformat()}}
    # The time that passed since the wrong check does not count.
    check(now=deleted_at + 400 * DAY)
    assert tree(home(ids["alice"])) == before
    assert list(record()) == [ids["alice"]]


@pytest.mark.parametrize("mark", ["2999-01-01T00:00:00+00:00", "2020-01-01T00:00:00", "?", 5])
def test_a_mark_that_cannot_be_right_is_dropped(ids, mark):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    deleted_at = (FIXED_NOW - 31 * DAY).isoformat()
    rewrite(ids["alice"], deleted_at, due_since=mark)
    check()
    assert tree(home(ids["alice"])) == before
    assert record() == {ids["alice"]: {"deleted_at": deleted_at}}


def test_a_removal_that_has_begun_goes_on_whatever_the_clock_says(ids):
    assert delete(ids)
    rewrite(ids["alice"], "2999-01-01T00:00:00+00:00", removing=True)
    check()
    assert not home(ids["alice"]).exists()
    assert record() == {}


def test_the_time_does_not_depend_on_the_time_zone(ids, monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Kiritimati")
    time.tzset()
    try:
        assert delete(ids)
        stored = record()[ids["alice"]]["deleted_at"]
        monkeypatch.setenv("TZ", "Pacific/Pago_Pago")
        time.tzset()
        deleted_at = datetime.fromisoformat(stored)
        assert deleted_at.utcoffset() == timedelta(0)
        assert deleted_at == FIXED_NOW
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize(
    "deleted_at,reason",
    [
        ("2999-01-01T00:00:00+00:00", "the clock is behind the deletion"),
        ("2020-01-01T00:00:00", "the date of the deletion has no time zone"),
        ("long ago", "the date of the deletion is unreadable"),
        (None, "the date of the deletion is unreadable"),
    ],
)
def test_data_with_a_doubtful_date_stays(ids, caplog, deleted_at, reason):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    rewrite(ids["alice"], deleted_at)
    check()
    assert tree(home(ids["alice"])) == before
    assert f"kept user_id={ids['alice']} reason={reason}" in caplog.text


def test_an_account_deleted_before_dates_were_recorded_keeps_its_data(ids):
    old = write(home("u_old") / "user" / "chat_history.db", "old")
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert old.read_text() == "old"


def test_a_second_deletion_starts_the_30_days_again(ids):
    assert delete(ids)
    expire(ids["alice"])
    identity.save_user("alice", "hash", user_id=ids["alice"])
    assert delete(ids)
    check()
    assert (home(ids["alice"]) / "user" / "chat_history.db").read_text() == "chat of alice"


# --- whose data it is ----------------------------------------------------------------------------


def test_an_account_that_came_back_keeps_its_data(ids):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    # The same id, under another name.
    identity.save_user("returned", "hash", user_id=ids["alice"])
    give_credentials(ids["alice"])
    check()
    after = tree(home(ids["alice"]))
    # The new credentials put a key into the list of libraries.
    for files in (before, after):
        del files["knowledge_bases/kb_config.json"]
    assert before.items() <= after.items()
    assert (home(ids["alice"]) / "user" / "chat_history.db").read_text() == "chat of alice"
    assert credentials(ids["alice"]) == ALL
    assert record() == {}


def test_an_account_that_comes_back_during_the_check_keeps_its_data(
    ids, casdoor, monkeypatch, caplog
):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    answer = type(casdoor).__call__

    def come_back(self, request):
        if identity.get_user("alice") is None:
            identity.save_user("alice", "hash", user_id=ids["alice"])
        return answer(self, request)

    monkeypatch.setattr(type(casdoor), "__call__", come_back)
    check()
    assert tree(home(ids["alice"])) == before
    assert "reason=the account changed meanwhile" in caplog.text


@pytest.mark.parametrize("content", [None, "damaged"])
def test_nothing_goes_without_a_readable_list_of_accounts(ids, content):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    identity.USERS_FILE.unlink()
    if content:
        identity.USERS_FILE.write_text(content)
    identity.UserRegistryCache.invalidate()
    check()
    assert tree(home(ids["alice"])) == before


@pytest.mark.parametrize(
    "user_id", ["", ".", "..", "*", "a/b", "../system", LOCAL_ADMIN_ID, "u_1\n"]
)
def test_an_id_that_names_no_folder_of_an_account_removes_nothing(ids, caplog, user_id):
    write(home(LOCAL_ADMIN_ID) / "x", "x")
    write(home("a") / "b" / "x", "x")
    write(paths.SYSTEM_ROOT / "user-secrets" / LOCAL_ADMIN_ID / "oauth.json", "shared")
    write(deleted_accounts._record_file(), "{}")
    long_ago = "2020-01-01T00:00:00+00:00"
    rewrite(user_id, long_ago, due_since=long_ago)
    before = [tree(paths.USERS_ROOT), tree(paths.SYSTEM_ROOT / "user-secrets")]
    check()
    assert [tree(paths.USERS_ROOT), tree(paths.SYSTEM_ROOT / "user-secrets")] == before
    assert list(record()) == [user_id]
    assert "reason=the id does not name one folder" in caplog.text


def test_a_folder_that_is_a_link_stays_and_so_does_its_target(ids, caplog):
    assert delete(ids)
    expire(ids["alice"])
    shutil.rmtree(home(ids["alice"]))
    home(ids["alice"]).symlink_to(home(ids["alice-b"]))
    before = tree(home(ids["alice-b"]))
    check()
    assert home(ids["alice"]).is_symlink()
    assert tree(home(ids["alice-b"])) == before
    assert "reason=its folder is a link or not a folder" in caplog.text


def test_an_account_whose_id_names_no_folder_is_not_deleted(ids, casdoor):
    identity.save_user("odd", "hash", user_id="u.odd")
    casdoor.add_user("u.odd", "odd")
    with pytest.raises(ProvisioningError, match="disabled but not deleted"):
        delete(ids, "odd")
    assert identity.get_user("odd")["disabled"] is True
    assert not deleted_accounts._record_file().exists()


def test_a_folder_listed_under_another_name_stays(ids, monkeypatch, caplog):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    listed = os.listdir
    # A file system that ignores case finds the folder and lists it as it was created.
    monkeypatch.setattr(
        deleted_accounts.os,
        "listdir",
        lambda path: [n.upper() if n == ids["alice"] else n for n in listed(path)],
    )
    check()
    assert tree(home(ids["alice"])) == before
    assert "reason=its folder has another name" in caplog.text


def test_a_link_inside_the_data_is_removed_but_not_followed(ids, tmp_path):
    outside = write(tmp_path / "outside" / "file", "outside").parent
    (home(ids["alice"]) / "outside").symlink_to(outside)
    (home(ids["alice"]) / "knowledge_bases" / "other").symlink_to(home(ids["alice-b"]))
    before = tree(home(ids["alice-b"]))
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert not home(ids["alice"]).exists()
    assert (tree(outside), tree(home(ids["alice-b"]))) == ({"file": "outside"}, before)


# --- libraries shared with others ----------------------------------------------------------------


def test_a_library_lent_through_its_access_list_goes_with_the_share(mu_isolated_root, monkeypatch):
    from tests.casdoor_fake import install

    install(monkeypatch)
    ids = {
        name: identity.save_user(name, "hash", role=role)["id"]
        for name, role in (("boss", "admin"), ("alice", "user"), ("bob", "user"))
    }

    def shares():
        writer = casdoor_grants._writer()
        try:
            names = [row["resources"] for row in writer.permission_rows()]
        finally:
            writer.close()
        return [name for [name] in names if name.startswith("knowledge_base:account")]

    for name in ("alice", "bob"):
        library_of(ids[name], "notes")
    for owner, reader in (("alice", "bob"), ("bob", "boss")):
        with account_context(ids[owner]):
            library.grant_access("user:kb:notes", kind="user", subject=ids[reader], access="read")
    hers, his = (f"knowledge_base:account%3A{ids[name]}%3Akb%3Anotes" for name in ("alice", "bob"))
    assert sorted(shares()) == sorted([hers, his])

    assert delete(ids)
    assert sorted(shares()) == sorted([hers, his])
    assert (home(ids["alice"]) / "knowledge_bases" / "notes" / "raw" / "book.txt").exists()

    expire(ids["alice"])
    check()
    assert not home(ids["alice"]).exists()
    assert shares() == [his]
    assert (home(ids["bob"]) / "knowledge_bases" / "notes" / "raw" / "book.txt").exists()
    assert record() == {}


def test_every_permission_for_the_libraries_goes_and_nothing_else(ids, casdoor, caplog):
    caplog.set_level(logging.INFO)
    share(casdoor, ids["near"])
    share(casdoor, ids["alice"] + "%3Aother")
    casdoor.permissions += [
        permission("all", "knowledge_base:*", groups=["gradus/teachers"]),
        permission("site", "knowledge_base:admin%3Akb%3Anotes", users=["gradus/bob"]),
        permission("tool", "tool:reason", users=["gradus/alice-b"]),
    ]
    others = list(casdoor.permissions)
    share(casdoor, ids["alice"])
    share(casdoor, ids["alice"], groups=["gradus/class"], effect="Deny")
    share(casdoor, ids["alice"], roles=["gradus/some"], isEnabled=False)
    share(casdoor, ids["alice"], "kb:gone")
    share(casdoor, ids["alice"], "workspace:ws_1:kb:notes")
    for number, row in enumerate(casdoor.permissions[len(others) :]):
        row["name"] = f"hers-{number}"
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert casdoor.permissions == others
    assert not home(ids["alice"]).exists()
    assert (home(ids["near"]) / "knowledge_bases" / "notes" / "raw" / "book.txt").exists()
    assert "records=0 permissions=5" in caplog.text


@pytest.mark.parametrize("effect", ["Allow", "Deny"])
@pytest.mark.parametrize("answer", ["Affected", "Unaffected", None], ids=["lie", "refusal", "cut"])
def test_the_files_stay_until_casdoor_has_removed_the_share(ids, casdoor, effect, answer):
    share(casdoor, ids["alice"], effect=effect)
    shared = list(casdoor.permissions)
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    due = record()

    def cut(operation):
        raise httpx.ConnectError("synthetic outage")

    if answer is None:
        casdoor.before_write = cut
    else:
        casdoor.answers["delete-permission"] = answer
    called = []
    check(lambda *args: called.append(args) or 0)
    assert tree(home(ids["alice"])) == before
    assert casdoor.permissions == shared
    assert record() == due
    assert called == []

    casdoor.before_write = lambda operation: None
    casdoor.answers.clear()
    check()
    assert not home(ids["alice"]).exists()
    assert [row["name"] for row in casdoor.permissions] == ["default"]
    assert record() == {}


def test_a_denial_stays_while_casdoor_only_claims_to_have_removed_the_share(ids, casdoor, caplog):
    """The account may still come back, and nobody may then open more than before."""
    share(casdoor, ids["alice"], groups=["gradus/class"], effect="Deny")
    casdoor.permissions[-1]["name"] = "denied"
    share(casdoor, ids["alice"], groups=["gradus/all-users"])
    assert delete(ids)
    expire(ids["alice"])
    casdoor.answers["delete-permission"] = "Affected"
    writes = len(casdoor.writes)
    check()
    assert casdoor.writes[writes:] == ["delete-permission"]
    assert "reason=Library permission removal could not be verified" in caplog.text


def test_a_permission_that_also_names_something_of_others_stops_the_removal(ids, casdoor, caplog):
    share(casdoor, ids["alice"])
    casdoor.permissions[-1]["resources"].append("tool:reason")
    before = [list(casdoor.permissions), tree(home(ids["alice"]))]
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert [casdoor.permissions, tree(home(ids["alice"]))] == before
    assert list(record()) == [ids["alice"]]
    assert "reason=A permission also names something of others" in caplog.text


@pytest.mark.parametrize(
    "deleted,other",
    [("u%3Aother", "u:other"), ("u:other", "u%3Aother"), ("u", "u:other"), ("u:other", "u")],
)
def test_ids_that_look_alike_once_encoded_are_told_apart(casdoor, deleted, other):
    for user_id in (deleted, other):
        library_id = quote(f"account:{user_id}:kb:notes", safe="-._~")
        casdoor.permissions.append(
            permission("of " + user_id, "knowledge_base:" + library_id, users=["gradus/bob"])
        )
    assert casdoor_grants.remove_library_permissions(deleted, actor="test") == 1
    assert [row["name"] for row in casdoor.permissions] == ["default", "of " + other]


@pytest.mark.parametrize(
    "pattern",
    [
        "*",
        "knowledge*",
        "knowledge_base:*",
        "knowledge_base:account%3A*",
        "knowledge_base:account%3A{id}*",
        "knowledge_base:account%3A{id}%3A*",
        "knowledge_base:admin%3Akb%3A*",
        "knowledge_base:account%3A{near}%3Akb%3A*",
        "tool:*",
    ],
)
def test_a_wildcard_over_more_than_one_account_stays_and_holds_up_nothing(
    ids, casdoor, pattern, caplog
):
    pattern = pattern.replace("{id}", ids["alice"]).replace("{near}", ids["near"])
    wide = permission("wide", pattern, groups=["gradus/teachers"])
    casdoor.permissions.append(wide)
    share(casdoor, ids["alice"])
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert [row["name"] for row in casdoor.permissions] == ["default", "wide"]
    assert casdoor.permissions[1] == wide
    assert not home(ids["alice"]).exists()
    assert record() == {}
    assert "cannot be read" not in caplog.text


@pytest.mark.parametrize(
    "pattern", ["kb%3A*", "kb%3Ano*", "workspace%3A*", "workspace%3Aws_1%3Akb%3A*"]
)
def test_a_wildcard_over_the_libraries_of_the_account_alone_goes(ids, casdoor, pattern):
    pattern = f"knowledge_base:account%3A{ids['alice']}%3A{pattern}"
    casdoor.permissions.append(permission("hers", pattern, users=["gradus/bob"]))
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert [row["name"] for row in casdoor.permissions] == ["default"]
    assert not home(ids["alice"]).exists()


ANOTHER = "u_0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    "resources",
    [
        None,
        "tool:reason",
        [None],
        [7],
        [{"a": 1}],
        [""],
        ["knowledge_base"],
        ["knowledge_base:account:" + ANOTHER + ":kb:notes"],
        ["knowledge_base:account%3a" + ANOTHER + "%3Akb%3Anotes"],
        ["knowledge_base:account%*"],
        ["knowledge_base:account%3A%3Akb%3Anotes"],
    ],
    ids=str,
)
def test_an_unreadable_permission_about_something_else_holds_up_nothing(
    ids, casdoor, resources, caplog
):
    odd = permission("odd", "", users=["gradus/bob"], resources=resources)
    casdoor.permissions.append(odd)
    share(casdoor, ids["alice"])
    share(casdoor, ids["alice"], effect="Deny")
    casdoor.permissions[-1]["name"] = "denied"
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert [row["name"] for row in casdoor.permissions] == ["default", "odd"]
    assert casdoor.permissions[1] == odd
    assert not home(ids["alice"]).exists()
    assert record() == {}
    assert caplog.text.count("Casdoor permission cannot be read and stays name=odd") == 1


@pytest.mark.parametrize(
    "resources",
    [
        "knowledge_base:account%3A{id}%3Akb%3Anotes",
        ["knowledge_base:account:{id}:kb:notes"],
        ["knowledge_base:account%3a{id}%3Akb%3Anotes"],
        ["knowledge_base:account%3A{id}%3Akb%3A%FF"],
        ["knowledge_base:account%3A{id}%3A%2A"],
        ["knowledge_base:account%3A{id}%3Akb%3A"],
        ["knowledge_base:account%3A{id}%3Akb%*"],
        ["knowledge_base:account%3A{escaped}%3Akb%3Anotes"],
        [{"library": "{id}"}],
        ["knowledge_base:account%3A{id}%3Akb%3Anotes", None],
        ["knowledge_base:account%3A{id}%3Akb%3Anotes", 7],
        ["", "knowledge_base:account%3A{id}%3Akb%3Anotes"],
    ],
    ids=str,
)
def test_an_unreadable_permission_that_may_be_about_the_account_stops_the_removal(
    ids, casdoor, resources, caplog
):
    escaped = "%75" + ids["alice"].removeprefix("u")
    text = json.dumps(resources).replace("{id}", ids["alice"]).replace("{escaped}", escaped)
    share(casdoor, ids["alice"])
    casdoor.permissions.append(
        permission("odd", "", users=["gradus/bob"], resources=json.loads(text))
    )
    before = [deepcopy(casdoor.permissions), tree(home(ids["alice"]))]
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert [casdoor.permissions, tree(home(ids["alice"]))] == before
    assert list(record()) == [ids["alice"]]
    assert "reason=An unreadable permission may be about this account" in caplog.text


def test_everything_stays_while_casdoor_cannot_say_what_is_shared(ids, casdoor, monkeypatch):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    with monkeypatch.context() as outage:
        outage.setattr(
            type(casdoor), "__call__", lambda self, request: httpx.Response(503, request=request)
        )
        check()
    assert tree(home(ids["alice"])) == before
    check()
    assert not home(ids["alice"]).exists()


@pytest.mark.parametrize(
    "answer,reason",
    [
        ("nothing", "Casdoor named no permission at all"),
        ("another model", "Casdoor named no permission at all"),
        ("no resources", "Casdoor named no permission at all"),
    ],
)
def test_everything_stays_if_the_permissions_cannot_be_right(ids, casdoor, answer, reason, caplog):
    share(casdoor, ids["alice"])
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    if answer == "nothing":
        casdoor.permissions.clear()
    for row in casdoor.permissions:
        row |= {"model": "gradus/other"} if answer == "another model" else {"resources": None}
    check()
    assert tree(home(ids["alice"])) == before
    assert list(record()) == [ids["alice"]]
    assert "removing" not in record()[ids["alice"]]
    assert f"kept user_id={ids['alice']} reason={reason}" in caplog.text


# --- folders outside the account's own -----------------------------------------------------------


def test_content_in_the_shared_folder_goes_and_that_of_others_stays(ids, tmp_path, monkeypatch):
    from deeptutor.services.workspace import get_content_workspace_service

    deployment = tmp_path / "deployment"
    write(deployment / "common.txt", "common")
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ROOT", str(deployment))
    for name in ("alice", "alice-b"):
        with account_context(ids[name]):
            folder = get_content_workspace_service().create_workspace("mine")["path"]
        write(Path(folder) / "outputs" / "draft.txt", name)
    other = shared_content_root(deployment, ids["alice-b"])
    before = tree(other)
    assert delete(ids)
    expire(ids["alice"])
    check()
    assert not shared_content_root(deployment, ids["alice"]).exists()
    assert not home(ids["alice"]).exists()
    assert tree(other) == before
    assert (deployment / "common.txt").read_text() == "common"


def test_a_linked_folder_of_shared_content_stays(ids, tmp_path, monkeypatch, caplog):
    deployment = tmp_path / "deployment"
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ROOT", str(deployment))
    other = write(shared_content_root(deployment, ids["alice-b"]) / "x", "x").parent
    shared_content_root(deployment, ids["alice"]).symlink_to(other)
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    check()
    assert (tree(other), tree(home(ids["alice"]))) == ({"x": "x"}, before)
    assert "reason=its folder is a link or not a folder" in caplog.text


def test_an_account_with_a_workspace_elsewhere_keeps_its_data(ids, tmp_path, monkeypatch, caplog):
    from deeptutor.services.workspace import get_content_workspace_service

    chosen = tmp_path / "open" / "hers"
    chosen.mkdir(parents=True)
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(chosen.parent))
    with account_context(ids["alice"]):
        get_content_workspace_service().create_workspace("hers", str(chosen))
    write(chosen / "draft.txt", "draft")
    assert delete(ids)
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    check()
    assert tree(home(ids["alice"])) == before
    assert (chosen / "draft.txt").read_text() == "draft"
    assert "reason=it has a workspace in a folder outside its own" in caplog.text
    assert str(chosen) not in caplog.text

    shutil.rmtree(chosen)
    check()
    assert not home(ids["alice"]).exists()


@pytest.mark.parametrize("file", [".runtime/workspaces.sqlite3", "settings/content_workspace.json"])
def test_data_whose_workspaces_are_unknown_stays(ids, file):
    assert delete(ids)
    write(home(ids["alice"]) / "user" / file, "damaged")
    before = tree(home(ids["alice"]))
    expire(ids["alice"])
    check()
    assert tree(home(ids["alice"])) == before


# --- stopping halfway ----------------------------------------------------------------------------


def test_a_removal_cut_short_is_finished_by_the_next_check(ids, caplog):
    locked = write(home(ids["alice"]) / "locked" / "file", "x").parent
    assert delete(ids)
    assert delete(ids, "alice-b")
    expire(ids["alice"])
    expire(ids["alice-b"])
    locked.chmod(0o500)
    try:
        check()
    finally:
        locked.chmod(0o700)
    assert (locked / "file").exists()
    assert f"kept user_id={ids['alice']} reason=PermissionError" in caplog.text
    # The failure of one does not hold up the next.
    assert not home(ids["alice-b"]).exists()

    # Nobody gets half of the data back.
    with pytest.raises(deleted_accounts.DataBeingRemoved, match="already being removed"):
        identity.save_user("alice", "hash", user_id=ids["alice"])
    assert identity.get_user("alice") is None

    check()
    assert not home(ids["alice"]).exists()
    assert record() == {}


def test_a_store_that_could_not_be_cleaned_is_cleaned_by_the_next_check(ids):
    assert delete(ids)
    expire(ids["alice"])
    seen = []

    def fail_once(user_id, places):
        seen.append((user_id, places))
        if len(seen) == 1:
            raise sqlite3.OperationalError("synthetic failure")
        return 1

    check(fail_once)
    assert list(record()) == [ids["alice"]]
    check(fail_once)
    assert seen == [(ids["alice"], [home(ids["alice"])])] * 2
    assert record() == {}


# --- coming back within the 30 days ---------------------------------------------------------------


def test_an_account_recorded_again_with_its_id_has_its_data(ids):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    again = identity.save_user("alice", "!", user_id=ids["alice"], create_only=True)
    assert again["id"] == ids["alice"]
    with account_context(ids["alice"]):
        chat = paths.get_account_path_service().get_chat_history_db()
        assert chat.read_text() == "chat of alice"
    assert before.items() <= tree(home(ids["alice"])).items()


def test_an_account_is_restored_by_the_documented_steps(ids, casdoor):
    assert delete(ids)
    before = tree(home(ids["alice"]))
    assert casdoor.users[ids["alice"]]["isForbidden"] is True

    identity.save_user("alice", "!", create_only=True, user_id=ids["alice"])
    identity.set_disabled(ids["alice"], True, sync_provider=False)
    assert identity.get_user("alice")["disabled"] is True
    casdoor.users[ids["alice"]]["groups"] = ["gradus/all-users", "gradus/default-standard"]
    with account_context(ids["boss"]):
        assert identity.set_disabled(ids["alice"], False)

    account = identity.get_user("alice")
    assert (account["id"], account["role"], account["disabled"]) == (ids["alice"], "user", False)
    assert casdoor.users[ids["alice"]]["isForbidden"] is False
    later = FIXED_NOW + 60 * DAY
    check(now=later)
    check(now=later + DAY)
    assert before.items() <= tree(home(ids["alice"])).items()


def test_a_name_that_was_given_away_cannot_be_restored(ids):
    assert delete(ids)
    new = identity.save_user("alice", "hash")["id"]
    with pytest.raises(identity.UsernameConflict):
        identity.save_user("alice", "!", create_only=True, user_id=ids["alice"])
    assert identity.get_user("alice")["id"] == new
    assert list(record()) == [ids["alice"]]


# --- in the running application ------------------------------------------------------------------


def test_scheduled_jobs_and_recognition_records_go_with_the_data(
    ids, monkeypatch, reset_ocr_service
):
    from deeptutor.services.cron import CronOwner, CronSchedule, get_cron_service, service

    monkeypatch.setattr(service, "_service", None)
    reset_ocr_service()
    library_of(ids["alice"], "more")
    jobs = get_cron_service()
    for name in ("alice", "near"):
        with account_context(ids[name]):
            jobs.add_job(
                name=name,
                schedule=CronSchedule(kind="every", every_seconds=3600),
                message="study",
                owner=CronOwner(kind="chat", user_id=ids[name]),
            )
    # A library that is not there may be on a disk that is not mounted.
    rows = [("alice", "notes"), ("alice", "more"), ("near", "notes"), ("near", "away")]
    write_queue(
        ocr_service.default_state_dir(),
        [
            {
                "file_id": f"{name}-{kb}",
                "kb_name": f"{name}-{kb}",
                "kb_ref": kb,
                "sha256": "a" * 64,
                "name": "book.pdf",
                "state": "ingested",
                "base_dir": str(home(ids[name]) / "knowledge_bases"),
            }
            for name, kb in rows
        ],
    )
    assert delete(ids)
    expire(ids["alice"])
    try:
        check(api_main._forget_scheduled_jobs, api_main._forget_recognition_records)
        left = [row.file_id for row in ocr_service.get_queue().list_files()]
    finally:
        reset_ocr_service()
    assert [job.name for job in jobs.list_jobs()] == ["near"]
    assert left == ["near-notes", "near-away"]


def test_the_background_work_checks_at_once_and_then_every_day(ids, monkeypatch):
    assert delete(ids)
    expire(ids["alice"])
    waits = []

    async def run():
        slept = asyncio.Event()

        async def sleep(seconds):
            waits.append(seconds)
            slept.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(
            deleted_accounts, "asyncio", type("Clock", (), {**vars(asyncio), "sleep": sleep})
        )
        cleanup = deleted_accounts.DeletedAccountCleanup()
        await cleanup.start()
        await asyncio.wait_for(slept.wait(), 20)
        await cleanup.stop()

    asyncio.run(run())
    assert not home(ids["alice"]).exists()
    assert waits == [24 * 3600]


def test_the_application_checks_when_it_starts(ids, monkeypatch, reset_ocr_service):
    from deeptutor.services.cron import service

    monkeypatch.setattr(service, "_service", None)
    reset_ocr_service()
    _patch_lifespan_dependencies(monkeypatch)
    monkeypatch.setattr(api_main, "module_enabled", lambda name: False)
    assert delete(ids)
    expire(ids["alice"])

    async def run():
        app = FastAPI()
        app.state.application_container = FakeContainer()
        async with api_main.lifespan(app):
            async with asyncio.timeout(20):
                while record() != {}:
                    await asyncio.sleep(0)

    asyncio.run(run())
    assert record() == {}
    assert not home(ids["alice"]).exists()
    assert (home(ids["near"]) / "user" / "chat_history.db").read_text() == "chat of near"
