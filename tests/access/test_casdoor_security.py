import asyncio
from contextlib import contextmanager
from copy import deepcopy
import json

import httpx
import pytest

from deeptutor.access import casdoor_grants
from deeptutor.access.account import Principal
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.casdoor_translation import casdoor_name
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from tests.access.casdoor_fixtures import fixture_backend, policy_set
from tests.access.test_casdoor import FakeCasdoor, synthetic_catalog
from tests.access.test_casdoor_grants import GrantCasdoor, grant, permission, writer


@pytest.fixture(autouse=True)
def inline_async_account_reads(monkeypatch, mu_isolated_root):
    async def read(deadline, function, *args):
        deadline.remaining()
        return function(*args)

    monkeypatch.setattr("deeptutor.access.casdoor_backend.LOCAL_READS.arun", read)


@pytest.fixture
def catalog():
    return {
        "accounts": [{"id": "alice-id", "username": "alice", "role": "user"}],
        "default_grant": grant(exec_enabled=True),
        "personal_grants": {"alice-id": grant(exec_enabled=False)},
        "requests": [],
    }


@contextmanager
def runtime_client(server):
    def respond(request):
        operation = request.url.path.removeprefix("/api/")
        if operation == "get-user":
            uid = request.url.params["userId"]
            account = next(row for row in server.catalog["accounts"] if row["id"] == uid)
            name = casdoor_name(uid, account["username"])
            data = {
                "owner": "gradus",
                "id": uid,
                "name": name,
                "isForbidden": account.get("disabled", False),
                "isDeleted": False,
                "groups": [
                    group.removeprefix("group:")
                    for member, group in server.policies.get("memberships", [])
                    if member == "gradus/" + name and group.startswith("group:")
                ],
            }
        elif operation == "get-permissions":
            params = request.url.params
            server.calls.append((operation, dict(params)))
            assert params["field"] in {"users", "resources"}
            rows = [
                row
                for row in server.policies["permissions"]
                if any(params["value"] in item for item in row.get(params["field"]) or [])
            ]
            page, size = int(params["p"]), int(params["pageSize"])
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": rows[(page - 1) * size : page * size],
                    "data2": len(rows),
                },
            )
        else:
            body = json.loads(request.content)
            server.calls.append((operation, body))
            assert operation in {"enforce", "batch-enforce"}
            data = (
                [server.enforce(body)]
                if operation == "enforce"
                else [[server.enforce(row) for row in body]]
            )
        return httpx.Response(200, json={"status": "ok", "data": data})

    transport = httpx.MockTransport(respond)
    client = CasdoorClient(
        Config(
            "http://casdoor.invalid",
            "gradus",
            "runtime",
            "runtime-id",
            "secret",
            "gradus/model-gradus",
        ),
        transport=transport,
        async_transport=transport,
    )
    try:
        yield client
    finally:
        client.close()


def test_partial_exec_save_denies_without_override_marker(catalog, monkeypatch):
    catalog["default_grant"]["exec_enabled"] = None
    catalog["personal_grants"] = {}
    remote = FakeCasdoor(catalog)
    editor = GrantCasdoor(remote.policies["permissions"])
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(editor))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    original = MigrationWriter.add_permission

    def fail_marker(self, row, *, actor):
        if row["resources"] == ["system:exec-override"]:
            raise ProvisioningError("marker write failed")
        return original(self, row, actor=actor)

    monkeypatch.setattr(MigrationWriter, "add_permission", fail_marker)
    with pytest.raises(ProvisioningError, match="marker write failed"):
        casdoor_grants.save_grant("alice-id", grant(exec_enabled=False), actor="operator")
    remote.policies["permissions"] = editor.permissions
    assert any(
        row["resources"] == ["system:exec-enabled"] and row["effect"] == "Deny"
        for row in editor.permissions
    )
    assert not any(row["resources"] == ["system:exec-override"] for row in editor.permissions)
    assert casdoor_grants.project(editor.permissions, "alice-id")["exec_enabled"] is False
    monkeypatch.setattr(
        casdoor_grants, "_writer", lambda: pytest.fail("runtime must not open provisioning")
    )
    with runtime_client(remote) as client:
        backend = fixture_backend(catalog, client)
        principal = Principal("alice-id", "")
        assert backend.exec_override(principal) is False

        async def async_decision():
            try:
                assert await backend.aexec_override(principal) is False
            finally:
                await client.aclose()

        asyncio.run(async_decision())


def test_runtime_exec_pages_and_filters_personal_rows(catalog, monkeypatch):
    catalog["personal_grants"]["alice-id"]["exec_enabled"] = True
    remote = FakeCasdoor(catalog)
    unrelated = [
        permission(
            f"other-{index}", "system:exec-enabled", users=["gradus/alice-extra"], effect="Deny"
        )
        for index in range(100)
    ]
    remote.policies["permissions"] = unrelated + remote.policies["permissions"]
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    assert (
        casdoor_grants.project(remote.policies["permissions"], "alice-id")["exec_enabled"] is True
    )
    monkeypatch.setattr(
        casdoor_grants, "_writer", lambda: pytest.fail("runtime must not open provisioning")
    )
    with runtime_client(remote) as client:
        backend = fixture_backend(catalog, client)
        principal = Principal("alice-id", "")
        assert backend.exec_override(principal) is True

        async def async_decision():
            try:
                assert await backend.aexec_override(principal) is True
            finally:
                await client.aclose()

        asyncio.run(async_decision())
    assert [params["p"] for op, params in remote.calls if op == "get-permissions"] == [
        "1",
        "2",
        "1",
        "2",
    ]


@pytest.mark.parametrize("default_exec", [False, True])
@pytest.mark.parametrize("source", ["editor", "migration"])
def test_personal_exec_deny_survives_removing_default_exec_rows(
    catalog, monkeypatch, default_exec, source
):
    catalog["default_grant"]["exec_enabled"] = default_exec
    remote = FakeCasdoor(catalog)
    if source == "editor":
        defaults = [row for row in remote.policies["permissions"] if row.get("groups")]
        editor = GrantCasdoor(defaults)
        monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(editor))
        monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
        casdoor_grants.save_grant("alice-id", grant(exec_enabled=False), actor="operator")
        remote.policies["permissions"] = editor.permissions

    principal = Principal("alice-id", "")
    with runtime_client(remote) as client:
        backend = fixture_backend(catalog, client)
        assert backend.exec_override(principal) is False
        remote.policies["permissions"] = [
            row
            for row in remote.policies["permissions"]
            if not (
                row.get("groups")
                and row["resources"][0] in {"system:exec-enabled", "system:exec-override"}
            )
        ]
        assert any(
            row.get("users") == ["gradus/alice"]
            and row["resources"] == ["system:exec-enabled"]
            and row["effect"] == "Deny"
            for row in remote.policies["permissions"]
        )
        assert backend.exec_override(principal) is False

        async def async_decision():
            try:
                assert await backend.aexec_override(principal) is False
            finally:
                await client.aclose()

        asyncio.run(async_decision())


@pytest.mark.parametrize("default_exec", [False, True])
def test_inherited_exec_never_denies_override_marker(catalog, monkeypatch, default_exec):
    catalog["default_grant"]["exec_enabled"] = default_exec
    catalog["personal_grants"]["alice-id"]["exec_enabled"] = None
    policies = policy_set(catalog)
    assert not any(
        row["effect"] == "Deny" and row["resources"] == ["system:exec-override"]
        for row in policies["permissions"]
    )
    editor = GrantCasdoor(policies["permissions"])
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(editor))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    casdoor_grants.save_grant("alice-id", grant(exec_enabled=None), actor="operator")
    assert not any(
        row["effect"] == "Deny" and row["resources"][0].startswith("system:")
        for row in editor.permissions
    )
