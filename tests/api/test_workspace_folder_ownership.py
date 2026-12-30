# MIT-licensed project file (not derived from DeepTutor sources).
"""No account registers, opens or sees another account's workspace folder."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.account import account_context
from deeptutor.api.routers import workspace
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.services.rag.linked_kb import LINK_ROOTS_ENV, STORED_PATH_DENIED
from deeptutor.services.workspace import (
    ContentWorkspaceService,
    get_content_workspace_service,
    ownership,
)
from deeptutor.services.workspace.activity import WorkspaceActivityMiddleware
from deeptutor.services.workspace.ownership import FOLDER_REFUSED
from tests._knowledge_router_import import import_knowledge_router
from tests._support.auth import signed_session_token

SETTINGS = "/api/settings/workspace"
SECRET = "alice's private notes"


@pytest.fixture
def lab(make_user, monkeypatch, tmp_path):
    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in ("alice", "bob", "operator")
    }
    allowed = tmp_path / "projects"
    for name in ("alice", "bob", "free"):
        (allowed / name / "notes").mkdir(parents=True)
    monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(allowed))
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT", raising=False)
    monkeypatch.delenv("DEEPTUTOR_WORKSPACE_BROWSER_ROOTS", raising=False)
    app = FastAPI()
    app.add_middleware(WorkspaceActivityMiddleware)
    signed_in = [Depends(require_auth)]
    app.include_router(workspace.settings_router, prefix=SETTINGS, dependencies=signed_in)
    app.include_router(knowledge.router, prefix="/api", dependencies=signed_in)

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user, method, path, **kwargs):
        account = users[user]
        token = signed_session_token(account.id)
        headers = {"Authorization": "Bearer " + token, **kwargs.pop("headers", {})}
        return client.request(method, path, headers=headers, **kwargs)

    def create(user, path, name="Course"):
        body = {"name": name, "path": None if path is None else str(path)}
        return call(user, "POST", SETTINGS + "/registrations", json=body)

    def rows(user):
        listing = call(user, "GET", SETTINGS + "/registrations").json()["workspaces"]
        return {row["path"]: row for row in listing if row["kind"] == "workspace"}

    record_number = 0

    def old_record(user, path, *, created_at, archived=False):
        nonlocal record_number
        """Write a registration the way a release without the check left it."""
        workspace_id = f"ws_{record_number:032x}"
        record_number += 1
        with account_context(user):
            service = get_content_workspace_service()
            service.list_workspaces()
            row = {
                "workspace_id": workspace_id,
                "owner_id": user,
                "path": str(path),
                "display_name": "old",
                "kind": "workspace",
                "follows_root": False,
                "archived": archived,
                "created_at": created_at,
            }
            with closing(sqlite3.connect(service._catalog_file())) as conn, conn:
                conn.execute(
                    "INSERT INTO workspaces VALUES (?, ?)", (workspace_id, json.dumps(row))
                )
        forget_cached_registrations()
        return workspace_id

    yield SimpleNamespace(
        call=call, create=create, rows=rows, old=old_record, allowed=allowed, users=users,
        tmp=tmp_path, monkeypatch=monkeypatch,
    )  # fmt: skip
    client.close()


@pytest.fixture
def owned(lab):
    created = lab.create("alice", lab.allowed / "alice")
    assert created.status_code == 200, created.text
    library = lab.allowed / "alice" / ".deeptutor" / "data" / "knowledge_bases" / "private"
    (library / "raw").mkdir(parents=True)
    (library / "raw" / "private.txt").write_text(SECRET)
    (library.parent / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"private": {"path": "private", "status": "ready"}}})
    )
    lab.alice_id = created.json()["workspace"]["workspace_id"]
    return lab


def forget_cached_registrations(*, restarted=False):
    """Let the few seconds pass in which old registrations are remembered."""
    for name in ("_snapshots", "_last_read") if restarted else ("_snapshots",):
        getattr(ownership, name, {}).clear()


def _refusal(response):
    assert response.status_code in {400, 409}, response.text
    return response.json()["detail"]


def test_another_accounts_folder_cannot_be_registered(owned):
    allowed = owned.allowed
    (allowed / "innocent").symlink_to(allowed / "alice", target_is_directory=True)
    spellings = [
        allowed / "alice",
        f"{allowed}/alice/",
        f"{allowed}/bob/../alice",
        f"{allowed}//alice/.",
        allowed / "innocent",
        allowed / "innocent" / "notes",
        allowed / "alice" / "notes",
        allowed / "alice" / ".deeptutor",
        allowed / "alice" / "no-such-folder",
        allowed,
        allowed / "no-such-folder",
        allowed / "ALICE",
    ]
    answers = {_refusal(owned.create("bob", path)) for path in spellings}
    answers |= {
        _refusal(owned.call("bob", "PUT", SETTINGS, json={"path": str(path)})) for path in spellings
    }
    checks = [
        owned.call("bob", "POST", SETTINGS + "/validate", json={"path": str(path)}).json()
        for path in spellings
    ]
    assert {check["status"] for check in checks} == {"invalid"}
    answers |= {check["error"] for check in checks}
    # A taken folder and a missing one get the same words.
    assert len(answers) == 1, answers
    assert "alice" not in answers.pop()
    assert owned.rows("bob") == {}
    assert owned.create("bob", allowed / "bob").status_code == 200
    # A sibling whose name merely starts the same is not inside alice's folder.
    (allowed / "alice-2").mkdir()
    assert owned.create("bob", allowed / "alice-2").status_code == 200


def test_same_folder_through_another_mount_is_recognized(owned, monkeypatch):
    """Bind mounts and case-insensitive disks give one folder two real names."""
    alias, real = owned.allowed / "Alice", owned.allowed / "alice"
    stat = Path.stat

    def mounted(self, **kwargs):
        if self == alias or alias in self.parents:
            self = real / self.relative_to(alias)
        return stat(self, **kwargs)

    monkeypatch.setattr(Path, "stat", mounted)
    before = owned.rows("bob")
    for path in (alias, alias / "notes"):
        assert _refusal(owned.create("bob", path)) == FOLDER_REFUSED
    assert owned.rows("bob") == before


@pytest.mark.parametrize("target", ["data", "data/users", "data/users/alice", "data/system",
                                    "data/user", "data/users/alice/user/workspace"])  # fmt: skip
def test_server_data_is_closed_even_when_the_roots_cover_it(owned, target):
    owned.monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(owned.tmp))
    folder = owned.tmp / target
    folder.mkdir(parents=True, exist_ok=True)
    _refusal(owned.create("bob", folder))
    assert owned.create("bob", None).status_code == 200


def test_folders_chosen_through_the_older_setting_count_as_taken(lab):
    chosen = lab.call("alice", "PUT", SETTINGS, json={"path": str(lab.allowed / "alice")})
    assert chosen.status_code == 200, chosen.text
    _refusal(lab.create("bob", lab.allowed / "alice"))


def test_archived_and_moved_away_folders_stay_closed(owned):
    url = f"{SETTINGS}/registrations/{owned.alice_id}"
    assert owned.call("alice", "PATCH", url, json={"archived": True}).status_code == 200
    _refusal(owned.create("bob", owned.allowed / "alice"))
    assert owned.call("alice", "PATCH", url, json={"archived": False}).status_code == 200
    moved = owned.call(
        "alice", "POST", url + "/migrate", json={"path": str(owned.allowed / "moved")}
    )
    assert moved.status_code == 200, moved.text
    # The move copies: the first folder still holds the files.
    for name in ("alice", "moved"):
        _refusal(owned.create("bob", owned.allowed / name))
    assert owned.rows("alice")[str(owned.allowed / "moved")]["status"] == "ready"


def test_moving_a_workspace_cannot_enter_another_accounts_folder(owned):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    target = {"path": str(owned.allowed / "alice" / "mine")}
    _refusal(owned.call("bob", "POST", f"{SETTINGS}/registrations/{mine}/migrate", json=target))
    _refusal(owned.call("bob", "POST", f"{SETTINGS}/registrations/migrate-root", json=target))
    assert not (owned.allowed / "alice" / "mine").exists()


def test_destination_claimed_during_the_copy_is_left_alone(lab, monkeypatch):
    from deeptutor.services.workspace import migration

    mine = lab.create("bob", lab.allowed / "bob").json()["workspace"]["workspace_id"]
    target = lab.allowed / "new"
    copytree = shutil.copytree

    def slow(source, *args, **kwargs):
        copied = copytree(source, *args, **kwargs)
        if source == lab.allowed / "bob":
            target.mkdir()
            assert lab.create("alice", target).status_code == 200
        return copied

    monkeypatch.setattr(migration.shutil, "copytree", slow)
    url = f"{SETTINGS}/registrations/{mine}/migrate"
    moved = lab.call("bob", "POST", url, json={"path": str(target)})
    assert _refusal(moved) == FOLDER_REFUSED
    assert target.is_dir()
    assert list(lab.rows("bob")) == [str(lab.allowed / "bob")]
    assert not list(lab.allowed.glob(".new.migrate-*"))


def test_old_overlapping_records_cannot_be_selected_as_content_scopes(owned):
    allowed = owned.allowed
    late = owned.old("bob", allowed / "alice", created_at="2999-01-01")
    archived = owned.old("bob", allowed / "alice" / "notes", created_at="2999-01-01", archived=True)
    row = owned.rows("bob")[str(allowed / "alice")]
    assert row["status"] == "invalid"
    scoped = {"X-DeepTutor-Workspace": late}
    opened = owned.call("bob", "GET", "/api/knowledge-bases", headers=scoped)
    assert opened.status_code == 400
    assert opened.json()["detail"] == "Workspace selection headers and parameters are no longer supported."
    library = owned.call("bob", "GET", "/api/knowledge-bases?resource_library=true")
    assert library.status_code == 200 and "private" not in library.text
    _refusal(
        owned.call("bob", "PATCH", f"{SETTINGS}/registrations/{archived}", json={"archived": False})
    )
    copy = {"path": str(allowed / "copy")}
    _refusal(owned.call("bob", "POST", f"{SETTINGS}/registrations/{late}/migrate", json=copy))
    assert not (allowed / "copy").exists()
    with account_context("bob"):
        usable = get_content_workspace_service().registered_bindings()
        assert not {late, archived} & {binding.workspace_id for binding in usable}
    # The record itself stays for an administrator to look at, and alice keeps working.
    assert set(owned.rows("bob")) == {str(allowed / "alice"), str(allowed / "alice" / "notes")}
    scoped = {"X-DeepTutor-Workspace": owned.alice_id}
    opened = owned.call("alice", "GET", "/api/knowledge-bases", headers=scoped)
    assert opened.status_code == 400
    assert opened.json()["detail"] == "Workspace selection headers and parameters are no longer supported."


def test_registered_folder_replaced_by_a_link_cannot_be_selected_as_content_scope(owned):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    owned.old("bob", owned.allowed / "bob", created_at="1999-01-01")
    scoped = {"X-DeepTutor-Workspace": mine}
    opened = owned.call("bob", "GET", "/api/knowledge-bases", headers=scoped)
    assert opened.status_code == 400
    assert opened.json()["detail"] == "Workspace selection headers and parameters are no longer supported."
    shutil.rmtree(owned.allowed / "bob")
    (owned.allowed / "bob").symlink_to(owned.allowed / "alice", target_is_directory=True)
    opened = owned.call("bob", "GET", "/api/knowledge-bases", headers=scoped)
    assert opened.status_code == 400
    assert opened.json()["detail"] == "Workspace selection headers and parameters are no longer supported."


def test_two_accounts_racing_for_one_folder(lab, monkeypatch):
    from deeptutor.services.workspace import catalog

    lock = catalog.registration_lock
    barrier = threading.Barrier(2)

    @contextmanager
    def simultaneous():
        barrier.wait(timeout=5)
        with lock():
            yield

    monkeypatch.setattr(catalog, "registration_lock", simultaneous)
    for turn in range(3):
        barrier = threading.Barrier(2)
        folder = lab.allowed / f"race-{turn}"
        (folder / "inner").mkdir(parents=True)
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lab.create, ("alice", "bob"), (folder, folder / "inner")))
        assert sorted(answer.status_code for answer in answers) == [200, 400]


def test_picker_hides_other_accounts_folders(owned):
    def browse(user, path=""):
        return owned.call(user, "GET", SETTINGS + "/folders", params={"path": str(path)})

    (owned.allowed / "innocent").symlink_to(owned.allowed / "alice", target_is_directory=True)
    names = [entry["name"] for entry in browse("bob", owned.allowed).json()["folders"]]
    assert names == ["bob", "free"]
    taken, missing = (browse("bob", owned.allowed / name) for name in ("alice", "nothing"))
    assert taken.status_code == missing.status_code == 400
    assert taken.json() == missing.json()
    own = [entry["name"] for entry in browse("alice", owned.allowed).json()["folders"]]
    assert own == ["alice", "bob", "free", "innocent"]
    seen = [entry["name"] for entry in browse("operator", owned.allowed).json()["folders"]]
    assert seen == ["alice", "bob", "free", "innocent"]


def test_administrators_are_not_restricted_and_do_not_close_an_opened_root(owned):
    assert owned.create("operator", owned.allowed / "alice").status_code == 200
    missing = owned.create("operator", owned.allowed / "nothing")
    assert "does not exist" in _refusal(missing)
    assert owned.create("operator", owned.allowed).status_code == 200
    # Students still use the root the deployment opened for them ...
    assert owned.create("bob", owned.allowed / "bob").status_code == 200
    # ... but not the administrators' own data or their chosen folder.
    _refusal(owned.create("bob", owned.allowed / ".deeptutor"))
    assert owned.create("operator", owned.allowed / "free").status_code == 200
    _refusal(owned.create("bob", owned.allowed / "free"))
    # Nor does an administrator's later registration take alice's folder away.
    assert owned.rows("alice")[str(owned.allowed / "alice")]["status"] == "ready"


def test_shared_deployment_folder_keeps_working_without_exposing_accounts(lab):
    shared = lab.tmp / "shared"
    (shared / "project").mkdir(parents=True)
    lab.monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ROOT", str(shared))
    lab.monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(shared))
    for user in ("operator", "alice", "bob"):
        assert lab.rows(user)[str(shared)]["status"] == "ready"
    private = lab.create("alice", None)
    assert private.status_code == 200, private.text
    folder = private.json()["workspace"]["path"]
    assert folder.startswith(str(shared / "outputs" / ".deeptutor" / "chat"))
    for path in (
        folder,
        folder + "/outputs",
        shared / "outputs" / ".deeptutor",
        shared / "outputs",
    ):
        _refusal(lab.create("bob", path))
    assert lab.create("bob", None).status_code == 200
    assert lab.create("bob", shared / "project").status_code == 200
    _refusal(lab.create("alice", shared / "project"))


@pytest.fixture
def linking(owned):
    """The operator also lets students link folders below the workspace root."""
    owned.monkeypatch.setenv(LINK_ROOTS_ENV, str(owned.allowed))
    (owned.allowed / "alice" / "diary.md").write_text(SECRET)
    store = owned.tmp / "data" / "users" / "bob" / "knowledge_bases"
    (store / "mine" / "raw").mkdir(parents=True)

    def libraries(**entries):
        entries["mine"] = {"path": "mine", "status": "ready"}
        (store / "kb_config.json").write_text(json.dumps({"knowledge_bases": entries}))

    libraries()
    owned.libraries, owned.store = libraries, store
    return owned


def _link(lab, user, path):
    routes = {
        "connect-obsidian": {"name": f"vault-{path.name}", "vault_path": str(path)},
        "connect-folder": {"name": "linked", "folder_path": str(path)},
        "probe-folder": {"folder_path": str(path)},
        "mine/link-folder": {"folder_path": str(path)},
    }
    return {
        route: lab.call(user, "POST", "/api/knowledge-bases/" + route, json=body)
        for route, body in routes.items()
    }


def test_another_accounts_workspace_cannot_be_linked(linking):
    allowed = linking.allowed
    (allowed / "innocent").symlink_to(allowed / "alice", target_is_directory=True)
    missing = _link(linking, "bob", allowed / "nothing")
    for path in (allowed / "alice", allowed / "alice" / "notes", allowed / "innocent", allowed):
        for route, answer in _link(linking, "bob", path).items():
            assert answer.status_code == 400, (route, path, answer.text)
            assert answer.json() == missing[route].json()
    # Folders nobody registered, and the account's own workspace, still link.
    assert linking.create("bob", allowed / "bob").status_code == 200
    for path in (allowed / "free", allowed / "bob", allowed / "bob" / "notes"):
        answers = _link(linking, "bob", path)
        for route in ("connect-obsidian", "mine/link-folder"):
            assert answers[route].status_code == 200, (route, path, answers[route].text)
    # The library decides whose folder it is, not the administrator who syncs it.
    listed = linking.call("bob", "GET", "/api/knowledge-bases/mine/linked-folders").json()
    folder_id = next(row["id"] for row in listed if row["path"] == str(allowed / "bob"))
    url = f"/api/knowledge-bases/account:bob:kb:mine/sync-folder/{folder_id}"
    assert linking.call("operator", "POST", url).status_code == 200


def test_old_links_into_another_accounts_workspace_stop_working(linking):
    from deeptutor.access.knowledge import resolve_kb_metadata

    target = str(linking.allowed / "alice")
    linking.libraries(vault={"path": "vault", "type": "obsidian", "vault_path": target})
    folder = {"id": "old", "path": target, "added_at": "2026-01-01", "file_count": 1}
    (linking.store / "mine" / "metadata.json").write_text(json.dumps({"linked_folders": [folder]}))
    # An administrator is not led into syncing it either.
    for user, name in (("bob", "mine"), ("operator", "account:bob:kb:mine")):
        synced = linking.call(user, "POST", f"/api/knowledge-bases/{name}/sync-folder/old")
        assert synced.status_code == 403, synced.text
        assert target not in synced.text
    details = linking.call("bob", "GET", "/api/knowledge-bases/vault")
    assert details.json()["status"] == "error", details.text
    with account_context("bob"):
        # What the vault tools are given to read and write.
        assert "vault_path" not in resolve_kb_metadata("vault")
    assert linking.call("bob", "DELETE", "/api/knowledge-bases/vault").status_code == 200
    assert (linking.allowed / "alice" / "diary.md").read_text() == SECRET


def test_link_roots_stay_open_when_administrators_work_above_them(linking):
    assert linking.create("operator", linking.allowed).status_code == 200
    linking.monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", str(linking.tmp / "other"))
    assert _link(linking, "bob", linking.allowed / "free")["mine/link-folder"].status_code == 200
    (linking.allowed / ".deeptutor").mkdir()
    refused = _link(linking, "bob", linking.allowed / ".deeptutor")
    assert {answer.status_code for answer in refused.values()} == {400}


def test_students_cannot_newly_register_a_whole_opened_root(lab):
    lab.monkeypatch.setenv(
        "DEEPTUTOR_WORKSPACE_ALLOWED_ROOTS", f"{lab.allowed}:{lab.allowed / 'free' / 'notes'}"
    )
    migrate = f"{SETTINGS}/registrations/migrate-root"
    # The second root lies in "free", which therefore belongs to nobody either.
    for path in (lab.allowed, lab.allowed / "free"):
        body = {"path": str(path)}
        assert _refusal(lab.create("alice", path)) == FOLDER_REFUSED
        assert _refusal(lab.call("alice", "PUT", SETTINGS, json=body)) == FOLDER_REFUSED
        assert _refusal(lab.call("alice", "POST", migrate, json=body)) == FOLDER_REFUSED
    moved = lab.call("alice", "POST", migrate, json={"path": str(lab.allowed / "alice" / "all")})
    assert moved.status_code == 200, moved.text
    assert lab.create("alice", None).status_code == 200
    assert lab.create("bob", lab.allowed / "bob").status_code == 200
    # Administrators may still choose it.
    assert lab.create("operator", lab.allowed).status_code == 200


def test_old_registration_of_a_whole_root_cannot_be_selected_as_content_scope(lab):
    root = lab.old("alice", lab.allowed, created_at="2000-01-01")
    assert lab.rows("alice")[str(lab.allowed)]["status"] == "ready"
    lab.old("bob", lab.allowed / "bob", created_at="2020-01-01")
    assert lab.rows("bob")[str(lab.allowed / "bob")]["status"] == "ready"
    assert lab.create("bob", lab.allowed / "free").status_code == 200
    browse = lab.call("bob", "GET", SETTINGS + "/folders", params={"path": str(lab.allowed)})
    assert {"bob", "free"} <= {entry["name"] for entry in browse.json()["folders"]}
    # Alice's own data in the root stays hers ...
    _refusal(lab.create("bob", lab.allowed / ".deeptutor"))
    # ... and being first there does not let her read bob's folders.
    assert lab.rows("alice")[str(lab.allowed)]["status"] == "invalid"
    scoped = {"X-DeepTutor-Workspace": root}
    opened = lab.call("alice", "GET", "/api/knowledge-bases", headers=scoped)
    assert opened.status_code == 400
    assert opened.json()["detail"] == "Workspace selection headers and parameters are no longer supported."
    assert lab.create("alice", lab.allowed / "alice").status_code == 200


def test_of_two_old_whole_root_registrations_the_first_works(lab):
    lab.old("alice", lab.allowed, created_at="2000-01-01")
    lab.old("bob", lab.allowed, created_at="2020-01-01")
    assert lab.rows("alice")[str(lab.allowed)]["status"] == "ready"
    assert lab.rows("bob")[str(lab.allowed)]["status"] == "invalid"


def test_folder_registered_inside_an_administrators_folder_keeps_working(lab):
    course = lab.allowed / "class"
    for path in ("bob/notes", "free", ".deeptutor/data"):
        (course / path).mkdir(parents=True)
    assert lab.create("operator", course).status_code == 200
    lab.old("bob", course / "bob", created_at="2999-01-01")
    lab.old("bob", course / ".deeptutor" / "data", created_at="2999-01-01")
    lab.old("alice", course, created_at="2999-01-01")
    rows = lab.rows("bob")
    assert rows[str(course / "bob")]["status"] == "ready"
    assert lab.create("bob", course / "bob" / "notes").status_code == 200
    # The administrators' own data and new folders below theirs stay closed.
    assert rows[str(course / ".deeptutor" / "data")]["status"] == "invalid"
    assert lab.rows("alice")[str(course)]["status"] == "invalid"
    _refusal(lab.create("bob", course / "free"))


def test_former_shared_folder_stays_usable_by_everyone_who_used_it(lab):
    shared = lab.allowed / "shared"
    shared.mkdir()
    lab.monkeypatch.setenv("DEEPTUTOR_WORKSPACE_ROOT", str(shared))
    users = ("operator", "alice", "bob")
    private = {}
    for user in users:
        lab.rows(user)
        private[user] = lab.create(user, None).json()["workspace"]["path"]
    lab.monkeypatch.delenv("DEEPTUTOR_WORKSPACE_ROOT")
    forget_cached_registrations()
    for user in users:
        rows = lab.rows(user)
        assert rows[str(shared)]["status"] == rows[private[user]]["status"] == "ready", user
    for path in (private["alice"], shared / "outputs" / ".deeptutor", shared / ".deeptutor"):
        _refusal(lab.create("bob", path))
    (shared / "project").mkdir()
    assert lab.create("bob", shared / "project").status_code == 200


def test_first_of_two_nested_student_registrations_wins(lab):
    lab.old("bob", lab.allowed / "bob", created_at="2020-01-01")
    lab.old("alice", lab.allowed / "bob" / "notes", created_at="2021-01-01")
    assert lab.rows("bob")[str(lab.allowed / "bob")]["status"] == "ready"
    assert lab.rows("alice")[str(lab.allowed / "bob" / "notes")]["status"] == "invalid"


def _open(lab, user, workspace_id):
    scoped = {"X-DeepTutor-Workspace": workspace_id}
    return lab.call(user, "GET", "/api/knowledge-bases", headers=scoped).status_code


@pytest.mark.parametrize("restarted", [False, True])
def test_unreadable_registry_never_allows_an_explicit_content_scope(owned, caplog, restarted):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    private = owned.create("bob", None).json()["workspace"]["workspace_id"]
    late = owned.old("bob", owned.allowed / "alice", created_at="2999-01-01")
    assert (_open(owned, "bob", mine), _open(owned, "bob", late)) == (400, 400)
    with account_context("alice"):
        catalog = get_content_workspace_service()._catalog_file()
    catalog.write_bytes(b"not a database, long enough to be read as one" * 40)
    forget_cached_registrations(restarted=restarted)
    assert owned.create("bob", None).status_code == 200
    forget_cached_registrations(restarted=restarted)
    _refusal(owned.create("bob", owned.allowed / "free"))
    assert _open(owned, "bob", late) == 400
    # What was read before still holds; without it only the account's own directory is sure.
    assert _open(owned, "bob", mine) == 400
    assert _open(owned, "bob", private) == 400
    logged = [r.getMessage() for r in caplog.records if "could not be read" in r.getMessage()]
    assert logged and all("account alice " in message for message in logged)
    assert str(owned.tmp) not in "".join(logged) and str(owned.tmp) not in caplog.text


def test_explicit_content_scope_rejection_does_not_read_every_registry_each_time(owned, monkeypatch):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    assert _open(owned, "bob", mine) == 400
    stamps = []
    stamp = ownership._stamp
    monkeypatch.setattr(ownership, "_stamp", lambda path: stamps.append(path) or stamp(path))
    for _ in range(3):
        assert _open(owned, "bob", mine) == 400
    assert not [path for path in stamps if "alice" in path.parts]
    # A new registration does not rely on what is remembered: another process may have written.
    with closing(sqlite3.connect(owned.tmp / "data/users/alice/user/.runtime/workspaces.sqlite3")) as conn, conn:  # fmt: skip
        (payload,) = conn.execute(
            "SELECT payload FROM workspaces WHERE id = ?", (owned.alice_id,)
        ).fetchone()
        row = {**json.loads(payload), "workspace_id": "ws_other", "path": str(owned.allowed / "free")}  # fmt: skip
        conn.execute("INSERT INTO workspaces VALUES ('ws_other', ?)", (json.dumps(row),))
    _refusal(owned.create("bob", owned.allowed / "free"))


def test_what_an_old_whole_root_workspace_wrote_stays_its_owners(lab):
    lab.old("alice", lab.allowed, created_at="2000-01-01")
    for folder in ("outputs/chat/s1", "skills/mine", "algebra"):
        (lab.allowed / folder).mkdir(parents=True)
        (lab.allowed / folder / "note.md").write_text(SECRET)
    for folder in ("outputs", "outputs/chat/s1", "skills", "skills/mine"):
        assert _refusal(lab.create("bob", lab.allowed / folder)) == FOLDER_REFUSED
    # What else lies in the root belongs to nobody.
    assert lab.create("bob", lab.allowed / "algebra").status_code == 200
    row = lab.rows("alice")[str(lab.allowed)]
    assert row["status"] == "invalid"
    assert "still there" in row["error"] and "administrator" in row["error"]
    # Others are not told that somebody used the root before.
    assert _refusal(lab.create("bob", lab.allowed)) == FOLDER_REFUSED


def test_refusals_are_translated(lab):
    locales = Path(__file__).resolve().parents[2] / "web" / "locales"
    for language in ("en", "zh", "ja"):
        catalog = json.loads((locales / language / "app.json").read_text(encoding="utf-8"))
        for text in (FOLDER_REFUSED, ownership.OLD_ROOT_CLOSED, STORED_PATH_DENIED):
            assert catalog.get(text), (language, text)


@pytest.mark.parametrize("place", ["free", "free/sub", ""])
def test_links_survive_a_later_registration_by_administrators(linking, place):
    free = linking.allowed / "free"
    (free / "sub").mkdir()
    for name in ("a.txt", "sub/b.txt"):
        (free / name).write_text("fine")
    linked = _link(linking, "bob", free)
    vault = linked["connect-obsidian"].json()["name"]
    folder_id = linked["mine/link-folder"].json()["id"]
    administrators = linking.allowed / place
    assert linking.create("operator", administrators).status_code == 200
    private = administrators / ".deeptutor"
    private.mkdir(exist_ok=True)
    (private / "chat.md").write_text(SECRET)
    forget_cached_registrations()
    details = linking.call("bob", "GET", f"/api/knowledge-bases/{vault}").json()
    assert details["status"] == "ready", details
    synced = linking.call("bob", "POST", f"/api/knowledge-bases/mine/sync-folder/{folder_id}")
    assert synced.status_code == 200, synced.text
    assert {str(free / "a.txt"), str(free / "sub" / "b.txt")} <= set(synced.json()["files"])
    # Their own data below the link is not part of it.
    assert not [path for path in synced.json()["files"] if ".deeptutor" in path]
    # The registration does stop new links.
    if place:
        assert _link(linking, "bob", free)["mine/link-folder"].status_code == 400


@pytest.mark.parametrize("place", ["free", "free/sub"])
def test_a_student_registration_still_ends_a_link(linking, place):
    (linking.allowed / "free" / "sub").mkdir()
    folder_id = _link(linking, "bob", linking.allowed / "free")["mine/link-folder"].json()["id"]
    assert linking.create("alice", linking.allowed / place).status_code == 200
    synced = linking.call("bob", "POST", f"/api/knowledge-bases/mine/sync-folder/{folder_id}")
    assert synced.status_code == 403
    assert "can no longer be used for linking" in synced.json()["detail"]


def _interrupt_a_write(catalog):
    """Die in the middle of a transaction whose pages already reached the file."""
    code = """
import os, sqlite3, sys
conn = sqlite3.connect(sys.argv[1], isolation_level=None)
conn.execute("PRAGMA cache_size=1")
conn.execute("BEGIN IMMEDIATE")
conn.execute("UPDATE workspaces SET payload = '{}'")
conn.execute("CREATE TABLE filler (x)")
for _ in range(200):
    conn.execute("INSERT INTO filler VALUES (?)", ("y" * 4000,))
os._exit(9)
"""
    subprocess.run([sys.executable, "-c", code, str(catalog)], check=False)
    journal = Path(f"{catalog}-journal")
    assert journal.exists()
    return journal


def _catalog_of(user):
    with account_context(user):
        return get_content_workspace_service()._catalog_file()


def test_a_registry_left_half_written_cannot_enable_an_explicit_content_scope(owned):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    late = owned.old("bob", owned.allowed / "alice", created_at="2999-01-01")
    catalog = _catalog_of("alice")
    mode = catalog.stat().st_mode
    journal = _interrupt_a_write(catalog)
    forget_cached_registrations(restarted=True)
    ownership._cached_registry.cache_clear()
    assert (_open(owned, "bob", mine), _open(owned, "bob", late)) == (400, 400)
    assert journal.exists() and catalog.stat().st_mode == mode
    assert owned.create("bob", owned.allowed / "free").status_code == 200
    # Alice's registration is the one from before the interrupted write.
    assert owned.rows("alice")[str(owned.allowed / "alice")]["status"] == "ready"


def test_a_damaged_registry_is_never_written_to_by_an_explicit_content_scope(owned):
    mine = owned.create("bob", owned.allowed / "bob").json()["workspace"]["workspace_id"]
    catalog = _catalog_of("alice")
    journal = _interrupt_a_write(catalog)
    catalog.write_bytes(b"not a database, long enough to be read as one" * 400)
    before = catalog.read_bytes(), journal.read_bytes()
    forget_cached_registrations(restarted=True)
    ownership._cached_registry.cache_clear()
    assert _open(owned, "bob", mine) == 400
    _refusal(owned.create("bob", owned.allowed / "free"))
    assert (catalog.read_bytes(), journal.read_bytes()) == before


def test_a_running_write_is_left_alone(owned):
    """Its journal looks the same, but the writer still holds the lock."""
    catalog = _catalog_of("alice")
    with closing(sqlite3.connect(catalog, isolation_level=None)) as writer:
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("UPDATE metadata SET value = value")
        writer.execute("CREATE TABLE added (x)")
        _refusal(owned.create("bob", owned.allowed / "alice"))
        assert owned.create("bob", owned.allowed / "free").status_code == 200
        writer.execute("COMMIT")
        assert writer.execute("SELECT count(*) FROM added").fetchone() == (0,)
