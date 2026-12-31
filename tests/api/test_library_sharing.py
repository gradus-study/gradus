# MIT-licensed project file (not derived from DeepTutor sources).
"""Shared libraries in the list, and who may change a material without an adder."""

import json
from pathlib import Path
import threading

import httpx
import pytest

from deeptutor.access.casdoor_client import CasdoorClient, Deadline, Denied
from deeptutor.api.routers.knowledge import run_upload_processing_task
from tests._support.timing import HANG_GUARD_S
from tests.api.test_library_access import library_api as library_api  # noqa: F401

SHARED = "account:owner:kb:shared"


@pytest.fixture
def shared(library_api, monkeypatch):  # noqa: F811
    call, users = library_api

    class Shared:
        root = users["owner"].scope.root / "knowledge_bases" / "shared"

        def __call__(self, user, method, path, **kwargs):
            return call(user, method, path, **kwargs)

        def create(self, user, name):
            response = call(user, "POST", "", data={"name": name, "rag_provider": "library_search"})
            assert response.status_code == 200, response.text

        def grant(self, subject, access="read", kind="user", ref=SHARED, by="owner"):
            body = {"kind": kind, "subject": subject, "access": access}
            response = call(by, "POST", f"/{ref}/access", json=body)
            assert response.status_code == 200, response.text

        def revoke(self, subject, kind="user"):
            body = {"kind": kind, "subject": subject}
            response = call("owner", "DELETE", f"/{SHARED}/access", json=body)
            assert response.status_code == 200, response.text

        def listed(self, user):
            response = call(user, "GET", "/list")
            assert response.status_code == 200, response.text
            rows = {row["id"]: row for row in response.json()}
            assert len(rows) == len(response.json())
            return rows

        def legacy(self, name):
            path = self.root / "raw" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("legacy")
            from deeptutor.knowledge.document_registry import register_library_document

            register_library_document(self.root / "metadata.json", name)

        def upload(self, user, name):
            files = {"files": (name, b"new", "text/plain")}
            return call(user, "POST", f"/{SHARED}/upload", files=files)

        def ready(self):
            from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

            KnowledgeBaseConfigService.get_instance(
                self.root.parent / "kb_config.json"
            ).set_kb_config("shared", {"status": "ready"})

        def publish(self, name):
            """Create an administrator library that every student may read."""
            from deeptutor.multi_user.paths import get_admin_path_service

            self.create("operator", name)
            base = get_admin_path_service().get_knowledge_bases_root()
            config = json.loads((base / "kb_config.json").read_text())
            config["knowledge_bases"][name]["visible_to_students"] = True
            (base / "kb_config.json").write_text(json.dumps(config))
            (base / name / "raw").mkdir(parents=True, exist_ok=True)
            (base / name / "raw" / "public.txt").write_text("public")
            from deeptutor.knowledge.document_registry import register_library_document

            register_library_document(base / name / "metadata.json", "public.txt")

        def catalogue(self, user):
            """Library ids and (library, document) pairs of the book catalogue."""
            from fastapi import Depends, FastAPI
            from fastapi.testclient import TestClient

            from deeptutor.api.routers import kb_catalog
            from deeptutor.api.routers.auth import require_auth
            from tests._support.auth import signed_session_token

            account = users[user]
            token = signed_session_token(account.id)
            app = FastAPI()
            app.include_router(
                kb_catalog.router, prefix="/api", dependencies=[Depends(require_auth)]
            )
            with TestClient(app) as client:
                response = client.get("/api/books", headers={"Authorization": "Bearer " + token})
            assert response.status_code == 200, response.text
            data = response.json()
            libraries = {row["kb_id"]: row for row in data["libraries"]}
            return libraries, {(row["kb_id"], row["document_id"]) for row in data["items"]}

    shared = Shared()
    shared.users = users
    shared.create("owner", "shared")
    return shared


def _doc_id(root: Path, rel_path: str) -> str:
    from tests._support.document_registry import register_documents

    return register_documents(root / "metadata.json", [rel_path], raw_dir=root / "raw")[rel_path]


def test_the_owner_changes_a_material_without_an_adder(shared):
    shared.grant("bob", "write")
    for name in ("delete.txt", "replace.txt", "move.txt", "folder/inner.txt"):
        shared.legacy(name)
    delete_id = _doc_id(shared.root, "delete.txt")
    inner_id = _doc_id(shared.root, "folder/inner.txt")
    move_id = _doc_id(shared.root, "move.txt")
    move = {"document_id": move_id, "dest_folder": "target"}
    move_inner = {"document_id": inner_id, "dest_folder": "target"}

    for doc_id in (delete_id, inner_id):
        assert shared("bob", "DELETE", f"/{SHARED}/documents/{doc_id}").status_code == 403
    assert shared.upload("bob", "replace.txt").status_code == 403
    for payload in (move, move_inner):
        assert shared("bob", "POST", f"/{SHARED}/files/move", json=payload).status_code == 403

    # The owner's own reference and the qualified one name the same library.
    deleted = shared("owner", "DELETE", f"/shared/documents/{delete_id}")
    assert deleted.status_code == 200, deleted.text
    for ref, payload in ((SHARED, move), ("account:kb:shared", move_inner)):
        moved = shared("owner", "POST", f"/{ref}/files/move", json=payload)
        assert moved.status_code == 200, moved.text
    replaced = shared.upload("owner", "replace.txt")
    assert replaced.status_code == 200, replaced.text


def test_the_owner_cannot_change_what_another_account_added(shared):
    shared.grant("bob", "write")
    assert shared.upload("bob", "theirs.txt").status_code == 200
    shared.ready()
    shared.legacy("mixed/old.txt")
    (shared.root / "raw" / "theirs.txt").rename(shared.root / "raw" / "mixed" / "theirs.txt")
    metadata = json.loads((shared.root / "metadata.json").read_text())
    metadata["adders"] = {"mixed/theirs.txt": "bob"}
    (shared.root / "metadata.json").write_text(json.dumps(metadata))
    theirs_id = _doc_id(shared.root, "mixed/theirs.txt")

    delete = shared("owner", "DELETE", f"/{SHARED}/documents/{theirs_id}")
    assert delete.status_code == 403
    payload = {"document_id": theirs_id, "dest_folder": "target"}
    assert shared("owner", "POST", f"/{SHARED}/files/move", json=payload).status_code == 403
    assert shared("bob", "DELETE", f"/{SHARED}/documents/{theirs_id}").status_code == 200


def test_slash_named_library_cannot_delete_or_reach_another_accounts_parent(shared):
    call = shared
    call.create("bob", "A")
    parent = call.users["bob"].scope.root / "knowledge_bases" / "A"
    (parent / "raw" / "private.txt").write_text("synthetic private material")

    child_root = call.users["owner"].scope.root / "knowledge_bases"
    (child_root / "A" / "B" / "raw").mkdir(parents=True)
    (child_root / "A" / "B" / "raw" / "child.txt").write_text("synthetic child material")
    catalog = json.loads((child_root / "kb_config.json").read_text())
    catalog["knowledge_bases"]["A/B"] = {
        "path": "A/B",
        "rag_provider": "library_search",
        "status": "ready",
    }
    (child_root / "kb_config.json").write_text(json.dumps(catalog))

    refused = call("owner", "POST", "/delete", json={"name": "A/B"})
    assert refused.status_code == 409
    assert refused.json()["detail"] == "Library cannot be safely deleted right now"
    assert (child_root / "A" / "B" / "raw" / "child.txt").read_text() == (
        "synthetic child material"
    )
    owner_catalog = json.loads((child_root / "kb_config.json").read_text())
    assert owner_catalog["knowledge_bases"].get("A/B") is not None
    assert (parent / "raw" / "private.txt").read_text() == "synthetic private material"
    bob_catalog = json.loads(
        (call.users["bob"].scope.root / "knowledge_bases" / "kb_config.json").read_text()
    )
    assert bob_catalog["knowledge_bases"].get("A") is not None

    assert call("owner", "GET", "/A/B/files").status_code == 404
    assert (
        call(
            "owner",
            "POST",
            "/A/B/upload",
            files={"files": ("attempt.txt", b"synthetic", "text/plain")},
        ).status_code
        == 404
    )
    assert (
        call(
            "owner",
            "POST",
            "/A/B/access",
            json={"kind": "user", "subject": "outsider", "access": "read"},
        ).status_code
        == 404
    )
    assert (parent / "raw" / "private.txt").read_text() == "synthetic private material"


@pytest.mark.parametrize("malformed", ["{", '{"knowledge_bases": []}'])
def test_malformed_other_account_library_catalog_blocks_slash_deletion(shared, malformed):
    from deeptutor.multi_user import paths

    child_root = shared.users["owner"].scope.root / "knowledge_bases"
    (child_root / "A" / "B" / "raw").mkdir(parents=True)
    child_file = child_root / "A" / "B" / "raw" / "child.txt"
    child_file.write_text("synthetic child material")
    config = json.loads((child_root / "kb_config.json").read_text())
    config["knowledge_bases"]["A/B"] = {
        "path": "A/B",
        "rag_provider": "library_search",
        "status": "ready",
    }
    (child_root / "kb_config.json").write_text(json.dumps(config))

    other_catalog = paths.USERS_ROOT / "unrelated" / "knowledge_bases" / "kb_config.json"
    other_catalog.parent.mkdir(parents=True)
    other_catalog.write_text(malformed)

    refused = shared("owner", "POST", "/delete", json={"name": "A/B"})

    assert refused.status_code == 409
    assert refused.json()["detail"] == "Library cannot be safely deleted right now"
    assert child_file.read_text() == "synthetic child material"
    assert "A/B" in json.loads((child_root / "kb_config.json").read_text())["knowledge_bases"]


@pytest.mark.parametrize("failure", [OSError, ValueError, TypeError, AttributeError])
def test_unreadable_current_catalog_blocks_slash_deletion(shared, monkeypatch, failure):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import account_kb_manager

    shared.legacy("keep.txt")
    slash_material = shared.root / "legacy" / "raw" / "keep.txt"
    slash_material.parent.mkdir(parents=True)
    slash_material.write_text("synthetic slash material")
    with account_context("owner"):
        manager = account_kb_manager()
        manager.config["knowledge_bases"]["shared/legacy"] = {
            "path": "shared/legacy",
            "rag_provider": "library_search",
            "status": "ready",
        }
        manager._save_config()
    shared.grant("bob")
    catalog = shared.users["owner"].scope.root / "knowledge_bases" / "kb_config.json"
    catalog_before = catalog.read_bytes()
    grants_before = shared("owner", "GET", f"/{SHARED}/access").json()

    def unreadable():
        raise failure("synthetic catalog failure")

    monkeypatch.setattr(manager, "_load_config", unreadable)
    refused = shared("owner", "POST", "/delete", json={"name": "shared/legacy"})

    assert refused.status_code == 409
    assert refused.json()["detail"] == "Library cannot be safely deleted right now"
    assert catalog.read_bytes() == catalog_before
    assert slash_material.read_text() == "synthetic slash material"
    assert shared("owner", "GET", f"/{SHARED}/access").json() == grants_before


def test_a_non_owner_cannot_delete_a_shared_library(shared):
    shared.legacy("keep.txt")
    shared.grant("bob", "write")
    catalog = shared.users["owner"].scope.root / "knowledge_bases" / "kb_config.json"
    catalog_before = catalog.read_bytes()
    grants_before = shared("owner", "GET", f"/{SHARED}/access").json()

    refused = shared("bob", "POST", "/delete", json={"name": SHARED})

    assert refused.status_code == 403
    assert "requires owner or administrator" in refused.json()["detail"]
    assert catalog.read_bytes() == catalog_before
    assert (shared.root / "raw" / "keep.txt").read_text() == "legacy"
    assert shared("owner", "GET", f"/{SHARED}/access").json() == grants_before


@pytest.mark.parametrize("content", ["{", "[]", '{"adders": ["bob"]}'])
def test_unreadable_adder_records_do_not_pass_for_missing_ones(shared, content):
    shared.legacy("notes.txt")
    doc_id = _doc_id(shared.root, "notes.txt")
    if content == '{"adders": ["bob"]}':
        metadata = json.loads((shared.root / "metadata.json").read_text())
        metadata["adders"] = ["bob"]
        content = json.dumps(metadata)
    (shared.root / "metadata.json").write_text(content)

    assert shared("owner", "DELETE", f"/{SHARED}/documents/{doc_id}").status_code == 403
    assert (shared.root / "raw" / "notes.txt").exists()


def test_only_an_administrator_changes_an_administrator_library_material(shared):
    from deeptutor.multi_user.paths import get_admin_path_service

    shared.create("operator", "textbooks")
    shared.grant("bob", "write", ref="admin:kb:textbooks", by="operator")
    kb_root = get_admin_path_service().get_knowledge_bases_root() / "textbooks"
    raw = kb_root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "legacy.txt").write_text("legacy")
    doc_id = _doc_id(kb_root, "legacy.txt")

    path = f"/admin:kb:textbooks/documents/{doc_id}"
    assert shared("bob", "DELETE", path).status_code == 403
    assert shared("operator", "DELETE", path).status_code == 200


@pytest.mark.parametrize("kind, subject", [("user", "bob"), ("group", "gradus/all-users")])
@pytest.mark.parametrize("access", ["read", "write"])
def test_a_granted_library_is_listed_until_the_grant_is_revoked(shared, kind, subject, access):
    shared.create("bob", "mine")
    shared.create("owner", "private")
    assert set(shared.listed("bob")) == {"user:kb:mine"}

    shared.grant(subject, access, kind)
    row = shared.listed("bob")[SHARED]
    assert (row["name"], row["assigned"], row["read_only"]) == ("shared", True, access == "read")
    assert row["path"] is None and str(shared.root) not in json.dumps(row)
    assert row["is_default"] is False and row["available"] is True
    assert set(shared.listed("bob")) == {"user:kb:mine", SHARED}
    # A grant to the owner's own group must not list the library twice.
    assert set(shared.listed("owner")) == {"user:kb:shared", "user:kb:private"}
    assert (SHARED in shared.listed("outsider")) is (kind == "group")

    # The listed id opens the library.
    details = shared("bob", "GET", "/" + SHARED).json()
    assert (details["id"], details["read_only"]) == (SHARED, access == "read")
    assert str(shared.root) not in json.dumps(details)
    assert shared("bob", "GET", f"/{SHARED}/files").status_code == 200

    shared.revoke(subject, kind)
    assert set(shared.listed("bob")) == {"user:kb:mine"}


def test_a_deleted_library_leaves_the_list(shared):
    shared.grant("bob")
    assert SHARED in shared.listed("bob")
    assert shared("owner", "DELETE", "/" + SHARED).status_code == 200
    assert shared.listed("bob") == {}


def test_a_library_of_a_deleted_account_is_not_listed_or_opened(shared):
    from deeptutor.services.auth import delete_user

    shared.grant("bob", "write")
    shared.legacy("notes.txt")
    doc_id = _doc_id(shared.root, "notes.txt")
    assert SHARED in shared.listed("bob")
    assert delete_user("owner")

    assert shared.listed("bob") == {}
    assert shared("bob", "GET", f"/{SHARED}/files").status_code in {403, 404}
    assert shared("bob", "DELETE", f"/{SHARED}/documents/{doc_id}").status_code in {403, 404}


def test_the_next_account_of_a_deleted_name_gets_none_of_its_shares(shared, make_user):
    from deeptutor.services.auth import delete_user

    shared.grant("bob", "write")
    shared.grant("carol")
    shared.legacy("notes.txt")
    assert delete_user("bob")
    shared.users["bob"] = make_user("bob-2", username="bob")

    assert shared.listed("bob") == {}
    assert shared("bob", "GET", f"/{SHARED}/files").status_code in {403, 404}
    assert shared.upload("bob", "new.txt").status_code in {403, 404}
    assert set(shared.listed("carol")) == {SHARED}
    assert (shared.root / "raw" / "notes.txt").read_text() == "legacy"


def test_a_failed_grant_lookup_hides_only_granted_libraries(shared, monkeypatch):
    from deeptutor.access import entry
    from deeptutor.access.account import account_context, current_principal
    from deeptutor.access.knowledge import list_visible_knowledge_bases
    from deeptutor.evidence.catalog import list_books, list_libraries

    shared.create("bob", "mine")
    shared.publish("textbooks")
    shared.legacy("notes.txt")
    shared.grant("bob")
    mine = shared.users["bob"].scope.root / "knowledge_bases" / "mine" / "raw"
    mine.mkdir(parents=True, exist_ok=True)
    (mine / "own.txt").write_text("own")
    from deeptutor.knowledge.document_registry import register_library_document

    register_library_document(mine.parent / "metadata.json", "own.txt")

    def seen():
        """What each reader of the list shows: page, catalogue, tutor and access layer."""
        libraries, books = shared.catalogue("bob")
        with account_context("bob"):
            return {
                "page": set(shared.listed("bob")),
                "catalogue": (len(libraries), {key for _, key in books}),
                "tutor": sorted(library.name for library in list_libraries()),
                "tutor books": sorted(book.document_key for book in list_books()),
                "access": {row["id"] for row in list_visible_knowledge_bases()},
                "ids": entry.list_visible(current_principal(), entry.ResourceType.knowledge_base),
            }

    kept = {"user:kb:mine", "admin:kb:textbooks"}
    before = seen()
    assert before["page"] == before["access"] == kept | {SHARED}
    from deeptutor.knowledge.document_registry import document_id_for_path
    from deeptutor.multi_user.paths import get_admin_path_service

    admin_textbooks = get_admin_path_service().get_knowledge_bases_root() / "textbooks"
    expected_ids = {
        document_id_for_path(mine.parent / "metadata.json", "own.txt"),
        document_id_for_path(admin_textbooks / "metadata.json", "public.txt"),
        document_id_for_path(shared.root / "metadata.json", "notes.txt"),
    }
    assert before["catalogue"] == (3, expected_ids)
    assert SHARED in before["ids"]

    arguments = CasdoorClient._arguments

    def broken(self, operation, value):
        if operation == "get-permissions":
            raise httpx.ConnectError("synthetic outage")
        return arguments(self, operation, value)

    monkeypatch.setattr(CasdoorClient, "_arguments", broken)
    assert seen() == {
        "page": kept,
        "catalogue": (
            2,
            expected_ids - {document_id_for_path(shared.root / "metadata.json", "notes.txt")},
        ),
        "tutor": ["mine", "textbooks"],
        "tutor books": ["own.txt", "public.txt"],
        "access": kept,
        "ids": before["ids"] - {SHARED},
    }


@pytest.mark.parametrize(("outage", "during"), [("get-permissions", 200), ("", 503)])
def test_only_a_revoked_library_is_said_to_be_gone(shared, monkeypatch, outage, during):
    """The chat page asks this before it drops a library that the list left out."""
    from deeptutor.access import entry
    from deeptutor.access.casdoor_backend import CasdoorBackend

    shared.grant("bob")

    def status():
        return shared("bob", "GET", f"/{SHARED}").status_code

    assert status() == 200

    arguments = CasdoorClient._arguments

    def broken(self, operation, value):
        if outage in operation:
            raise Denied("rpc_error")
        return arguments(self, operation, value)

    with monkeypatch.context() as patch:
        # The stand-in takes every failure for a refusal; the real one tells them apart.
        patch.setattr(type(entry._casdoor()), "_run", CasdoorBackend._run)
        patch.setattr(CasdoorClient, "_arguments", broken)
        assert status() == during
    shared.revoke("bob")
    assert status() in {403, 404}


def test_a_slow_grant_lookup_does_not_hold_up_the_list(tmp_path, monkeypatch):
    from deeptutor.access import casdoor_backend
    from deeptutor.access.casdoor_backend import CasdoorBackend, Local
    from deeptutor.access.casdoor_resources import KnowledgeScope

    monkeypatch.setattr(casdoor_backend, "Deadline", Deadline)
    release, answered = threading.Event(), threading.Event()

    def lookup():
        release.wait(HANG_GUARD_S)
        answered.set()

    class Slow(CasdoorBackend):
        def _knowledge_scope(self, principal):
            yield Local(int)
            return KnowledgeScope(tmp_path, False, ("textbooks",)), "gradus/bob", frozenset()

        def _granted_libraries(self, *args):
            yield Local(lookup)
            raise AssertionError("the lookup outlived its deadline")

    try:
        scope = Slow(client=object()).knowledge_scope(None)
        assert not answered.is_set()  # the list did not wait for the lookup
    finally:
        release.set()
    assert (scope.shared, scope.granted) == (("textbooks",), ())


def test_a_grant_revoked_while_listing_hides_only_that_library(shared, monkeypatch):
    from deeptutor.api.routers import knowledge

    shared.create("bob", "mine")
    shared.grant("bob")
    rows = knowledge.list_visible_kb_access

    def revoked_after_listing():
        items = rows()
        monkeypatch.setattr(knowledge, "list_visible_kb_access", rows)
        shared.revoke("bob")
        return items

    monkeypatch.setattr(knowledge, "list_visible_kb_access", revoked_after_listing)
    assert set(shared.listed("bob")) == {"user:kb:mine"}


def test_listing_opens_only_granted_accounts(shared, monkeypatch):
    from deeptutor.access import casdoor_resources
    from deeptutor.multi_user import paths

    shared.create("carol", "unrelated")
    shared.grant("bob")
    opened = []
    child = casdoor_resources.child

    def recording(root, key):
        if root == paths.USERS_ROOT:
            opened.append(key)
        return child(root, key)

    monkeypatch.setattr(casdoor_resources, "child", recording)
    assert SHARED in shared.listed("bob")
    assert "owner" in opened and "carol" not in opened


def test_a_granted_library_serves_the_book_catalogue_and_retrieval(shared):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import resolve_for_rag
    from deeptutor.core.errors import AccessError
    from deeptutor.evidence.catalog import list_books, list_libraries

    shared.legacy("notes.txt")

    assert shared.catalogue("bob") == ({}, set())
    shared.grant("bob")
    libraries, books = shared.catalogue("bob")
    # "admin" is the page's group for every library the caller does not own.
    assert (libraries[SHARED]["source"], libraries[SHARED]["read_only"]) == ("admin", True)
    from deeptutor.knowledge.document_registry import document_id_for_path

    notes_id = document_id_for_path(shared.root / "metadata.json", "notes.txt")
    assert books == {(SHARED, notes_id)}
    with account_context("bob"):
        assert [library.knowledge_base for library in list_libraries()] == [SHARED]
        assert [book.document_key for book in list_books()] == ["notes.txt"]
        assert resolve_for_rag(SHARED).base_dir == shared.root.parent

    shared.revoke("bob")
    assert shared.catalogue("bob") == ({}, set())
    with account_context("bob"):
        assert list_libraries() == []
        with pytest.raises(AccessError):
            resolve_for_rag(SHARED)


@pytest.fixture
def repository(shared, monkeypatch):
    """A GitHub repository whose files the test sets, synced without indexing."""
    from types import SimpleNamespace

    from deeptutor.services.github_source import sync

    class Repository:
        files: dict[str, str] = {}
        removed: tuple[str, ...] = ()
        commit = 0

        def __init__(self, **_options):
            pass

        @classmethod
        def push(cls, files, removed=()):
            cls.files, cls.removed, cls.commit = files, removed, cls.commit + 1

        async def get_latest_commit_sha(self, *_args):
            return f"sha{self.commit}"

        async def get_tree(self, *_args, **_kwargs):
            return [SimpleNamespace(path=path) for path in self.files]

        async def compare_commits(self, *_args):
            changes = [(path, "modified") for path in self.files]
            changes += [(path, "removed") for path in self.removed]
            return [SimpleNamespace(path=path, status=status) for path, status in changes]

        async def download_file(self, _repo, path, _sha):
            return self.files[path].encode()

    async def no_index(*_args, **_kwargs):
        return 0

    monkeypatch.setattr(sync, "GitHubClient", Repository)
    monkeypatch.setattr(sync, "_index_files", no_index)
    return Repository


def _raw_texts(shared):
    raw = shared.root / "raw"
    return {path.name: path.read_text() for path in raw.rglob("*") if path.is_file()}


def test_a_github_source_leaves_materials_of_others_alone(shared, repository):
    shared.grant("bob", "write")
    shared.legacy("guide.md")
    added = shared("bob", "POST", f"/{SHARED}/github-source", json={"repo": "a/b"})
    assert added.status_code == 200, added.text
    assert "added_by" not in added.json()

    def sync():
        # Whoever presses the button, the files belong to the source's adder.
        response = shared("owner", "POST", "/shared/sync-github")
        assert response.status_code == 200, response.text
        return response.json()["results"][0]

    repository.push({"guide.md": "repo", "new.md": "one"})
    result = sync()
    assert (result["ok"], result["files_added"], result["files_kept"]) == (True, 1, ["guide.md"])
    assert _raw_texts(shared) == {"guide.md": "legacy", "new.md": "one"}

    repository.push({"new.md": "two"}, removed=("guide.md",))
    result = sync()
    assert (result["files_removed"], result["files_kept"]) == (0, ["guide.md"])
    assert _raw_texts(shared) == {"guide.md": "legacy", "new.md": "two"}

    doc_id = _doc_id(shared.root, "new.md")
    path = f"/{SHARED}/documents/{doc_id}"
    assert shared("owner", "DELETE", path).status_code == 403
    assert shared("bob", "DELETE", path).status_code == 200


def test_a_github_source_without_an_adder_counts_as_the_owners(shared, repository):
    import asyncio

    from deeptutor.services.github_source.sync_service import GitHubSourceSyncService

    shared.grant("bob", "write")
    shared.legacy("guide.md")
    assert shared("owner", "POST", "/shared/github-source", json={"repo": "a/b"}).status_code == 200
    metadata = json.loads((shared.root / "metadata.json").read_text())
    del metadata["github_sources"][0]["added_by"]
    metadata["adders"] = {"theirs.md": "bob"}
    (shared.root / "metadata.json").write_text(json.dumps(metadata))
    shared.legacy("theirs.md")

    repository.push({"guide.md": "repo", "theirs.md": "repo", "new.md": "repo"})
    service = GitHubSourceSyncService(base_dir=shared.root.parent, owner=shared.users["owner"])
    asyncio.run(service._sync_one_cycle())

    assert _raw_texts(shared) == {"guide.md": "repo", "theirs.md": "legacy", "new.md": "repo"}
    adders = json.loads((shared.root / "metadata.json").read_text())["adders"]
    assert adders == {"guide.md": "owner", "theirs.md": "bob", "new.md": "owner"}


def test_an_administrator_library_source_still_updates_its_older_files(shared, repository):
    from deeptutor.multi_user.paths import get_admin_path_service

    shared.create("operator", "textbooks")
    raw = get_admin_path_service().get_knowledge_bases_root() / "textbooks" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "guide.md").write_text("legacy")
    path = "/admin:kb:textbooks"
    assert (
        shared("operator", "POST", path + "/github-source", json={"repo": "a/b"}).status_code == 200
    )

    repository.push({"guide.md": "repo"})
    result = shared("operator", "POST", path + "/sync-github").json()["results"][0]
    assert (result["ok"], result["files_kept"]) == (True, [])
    assert (raw / "guide.md").read_text() == "repo"


def test_a_linked_folder_names_its_syncer_on_new_files_only(shared, tmp_path, monkeypatch):
    import asyncio

    from deeptutor.api.routers import knowledge
    from deeptutor.knowledge.add_documents import DocumentAdder, DocumentIndexResult

    async def no_index(_self, files):
        return DocumentIndexResult(processed_files=list(files), failures=[])

    monkeypatch.setattr(DocumentAdder, "process_new_documents", no_index)
    # The library fixture stubs the task out.
    monkeypatch.setattr(knowledge, "run_upload_processing_task", run_upload_processing_task)
    monkeypatch.setattr(knowledge, "_allowed_files", lambda _base, paths: paths)
    shared.legacy("notes/old.md")
    folder = tmp_path / "linked"
    (folder / "notes").mkdir(parents=True)
    # The same content as the stored file, so staging reuses that one.
    (folder / "notes" / "old.md").write_text("legacy")
    (folder / "notes" / "new.md").write_text("new")

    asyncio.run(
        run_upload_processing_task(
            kb_name="shared",
            base_dir=str(shared.root.parent),
            uploaded_file_paths=[str(folder / "notes" / name) for name in ("old.md", "new.md")],
            task_id="folder-adders",
            rag_provider="library_search",
            folder_id="folder",
            folder_root=str(folder),
            owner=shared.users["bob"],
        )
    )

    assert (shared.root / "raw" / "notes" / "new.md").read_text() == "new"
    adders = json.loads((shared.root / "metadata.json").read_text())["adders"]
    assert adders == {"notes/new.md": "bob"}


def test_diagnostics_of_a_library_stay_with_its_owner(shared, monkeypatch):
    from deeptutor.access.account import account_context
    from deeptutor.api.routers import knowledge
    from deeptutor.api.routers.ocr_queue import resolve_queue_scope
    from deeptutor.services.ocr_incremental.visibility import OcrRecordView

    shared.grant("bob", "write")
    for user, ref, write, redacted in (
        ("owner", "shared", True, False),
        ("owner", SHARED, False, False),
        ("operator", SHARED, True, False),
        ("bob", SHARED, False, True),
        ("bob", SHARED, True, True),
    ):
        with account_context(user):
            scope = resolve_queue_scope(ref, write=write)
            assert OcrRecordView.for_scope(scope).redact is redacted, (user, ref, write)

    def broken(*_args, **_kwargs):
        raise OSError(f"cannot write {shared.root}/raw")

    monkeypatch.setattr(knowledge, "_record_material_adders", broken)
    for user, readable in (("bob", False), ("owner", True), ("operator", True)):
        response = shared.upload(user, f"{user}.txt")
        assert response.status_code == 500
        assert (str(shared.root) in response.text) is readable, user


def test_a_failed_upload_names_no_server_path(shared, monkeypatch):
    from deeptutor.api.routers import knowledge

    def taken(*_args, **_kwargs):
        raise FileExistsError(17, "File exists", f"{shared.root}/raw/notes.txt")

    monkeypatch.setattr(knowledge, "_save_zip_archive", taken)
    shared.grant("bob", "write")
    response = shared.upload("bob", "notes.zip")
    assert response.status_code == 400
    assert "File exists" in response.text
    assert str(shared.root) not in response.text
