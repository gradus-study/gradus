"""Concurrent saves, verification repair, and permission-total rejection."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import multiprocessing
import threading

import httpx
import pytest

from deeptutor.access import casdoor_grants
from deeptutor.access.account import Principal
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from tests.access.casdoor_editor_fixtures import editor_for, make_catalog
from tests.access.casdoor_fixtures import fixture_backend
from tests.access.test_casdoor import FakeCasdoor
from tests.access.test_casdoor_grants import GrantCasdoor, grant, permission, writer
from tests.access.test_casdoor_security import runtime_client


@pytest.fixture(autouse=True)
def isolate(mu_isolated_root, monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _: ("alice", {"role": "user"}))

    async def read(deadline, function, *args):
        deadline.remaining()
        return function(*args)

    monkeypatch.setattr("deeptutor.access.casdoor_backend.LOCAL_READS.arun", read)


def assert_tools(server, expected):
    catalog = make_catalog(grant(enabled_tools=None), None)
    remote = FakeCasdoor(catalog)
    remote.policies["permissions"] = server.permissions
    with runtime_client(remote) as client:
        backend = fixture_backend(catalog, client)
        principal = Principal("alice-id", "")
        assert backend.tools(principal) == expected
        assert asyncio.run(backend.atools(principal)) == expected
        asyncio.run(client.aclose())


@pytest.mark.parametrize("tools", ([], ["brainstorm"]))
def test_zero_delta_personal_save_survives_default_expansion(monkeypatch, tools):
    catalog = make_catalog(grant(enabled_tools=tools), None)
    _, server = editor_for(catalog, monkeypatch)
    casdoor_grants.save_grant("alice-id", grant(enabled_tools=tools), actor="operator")

    casdoor_grants.save_default_grant(grant(enabled_tools=[*tools, "reason"]), actor="operator")
    assert_tools(server, set(tools))
    assert casdoor_grants.has_individual_grant("alice-id")
    assert any(
        row.get("users") == ["gradus/alice"] and row["resources"] == ["system:grant-personal"]
        for row in server.permissions
    )


def test_create_library_revocation_survives_other_grant_edits(monkeypatch):
    _, server = editor_for(make_catalog(grant(enabled_tools=[]), None), monkeypatch)
    denied = permission(
        "create-revoked", "system:create-knowledge-base",
        users=["gradus/alice"], effect="Deny",
    )
    server.permissions.append(deepcopy(denied))
    casdoor_grants.save_grant("alice-id", grant(enabled_tools=[]), actor="operator")
    assert denied in server.permissions
    casdoor_grants.save_default_grant(grant(enabled_tools=["reason"]), actor="operator")
    assert denied in server.permissions
    casdoor_grants.reset_grant("alice-id", actor="operator")
    assert denied in server.permissions


def test_direct_policy_without_personal_marker_is_not_rebased(monkeypatch):
    _, server = editor_for(make_catalog(grant(enabled_tools=[]), None), monkeypatch)
    direct = permission("console-policy", "tool:web_search", users=["gradus/alice"])
    server.permissions.append(deepcopy(direct))
    assert not casdoor_grants.has_individual_grant("alice-id")
    casdoor_grants.save_default_grant(grant(enabled_tools=["reason"]), actor="operator")
    assert [row for row in server.permissions if row.get("users")] == [direct]
    assert_tools(server, {"reason", "web_search"})


@pytest.mark.parametrize("fail_marker", (False, True))
def test_personal_delta_becoming_zero_keeps_marker_on_default_rebase(monkeypatch, fail_marker):
    _, server = editor_for(make_catalog(grant(enabled_tools=[]), None), monkeypatch)
    casdoor_grants.save_grant("alice-id", grant(enabled_tools=["web_search"]), actor="operator")
    original = MigrationWriter.add_permission
    injected = False

    def add(self, row, *, actor):
        nonlocal injected
        if fail_marker and row["resources"] == ["system:grant-personal"]:
            injected = True
            raise ProvisioningError("injected marker write failure")
        return original(self, row, actor=actor)

    monkeypatch.setattr(MigrationWriter, "add_permission", add)
    try:
        casdoor_grants.save_default_grant(grant(enabled_tools=["web_search"]), actor="operator")
    except ProvisioningError:
        assert injected
    assert casdoor_grants.has_individual_grant("alice-id")
    assert any(
        row.get("users") == ["gradus/alice"] and row["resources"] == ["system:grant-personal"]
        for row in server.permissions
    )
    casdoor_grants.save_default_grant(
        grant(enabled_tools=["web_search", "reason"]), actor="operator"
    )
    assert_tools(server, {"web_search"})


@pytest.mark.parametrize("operation", ("personal", "default"))
@pytest.mark.parametrize("persisted", (False, True))
def test_marker_write_failure_repairs_before_raising(monkeypatch, operation, persisted):
    catalog = make_catalog(grant(enabled_tools=[]), grant(enabled_tools=["web_search"]))
    _, server = editor_for(catalog, monkeypatch)
    server.permissions = [
        row for row in server.permissions if row["resources"] != ["system:grant-personal"]
    ]
    # A preexisting marker with extra actions needs replacement during rebase.
    # The old personal identity must survive until the replacement is stored.
    server.permissions.append(
        permission(
            "old-personal-marker",
            "system:grant-personal",
            users=["gradus/alice"],
            actions=("read", "use"),
        )
    )
    original_add = MigrationWriter.add_permission
    original_delete = MigrationWriter.delete_permission
    attempts = 0
    snapshots = []

    def record():
        snapshots.append(deepcopy(server.permissions))

    def add(self, row, *, actor):
        nonlocal attempts
        if row["resources"] == ["system:grant-personal"]:
            attempts += 1
            if attempts == 1:
                if persisted:
                    original_add(self, row, actor=actor)
                record()
                raise ProvisioningError("injected marker write failure")
        result = original_add(self, row, actor=actor)
        record()
        return result

    def delete(self, row, *, actor):
        result = original_delete(self, row, actor=actor)
        record()
        return result

    monkeypatch.setattr(MigrationWriter, "add_permission", add)
    monkeypatch.setattr(MigrationWriter, "delete_permission", delete)
    with pytest.raises(ProvisioningError, match="injected marker write failure"):
        if operation == "personal":
            casdoor_grants.save_grant("alice-id", grant(enabled_tools=[]), actor="operator")
        else:
            casdoor_grants.save_default_grant(grant(enabled_tools=["web_search"]), actor="operator")
    assert snapshots
    assert all(
        any(
            row.get("users") == ["gradus/alice"] and row["resources"] == ["system:grant-personal"]
            for row in rows
        )
        for rows in snapshots
    )
    assert any(
        row["name"] != "old-personal-marker" and row["resources"] == ["system:grant-personal"]
        for row in server.permissions
    )
    assert not any(row["name"] == "old-personal-marker" for row in server.permissions)
    expected = {"web_search"} if operation == "default" else set()
    assert_tools(server, expected)
    casdoor_grants.save_default_grant(
        grant(enabled_tools=["web_search", "reason"]), actor="operator"
    )
    assert_tools(server, expected)


def test_overlapping_saves_cannot_interleave_obsolete_deny_removal(monkeypatch):
    remote = FakeCasdoor(make_catalog(grant(enabled_tools=None), grant()))
    server = GrantCasdoor(remote.policies["permissions"])
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    removing, release, second_started, second_entered = (threading.Event() for _ in range(4))
    original_delete = MigrationWriter.delete_permission
    original_writer = casdoor_grants._writer

    def delete(self, row, *, actor):
        if actor == "A" and row["effect"] == "Deny":
            removing.set()
            assert release.wait(5)
        return original_delete(self, row, actor=actor)

    def get_writer():
        if threading.current_thread().name.startswith("save-B"):
            second_entered.set()
        return original_writer()

    def save_b():
        second_started.set()
        return casdoor_grants.save_grant("alice-id", grant(enabled_tools=["web_search"]), actor="B")

    monkeypatch.setattr(MigrationWriter, "delete_permission", delete)
    monkeypatch.setattr(casdoor_grants, "_writer", get_writer)
    with ThreadPoolExecutor(1) as a, ThreadPoolExecutor(1, thread_name_prefix="save-B") as b:
        first = a.submit(
            casdoor_grants.save_grant,
            "alice-id",
            grant(enabled_tools=["brainstorm"]),
            actor="A",
        )
        try:
            assert removing.wait(5)
            second = b.submit(save_b)
            assert second_started.wait(5)
            assert not second_entered.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert second_entered.is_set()
    assert_tools(server, {"web_search"})


def acquire_in_worker(root, attempted, acquired):
    from deeptutor.multi_user import paths

    paths.SYSTEM_ROOT = root
    attempted.set()
    with casdoor_grants._save_lock("alice-id"):
        acquired.set()


def test_user_lock_excludes_another_worker_process():
    from deeptutor.multi_user.paths import SYSTEM_ROOT

    context = multiprocessing.get_context("spawn")
    attempted, acquired = context.Event(), context.Event()
    process = context.Process(target=acquire_in_worker, args=(SYSTEM_ROOT, attempted, acquired))
    try:
        with casdoor_grants._save_lock("alice-id"):
            process.start()
            assert attempted.wait(10)
            assert not acquired.wait(0.1)
        process.join(10)
        assert process.exitcode == 0
        assert acquired.is_set()
    finally:
        if process.is_alive():
            process.terminate()
            process.join(5)


@pytest.mark.parametrize("operation", ("save", "reset"))
def test_default_edit_serializes_with_personal_edit(monkeypatch, operation):
    from tests.access.casdoor_editor_fixtures import editor_for

    catalog = make_catalog(grant(enabled_tools=["brainstorm"]), grant(enabled_tools=["web_search"]))
    _, server = editor_for(catalog, monkeypatch)
    removing, release, attempted, entered = (threading.Event() for _ in range(4))
    original_delete = MigrationWriter.delete_permission
    original_writer = casdoor_grants._writer

    def delete(self, row, *, actor):
        if actor == "default":
            removing.set()
            assert release.wait(5)
        return original_delete(self, row, actor=actor)

    def get_writer():
        if threading.current_thread().name.startswith("personal-edit"):
            entered.set()
        return original_writer()

    def personal():
        attempted.set()
        if operation == "reset":
            return casdoor_grants.reset_grant("alice-id", actor="personal")
        return casdoor_grants.save_grant(
            "alice-id", grant(enabled_tools=["reason"]), actor="personal"
        )

    monkeypatch.setattr(MigrationWriter, "delete_permission", delete)
    monkeypatch.setattr(casdoor_grants, "_writer", get_writer)
    with ThreadPoolExecutor(1) as a, ThreadPoolExecutor(1, thread_name_prefix="personal-edit") as b:
        first = a.submit(
            casdoor_grants.save_default_grant, grant(enabled_tools=[]), actor="default"
        )
        try:
            assert removing.wait(5)
            second = b.submit(personal)
            assert attempted.wait(5)
            assert not entered.wait(0.1)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert entered.is_set()
    assert_tools(server, set() if operation == "reset" else {"reason"})


@pytest.mark.parametrize("read_failure", (False, True))
def test_verification_failure_repairs_wider_persisted_state_before_raising(
    monkeypatch, read_failure
):
    remote = FakeCasdoor(make_catalog(grant(enabled_tools=None), grant()))
    server = GrantCasdoor(remote.policies["permissions"])
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    original = MigrationWriter.permission_rows
    personal_reads = 0

    def read(self, *, subject=None, **kwargs):
        nonlocal personal_reads
        if subject is not None:
            personal_reads += 1
            if personal_reads == 2:
                # Reproduce the review's wider final state at verification:
                # the Deny for the other save's tool has disappeared.
                server.permissions = [
                    row
                    for row in server.permissions
                    if not (row["effect"] == "Deny" and row["resources"] == ["tool:web_search"])
                ]
                server.permissions.append(
                    permission("unexpected", "tool:web_search", users=["gradus/alice"])
                )
                if read_failure:
                    raise ProvisioningError("verification read unavailable")
        return original(self, subject=subject, **kwargs)

    monkeypatch.setattr(MigrationWriter, "permission_rows", read)
    with pytest.raises(ProvisioningError, match="could not be verified|read unavailable"):
        casdoor_grants.save_grant("alice-id", grant(enabled_tools=["brainstorm"]), actor="A")
    assert personal_reads >= 4
    assert_tools(server, {"brainstorm"})


@pytest.mark.parametrize("total", [0, 2])
def test_inconsistent_totals_deny_runtime_sync_and_async(monkeypatch, total):
    row = permission("exec-deny", "system:exec-enabled", users=["gradus/alice"], effect="Deny")

    def respond(request):
        operation = request.url.path.removeprefix("/api/")
        if operation == "get-user":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "id": "alice-id",
                        "owner": "gradus",
                        "name": "alice",
                        "isForbidden": False,
                    },
                },
            )
        if operation == "get-permissions":
            data = [row] if request.url.params["p"] == "1" else []
            return httpx.Response(200, json={"status": "ok", "data": data, "data2": total})
        pytest.fail("inconsistent totals must reject before enforcement")

    transport = httpx.MockTransport(respond)
    client = CasdoorClient(
        Config(
            "http://casdoor.invalid", "gradus", "runtime", "id", "secret", "gradus/model-gradus"
        ),
        transport=transport,
        async_transport=transport,
    )
    try:
        backend = fixture_backend(make_catalog(grant(), None), client)
        principal = Principal("alice-id", "")
        assert backend.exec_override(principal) is False
        assert asyncio.run(backend.aexec_override(principal)) is False
        asyncio.run(client.aclose())
    finally:
        client.close()


@pytest.mark.parametrize("total", [0, 2])
def test_inconsistent_totals_raise_in_provisioning(total):
    server = GrantCasdoor([permission("one", "tool:brainstorm", users=["gradus/alice"])])

    def respond(request):
        response = server(request)
        payload = deepcopy(response.json())
        payload["data2"] = total
        if request.url.params.get("p") == "2":
            payload["data"] = []
        return httpx.Response(200, json=payload)

    current = writer(respond)
    try:
        with pytest.raises(ProvisioningError, match="inconsistent|incomplete"):
            current.permission_rows()
    finally:
        current.close()
