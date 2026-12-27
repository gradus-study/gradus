from concurrent.futures import ThreadPoolExecutor
import contextvars
import json
import multiprocessing
import threading

import pytest

from deeptutor.access import entry, provisioning
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_translation import encode
from deeptutor.access.entry import ResourceType
from deeptutor.access.knowledge import account_kb_manager, admin_kb_base_dir, admin_kb_manager
from deeptutor.access.provisioning import ProvisioningError, library_publication
from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
from tests.access.grant_casdoor import permission
from tests.access.library_publication_support import (
    ADMINS,
    BOOK,
    STANDARD,
    PublicationServer,
    SlowValues,
    serve,
    student_access,
)

EVERY_WAY = (True, True, True, True)
NO_WAY = (False, False, False, False)


@pytest.fixture
def publication(mu_isolated_root, monkeypatch, make_user):
    """An administrator is signed in, and their library ``book`` is not published yet."""
    server = PublicationServer()
    serve(server, monkeypatch)
    # The process keeps one client; another test's may point elsewhere.
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", None)
    admin = make_user("operator", role="admin")
    make_user("alice")
    root = admin_kb_base_dir()
    (root / "book").mkdir(parents=True)
    manager = admin_kb_manager()
    service = KnowledgeBaseConfigService.get_instance(root / "kb_config.json")
    with account_context(admin.id):
        manager.register_knowledge_base("book")
        server.calls.clear()
        yield manager, service, server
    if entry._CASDOOR_BACKEND is not None and entry._CASDOOR_BACKEND.client is not None:
        entry._CASDOOR_BACKEND.client.close()


def set_visibility(publication, visible, name="book"):
    manager, service, _ = publication
    with library_publication(manager, name, {"visible_to_students": visible}):
        service.set_kb_config(name, {"visible_to_students": visible})


def saved_libraries(manager):
    return json.loads(manager.config_file.read_text())["knowledge_bases"]


def orphan():
    """A publication that outlived what it was made for."""
    return permission("orphan", BOOK, groups=[STANDARD], actions=("read", "use"))


def direct_grant():
    """An assignment of the library to Alice alone."""
    return permission("direct", BOOK, users=["gradus/alice"], actions=("read", "use"))


def test_show_hide_preserves_explicit_assignments_and_is_idempotent(publication):
    manager, service, server = publication
    direct = permission("direct", BOOK, users=["gradus/alice"])
    server.permissions.append(direct)
    for visible in (True, True, False, False, True):
        with library_publication(manager, "book", {"visible_to_students": visible}):
            if visible:
                assert len(server.published) == 1
            service.set_kb_config("book", {"visible_to_students": visible})
        assert bool(server.published) is visible
        assert direct in server.permissions
        assert manager.get_kb_entry("book")["visible_to_students"] is visible


@pytest.mark.parametrize("persisted", [False, True])
@pytest.mark.parametrize("visible", [False, True])
def test_uncertain_provider_failure_repairs_from_persisted_metadata(
    publication, persisted, visible
):
    manager, service, server = publication
    if visible:
        service.set_kb_config("book", {"visible_to_students": False})
    else:
        set_visibility(publication, True)
    server.uncertain = ("add-permission" if visible else "delete-permission", persisted)
    with pytest.raises(ProvisioningError):
        set_visibility(publication, visible)
    assert server.uncertain is None
    # Publishing asks the service first, and hiding saves the setting first.
    actual = manager.get_kb_entry("book")["visible_to_students"]
    assert actual is False
    assert bool(server.published) is actual


@pytest.mark.parametrize("persisted", [False, True])
def test_local_failure_repairs_policy(publication, persisted):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    with pytest.raises(OSError):
        with library_publication(manager, "book", {}):
            if persisted:
                service.set_kb_config("book", {"visible_to_students": True})
            raise OSError("synthetic local failure")
    assert bool(server.published) is persisted


def test_create_and_delete_publish_only_admin_libraries(publication):
    manager, _, server = publication
    with library_publication(manager, "new", {}):
        assert server.published
        manager.update_kb_status("new", "initializing")
    with library_publication(manager, "new", None):
        # Delete locally first; the revoke follows the local change.
        assert server.published
        manager.delete_knowledge_base("new", confirm=True)
    assert not server.published


def test_failed_delete_revocation_leaves_a_retry_hint(publication):
    manager, _, server = publication
    with library_publication(manager, "book", {}):
        pass
    server.unavailable.add("delete-permission")
    with pytest.raises(ProvisioningError) as failed:
        with library_publication(manager, "book", None):
            manager.delete_knowledge_base("book", confirm=True)
    assert failed.value.category == "retry_required"
    # The local library is gone first; the orphan grant reaches nothing.
    assert manager.get_kb_entry("book") is None
    assert server.published
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    assert pending.is_file()
    server.unavailable.clear()
    # The next publication change for that name retries the revoke first.
    with library_publication(manager, "book", None):
        pass
    assert not server.published
    assert not pending.exists()


def test_connected_library_toggle_never_publishes(publication):
    manager, service, server = publication
    connected = {"type": "obsidian", "vault_path": "/unused", "visible_to_students": True}
    with library_publication(manager, "book", connected):
        service.set_kb_config("book", connected)
    assert not server.published
    # Nor does a publication left over from an earlier library of this name.
    server.permissions.append(orphan())
    assert student_access() == NO_WAY


@pytest.mark.parametrize("account", ["alice", "operator"])
def test_unauthorized_publication_has_no_writes(publication, account):
    """The permission service decides, whatever role the stored account has."""
    manager, _, server = publication
    server.groups["operator"] = [STANDARD]
    with account_context(account), pytest.raises(entry.Forbidden):
        with library_publication(manager, "book", {}):
            pytest.fail("unauthorized metadata write")
    # The permissions were neither read nor written.
    assert not server.calls
    assert not provisioning.library_repair_path(manager.base_dir, "book").exists()


@pytest.fixture
def request_as(publication):
    """Send a request to the library routes with an account's own token."""
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    from deeptutor.access.account import resolve_user
    from deeptutor.api.routers.auth import require_auth
    from deeptutor.services.auth import create_token
    from tests._knowledge_router_import import import_knowledge_router

    app = FastAPI()
    app.include_router(
        import_knowledge_router().router, prefix="/api", dependencies=[Depends(require_auth)]
    )

    def send(user_id, method, path="", **kwargs):
        account = resolve_user(user_id)
        token = create_token(account.username, account.role, account.id)
        headers = {"Authorization": "Bearer " + token}
        return client.request(method, "/api/knowledge-bases" + path, headers=headers, **kwargs)

    with TestClient(app) as client:
        yield send


def test_knowledge_toggle_and_delete_routes_use_publication(publication, request_as):
    manager, _, server = publication
    for visible in (False, True):
        result = request_as(
            "operator", "PUT", "/book/student-visibility", json={"visible_to_students": visible}
        )
        assert result.status_code == 200
        assert bool(server.published) is visible
        assert student_access() == (EVERY_WAY if visible else NO_WAY)
    refused = request_as(
        "alice", "PUT", "/book/student-visibility", json={"visible_to_students": False}
    )
    assert refused.status_code == 403
    assert server.published
    result = request_as("operator", "DELETE", "/book")
    assert result.status_code == 200
    assert not server.published
    assert manager.get_kb_entry("book") is None


NEW_LIBRARY = {"name": "created", "rag_provider": "library_search"}


def test_admin_create_route_publishes_before_it_makes_the_library(publication, request_as):
    manager, _, server = publication
    before = []

    def observe(row):
        before.append((row["resources"], (manager.base_dir / "created").exists()))

    server.before["add-permission"] = observe
    result = request_as("operator", "POST", data=NEW_LIBRARY)
    assert result.status_code == 200, result.text
    assert result.json()["name"] == "created"
    created = encode(ResourceType.knowledge_base, "admin:kb:created")
    assert before == [([created], False)]
    assert [row["resources"] for row in server.published] == [[created]]
    assert (manager.base_dir / "created").is_dir()
    assert manager.get_kb_entry("created")["status"] == "ready"


def test_admin_create_route_makes_nothing_when_it_cannot_publish(publication, request_as):
    manager, _, server = publication
    server.unavailable.add("add-permission")
    result = request_as("operator", "POST", data=NEW_LIBRARY)
    assert result.status_code == 500
    assert "synthetic-secret" not in result.text
    assert manager.get_kb_entry("created") is None
    assert not (manager.base_dir / "created").exists()
    assert not server.published


def test_owned_creation_never_provisions(publication):
    _, _, server = publication
    with account_context("alice"):
        with library_publication(account_kb_manager(), "own", {}):
            pass
    assert not server.calls


def test_unverified_repair_requires_retry(publication, caplog):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": True})
    server.unavailable.add("add-permission")
    with caplog.at_level("INFO"), pytest.raises(ProvisioningError) as failed:
        with library_publication(manager, "book", {}):
            pytest.fail("failed publication reached local write")
    assert "repair required" in str(failed.value)
    assert failed.value.category == "retry_required"
    assert "repair required target=" + BOOK in caplog.text
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize("visible", [False, True])
def test_write_that_the_service_confirms_but_does_not_keep_is_a_failure(publication, visible):
    manager, service, server = publication
    if visible:
        service.set_kb_config("book", {"visible_to_students": False})
        server.forgotten.add("add-permission")
    else:
        set_visibility(publication, True)
        server.forgotten.add("delete-permission")
    # A publication that never arrived is already what the hidden library needs.
    reason = "could not be verified" if visible else "repair required"
    with pytest.raises(ProvisioningError, match=reason):
        set_visibility(publication, visible)
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    assert pending.is_file() is not visible
    assert student_access() == NO_WAY


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_orphan_grant_on_hidden_library_is_denied_until_repaired(publication, failure):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    server.unavailable.add("delete-permission")
    expected = ProvisioningError if failure is OSError else KeyboardInterrupt
    with pytest.raises(expected) as result:
        with library_publication(manager, "book", {}):
            raise failure("synthetic metadata write failure or worker exit")
    if failure is OSError:
        assert result.value.category == "retry_required"
    assert manager.get_kb_entry("book")["visible_to_students"] is False
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    assert pending.is_file()

    # Casdoor still allows; the fresh local visibility read denies.
    assert server.published
    assert server.allows(["gradus/alice", BOOK, "read"])
    assert student_access() == NO_WAY
    with pytest.raises(ProvisioningError) as retry:
        with library_publication(manager, "book", {}):
            pytest.fail("unrepaired orphan reached a new metadata write")
    assert retry.value.category == "retry_required"
    assert pending.is_file()
    server.unavailable.clear()
    with library_publication(manager, "book", {"visible_to_students": False}):
        assert not server.published
        service.set_kb_config("book", {"visible_to_students": False})
    assert not pending.exists()
    assert not server.published

    # A hidden library with a deliberate assignment retains the spec's additive access.
    server.permissions.append(direct_grant())
    assert student_access() == EVERY_WAY


def run_together(*tasks):
    """Run each task in its own thread, signed in as the current account."""
    with ThreadPoolExecutor(len(tasks)) as pool:
        futures = [pool.submit(contextvars.copy_context().run, task) for task in tasks]
        for future in futures:
            future.result(timeout=10)


def test_concurrent_publish_and_hide_preserve_both_catalog_entries(publication):
    manager, service_a, server = publication
    (manager.base_dir / "other").mkdir()
    manager.register_knowledge_base("other")
    service_a.set_kb_config("book", {"visible_to_students": False})
    set_visibility(publication, True, "other")
    service_b = KnowledgeBaseConfigService(manager.config_file)
    loaded, attempted, refreshed, release = (threading.Event() for _ in range(4))

    def pause_after_read():
        loaded.set()
        assert release.wait(5)

    def publish():
        values = SlowValues({"visible_to_students": True}, pause_after_read)
        with library_publication(manager, "book", {}):
            service_a.set_kb_config("book", values)

    def hide():
        assert loaded.wait(5)
        values = SlowValues({"visible_to_students": False}, refreshed.set)
        with library_publication(manager, "other", {"visible_to_students": False}):
            attempted.set()
            service_b.set_kb_config("other", values)

    def let_the_first_finish():
        try:
            assert attempted.wait(5)
            assert not refreshed.wait(0.1)
        finally:
            release.set()

    run_together(publish, hide, let_the_first_finish)
    assert refreshed.is_set()
    config = saved_libraries(manager)
    assert config["book"]["visible_to_students"] is True
    assert config["other"]["visible_to_students"] is False
    assert [row["resources"] for row in server.published] == [[BOOK]]


def write_visibility_in_worker(path, attempted, acquired):
    service = KnowledgeBaseConfigService(path)
    attempted.set()
    service.set_kb_config("book", {"visible_to_students": False})
    acquired.set()


def test_visibility_write_excludes_another_worker_process(publication):
    from deeptutor.services.file_io import PathLock

    manager, _, _ = publication
    context = multiprocessing.get_context("spawn")
    attempted, acquired = context.Event(), context.Event()
    process = context.Process(
        target=write_visibility_in_worker, args=(manager.config_file, attempted, acquired)
    )
    try:
        with PathLock(manager.config_file).locked():
            process.start()
            assert attempted.wait(15)
            assert not acquired.wait(0.1)
        process.join(15)
        assert process.exitcode == 0
        assert acquired.is_set()
        assert saved_libraries(manager)["book"]["visible_to_students"] is False
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)


def test_orphan_publication_grant_never_exposes_a_hidden_library(publication):
    """No record of any kind: Casdoor allows, local metadata says hidden."""
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    server.permissions.append(orphan())
    assert not provisioning.library_repair_path(manager.base_dir, "book").exists()
    assert server.allows(["gradus/alice", BOOK, "read"])
    assert student_access() == NO_WAY
    service.set_kb_config("book", {"visible_to_students": True})
    assert student_access() == EVERY_WAY


@pytest.mark.parametrize("source", ["personal", "default", "admin"])
def test_hidden_library_keeps_explicit_assignments(publication, source):
    """Legacy kept explicit grants additive to the student-visibility flag."""
    _, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    assert student_access() == NO_WAY
    if source == "personal":
        server.permissions.append(direct_grant())
    elif source == "default":
        server.groups["alice"] = [STANDARD, "gradus/all-users"]
        server.permissions.append(
            permission("defaults", BOOK, groups=["gradus/all-users"], actions=("read", "use"))
        )
    else:
        server.groups["alice"] = [ADMINS]
    assert student_access() == EVERY_WAY


def test_default_grant_counts_only_for_its_members(publication):
    _, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    server.permissions += [
        orphan(),
        permission("defaults", BOOK, groups=["gradus/all-users"], actions=("read", "use")),
    ]
    assert student_access() == NO_WAY


def test_stale_repair_record_does_not_lock_out_a_published_library(publication):
    manager, _, server = publication
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text('{"resource": "stale"}')
    set_visibility(publication, True)
    assert server.published
    assert student_access() == EVERY_WAY
    # Even a record that outlives the publication is never read at runtime.
    pending.write_text('{"resource": "stale"}')
    assert student_access() == EVERY_WAY


def test_publish_grants_before_local_visibility_and_stays_hidden_meanwhile(publication):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    with library_publication(manager, "book", {"visible_to_students": True}):
        assert server.published
        assert student_access() == NO_WAY
        service.set_kb_config("book", {"visible_to_students": True})
    assert student_access() == EVERY_WAY


def test_unpublish_hides_locally_before_revoking(publication):
    manager, service, server = publication
    set_visibility(publication, True)
    seen = []
    server.before["delete-permission"] = lambda _: seen.append(saved_libraries(manager)["book"])
    with library_publication(manager, "book", {"visible_to_students": False}):
        assert server.published
        service.set_kb_config("book", {"visible_to_students": False})
    assert [saved["visible_to_students"] for saved in seen] == [False]
    assert not server.published


def test_failed_revoke_after_hide_stays_denied(publication):
    manager, _, server = publication
    set_visibility(publication, True)
    server.unavailable.add("delete-permission")
    with pytest.raises(ProvisioningError):
        set_visibility(publication, False)
    assert server.published
    assert provisioning.library_repair_path(manager.base_dir, "book").is_file()
    assert student_access() == NO_WAY


def test_indexing_save_of_another_library_keeps_a_concurrent_publish(publication):
    """The manager's older snapshot must not revert a visibility change it did not make."""
    manager, service, _ = publication
    (manager.base_dir / "other").mkdir()
    manager.register_knowledge_base("other")
    service.set_kb_config("book", {"visible_to_students": False})
    indexer = type(manager)(manager.base_dir)
    loaded, published = threading.Event(), threading.Event()

    def pause_after_read():
        loaded.set()
        assert published.wait(5)

    def index_other():
        progress = SlowValues({"stage": "processing_file"}, pause_after_read)
        indexer.update_kb_status("other", "processing", progress)

    def publish_book():
        assert loaded.wait(5)
        set_visibility(publication, True)
        published.set()

    run_together(index_other, publish_book)
    config = saved_libraries(manager)
    assert config["book"]["visible_to_students"] is True
    assert config["other"]["status"] == "processing"
    assert student_access() == EVERY_WAY


def test_config_getter_during_a_setter_keeps_the_change(publication):
    _, service, _ = publication
    service.set_kb_config("book", {"visible_to_students": False})
    inside, release = threading.Event(), threading.Event()

    def pause_after_read():
        inside.set()
        assert release.wait(5)

    values = SlowValues({"visible_to_students": True}, pause_after_read)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.set_kb_config, "book", values)
        try:
            assert inside.wait(5)
            # Getters read their own copy and never replace the setter's state.
            assert service.get_kb_config("book")["visible_to_students"] is False
            everything = service.get_all_configs()["knowledge_bases"]
            assert everything["book"]["visible_to_students"] is False
            service.get_default_kb()
        finally:
            release.set()
        future.result(timeout=5)
    assert service.get_kb_config("book")["visible_to_students"] is True


def test_missing_visibility_flag_counts_as_hidden_in_casdoor_mode(publication):
    manager, _, server = publication
    assert "visible_to_students" not in saved_libraries(manager)["book"]
    server.permissions.append(orphan())
    assert student_access() == NO_WAY


def test_creation_publishes_an_explicit_visibility_flag(publication):
    manager, _, server = publication
    (manager.base_dir / "fresh").mkdir()
    with library_publication(manager, "fresh", {}):
        manager.update_kb_status("fresh", "ready")
    assert manager.get_kb_entry("fresh")["visible_to_students"] is True
    fresh = encode(ResourceType.knowledge_base, "admin:kb:fresh")
    assert [row["resources"] for row in server.published] == [[fresh]]


def test_connected_library_reusing_a_deleted_books_name_stays_private(publication, tmp_path):
    """Delete a published book while revoke fails, then connect a vault under its name."""
    manager, _, server = publication
    set_visibility(publication, True)
    server.unavailable.add("delete-permission")
    with pytest.raises(ProvisioningError):
        with library_publication(manager, "book", None):
            manager.delete_knowledge_base("book", confirm=True)
    assert server.published and manager.get_kb_entry("book") is None
    vault = tmp_path / "private-vault"
    vault.mkdir()

    def connect():
        return manager.register_obsidian_vault("book", str(vault))

    # The connection routes refuse while the orphan grant cannot be revoked.
    with pytest.raises(ProvisioningError):
        provisioning.claim_library_name(manager, "book", connect)
    assert manager.get_kb_entry("book") is None

    # Even if a connected entry lands beside the orphan (any other path), the
    # publication grant never reaches it: check, resolve, list, scope, async.
    connect()
    assert server.published
    assert student_access() == NO_WAY
    # Explicit assignments still reach a connected library, as in legacy.
    server.permissions.append(direct_grant())
    assert student_access() == EVERY_WAY
    server.permissions.pop()

    # With the provider back, claiming the name revokes the orphan first.
    manager.delete_knowledge_base("book", confirm=True)
    server.unavailable.clear()
    connected = provisioning.claim_library_name(manager, "book", connect)
    assert connected["type"] == "obsidian"
    assert not server.published
    assert not provisioning.library_repair_path(manager.base_dir, "book").exists()


def test_publication_is_recorded_under_the_signed_in_administrator(publication, make_user, caplog):
    make_user("second-operator", role="admin")
    with account_context("second-operator"), caplog.at_level("INFO"):
        set_visibility(publication, True)
    start = "Casdoor provisioning actor="
    written = [line for line in caplog.messages if line.startswith(start)]
    assert len(written) == 1
    assert written[0].startswith(start + "second-operator operation=add-permission")
