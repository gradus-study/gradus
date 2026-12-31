# MIT-licensed project file (not derived from DeepTutor sources).
"""Publication locks and exact Permission shapes protect student access."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading

import pytest

from deeptutor.access import entry, provisioning
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import ResourceType
from deeptutor.access.knowledge import admin_kb_base_dir, admin_kb_manager
from deeptutor.access.provisioning import ProvisioningError, library_publication
from deeptutor.services.config.knowledge_base_config import KnowledgeBaseConfigService
from tests.access.grant_casdoor import MODEL, permission
from tests.access.library_publication_support import (
    BOOK,
    STANDARD,
    PublicationServer,
    serve,
    student_access,
)


@pytest.fixture
def publication(mu_isolated_root, monkeypatch, make_user):
    server = PublicationServer()
    serve(server, monkeypatch)
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", None)
    admin = make_user("operator", role="admin")
    make_user("alice")
    root = admin_kb_base_dir()
    (root / "book").mkdir(parents=True)
    manager = admin_kb_manager()
    from tests._support.libraries import create_library

    service = KnowledgeBaseConfigService.get_instance(root / "kb_config.json")
    with account_context(admin.id):
        create_library(manager, "book")
        server.calls.clear()
        yield manager, service, server
    if entry._CASDOOR_BACKEND is not None and entry._CASDOOR_BACKEND.client is not None:
        entry._CASDOOR_BACKEND.client.close()


def test_two_admins_cannot_finish_conflicting_publications_at_once(publication, make_user):
    manager, service, server = publication
    make_user("second-operator", role="admin")
    service.set_kb_config("book", {"visible_to_students": False})
    publication_paused, continue_publication = threading.Event(), threading.Event()
    hide_started, hide_finished = threading.Event(), threading.Event()

    def pause_permission_add(_row):
        publication_paused.set()
        assert continue_publication.wait(5)

    server.before["add-permission"] = pause_permission_add

    def publish():
        with (
            account_context("operator"),
            library_publication(manager, "book", {"visible_to_students": True}),
        ):
            service.set_kb_config("book", {"visible_to_students": True})

    def hide():
        hide_started.set()
        with (
            account_context("second-operator"),
            library_publication(manager, "book", {"visible_to_students": False}),
        ):
            service.set_kb_config("book", {"visible_to_students": False})
        hide_finished.set()

    with ThreadPoolExecutor(2) as workers:
        publishing = workers.submit(publish)
        assert publication_paused.wait(5)
        hiding = workers.submit(hide)
        try:
            assert hide_started.wait(5)
            assert not hide_finished.wait(0.1)
        finally:
            continue_publication.set()
        publishing.result(timeout=10)
        hiding.result(timeout=10)

    assert manager.get_kb_entry("book")["visible_to_students"] is False
    assert not server.published
    assert student_access() == (False, False, False, False)


def test_claiming_a_connected_name_repairs_its_old_publication_first(publication, tmp_path):
    manager, _, server = publication
    with library_publication(manager, "book", {"visible_to_students": True}):
        pass
    with library_publication(manager, "book", None):
        manager.delete_knowledge_base("book", confirm=True)
    publication_row = Permission("group:" + STANDARD, BOOK, ("read", "use")).object()
    server.permissions.append(publication_row)
    vault = tmp_path / "private-vault"
    vault.mkdir()

    def connect():
        assert publication_row not in server.permissions
        return manager.register_linked_kb("book", str(vault), "library_search")

    connected = provisioning.claim_library_name(manager, "book", connect)

    assert connected["type"] == "linked"
    assert publication_row not in server.permissions
    assert student_access() == (False, False, False, False)


def test_publishing_a_book_preserves_a_permission_from_another_model(publication):
    manager, service, server = publication
    other_model = permission("other-model", BOOK, groups=[STANDARD], actions=("read", "use"))
    other_model["model"] = "gradus/other-model"
    server.permissions.append(other_model)

    with library_publication(manager, "book", {"visible_to_students": True}):
        service.set_kb_config("book", {"visible_to_students": True})

    assert other_model in server.permissions
    assert any(row["model"] == MODEL and row["resources"] == [BOOK] for row in server.published)
    assert student_access() == (True, True, True, True)


def test_publication_skips_personal_lists_named_for_library_access(publication):
    manager, service, server = publication
    personal = permission(
        "alice-library-access",
        BOOK,
        users=["gradus/alice"],
        groups=[STANDARD],
        actions=("read", "use"),
    )
    server.permissions.append(personal)

    with library_publication(manager, "book", {"visible_to_students": True}):
        service.set_kb_config("book", {"visible_to_students": True})

    assert personal in server.permissions
    assert json.loads(manager.config_file.read_text())["knowledge_bases"]["book"][
        "visible_to_students"
    ]
    assert student_access() == (True, True, True, True)


def test_publication_refuses_to_edit_a_permission_with_personal_users(publication):
    manager, service, server = publication
    mixed = permission(
        "mixed-users",
        BOOK,
        users=["gradus/alice"],
        groups=[STANDARD],
        actions=("read", "use"),
    )
    server.permissions.append(mixed)

    with pytest.raises(ProvisioningError, match="repair required"):
        with library_publication(manager, "book", {"visible_to_students": True}):
            service.set_kb_config("book", {"visible_to_students": True})

    assert manager.get_kb_entry("book").get("visible_to_students") is None
    assert [row for row in server.permissions if row["resources"] == [BOOK]] == [mixed]
    assert student_access() == (True, True, True, True)


def test_publication_refuses_to_edit_a_permission_with_write_action(publication):
    manager, service, server = publication
    writable = permission(
        "writable-standard",
        BOOK,
        groups=[STANDARD],
        actions=("read", "use", "write"),
    )
    server.permissions.append(writable)

    with pytest.raises(ProvisioningError, match="repair required"):
        with library_publication(manager, "book", {"visible_to_students": True}):
            service.set_kb_config("book", {"visible_to_students": True})

    assert manager.get_kb_entry("book").get("visible_to_students") is None
    assert [row for row in server.permissions if row["resources"] == [BOOK]] == [writable]
    assert student_access() == (False, False, False, False)
