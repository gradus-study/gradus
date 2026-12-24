import asyncio
from concurrent.futures import ThreadPoolExecutor
import contextvars
from copy import deepcopy
import json
import multiprocessing
import threading

import httpx
import pytest

from deeptutor.access import entry, library, provisioning
from deeptutor.access.account import Principal
from deeptutor.access.casdoor_translation import encode
from deeptutor.access.entry import ResourceType
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from tests.access.test_casdoor_grants import GrantCasdoor, permission, writer


@pytest.fixture
def publication(mu_isolated_root, monkeypatch, make_user):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import admin_kb_base_dir, admin_kb_manager
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    root = admin_kb_base_dir()
    (root / "book").mkdir(parents=True)
    manager = admin_kb_manager()
    admin = make_user("operator", role="admin")
    with account_context(admin.id):
        manager.register_knowledge_base("book")
    service = KnowledgeBaseConfigService.get_instance(root / "kb_config.json")
    server = GrantCasdoor()
    monkeypatch.setattr(entry, "_casdoor", lambda: object())
    monkeypatch.setattr(entry, "require", lambda *args: None)
    # library binds current_principal at import; patch its own name too, so a
    # first import during this fixture cannot keep the stub after teardown.
    operator = lambda: Principal("operator", "")  # noqa: E731
    monkeypatch.setattr("deeptutor.access.account.current_principal", operator)
    monkeypatch.setattr(library, "current_principal", operator)
    monkeypatch.setattr(provisioning, "migration_config", lambda _: None)
    monkeypatch.setattr(provisioning, "MigrationWriter", lambda _: writer(server))
    # Library creation clears stale access-list rows through the runtime writer.
    monkeypatch.setattr("deeptutor.access.library._writer", lambda: writer(server))
    with account_context(admin.id):
        yield manager, service, server


def rows(server):
    return [row for row in server.permissions if row.get("groups") == ["gradus/standard-users"]]


def test_show_hide_preserves_explicit_assignments_and_is_idempotent(publication):
    manager, service, server = publication
    direct = permission(
        "direct", encode(ResourceType.knowledge_base, "admin:kb:book"), users=["gradus/alice"]
    )
    server.permissions.append(deepcopy(direct))
    for visible in (True, True, False, False, True):
        with provisioning.library_publication(manager, "book", {"visible_to_students": visible}):
            if visible:
                assert len(rows(server)) == 1
            service.set_kb_config("book", {"visible_to_students": visible})
        assert bool(rows(server)) is visible
        assert direct in server.permissions
        assert manager.get_kb_entry("book")["visible_to_students"] is visible


@pytest.mark.parametrize("persisted", [False, True])
@pytest.mark.parametrize("visible", [False, True])
def test_uncertain_provider_failure_repairs_from_persisted_metadata(
    publication, monkeypatch, persisted, visible
):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": not visible})
    if not visible:
        with provisioning.library_publication(manager, "book", {}):
            service.set_kb_config("book", {"visible_to_students": True})
    method = "add_permission" if visible else "delete_permission"
    original = getattr(MigrationWriter, method)
    attempts = 0

    def fail_once(self, row, *, actor):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            if persisted:
                original(self, row, actor=actor)
            raise ProvisioningError("synthetic timeout", category="uncertain_write")
        return original(self, row, actor=actor)

    monkeypatch.setattr(MigrationWriter, method, fail_once)
    with pytest.raises(ProvisioningError):
        with provisioning.library_publication(manager, "book", {"visible_to_students": visible}):
            service.set_kb_config("book", {"visible_to_students": visible})
    actual = manager.get_kb_entry("book")["visible_to_students"]
    assert bool(rows(server)) is actual


@pytest.mark.parametrize("persisted", [False, True])
def test_local_failure_repairs_policy(publication, persisted):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    with pytest.raises(OSError):
        with provisioning.library_publication(manager, "book", {}):
            if persisted:
                service.set_kb_config("book", {"visible_to_students": True})
            raise OSError("synthetic local failure")
    assert bool(rows(server)) is persisted


def test_create_and_delete_publish_only_admin_libraries(publication):
    manager, _, server = publication
    with provisioning.library_publication(manager, "new", {}):
        assert rows(server)
        manager.update_kb_status("new", "initializing")
    with provisioning.library_publication(manager, "new", None):
        # Delete locally first; the revoke follows the local change.
        assert rows(server)
        manager.delete_knowledge_base("new", confirm=True)
    assert not rows(server)


def test_failed_delete_revocation_leaves_a_retry_hint(publication, monkeypatch):
    manager, _, server = publication
    with provisioning.library_publication(manager, "book", {}):
        pass
    original = MigrationWriter.delete_permission

    def unavailable(self, row, *, actor):
        raise ProvisioningError("synthetic provider outage")

    monkeypatch.setattr(MigrationWriter, "delete_permission", unavailable)
    with pytest.raises(ProvisioningError) as failed:
        with provisioning.library_publication(manager, "book", None):
            manager.delete_knowledge_base("book", confirm=True)
    assert failed.value.category == "retry_required"
    # The local library is gone first; the orphan grant reaches nothing.
    assert manager.get_kb_entry("book") is None
    assert rows(server)
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    assert pending.is_file()
    monkeypatch.setattr(MigrationWriter, "delete_permission", original)
    # The next publication change for that name retries the revoke first.
    with provisioning.library_publication(manager, "book", None):
        pass
    assert not rows(server)
    assert not pending.exists()


def test_connected_library_toggle_never_publishes(publication):
    manager, service, server = publication
    entry = {"type": "subagent", "visible_to_students": True}
    with provisioning.library_publication(manager, "book", entry):
        service.set_kb_config("book", entry)
    assert not rows(server)


def test_unauthorized_publication_has_no_writes(publication, monkeypatch):
    manager, _, server = publication

    def deny(*args):
        raise entry.Forbidden("synthetic denied")

    monkeypatch.setattr(entry, "require", deny)
    with pytest.raises(entry.Forbidden):
        with provisioning.library_publication(manager, "book", {}):
            pytest.fail("unauthorized metadata write")
    assert not server.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["casdoor"])
async def test_knowledge_toggle_and_delete_routes_use_publication(
    publication, monkeypatch, backend
):
    from fastapi import FastAPI

    from deeptutor.api.routers.auth import require_admin
    from tests._knowledge_router_import import import_knowledge_router

    manager, _, server = publication
    if backend == "legacy":
        monkeypatch.setattr(entry, "_casdoor", lambda: None)
    router = import_knowledge_router()
    app = FastAPI()
    app.include_router(router.router, prefix="/api")

    async def admin():
        return object()

    app.dependency_overrides[require_admin] = admin
    monkeypatch.setattr(router, "_writable_kb", lambda _: (manager, "book", manager.base_dir))
    # The publication fixture replaces the resolver backend with an object.
    # Keep policy cleanup real, using this fixture's Casdoor writer and actor.
    monkeypatch.setattr(
        "deeptutor.access.library._authorized",
        lambda _: ("admin:kb:book", Principal("operator", "")),
    )
    monkeypatch.setattr("deeptutor.access.library._writer", lambda: writer(server))
    monkeypatch.setattr(router, "_ocr_review_key", lambda _: None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="http://test"
    ) as client:
        for visible in (False, True):
            result = await client.put(
                "/api/knowledge-bases/book/student-visibility",
                json={"visible_to_students": visible},
            )
            assert result.status_code == 200
            assert bool(rows(server)) is (visible and backend == "casdoor")
        result = await client.delete("/api/knowledge-bases/book")
        assert result.status_code == 200
        assert not rows(server)
    if backend == "legacy":
        assert not server.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("backend", ["casdoor"])
@pytest.mark.parametrize("failure", [False, True])
async def test_admin_create_route_orders_publication(publication, monkeypatch, backend, failure):
    from types import SimpleNamespace

    from fastapi import BackgroundTasks, HTTPException

    from tests._knowledge_router_import import import_knowledge_router

    manager, _, server = publication
    router = import_knowledge_router()
    if backend == "legacy":
        monkeypatch.setattr(entry, "_casdoor", lambda: None)

    def add(self, row, *, actor):
        raise ProvisioningError("synthetic unavailable")

    if failure:
        monkeypatch.setattr(MigrationWriter, "add_permission", add)
    monkeypatch.setattr(router, "get_kb_manager", lambda: manager)
    monkeypatch.setattr(router, "_current_kb_base_dir", lambda: manager.base_dir)
    monkeypatch.setattr(router, "_resolve_embedding_form", lambda *args: (None, None))
    monkeypatch.setattr(router, "_assert_provider_ready", lambda *args: None)
    monkeypatch.setattr(router, "_bind_kb_task_scope", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        router, "get_task_stream_manager", lambda: SimpleNamespace(ensure_task=lambda _: None)
    )
    monkeypatch.setattr(
        router, "ProgressTracker", lambda *args: SimpleNamespace(update=lambda *a, **kw: None)
    )

    class Initializer:
        def __init__(self, **kwargs):
            pass

        def create_directory_structure(self):
            assert bool(rows(server)) is (backend == "casdoor")
            (manager.base_dir / "created").mkdir()

    monkeypatch.setattr(router, "KnowledgeBaseInitializer", Initializer)

    async def create():
        return await router._create_knowledge_base_owned(
            BackgroundTasks(), "created", [], "cheap_first", "", None, "", ""
        )

    if failure and backend == "casdoor":
        with pytest.raises(HTTPException):
            await create()
        assert manager.get_kb_entry("created") is None
        assert not rows(server)
    else:
        assert (await create())["name"] == "created"
        assert manager.get_kb_entry("created")["status"] == "ready"
    if backend == "legacy":
        assert not server.calls


def test_owned_creation_never_provisions(publication, tmp_path):
    from types import SimpleNamespace

    _, _, server = publication
    with provisioning.library_publication(SimpleNamespace(base_dir=tmp_path), "own", {}):
        pass
    assert not server.calls


def test_unverified_repair_requires_retry(publication, monkeypatch, caplog):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": True})

    def add(self, row, *, actor):
        raise ProvisioningError("synthetic-secret")

    monkeypatch.setattr(MigrationWriter, "add_permission", add)
    with pytest.raises(ProvisioningError, match="repair required") as result:
        with provisioning.library_publication(manager, "book", {}):
            pytest.fail("failed publication reached local write")
    assert result.value.category == "retry_required"
    assert "target=knowledge_base:admin%3Akb%3Abook" in caplog.text
    assert "synthetic-secret" not in caplog.text


@pytest.mark.parametrize("failure", [OSError, KeyboardInterrupt])
def test_orphan_grant_on_hidden_library_is_denied_until_repaired(publication, monkeypatch, failure):
    from deeptutor.access.casdoor_backend import CasdoorBackend
    from deeptutor.access.entry import Action, Forbidden, Resource
    from tests.access.test_casdoor import FakeCasdoor
    from tests.access.test_casdoor_security import runtime_client

    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    original_delete = MigrationWriter.delete_permission

    def unavailable(self, row, *, actor):
        raise ProvisioningError("synthetic rollback outage")

    monkeypatch.setattr(MigrationWriter, "delete_permission", unavailable)
    expected = ProvisioningError if failure is OSError else KeyboardInterrupt
    with pytest.raises(expected) as result:
        with provisioning.library_publication(manager, "book", {}):
            raise failure("synthetic metadata write failure or worker exit")
    if failure is OSError:
        assert result.value.category == "retry_required"
    assert rows(server)
    assert manager.get_kb_entry("book")["visible_to_students"] is False
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    assert pending.is_file()

    remote = FakeCasdoor({"accounts": [{"id": "alice", "username": "alice", "role": "user"}]})
    remote.policies = {
        "permissions": server.permissions,
        "memberships": [["gradus/alice", "group:gradus/standard-users"]],
    }
    principal = Principal("alice", "")
    resource = Resource(ResourceType.knowledge_base, "admin:kb:book")

    async def check_async(backend):
        for action in (Action.read, Action.use):
            assert not (await backend.acheck(principal, action, resource)).allowed
            with pytest.raises(Forbidden):
                await backend.arequire(principal, action, resource)
        assert "admin:kb:book" not in await backend.alist_visible(principal, resource.type)

    def check_runtime(allowed):
        with runtime_client(remote) as client:
            backend = CasdoorBackend(client, account_reader=lambda _: "alice")
            for action in (Action.read, Action.use):
                assert backend.check(principal, action, resource).allowed is allowed
                if not allowed:
                    with pytest.raises(Forbidden):
                        backend.resolve(principal, action, resource)
            assert ("admin:kb:book" in backend.list_visible(principal, resource.type)) is allowed
            if not allowed:
                asyncio.run(check_async(backend))
            asyncio.run(client.aclose())

    # Casdoor still allows; the fresh local visibility read denies.
    assert remote.enforce(["gradus/alice", encode(resource.type, resource.id), "read"])
    check_runtime(False)
    with pytest.raises(ProvisioningError) as retry:
        with provisioning.library_publication(manager, "book", {}):
            pytest.fail("unrepaired orphan reached a new metadata write")
    assert retry.value.category == "retry_required"
    assert pending.is_file()
    monkeypatch.setattr(MigrationWriter, "delete_permission", original_delete)
    with provisioning.library_publication(manager, "book", {"visible_to_students": False}):
        assert not rows(server)
        service.set_kb_config("book", {"visible_to_students": False})
    assert not pending.exists()
    assert not rows(server)

    # A hidden library with a deliberate assignment retains the spec's additive access.
    remote.policies["permissions"] = [
        permission(
            "direct",
            encode(resource.type, resource.id),
            users=["gradus/alice"],
            actions=("read", "use"),
        )
    ]
    check_runtime(True)


def test_concurrent_publish_and_hide_preserve_both_catalog_entries(publication, monkeypatch):
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

    manager, service_a, server = publication
    (manager.base_dir / "other").mkdir()
    manager.register_knowledge_base("other")
    service_a.set_kb_config("book", {"visible_to_students": False})
    with provisioning.library_publication(manager, "other", {}):
        service_a.set_kb_config("other", {"visible_to_students": True})
    service_b = KnowledgeBaseConfigService(manager.config_file)
    loaded, release, attempted, refreshed = (threading.Event() for _ in range(4))
    refresh_a, refresh_b = service_a._read_for_write, service_b._read_for_write

    def pause_after_read():
        config = refresh_a()
        loaded.set()
        assert release.wait(5)
        return config

    def observe_read():
        config = refresh_b()
        refreshed.set()
        return config

    def publish():
        with provisioning.library_publication(manager, "book", {}):
            service_a.set_kb_config("book", {"visible_to_students": True})

    def hide():
        with provisioning.library_publication(manager, "other", {"visible_to_students": False}):
            attempted.set()
            service_b.set_kb_config("other", {"visible_to_students": False})

    monkeypatch.setattr(service_a, "_read_for_write", pause_after_read)
    monkeypatch.setattr(service_b, "_read_for_write", observe_read)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(publish)
        try:
            assert loaded.wait(5)
            second = pool.submit(hide)
            assert attempted.wait(5)
            assert not refreshed.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    config = json.loads(manager.config_file.read_text())["knowledge_bases"]
    assert config["book"]["visible_to_students"] is True
    assert config["other"]["visible_to_students"] is False
    assert [row["resources"] for row in rows(server)] == [
        [encode(ResourceType.knowledge_base, "admin:kb:book")]
    ]


def write_visibility_in_worker(path, attempted, acquired):
    from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService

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
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)


STANDARD = "gradus/standard-users"
BOOK = encode(ResourceType.knowledge_base, "admin:kb:book")


def student_runtime(server, *, groups=(STANDARD,)):
    from tests.access.test_casdoor import FakeCasdoor

    remote = FakeCasdoor({"accounts": [{"id": "alice", "username": "alice", "role": "user"}]})
    remote.policies = {
        "permissions": server.permissions,
        "memberships": [["gradus/alice", "group:" + group] for group in groups],
    }
    return remote


def student_access(remote):
    """(check read, check use, resolve read, listed) for a student on admin:kb:book."""
    from deeptutor.access.casdoor_backend import CasdoorBackend
    from deeptutor.access.entry import Action, Forbidden, Resource
    from tests.access.test_casdoor_security import runtime_client

    principal = Principal("alice", "")
    resource = Resource(ResourceType.knowledge_base, "admin:kb:book")
    with runtime_client(remote) as client:
        backend = CasdoorBackend(client, account_reader=lambda _: "alice")
        read = backend.check(principal, Action.read, resource).allowed
        use = backend.check(principal, Action.use, resource).allowed
        try:
            backend.resolve(principal, Action.read, resource)
            resolved = True
        except Forbidden:
            resolved = False
        listed = "admin:kb:book" in backend.list_visible(principal, resource.type)
        # The knowledge-scope listing and the async variants follow the same rule.
        scope = backend.knowledge_scope(principal)
        # Administrators list the shared catalog as their own storage root.
        assert scope is not None
        assert (scope.administrative or "book" in scope.shared) is listed

        async def async_view():
            checked = (await backend.acheck(principal, Action.read, resource)).allowed
            shown = "admin:kb:book" in await backend.alist_visible(principal, resource.type)
            await client.aclose()
            return checked, shown

        assert asyncio.run(async_view()) == (read, listed)
    return read, use, resolved, listed


def test_orphan_publication_grant_never_exposes_a_hidden_library(publication):
    """No record of any kind: Casdoor allows, local metadata says hidden."""
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    server.permissions.append(
        permission("orphan", BOOK, groups=[STANDARD], actions=("read", "use"))
    )
    assert not provisioning.library_repair_path(manager.base_dir, "book").exists()
    remote = student_runtime(server)
    assert remote.enforce(["gradus/alice", BOOK, "read"])
    assert student_access(remote) == (False, False, False, False)
    service.set_kb_config("book", {"visible_to_students": True})
    assert student_access(remote) == (True, True, True, True)


@pytest.mark.parametrize("source", ["personal", "default", "admin"])
def test_hidden_library_keeps_explicit_assignments(publication, source):
    """Legacy kept explicit grants additive to the student-visibility flag."""
    _, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    groups = (STANDARD,)
    if source == "personal":
        server.permissions.append(
            permission("direct", BOOK, users=["gradus/alice"], actions=("read", "use"))
        )
    elif source == "default":
        groups = (STANDARD, "gradus/all-users")
        server.permissions.append(
            permission("defaults", BOOK, groups=["gradus/all-users"], actions=("read", "use"))
        )
    else:
        groups = ("gradus/admins",)
        server.permissions.append(
            permission("admin-manage", "system:*", groups=["gradus/admins"], actions=("manage",))
        )
        server.permissions.append(
            permission(
                "admin-kb", "knowledge_base:*", groups=["gradus/admins"], actions=("read", "use")
            )
        )
    assert student_access(student_runtime(server, groups=groups)) == (True, True, True, True)


def test_default_grant_counts_only_for_its_members(publication):
    _, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    server.permissions += [
        permission("orphan", BOOK, groups=[STANDARD], actions=("read", "use")),
        permission("defaults", BOOK, groups=["gradus/all-users"], actions=("read", "use")),
    ]
    assert student_access(student_runtime(server)) == (False, False, False, False)


def test_stale_repair_record_does_not_lock_out_a_published_library(publication):
    manager, service, server = publication
    pending = provisioning.library_repair_path(manager.base_dir, "book")
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text('{"resource": "stale"}')
    with provisioning.library_publication(manager, "book", {"visible_to_students": True}):
        service.set_kb_config("book", {"visible_to_students": True})
    assert rows(server)
    assert student_access(student_runtime(server)) == (True, True, True, True)
    # Even a record that outlives the publication is never read at runtime.
    pending.write_text('{"resource": "stale"}')
    assert student_access(student_runtime(server)) == (True, True, True, True)


def test_publish_grants_before_local_visibility_and_stays_hidden_meanwhile(publication):
    manager, service, server = publication
    service.set_kb_config("book", {"visible_to_students": False})
    remote = student_runtime(server)
    with provisioning.library_publication(manager, "book", {"visible_to_students": True}):
        assert rows(server)
        assert student_access(remote) == (False, False, False, False)
        service.set_kb_config("book", {"visible_to_students": True})
    assert student_access(remote) == (True, True, True, True)


def test_unpublish_hides_locally_before_revoking(publication, monkeypatch):
    manager, service, server = publication
    with provisioning.library_publication(manager, "book", {}):
        service.set_kb_config("book", {"visible_to_students": True})
    seen = []
    original = MigrationWriter.delete_permission

    def observe(self, row, *, actor):
        seen.append(json.loads(manager.config_file.read_text())["knowledge_bases"]["book"])
        return original(self, row, actor=actor)

    monkeypatch.setattr(MigrationWriter, "delete_permission", observe)
    with provisioning.library_publication(manager, "book", {"visible_to_students": False}):
        assert rows(server)
        service.set_kb_config("book", {"visible_to_students": False})
    assert seen and all(entry["visible_to_students"] is False for entry in seen)
    assert not rows(server)


def test_failed_revoke_after_hide_stays_denied(publication, monkeypatch):
    manager, service, server = publication
    with provisioning.library_publication(manager, "book", {}):
        service.set_kb_config("book", {"visible_to_students": True})

    def unavailable(self, row, *, actor):
        raise ProvisioningError("synthetic provider outage")

    monkeypatch.setattr(MigrationWriter, "delete_permission", unavailable)
    with pytest.raises(ProvisioningError):
        with provisioning.library_publication(manager, "book", {"visible_to_students": False}):
            service.set_kb_config("book", {"visible_to_students": False})
    assert rows(server)
    assert provisioning.library_repair_path(manager.base_dir, "book").is_file()
    assert student_access(student_runtime(server)) == (False, False, False, False)


def test_indexing_save_of_another_library_keeps_a_concurrent_publish(publication, monkeypatch):
    """The manager's older snapshot must not revert a visibility change it did not make."""
    manager, service, server = publication
    (manager.base_dir / "other").mkdir()
    manager.register_knowledge_base("other")
    service.set_kb_config("book", {"visible_to_students": False})
    indexer = type(manager)(manager.base_dir)
    loaded, published = threading.Event(), threading.Event()
    original = indexer._load_config

    def load_then_wait():
        config = original()
        loaded.set()
        assert published.wait(5)
        return config

    monkeypatch.setattr(indexer, "_load_config", load_then_wait)

    def index_other():
        indexer.update_kb_status("other", "processing", {"stage": "processing_file"})

    def publish_book():
        assert loaded.wait(5)
        with provisioning.library_publication(manager, "book", {"visible_to_students": True}):
            service.set_kb_config("book", {"visible_to_students": True})
        published.set()

    with ThreadPoolExecutor(2) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, index_other),
            pool.submit(contextvars.copy_context().run, publish_book),
        ]
        for future in futures:
            future.result(timeout=10)
    config = json.loads(manager.config_file.read_text())["knowledge_bases"]
    assert config["book"]["visible_to_students"] is True
    assert config["other"]["status"] == "processing"
    assert student_access(student_runtime(server)) == (True, True, True, True)


def test_config_getter_during_a_setter_keeps_the_change(publication, monkeypatch):
    _, service, _ = publication
    service.set_kb_config("book", {"visible_to_students": False})
    inside, release = threading.Event(), threading.Event()
    original = service._read_for_write

    def read_then_wait():
        config = original()
        inside.set()
        assert release.wait(5)
        return config

    monkeypatch.setattr(service, "_read_for_write", read_then_wait)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(service.set_kb_config, "book", {"visible_to_students": True})
        assert inside.wait(5)
        # Getters read their own copy and never replace the setter's state.
        assert service.get_kb_config("book")["visible_to_students"] is False
        assert service.get_all_configs()["knowledge_bases"]["book"]["visible_to_students"] is False
        service.get_default_kb()
        release.set()
        future.result(timeout=5)
    assert service.get_kb_config("book")["visible_to_students"] is True


def test_missing_visibility_flag_counts_as_hidden_in_casdoor_mode(publication):
    manager, _, server = publication
    entry = json.loads(manager.config_file.read_text())["knowledge_bases"]["book"]
    assert "visible_to_students" not in entry
    server.permissions.append(
        permission("orphan", BOOK, groups=[STANDARD], actions=("read", "use"))
    )
    assert student_access(student_runtime(server)) == (False, False, False, False)


def test_creation_publishes_an_explicit_visibility_flag(publication):
    manager, _, server = publication
    (manager.base_dir / "fresh").mkdir()
    with provisioning.library_publication(manager, "fresh", {}):
        manager.update_kb_status("fresh", "ready")
    assert manager.get_kb_entry("fresh")["visible_to_students"] is True
    assert any(
        row["resources"] == [encode(ResourceType.knowledge_base, "admin:kb:fresh")]
        for row in rows(server)
    )


def test_connected_library_reusing_a_deleted_books_name_stays_private(
    publication, monkeypatch, tmp_path
):
    """Delete a published book while revoke fails, then connect a vault under its name."""
    manager, service, server = publication
    with provisioning.library_publication(manager, "book", {"visible_to_students": True}):
        service.set_kb_config("book", {"visible_to_students": True})
    original = MigrationWriter.delete_permission

    def unavailable(self, row, *, actor):
        raise ProvisioningError("synthetic provider outage")

    monkeypatch.setattr(MigrationWriter, "delete_permission", unavailable)
    with pytest.raises(ProvisioningError):
        with provisioning.library_publication(manager, "book", None):
            manager.delete_knowledge_base("book", confirm=True)
    assert rows(server) and manager.get_kb_entry("book") is None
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
    assert rows(server)
    assert student_access(student_runtime(server)) == (False, False, False, False)
    # Explicit assignments still reach a connected library, as in legacy.
    server.permissions.append(
        permission("direct", BOOK, users=["gradus/alice"], actions=("read", "use"))
    )
    assert student_access(student_runtime(server)) == (True, True, True, True)
    server.permissions.pop()

    # With the provider back, claiming the name revokes the orphan first.
    manager.delete_knowledge_base("book", confirm=True)
    monkeypatch.setattr(MigrationWriter, "delete_permission", original)
    entry = provisioning.claim_library_name(manager, "book", connect)
    assert entry["type"] == "obsidian"
    assert not rows(server)
    assert not provisioning.library_repair_path(manager.base_dir, "book").exists()


def test_library_uses_the_real_principal_after_publication_tests():
    """The publication fixture's principal stub is restored on teardown."""
    from deeptutor.access import account

    assert library.current_principal is account.current_principal
    assert library.current_principal.__module__ == "deeptutor.access.account"
