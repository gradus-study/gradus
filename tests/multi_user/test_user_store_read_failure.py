"""An unreadable account store must never be treated as an empty one."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import errno
import json
from pathlib import Path
import stat
import subprocess
import sys

import httpx
import pytest

ORIGIN = "http://test"
CORRUPT = {
    "truncated": b'{"root": {"id": "u_',
    "empty": b"",
    "not-an-object": b"[]",
    "not-utf8": b"\xff\xfe\x00",
    "record-without-hash": b'{"root": {"id": "u_root", "role": "admin"}}',
}


@pytest.fixture
def store(mu_isolated_root):
    """Three accounts on disk, one with a saved 关于我, and an empty cache."""
    from deeptutor.multi_user import identity

    for name in ("root", "alice", "bob"):
        identity.save_user(name, "hash")
    identity.set_about_me("alice", {"address": "", "free_text": "likes diagrams"})
    identity.load_users()
    identity.UserRegistryCache.invalidate()
    return identity


@pytest.fixture
def fail_reads(store, monkeypatch):
    """Make the operating system refuse the next ``times`` reads of the store."""
    real = Path.read_text

    def _fail(times: int = 1) -> None:
        left = [times]

        def flaky(self, *args, **kwargs):
            if self == store.USERS_FILE and left[0]:
                left[0] -= 1
                raise OSError(errno.EMFILE, "Too many open files")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", flaky)

    return _fail


def _snapshot(identity) -> bytes:
    return identity.USERS_FILE.read_bytes()


def test_create_after_transient_read_failure_keeps_every_account(store, fail_reads):
    before = _snapshot(store)
    fail_reads()
    with pytest.raises(store.UserStoreUnavailable):
        store.save_user("carol", "hash")
    assert _snapshot(store) == before

    # The failure was not cached: the retry sees all accounts and adds one user.
    carol = store.save_user("carol", "hash")
    assert carol["role"] == "user"
    assert set(store.load_users()) == {"root", "alice", "bob", "carol"}
    assert store.get_about_me("alice")["free_text"] == "likes diagrams"


WRITES = {
    "save_user": lambda i: i.save_user("carol", "hash"),
    "set_about_me": lambda i: i.set_about_me("alice", {"address": "", "free_text": "x"}),
    "set_display_name": lambda i: i.set_display_name("alice", "Alice"),
    "set_disabled": lambda i: i.set_disabled("u_x", True, sync_provider=False),
    "delete_user": lambda i: i.delete_user("alice"),
    "set_password": lambda i: i.set_password("alice", "new"),
    "set_must_change_password": lambda i: i.set_must_change_password("alice", True),
    "set_avatar": lambda i: i.set_avatar("alice", "icon:a:b"),
    "set_role": lambda i: i.set_role("alice", "admin"),
    "_write_users": lambda i: i._write_users({}),
}


@pytest.mark.parametrize("content", CORRUPT.values(), ids=CORRUPT.keys())
@pytest.mark.parametrize("write", WRITES.values(), ids=WRITES.keys())
def test_every_write_is_refused_on_a_corrupt_store(store, write, content):
    if write is WRITES["_write_users"] and content == CORRUPT["record-without-hash"]:
        pytest.skip("the raw writer replaces records its caller already validated")
    store.USERS_FILE.write_bytes(content)
    with pytest.raises(store.UserStoreUnavailable):
        write(store)
    assert _snapshot(store) == content


def test_missing_store_still_makes_the_first_account_admin(mu_isolated_root):
    from deeptutor.multi_user import identity

    assert identity.load_users() == {}
    assert identity.set_role("nobody", "admin") is False
    assert identity.save_user("first", "hash")["role"] == "admin"
    assert identity.save_user("second", "hash")["role"] == "user"


def test_writes_keep_the_store_permissions(store):
    store.USERS_FILE.chmod(0o640)
    store.set_avatar("alice", "icon:a:b")
    assert stat.S_IMODE(store.USERS_FILE.stat().st_mode) == 0o640
    assert not list(store.USERS_FILE.parent.glob("tmp*"))


def test_interrupted_replace_leaves_the_previous_store(store, monkeypatch):
    before = _snapshot(store)

    def broken(self, target):
        raise OSError(errno.EIO, "I/O error")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", broken)
        with pytest.raises(store.UserStoreUnavailable):
            store.save_user("carol", "hash")
    assert _snapshot(store) == before


def test_unlockable_store_refuses_the_write(store, monkeypatch):
    before = _snapshot(store)

    def refuse(self):
        raise PermissionError(errno.EACCES, "Permission denied")

    with monkeypatch.context() as patch:
        patch.setattr(store.PathLock, "locked", refuse)
        with pytest.raises(store.UserStoreUnavailable):
            store.save_user("carol", "hash")
    assert _snapshot(store) == before
    store.save_user("carol", "hash")
    assert set(store.load_users()) == {"root", "alice", "bob", "carol"}


def test_concurrent_creates_in_threads_and_processes_lose_nothing(store):
    code = (
        "import sys; from pathlib import Path\n"
        "from deeptutor.multi_user import identity as i\n"
        "i.USERS_FILE = Path(sys.argv[1])\n"
        "for n in range(15): i.save_user(f'{sys.argv[2]}{n}', 'hash')\n"
    )
    workers = [
        subprocess.Popen([sys.executable, "-c", code, str(store.USERS_FILE), name])
        for name in ("p", "q")
    ]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda n: store.save_user(f"t{n}", "hash"), range(15)))
    assert [worker.wait(timeout=60) for worker in workers] == [0, 0]

    users = store.load_users()
    assert len(users) == 3 + 45
    assert [name for name, record in users.items() if record["role"] == "admin"] == ["root"]


def test_reading_an_old_record_does_not_undo_a_concurrent_write(store, monkeypatch):
    """The in-place upgrade re-reads the store after it has taken the lock."""
    raw = json.loads(_snapshot(store))
    del raw["bob"]["avatar"]
    store.USERS_FILE.write_text(json.dumps(raw), encoding="utf-8")
    real, first = store._load_user_registry, [True]

    def racing_load():
        result = real()
        if first[0]:
            first[0] = False
            store.save_user("carol", "hash")
        return result

    monkeypatch.setattr(store, "_load_user_registry", racing_load)
    store.load_users()
    assert "carol" in json.loads(_snapshot(store))


# ---------------------------------------------------------------- HTTP / WS


@pytest.fixture
def app():
    from deeptutor.api.main import app as real_app

    return real_app


async def _request(app, method: str, path: str, token: str, **kwargs) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        return await client.request(
            method, path, headers={"Authorization": f"Bearer {token}"}, **kwargs
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/api/auth/status", None),
        ("GET", "/api/auth/profile/about_me", None),
        ("GET", "/api/auth/users", None),
        ("POST", "/api/auth/users", {"username": "carol", "password": "carol-password"}),
    ],
)
async def test_signed_in_request_gets_503_not_401(app, store, method, path, body):
    from deeptutor.services.auth import issue_session

    token = issue_session(store.load_users()["root"]["id"])
    good = _snapshot(store)
    assert (await _request(app, "GET", "/api/auth/status", token)).json()["authenticated"] is True

    store.USERS_FILE.write_bytes(CORRUPT["truncated"])
    response = await _request(app, method, path, token, json=body)
    assert response.status_code == 503, response.text
    assert response.json() == {"detail": "Account store is unavailable"}
    assert _snapshot(store) == CORRUPT["truncated"]

    # The same session works again once the file is back.
    store.USERS_FILE.write_bytes(good)
    assert (await _request(app, "GET", "/api/auth/status", token)).json()["authenticated"] is True


@pytest.mark.asyncio
async def test_failed_upgrade_of_an_old_record_gets_503_not_401(app, store, monkeypatch):
    from deeptutor.services.auth import issue_session

    token = issue_session(store.load_users()["root"]["id"])
    old = json.loads(_snapshot(store))
    del old["alice"]["avatar"]
    store.USERS_FILE.write_text(json.dumps(old), encoding="utf-8")
    store.UserRegistryCache.invalidate()

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device")

    with monkeypatch.context() as patch:
        patch.setattr(store, "atomic_write_text", full)
        assert (await _request(app, "GET", "/api/auth/status", token)).status_code == 503
    assert (await _request(app, "GET", "/api/auth/status", token)).json()["authenticated"] is True


def test_websocket_asks_the_browser_to_come_back(app, store):
    from starlette.testclient import TestClient
    from starlette.websockets import WebSocketDisconnect

    from deeptutor.services.auth import issue_session

    token = issue_session(store.load_users()["root"]["id"])
    store.USERS_FILE.write_bytes(CORRUPT["truncated"])
    with TestClient(app).websocket_connect(f"/ws?token={token}") as ws:
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1013
