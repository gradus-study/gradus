# MIT-licensed project file (not derived from DeepTutor sources).
import json
from pathlib import Path
import sqlite3

from fastapi import HTTPException
import pytest

from scripts.migrate_legacy_material_adders import main


@pytest.fixture
def knowledge(monkeypatch, tmp_path):
    import importlib

    from deeptutor.services.config import loader

    (tmp_path / "main.yaml").write_text("{}")
    monkeypatch.setattr(loader, "get_runtime_settings_dir", lambda *_: tmp_path)
    return importlib.import_module("deeptutor.api.routers.knowledge")


def _library(root: Path, relative: str, owner: str, *, name: str, adders=None):
    base = root / relative / "knowledge_bases"
    kb = base / name
    (kb / "raw" / "nested").mkdir(parents=True)
    (kb / "raw" / "nested" / "old.txt").write_text("legacy")
    (kb / "raw" / "known.txt").write_text("known")
    (base / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {name: {"owner_id": owner}}})
    )
    metadata = {"adders": adders or {"known.txt": "other"}, "label": "preserve"}
    (kb / "metadata.json").write_text(json.dumps(metadata, separators=(",", ":")))
    return kb


def test_dry_run_and_apply_are_scoped_backed_up_and_idempotent(tmp_path, capsys, knowledge):
    data = tmp_path / "data"
    account = data / "users" / "acct-17"
    account_kb = _library(account, ".", "acct-17", name="Personal")
    workspace = tmp_path / "external-workspace"
    workspace_kb = _library(workspace, ".deeptutor/data", "acct-17", name="Workspace")
    admin_kb = _library(data, ".", "admin", name="Shared")
    catalog = account / "user" / ".runtime" / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    with sqlite3.connect(catalog) as conn:
        conn.execute("CREATE TABLE workspaces (id TEXT, payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?, ?)",
            (
                "w1",
                json.dumps(
                    {
                        "workspace_id": "w1",
                        "kind": "workspace",
                        "path": str(workspace),
                        "owner_id": "acct-17",
                        "archived": False,
                    }
                ),
            ),
        )

    original = (account_kb / "metadata.json").read_bytes()
    before = sorted(data.rglob("*"))
    args = ["--data-root", str(data)]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert '"Personal": 1' in output and '"Workspace": 1' in output
    assert "acct-17" not in output and "old.txt" not in output
    assert (account_kb / "metadata.json").read_bytes() == original
    assert sorted(data.rglob("*")) == before
    assert main([*args, "--apply", "--backup-dir", str(tmp_path / "backup")]) == 0
    output = capsys.readouterr().out
    assert '"Personal": 1' in output
    backups = list(
        (tmp_path / "backup").glob("*/users/acct-17/knowledge_bases/Personal/metadata.json")
    )
    assert len(backups) == 1 and backups[0].read_bytes() == original
    saved = json.loads((account_kb / "metadata.json").read_text())
    assert saved["adders"] == {"known.txt": "other", "nested/old.txt": "acct-17"}
    assert saved["label"] == "preserve"
    assert json.loads((admin_kb / "metadata.json").read_text())["adders"] == {"known.txt": "other"}

    knowledge._assert_material_mutation_allowed(account_kb, "nested/old.txt", "acct-17", False)
    with pytest.raises(HTTPException) as denied:
        knowledge._assert_material_mutation_allowed(account_kb, "nested/old.txt", "other", False)
    assert denied.value.status_code == 403
    assert main(args) == 0
    output = capsys.readouterr().out
    assert '"Personal": 0' in output and '"Workspace": 0' in output
    assert main([*args, "--apply", "--backup-dir", str(tmp_path / "backup")]) == 0
    assert len(list((tmp_path / "backup").iterdir())) == 1
    assert (
        json.loads((workspace_kb / "metadata.json").read_text())["adders"]["nested/old.txt"]
        == "acct-17"
    )


def test_adders_use_posix_raw_relative_paths_for_upload_move_and_replace(tmp_path, knowledge):
    from io import BytesIO

    from fastapi import UploadFile

    _move_material_adders = knowledge._move_material_adders
    _record_material_adders = knowledge._record_material_adders
    _assert_material_mutation_allowed = knowledge._assert_material_mutation_allowed

    # Upload/replacement records exactly the raw-relative key consumed by mutation checks.
    data = tmp_path / "data"
    kb = _library(data, "users/owner", "owner", name="Personal")
    raw = kb / "raw"
    paths, _ = knowledge._save_uploaded_files(
        [UploadFile(filename="new.txt", file=BytesIO(b"upload"))],
        raw,
        allowed_extensions={".txt"},
        rel_paths=["folder/new.txt"],
        dest_subdir="nested",
    )
    assert paths == ["nested/folder/new.txt"]
    _record_material_adders(kb, paths, "owner")
    _assert_material_mutation_allowed(kb, paths[0], "owner", False)
    _move_material_adders(kb, paths, "nested/folder", "archive")
    (raw / "archive").mkdir()
    (raw / paths[0]).rename(raw / "archive/new.txt")
    (kb / "metadata.json").write_text("{}")
    assert main(["--data-root", str(data), "--apply"]) == 0
    _assert_material_mutation_allowed(kb, "archive/new.txt", "owner", False)
    # Replacement uses the same destination key, not raw/ or an absolute path.
    replaced, _ = knowledge._save_uploaded_files(
        [UploadFile(filename="new.txt", file=BytesIO(b"replacement"))],
        raw,
        allowed_extensions={".txt"},
        dest_subdir="archive",
    )
    assert replaced == ["archive/new.txt"]
    _record_material_adders(kb, replaced, "owner")
    _assert_material_mutation_allowed(kb, replaced[0], "owner", False)


def test_backup_failure_prevents_writes(tmp_path, monkeypatch, capsys):
    from scripts import migrate_legacy_material_adders as migration

    data = tmp_path / "data"
    kb = _library(data, "users/secret-id", "secret-id", name="Personal")
    original = (kb / "metadata.json").read_bytes()

    def fail(*_args, **_kwargs):
        raise OSError("secret-id old.txt /private/path")

    monkeypatch.setattr(migration.shutil, "copy2", fail)
    assert main(["--data-root", str(data), "--apply"]) == 2
    assert (kb / "metadata.json").read_bytes() == original
    output = capsys.readouterr().out
    assert "secret-id" not in output and "old.txt" not in output


def test_pre_718_owner_metadata_not_required(tmp_path, capsys):
    data = tmp_path / "data"
    kb = _library(data, "users/owner", "owner", name="Personal")
    (kb.parent / "kb_config.json").unlink()
    (kb / "metadata.json").unlink()
    assert main(["--data-root", str(data), "--apply"]) == 0
    assert json.loads((kb / "metadata.json").read_text())["adders"] == {
        "known.txt": "owner",
        "nested/old.txt": "owner",
    }


def test_workspace_pointing_into_another_account_stops_the_migration(tmp_path, capsys):
    data = tmp_path / "data"
    account = data / "users" / "acct-17"
    account.mkdir(parents=True)
    other_kb = _library(data / "users" / "acct-99", ".", "acct-99", name="Theirs")
    catalog = account / "user" / ".runtime" / "workspaces.sqlite3"
    catalog.parent.mkdir(parents=True)
    with sqlite3.connect(catalog) as conn:
        conn.execute("CREATE TABLE workspaces (id TEXT, payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?, ?)",
            (
                "w1",
                json.dumps(
                    {
                        "workspace_id": "w1",
                        "kind": "workspace",
                        "path": str(data / "users" / "acct-99"),
                        "owner_id": "acct-17",
                    }
                ),
            ),
        )
    before = (other_kb / "metadata.json").read_bytes()
    assert main(["--data-root", str(data), "--apply"]) == 2
    assert "Migration failed" in capsys.readouterr().out
    assert (other_kb / "metadata.json").read_bytes() == before
