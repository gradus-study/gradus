# MIT-licensed project file (not derived from DeepTutor sources).
"""Library policies and material ownership through authenticated HTTP routes."""

import errno
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.access.casdoor_client import Denied
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from tests._knowledge_router_import import import_knowledge_router
from tests._support.auth import signed_session_token


@pytest.fixture
def library_api(make_user, monkeypatch):
    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in ("owner", "bob", "carol", "outsider", "operator")
    }

    async def noop(*args, **kwargs):
        pass

    monkeypatch.setattr(knowledge, "run_upload_processing_task", noop)
    monkeypatch.setattr(
        "deeptutor.services.rag.factory.get_pipeline",
        lambda *a, **kw: SimpleNamespace(remove_document=noop),
    )
    app = FastAPI()
    app.include_router(knowledge.router, prefix="/api", dependencies=[Depends(require_auth)])

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user, method, path, **kwargs):
        account = users[user]
        token = signed_session_token(account.id)
        return client.request(
            method,
            "/api/knowledge-bases" + path,
            headers={"Authorization": "Bearer " + token},
            **kwargs,
        )

    yield call, users
    client.close()


def test_library_access_and_material_adders(library_api):
    call, users = library_api
    created = call("owner", "POST", "", data={"name": "shared", "rag_provider": "library_search"})
    assert created.status_code == 200, created.text
    ref = "/account:owner:kb:shared"
    path = users["owner"].scope.root / "knowledge_bases" / "shared"
    # The persisted catalog stores the creator independently of policy writers.
    config = json.loads((path.parent / "kb_config.json").read_text())
    assert config["knowledge_bases"]["shared"]["owner_id"] == "owner"

    def grant(user, access="write"):
        return call(
            "owner",
            "POST",
            "/account:kb:shared/access",
            json={"kind": "user", "subject": user, "access": access},
        )

    assert grant("bob").status_code == 200
    assert grant("carol").status_code == 200
    listed = call("owner", "GET", ref + "/access")
    assert listed.status_code == 200, listed.text
    assert {"kind": "user", "id": "bob", "access": "write"} in listed.json()
    for method in ("GET", "POST", "DELETE"):
        kwargs = (
            {}
            if method == "GET"
            else {"json": {"kind": "user", "subject": "outsider", "access": "write"}}
        )
        response = call("bob", method, ref + "/access", **kwargs)
        assert response.status_code == 403, response.text

    def upload(user, name="notes.txt", content=b"hello"):
        return call(user, "POST", ref + "/upload", files={"files": (name, content, "text/plain")})

    added = upload("bob")
    assert added.status_code == 200, added.text
    metadata = json.loads((path / "metadata.json").read_text())
    assert metadata["adders"]["notes.txt"] == "bob"
    assert upload("carol").status_code == 403
    assert (path / "raw" / "notes.txt").read_bytes() == b"hello"

    def doc_id(rel_path: str) -> str:
        from deeptutor.knowledge.document_registry import ensure_document_ids

        return ensure_document_ids(path / "metadata.json", [rel_path], raw_dir=path / "raw")[
            rel_path
        ]

    notes_id = doc_id("notes.txt")
    assert call("carol", "DELETE", f"{ref}/documents/{notes_id}").status_code == 403
    assert call("bob", "DELETE", f"{ref}/documents/{notes_id}").status_code == 200
    assert upload("bob").status_code == 200
    notes_id = doc_id("notes.txt")
    admin_delete = call("operator", "DELETE", f"{ref}/documents/{notes_id}")
    assert admin_delete.status_code == 200, admin_delete.text

    (path / "raw" / "legacy.txt").write_text("legacy")
    legacy_id = doc_id("legacy.txt")
    assert call("bob", "DELETE", f"{ref}/documents/{legacy_id}").status_code == 403
    assert upload("bob", "legacy.txt").status_code == 403
    assert call("operator", "DELETE", f"{ref}/documents/{legacy_id}").status_code == 200
    assert call("outsider", "GET", ref + "/files").status_code in {403, 404}
    # This search endpoint resolves read access before invoking retrieval.
    assert (
        call(
            "outsider", "GET", "/kiwix-articles", params={"kb_ref": ref[1:], "q": "test"}
        ).status_code
        == 404
    )
    assert grant("bob", "read").status_code == 200
    assert upload("bob", "blocked.txt").status_code == 403
    revoked = call("owner", "DELETE", ref + "/access", json={"kind": "user", "subject": "bob"})
    assert revoked.status_code == 200, revoked.text
    assert upload("bob", "blocked.txt").status_code in {403, 404}


def test_library_create_permission_can_be_revoked(library_api):
    from deeptutor.access.casdoor_grants import RuntimeGrantWriter
    from deeptutor.access.casdoor_translation import Permission

    call, _ = library_api
    writer = RuntimeGrantWriter()
    try:
        writer.add_permission(
            Permission(
                "gradus/owner", "system:create-knowledge-base", ("use",), effect="Deny"
            ).object(),
            actor="operator",
        )
    finally:
        writer.close()
    denied = call("owner", "POST", "", data={"name": "blocked", "rag_provider": "library_search"})
    assert denied.status_code == 403, denied.text
    admin = call("operator", "POST", "", data={"name": "admin", "rag_provider": "library_search"})
    assert admin.status_code == 200, admin.text


def test_library_group_grant_and_revoke(library_api):
    call, _ = library_api
    assert (
        call(
            "owner",
            "POST",
            "",
            data={
                "name": "group-shared",
                "rag_provider": "library_search",
            },
        ).status_code
        == 200
    )
    ref = "/account:owner:kb:group-shared"
    payload = {"kind": "group", "subject": "gradus/all-users", "access": "write"}
    granted = call("owner", "POST", "/account:kb:group-shared/access", json=payload)
    assert granted.status_code == 200, granted.text
    assert {"kind": "group", "id": "gradus/all-users", "access": "write"} in call(
        "owner",
        "GET",
        ref + "/access",
    ).json()
    assert (
        call(
            "bob",
            "POST",
            ref + "/upload",
            files={
                "files": ("group.txt", b"group material", "text/plain"),
            },
        ).status_code
        == 200
    )
    assert call("bob", "POST", ref + "/access", json=payload).status_code == 403
    assert call("owner", "DELETE", ref + "/access", json=payload).status_code == 200
    assert call(
        "bob",
        "POST",
        ref + "/upload",
        files={
            "files": ("revoked.txt", b"blocked", "text/plain"),
        },
    ).status_code in {403, 404}


@pytest.mark.parametrize("route", ["path", "body"])
@pytest.mark.parametrize("deleter", ["owner", "operator"])
def test_library_delete_requires_owner_or_admin(library_api, route, deleter):
    call, _ = library_api
    assert (
        call(
            "owner",
            "POST",
            "",
            data={
                "name": "shared",
                "rag_provider": "library_search",
            },
        ).status_code
        == 200
    )
    ref = "/account:owner:kb:shared"
    assert (
        call(
            "owner",
            "POST",
            ref + "/access",
            json={
                "kind": "user",
                "subject": "bob",
                "access": "write",
            },
        ).status_code
        == 200
    )

    def delete(user):
        if route == "path":
            return call(user, "DELETE", ref)
        return call(user, "POST", "/delete", json={"name": ref[1:]})

    denied = delete("bob")
    assert denied.status_code == 403, denied.text
    allowed = delete(deleter)
    assert allowed.status_code == 200, allowed.text


def test_library_recreation_drops_access_list(library_api):
    call, _ = library_api
    ref = "/account:owner:kb:shared"
    for iteration in range(2):
        assert (
            call(
                "owner",
                "POST",
                "",
                data={
                    "name": "shared",
                    "rag_provider": "library_search",
                },
            ).status_code
            == 200
        )
        if iteration == 0:
            for kind, subject in (("user", "bob"), ("group", "gradus/all-users")):
                assert (
                    call(
                        "owner",
                        "POST",
                        ref + "/access",
                        json={
                            "kind": kind,
                            "subject": subject,
                            "access": "write",
                        },
                    ).status_code
                    == 200
                )
            assert call("bob", "GET", ref + "/files").status_code == 200
            assert call("owner", "DELETE", ref).status_code == 200
    assert call("owner", "GET", ref + "/access").json() == []
    assert call("bob", "GET", ref + "/files").status_code in {403, 404}
    assert call(
        "bob",
        "POST",
        ref + "/upload",
        files={
            "files": ("blocked.txt", b"blocked", "text/plain"),
        },
    ).status_code in {403, 404}


def test_library_move_requires_adder_and_preserves_metadata(library_api):
    call, users = library_api
    assert (
        call(
            "owner",
            "POST",
            "",
            data={
                "name": "shared",
                "rag_provider": "library_search",
            },
        ).status_code
        == 200
    )
    ref = "/account:owner:kb:shared"
    for subject in ("bob", "carol"):
        assert (
            call(
                "owner",
                "POST",
                ref + "/access",
                json={
                    "kind": "user",
                    "subject": subject,
                    "access": "write",
                },
            ).status_code
            == 200
        )
    added = call(
        "bob",
        "POST",
        ref + "/upload",
        data={"dest_subdir": "source"},
        files={"files": ("notes.txt", b"hello", "text/plain")},
    )
    assert added.status_code == 200, added.text
    path = users["owner"].scope.root / "knowledge_bases" / "shared"
    # Processing is stubbed in this fixture; complete its catalog transition.
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    KnowledgeBaseConfigService.get_instance(path.parent / "kb_config.json").set_kb_config(
        "shared", {"status": "ready"}
    )
    from deeptutor.knowledge.document_registry import ensure_document_ids

    notes_id = ensure_document_ids(
        path / "metadata.json", ["source/notes.txt"], raw_dir=path / "raw"
    )["source/notes.txt"]
    payload = {"document_id": notes_id, "dest_folder": "target"}
    denied = call("carol", "POST", ref + "/files/move", json=payload)
    assert denied.status_code == 403, denied.text
    moved = call("bob", "POST", ref + "/files/move", json=payload)
    assert moved.status_code == 200, moved.text
    new_path = "target/notes.txt"
    metadata = json.loads((path / "metadata.json").read_text())
    assert "source/notes.txt" not in metadata["adders"]
    assert metadata["adders"][new_path] == "bob"
    assert call("carol", "DELETE", f"{ref}/documents/{notes_id}").status_code == 403
    assert call("bob", "DELETE", f"{ref}/documents/{notes_id}").status_code == 200

    # Legacy materials remain admin-only.
    (path / "raw" / "legacy").mkdir()
    (path / "raw" / "legacy" / "old.txt").write_text("old")
    legacy_id = ensure_document_ids(
        path / "metadata.json", ["legacy/old.txt"], raw_dir=path / "raw"
    )["legacy/old.txt"]
    payload = {"document_id": legacy_id, "dest_folder": "archive"}
    assert call("bob", "POST", ref + "/files/move", json=payload).status_code == 403
    assert call("operator", "POST", ref + "/files/move", json=payload).status_code == 200


@pytest.mark.parametrize("access", ["read", "write"])
def test_library_access_list_preserves_publication(library_api, access):
    from deeptutor.access.casdoor_grants import RuntimeGrantWriter
    from deeptutor.access.casdoor_translation import Permission, encode
    from deeptutor.access.entry import ResourceType

    call, users = library_api
    assert (
        call(
            "operator",
            "POST",
            "",
            data={
                "name": "textbooks",
                "rag_provider": "library_search",
            },
        ).status_code
        == 200
    )
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    KnowledgeBaseConfigService.get_instance(
        users["operator"].scope.root / "knowledge_bases" / "kb_config.json"
    ).set_kb_config("textbooks", {"visible_to_students": True})
    ref = "/admin:kb:textbooks"
    encoded = encode(ResourceType.knowledge_base, ref[1:])
    publication = Permission("group:gradus/standard-users", encoded, ("read", "use")).object()
    writer = RuntimeGrantWriter()
    try:
        # Seed the existing publication through the same Casdoor double.
        writer.add_permission(publication, actor="operator")
        payload = {"kind": "group", "subject": "gradus/standard-users", "access": access}
        granted = call("operator", "POST", ref + "/access", json=payload)
        assert granted.status_code == 200, granted.text
        assert publication in writer.permission_rows()
        revoked = call("operator", "DELETE", ref + "/access", json=payload)
        assert revoked.status_code == 200, revoked.text
        assert publication in writer.permission_rows()
        assert call("operator", "GET", ref + "/access").json() == []
        assert call("outsider", "GET", ref + "/files").status_code == 200
    finally:
        writer.close()


def _access_rows(resource):
    from deeptutor.access.casdoor_grants import RuntimeGrantWriter
    from deeptutor.access.casdoor_translation import encode
    from deeptutor.access.entry import ResourceType

    encoded = encode(ResourceType.knowledge_base, resource)
    writer = RuntimeGrantWriter()
    try:
        return [row for row in writer.permission_rows() if encoded in (row.get("resources") or [])]
    finally:
        writer.close()


def test_grant_racing_a_deletion_leaves_nothing_for_a_recreated_library(library_api, monkeypatch):
    """A grant that passed its check before the library was deleted cannot land."""
    import inspect
    import threading

    from deeptutor.access import library

    call, _ = library_api
    ref = "/account:owner:kb:shared"
    assert (
        call(
            "owner", "POST", "", data={"name": "shared", "rag_provider": "library_search"}
        ).status_code
        == 200
    )

    reached, proceed = threading.Event(), threading.Event()
    original = library._save_lock

    def paused_lock(*args, **kwargs):
        # Only the racing grant pauses, after its first ownership check and
        # before it takes the library lock; the deletion runs meanwhile.
        if not reached.is_set() and any(
            frame.function == "grant_access" for frame in inspect.stack(0)[1:8]
        ):
            reached.set()
            assert proceed.wait(30)
        return original(*args, **kwargs)

    monkeypatch.setattr(library, "_save_lock", paused_lock)
    result = {}

    def late_grant():
        result["response"] = call(
            "owner",
            "POST",
            ref + "/access",
            json={"kind": "user", "subject": "bob", "access": "write"},
        )

    thread = threading.Thread(target=late_grant, name="late-grant")
    thread.start()
    assert reached.wait(30)
    deleted = call("owner", "POST", "/delete", json={"name": ref[1:]})
    assert deleted.status_code == 200, deleted.text
    proceed.set()
    thread.join(30)
    assert not thread.is_alive()
    assert result["response"].status_code in {403, 404}, result["response"].text
    assert _access_rows("account:owner:kb:shared") == []

    assert (
        call(
            "owner", "POST", "", data={"name": "shared", "rag_provider": "library_search"}
        ).status_code
        == 200
    )
    assert call("bob", "GET", ref + "/files").status_code in {403, 404}
    assert call("owner", "GET", ref + "/files").status_code == 200


def test_creating_a_library_clears_stale_access_rows_for_its_name(library_api):
    """Rows left by an earlier library of the same name are removed at creation."""
    from deeptutor.access.casdoor_grants import RuntimeGrantWriter, _subject
    from deeptutor.access.casdoor_translation import Permission, encode
    from deeptutor.access.entry import ResourceType

    call, users = library_api
    ref = "/account:owner:kb:ghost"
    stale = Permission(
        _subject(users["bob"].id),
        encode(ResourceType.knowledge_base, "account:owner:kb:ghost"),
        ("read", "use", "write"),
    ).object()
    stale = stale | {"name": stale["name"] + "-library-access"}
    writer = RuntimeGrantWriter()
    try:
        writer.add_permission(stale, actor="operator")
    finally:
        writer.close()
    assert _access_rows("account:owner:kb:ghost")

    assert (
        call(
            "owner", "POST", "", data={"name": "ghost", "rag_provider": "library_search"}
        ).status_code
        == 200
    )
    assert _access_rows("account:owner:kb:ghost") == []
    assert call("bob", "GET", ref + "/files").status_code in {403, 404}
    assert call("owner", "GET", ref + "/files").status_code == 200


def test_failed_deletion_keeps_the_access_list(library_api, monkeypatch):
    """The access list is cleared only once the deletion itself is under way."""
    from contextlib import contextmanager

    from deeptutor.access import provisioning

    call, _ = library_api
    ref = "/account:owner:kb:kept"
    assert (
        call(
            "owner", "POST", "", data={"name": "kept", "rag_provider": "library_search"}
        ).status_code
        == 200
    )
    granted = call(
        "owner", "POST", ref + "/access", json={"kind": "user", "subject": "bob", "access": "read"}
    )
    assert granted.status_code == 200, granted.text

    @contextmanager
    def unavailable(*args, **kwargs):
        raise provisioning.ProvisioningError("synthetic unavailable")
        yield

    monkeypatch.setattr(provisioning, "library_publication", unavailable)
    failed = call("owner", "POST", "/delete", json={"name": ref[1:]})
    assert failed.status_code >= 500, failed.text
    assert call("bob", "GET", ref + "/files").status_code == 200


@pytest.mark.parametrize(
    "category,status", [("rpc_error", 503), ("deadline", 503), ("configuration", 500)]
)
def test_only_an_unanswered_access_check_asks_to_retry(library_api, monkeypatch, category, status):
    call, _ = library_api

    def failing(*args, **kwargs):
        raise Denied(category)

    monkeypatch.setattr("deeptutor.access.library._delete_library_access_locked", failing)
    form = {"name": "notes", "rag_provider": "library_search"}
    assert call("owner", "POST", "", data=form).status_code == status


@pytest.mark.parametrize("user", ["owner", "operator"])
@pytest.mark.parametrize("existing", [False, True])
def test_a_library_without_its_folder_is_unregistered(library_api, monkeypatch, user, existing):
    """Files that lay under the name before, unregistered, are not touched."""
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import current_kb_base_dir

    call, _ = library_api
    with account_context(user):
        folder = current_kb_base_dir() / "notes"
    if existing:
        (folder / "raw").mkdir(parents=True)
        (folder / "raw" / "old.txt").write_text("old")

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, "No space left on device", "/srv/data/x")

    form = {"name": "notes", "rag_provider": "library_search"}
    with monkeypatch.context() as patch:
        patch.setattr("deeptutor.knowledge.initializer.atomic_write_json", full)
        assert call(user, "POST", "", data=form).status_code == 500
    assert "notes" not in [row["name"] for row in call(user, "GET", "").json()]
    assert (folder / "raw" / "old.txt").exists() is existing
    assert call(user, "POST", "", data=form).status_code == 200
    assert "notes" in [row["name"] for row in call(user, "GET", "").json()]
