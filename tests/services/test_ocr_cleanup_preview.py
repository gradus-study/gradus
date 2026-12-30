# MIT-licensed project file (not derived from DeepTutor sources).
"""The preview and the search for libraries read every student's storage and change nothing."""

import hashlib
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys

import pytest

from deeptutor.multi_user import identity, paths
from deeptutor.services.ocr import retention
from deeptutor.services.ocr_incremental import service
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import attachments
from deeptutor.services.rag.student_storage import cleanup_library_directories, library_directories
from scripts.preview_ocr_cleanup import main

IDS = {name: "u_" + digit * 32 for name, digit in (("ann", "a"), ("ben", "b"), ("off", "c"))}


@pytest.fixture
def data(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "data"
    monkeypatch.setattr(paths, "ADMIN_WORKSPACE_ROOT", root)
    monkeypatch.setattr(paths, "USERS_ROOT", root / "users")
    users = {
        name: {
            "id": user_id,
            "role": "user",
            "hash": "x",
            "created_at": "2026-01-01T00:00:00+00:00",
            "disabled": name == "off",
        }
        for name, user_id in IDS.items()
    }
    accounts = root / "system" / "users.json"
    accounts.parent.mkdir(parents=True, exist_ok=True)
    accounts.write_text(json.dumps(users))
    monkeypatch.setattr(identity, "USERS_FILE", accounts)
    return root


def store(root: Path, *, wal: bool = False) -> None:
    """One old conversation with a recognized file, as an earlier release stored it."""
    storage = PathService(workspace_root=root)
    ocr = storage.get_user_root() / "ocr"
    ocr.mkdir(parents=True)
    retention.create_tables(ocr)
    snapshot = json.dumps({"request_id": "r", "state": "parsed", "expires_at": None})
    with sqlite3.connect(ocr / "tasks.sqlite") as db:
        db.execute("DROP TABLE task_retention")
        db.execute(
            "INSERT INTO tasks VALUES ('k', ?, 'f', '{}', x'00', NULL, ?)",
            (attachments._scope("s", "a"), snapshot),
        )
    registry = storage.get_parse_cache_root() / "chat_attachments.sqlite"
    registry.parent.mkdir(parents=True)
    with sqlite3.connect(registry) as db:
        db.execute("CREATE TABLE attachment_jobs (session_id, attachment_id, snapshot)")
        db.execute("CREATE TABLE deleted_sessions (session_id)")
        db.execute("INSERT INTO attachment_jobs VALUES ('s', 'a', ?)", (snapshot,))
    chat = sqlite3.connect(storage.get_chat_history_db())
    chat.execute("PRAGMA journal_mode=WAL")
    chat.execute("CREATE TABLE sessions (id, updated_at)")
    chat.execute("INSERT INTO sessions VALUES ('s', 1.0)")
    chat.commit()
    if wal:
        store.open = chat  # The application is running: its changes are still in the -wal file.
    else:
        chat.close()


def tree(root: Path) -> dict[str, str]:
    return {
        str(path.relative_to(root)): f"{path.stat().st_mode} {path.stat().st_mtime_ns} "
        + (hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "")
        for path in root.rglob("*")
    }


def test_the_preview_counts_without_touching_anything(data, capsys):
    store(data / "users" / IDS["ann"])
    store(data / "users" / IDS["ben"], wal=True)
    before = tree(data)
    main()
    assert tree(data) == before
    out = capsys.readouterr().out
    assert out.count("inactive 1") == 2 and "total inactive: 2 tasks" in out
    assert "OCR results without a document: 0" in out
    store.open.close()


@pytest.mark.parametrize("database", ["chat_history.db", "chat_attachments.sqlite"])
def test_the_preview_skips_an_older_layout_and_says_so(data, capsys, database):
    store(data / "users" / IDS["ann"])
    store(data / "users" / IDS["ben"])
    path = next((data / "users" / IDS["ann"]).rglob(database))
    path.unlink()
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE something_older (id)")
    before = tree(data)
    main()
    assert tree(data) == before
    out = capsys.readouterr().out
    assert f"{IDS['ann']}/-: skipped (OperationalError)" in out
    assert "total inactive: 1 tasks" in out


def library(root: Path, name: str) -> Path:
    path = root / "knowledge_bases" / name
    path.mkdir(parents=True)
    return path


def workspace(data: Path, name: str, root: Path) -> None:
    catalog = PathService(workspace_root=data / "users" / IDS[name]).get_runtime_state_dir()
    catalog.mkdir(parents=True)
    row = {"owner_id": IDS[name], "workspace_id": "w", "kind": "workspace", "path": str(root)}
    with sqlite3.connect(catalog / "workspaces.sqlite3") as db:
        db.execute("CREATE TABLE workspaces (id TEXT PRIMARY KEY, payload TEXT NOT NULL)")
        db.execute("INSERT INTO workspaces VALUES ('w', ?)", (json.dumps(row),))


@pytest.mark.parametrize("accounts", ["one disabled", "one deleted", "missing", "empty"])
def test_every_library_is_found_whatever_the_list_of_accounts_says(data, tmp_path, accounts):
    if accounts == "missing":
        identity.USERS_FILE.unlink()
    elif accounts != "one disabled":
        users = json.loads(identity.USERS_FILE.read_text()) if accounts == "one deleted" else {}
        users.pop("off", None)
        identity.USERS_FILE.write_text(json.dumps(users))
    expected = {
        library(data, "shared"),
        library(data / "users" / IDS["ann"], "own"),
        library(data / "users" / IDS["off"], "disabled"),
        library(tmp_path / "folder" / ".deeptutor" / "data", "in-workspace"),
    }
    workspace(data, "ann", tmp_path / "folder")
    before = tree(data)
    assert set(cleanup_library_directories()) == expected
    assert set(library_directories()) == expected - {
        tmp_path / "folder" / ".deeptutor" / "data" / "knowledge_bases" / "in-workspace"
    }
    assert tree(data) == before


@pytest.mark.parametrize("place", ["account", "workspace", "workspace list", "library link"])
def test_an_unreadable_place_stops_the_search(data, tmp_path, capsys, place):
    library(data, "shared")
    own = library(data / "users" / IDS["ann"], "own").parent
    if place == "account":
        own.chmod(0)
    elif place == "library link":
        (own / "other-disk").symlink_to(tmp_path / "gone")
    else:
        workspace(data, "ann", tmp_path / "gone")
        if place == "workspace list":
            next(data.rglob("workspaces.sqlite3")).write_bytes(b"damaged" * 100)
    try:
        with pytest.raises(OSError) as stopped:
            service._all_library_dirs()
        assert IDS["ann"] in str(stopped.value) and str(tmp_path) not in str(stopped.value)
        # The preview reports the same stop, if there is anything to look for.
        book = data / "user" / ".runtime" / "ocr_incremental" / "work" / ("ab" * 8)
        book.mkdir(parents=True)
        (book / "meta.json").write_text(json.dumps({"sha256": "ab" * 32}))
        assert main() == 1
        out = capsys.readouterr().out
        assert "none is removed until this is solved" in out and str(stopped.value) in out
        if place == "workspace":
            assert f"workspace w of account {IDS['ann']}" in out
            (tmp_path / "gone").mkdir()  # The way out if the folder is lost for good.
            assert set(service._all_library_dirs()) == {
                data / "knowledge_bases" / "shared",
                own / "own",
            }
    finally:
        own.chmod(0o755)


def test_the_preview_of_a_damaged_list_of_accounts_ends_with_a_sentence(data):
    identity.USERS_FILE.write_text("{damaged")
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; from deeptutor.multi_user import identity; "
            "identity.USERS_FILE = Path(sys.argv[1]); "
            "from scripts.preview_ocr_cleanup import main; sys.exit(main())",
            str(identity.USERS_FILE),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 1
    assert "stopped: the list of accounts" in result.stdout
    assert "Traceback" not in result.stdout + result.stderr


def test_a_stopped_preview_leaves_no_copy(data, tmp_path):
    store(data / "users" / IDS["ann"], wal=True)
    chat = next((data / "users").rglob("chat_history.db"))
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time; from pathlib import Path; "
            "from scripts.preview_ocr_cleanup import _last_activity\n"
            "with _last_activity(Path(sys.argv[1])):\n"
            # Short sleeps: a signal that lands just before a sleep waits until it is over.
            "    print('ready', flush=True)\n"
            "    for _ in range(600): time.sleep(0.1)",
            str(chat),
        ],
        env={**os.environ, "TMPDIR": str(scratch)},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    assert process.stdout.readline() == b"ready\n" and any(scratch.rglob("chat.db*"))
    process.send_signal(signal.SIGTERM)
    assert process.wait(30) != 0
    assert not list(scratch.iterdir())
    store.open.close()
