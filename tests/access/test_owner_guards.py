# MIT-licensed project file (not derived from DeepTutor sources).
"""Owner metadata keeps personal grants, workspaces and shared files separate."""

import json
import sqlite3

import pytest

from deeptutor.access.account import Principal
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import Action, Resource, ResourceType
from deeptutor.multi_user.paths import WorkspaceScope, workspace_context
from deeptutor.services.session.workspace_runtime import WorkspaceError
from tests.access.casdoor_owners_support import build_owner_files, write_manifest
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server


@pytest.fixture
def owner_files(mu_isolated_root, make_user):
    return build_owner_files(mu_isolated_root, make_user)


def native_backend(client):
    return CasdoorBackend(client)


def store_course(owner_files, *, owner_id="d"):
    root = owner_files / "users" / "d"
    content = root / "course"
    private = content / ".deeptutor" / "data"
    (private / "knowledge_bases" / "own").mkdir(parents=True)
    (private / "knowledge_bases" / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"own": {}}})
    )
    runtime = root / "user" / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(runtime / "workspaces.sqlite3") as conn:
        conn.execute("CREATE TABLE workspaces (payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?)",
            (
                json.dumps(
                    {
                        "workspace_id": "course",
                        "owner_id": owner_id,
                        "kind": "workspace",
                        "path": str(content),
                        "archived": False,
                    }
                ),
            ),
        )
    return root, content


def test_personal_library_permission_cannot_be_used_by_a_similarly_named_account(
    owner_files, client, server
):
    server.policies["permissions"].append(
        Permission(
            "group:gradus/standard-users",
            encode(ResourceType.knowledge_base, "admin:kb:hidden"),
            ("read", "use"),
        ).object()
    )
    foreign = Permission(
        "gradus/default-neighbor",
        encode(ResourceType.knowledge_base, "admin:kb:hidden"),
        ("read",),
    ).object()
    server.policies["permissions"].append(foreign)
    selected = native_backend(client)
    resource = Resource(ResourceType.knowledge_base, "hidden")

    assert not selected.check(Principal("d", ""), Action.read, resource).allowed
    assert "admin:kb:hidden" not in selected.list_visible(
        Principal("d", ""), ResourceType.knowledge_base
    )
    assert foreign in server.policies["permissions"]


def test_student_uses_their_default_account_library(owner_files, client):
    root, content = store_course(owner_files)
    scope = WorkspaceScope("", root.resolve(), root / "user" / "workspace")

    with workspace_context(scope):
        assert (
            native_backend(client)
            .check(
                Principal("d", ""),
                Action.read,
                Resource(ResourceType.knowledge_base, "own"),
            )
            .allowed
        )


def test_workspace_catalog_must_name_the_signed_in_owner(owner_files, client):
    root, content = store_course(owner_files, owner_id="p")
    selected = native_backend(client)
    scope = WorkspaceScope("course", root.resolve(), content.resolve())

    with pytest.raises(WorkspaceError, match="no longer supported"):
        with workspace_context(scope):
            pytest.fail("A registered folder must not become a request scope")
    assert not selected.check(
        Principal("d", ""),
        Action.read,
        Resource(ResourceType.knowledge_base, "workspace:course:kb:own"),
    ).allowed


@pytest.mark.parametrize(
    ("wrong_root", "archived"),
    [(True, False), (False, True)],
    ids=("another-account-root", "archived-scope"),
)
def test_student_cannot_use_workspace_with_wrong_root_or_archived_scope(
    owner_files, client, wrong_root, archived
):
    root, content = store_course(owner_files)
    account_root = (owner_files / "users" / "p").resolve() if wrong_root else root.resolve()
    scope = WorkspaceScope("course", account_root, content.resolve(), archived=archived)

    with pytest.raises(WorkspaceError, match="no longer supported"):
        with workspace_context(scope):
            pytest.fail("Invalid registered scopes must be rejected before access")
    assert (
        not native_backend(client)
        .check(
            Principal("d", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "workspace:course:kb:own"),
        )
        .allowed
    )


def test_shared_skill_file_is_not_owned_by_a_student(owner_files, client):
    write_manifest(owner_files, ResourceType.skill, "shared-item")
    selected = native_backend(client)
    shared = Resource(ResourceType.skill, "admin:skill:shared-item")

    assert not selected.check(Principal("d", ""), Action.read, shared).allowed
    assert "shared-item" not in selected.list_visible(Principal("d", ""), ResourceType.skill)
