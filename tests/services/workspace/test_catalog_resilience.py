# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import resource
import shutil
import signal
import sqlite3

import pytest

from deeptutor.services.path_service import PathService
from deeptutor.services.workspace import ContentWorkspaceService, WorkspaceError


def hold_migration(runtime_root: str, workspace_id: str, destination: str, connection) -> None:
    from deeptutor.services.workspace import service as service_module

    paths = PathService(workspace_root=Path(runtime_root))
    service_module.get_path_service = lambda: paths
    service = ContentWorkspaceService()
    with service.maintenance():
        connection.send("locked")
        if connection.recv() == "migrate":
            # Let the OS stop a real copy after its first half megabyte.
            resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
            resource.setrlimit(resource.RLIMIT_FSIZE, (512 * 1024, 512 * 1024))
            signal.signal(signal.SIGXFSZ, signal.SIG_DFL)
            service.migrate_workspace(workspace_id, destination)
    # A forked child must not run the parent test runner's inherited finalizers.
    connection.close()
    os._exit(0)


@pytest.fixture
def workspace_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ContentWorkspaceService:
    from deeptutor.services.workspace import service as service_module

    paths = PathService(workspace_root=tmp_path / "runtime")
    paths.ensure_all_directories()
    monkeypatch.setattr(service_module, "get_path_service", lambda: paths)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", raising=False)
    return ContentWorkspaceService()


def test_a_missing_workspace_is_listed_as_invalid_beside_healthy_ones(
    workspace_service: ContentWorkspaceService,
) -> None:
    healthy = workspace_service.create_workspace("Healthy")
    missing = workspace_service.create_workspace("Missing")
    shutil.rmtree(missing["path"])

    rows = {
        row["workspace_id"]: row
        for row in workspace_service.list_workspaces()
        if row["workspace_id"] in {healthy["workspace_id"], missing["workspace_id"]}
    }

    assert rows[healthy["workspace_id"]]["status"] == "ready"
    assert rows[missing["workspace_id"]]["status"] == "invalid"
    saved_ids = {row["workspace_id"] for row in workspace_service.registered_workspace_rows()}
    assert {healthy["workspace_id"], missing["workspace_id"]} <= saved_ids


def test_recreating_a_missing_workspace_folder_reuses_its_saved_identity(
    workspace_service: ContentWorkspaceService,
) -> None:
    original = workspace_service.create_workspace("Original")
    root = Path(original["path"])
    shutil.rmtree(root)
    root.mkdir()

    recreated = workspace_service.create_workspace("Recreated", str(root))

    assert recreated["workspace_id"] == original["workspace_id"]
    assert recreated["display_name"] == "Recreated"


def test_creating_a_workspace_in_an_archived_folder_brings_it_back(
    workspace_service: ContentWorkspaceService,
) -> None:
    original = workspace_service.create_workspace("Original")
    workspace_service.update_workspace(original["workspace_id"], archived=True)

    again = workspace_service.create_workspace("Again", original["path"])

    assert again["workspace_id"] == original["workspace_id"]
    assert again["archived"] is False


def test_one_damaged_registration_is_reported_as_a_workspace_error(
    workspace_service: ContentWorkspaceService,
    tmp_path: Path,
) -> None:
    damaged = workspace_service.create_workspace("Damaged")
    catalog = tmp_path / "runtime" / "user" / ".runtime" / "workspaces.sqlite3"
    with sqlite3.connect(catalog) as connection:
        connection.execute(
            "UPDATE workspaces SET payload = '{' WHERE id = ?", (damaged["workspace_id"],)
        )
    connection.close()

    with pytest.raises(WorkspaceError, match="registry could not be read"):
        workspace_service.registered_workspace_rows()


def test_corrupt_catalog_is_reported_as_a_workspace_error(
    workspace_service: ContentWorkspaceService,
    tmp_path: Path,
) -> None:
    workspace_service.create_workspace("Stored")
    catalog = tmp_path / "runtime" / "user" / ".runtime" / "workspaces.sqlite3"
    catalog.write_bytes(b"not a sqlite database")

    with pytest.raises(WorkspaceError, match="registry could not be read"):
        workspace_service.registered_workspace_rows()


@pytest.mark.parametrize("interrupted", [False, True], ids=["live-process", "dead-process"])
def test_migration_lock_blocks_live_process_and_recovers_after_process_death(
    workspace_service,
    tmp_path,
    interrupted,
) -> None:
    original = workspace_service.create_workspace("Original")
    source = Path(original["path"]) / "notes.txt"
    contents = b"synthetic notes\n" * (128 * 1024)
    source.write_bytes(contents)
    destination = tmp_path / "migrated"
    process_context = multiprocessing.get_context("fork")
    parent, child = process_context.Pipe()
    process = process_context.Process(
        target=hold_migration,
        args=(str(tmp_path / "runtime"), original["workspace_id"], str(destination), child),
    )
    process.start()
    try:
        assert parent.poll(15), "migration child never acquired its lock"
        assert parent.recv() == "locked"
        if interrupted:
            parent.send("migrate")
            process.join(10)
            assert process.exitcode == -signal.SIGXFSZ
            partial_copies = list(tmp_path.glob(".migrated.migrate-*/notes.txt"))
            assert len(partial_copies) == 1
            assert partial_copies[0].stat().st_size == 512 * 1024
            assert not destination.exists()
            workspace_service.assert_available()
            assert workspace_service.describe_catalog()["migration"] is None
            assert (
                workspace_service.validate_chat_binding(original["workspace_id"]).root
                == source.parent
            )
            created = workspace_service.create_workspace("After interruption")
            assert created["status"] == "ready"
        else:
            with pytest.raises(WorkspaceError, match="storage is being migrated"):
                workspace_service.create_workspace("While busy")
            parent.send("release")
            process.join(10)
            assert process.exitcode == 0
            assert workspace_service.create_workspace("After migration")["status"] == "ready"
        assert source.read_bytes() == contents
        assert (
            next(
                row
                for row in workspace_service.registered_workspace_rows()
                if row["workspace_id"] == original["workspace_id"]
            )["path"]
            == original["path"]
        )
    finally:
        if process.is_alive():
            process.kill()
        process.join(10)
        parent.close()
        child.close()


def test_unusable_registration_does_not_hide_healthy_bindings(
    workspace_service,
    tmp_path,
    make_user,
) -> None:
    from deeptutor.access.account import account_context

    user = make_user("catalog-reader")
    with account_context(user.id):
        healthy = workspace_service.create_workspace("Healthy")
        unavailable = workspace_service.create_workspace("Unavailable")
        root = Path(unavailable["path"])
        outside = tmp_path / "outside"
        outside.mkdir()
        shutil.rmtree(root)
        root.symlink_to(outside, target_is_directory=True)

        bindings = {
            binding.workspace_id: binding for binding in workspace_service.registered_bindings()
        }
        assert bindings[healthy["workspace_id"]].root == Path(healthy["path"])
        assert unavailable["workspace_id"] not in bindings
        rows = {row["workspace_id"]: row for row in workspace_service.list_workspaces()}
        assert rows[unavailable["workspace_id"]]["status"] == "invalid"
        assert rows[healthy["workspace_id"]]["status"] == "ready"
