"""Casdoor grant projection and provisioning writes over an in-process fake."""

import asyncio
from copy import deepcopy
import json

import httpx
import pytest

from deeptutor.access import casdoor_adapters, casdoor_grants
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import Forbidden, Principal, ResourceType
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from deeptutor.api.routers import multi_user as multi_user_router
from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

MODEL = "gradus/model-gradus"
SUBJECT = "gradus/alice"


@pytest.fixture(autouse=True)
def isolated_grant_locks(mu_isolated_root):
    pass


def permission(name, resource, *, users=(), groups=(), actions=("use",), **extra):
    return {
        "owner": "gradus",
        "name": name,
        "model": MODEL,
        "resources": [resource],
        "actions": list(actions),
        "users": list(users),
        "groups": list(groups),
        "effect": "Allow",
        "isEnabled": True,
        **extra,
    }


class GrantCasdoor:
    def __init__(self, permissions=()):
        self.user = {
            "owner": "gradus",
            "id": "alice-id",
            "name": "alice",
            "groups": ["gradus/all-users", "gradus/default-standard"],
        }
        self.permissions = [deepcopy(row) for row in permissions]
        self.calls = []
        self.fail_reads = False

    def __call__(self, request):
        operation = request.url.path.removeprefix("/api/")
        self.calls.append((operation, dict(request.url.params)))
        if self.fail_reads:
            return httpx.Response(503, json={"status": "error"})
        if operation == "get-user":
            return httpx.Response(200, json={"status": "ok", "data": deepcopy(self.user)})
        if operation == "get-permissions":
            params = request.url.params
            rows = self.permissions
            if params.get("field") == "users":
                value = params.get("value", "")
                rows = [row for row in rows if any(value in user for user in row.get("users", []))]
            page = int(params.get("p", "1"))
            page_size = int(params.get("pageSize", "100"))
            start = (page - 1) * page_size
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": deepcopy(rows[start : start + page_size]),
                    "data2": len(rows),
                },
            )
        if operation == "add-permission":
            self.permissions.append(json.loads(request.content))
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        if operation == "delete-permission":
            target = json.loads(request.content)
            self.permissions = [row for row in self.permissions if row["name"] != target["name"]]
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        if operation == "update-user":
            self.user["groups"] = json.loads(request.content)["groups"]
            return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        raise AssertionError(operation)


def writer(server):
    config = Config(
        "http://casdoor.invalid",
        "gradus",
        "provisioning",
        "writer-id",
        "credential",
        MODEL,
    )
    return MigrationWriter(config, transport=httpx.MockTransport(server))


def grant(**overrides):
    value = {
        "version": 2,
        "user_id": "alice-id",
        "models": {"llm": []},
        "knowledge_bases": [],
        "skills": [],
        "enabled_tools": [],
        "mcp_tools": [],
        "exec_enabled": None,
    }
    value.update(overrides)
    return value


def test_permission_read_filters_exact_subject_and_pages():
    rows = [
        permission("one", "tool:one", users=[SUBJECT]),
        permission("two", "tool:two", users=["gradus/alice-extra"]),
        permission("three", "tool:three", users=[SUBJECT]),
    ]
    server = GrantCasdoor(rows)
    current = writer(server)
    try:
        selected = current.permission_rows(subject=SUBJECT, page_size=1)
    finally:
        current.close()
    assert [row["name"] for row in selected] == ["one", "three"]
    permission_calls = [
        params for operation, params in server.calls if operation == "get-permissions"
    ]
    assert len(permission_calls) == 3
    assert all(
        params["field"] == "users" and params["value"] == SUBJECT for params in permission_calls
    )


def test_projection_ignores_invalid_rows_and_preserves_defaults_and_markers(monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    monkeypatch.setattr(
        casdoor_grants,
        "_available",
        lambda _user, kind, value: (
            (kind, value)
            in {
                ("model", "admin:model:profile/model"),
                ("knowledge_base", "admin:kb:default-kb"),
                ("skill", "admin:skill:default-skill"),
            }
        ),
    )
    rows = [
        permission(
            "default-model",
            encode(ResourceType.model, "admin:model:profile/model"),
            groups=["gradus/all-users"],
        ),
        permission(
            "deleted-model",
            encode(ResourceType.model, "admin:model:profile/deleted"),
            groups=["gradus/all-users"],
        ),
        permission(
            "default-kb",
            encode(ResourceType.knowledge_base, "admin:kb:default-kb"),
            groups=["gradus/all-users"],
            actions=("read", "use"),
        ),
        permission(
            "default-skill",
            encode(ResourceType.skill, "admin:skill:default-skill"),
            groups=["gradus/default-standard"],
            actions=("read", "use"),
        ),
        permission(
            "shared-library",
            encode(ResourceType.knowledge_base, "admin:kb:library"),
            groups=["gradus/standard-users"],
            actions=("read", "use"),
        ),
        permission(
            "tools",
            "system:tools-default",
            groups=["gradus/default-standard"],
        ),
        permission(
            "legacy-tool-wildcard",
            encode(ResourceType.tool, "*", whole_type=True),
            groups=["gradus/default-standard"],
        ),
        permission(
            "mcp",
            encode(ResourceType.mcp_tool, "_shared:read"),
            groups=["gradus/default-standard"],
        ),
        permission(
            "exec-off",
            "system:exec-enabled",
            users=[SUBJECT],
            effect="Deny",
        ),
        permission(
            "wrong-model",
            "tool:ignored",
            users=[SUBJECT],
            model="other/model",
        ),
        permission(
            "disabled",
            "tool:ignored",
            users=[SUBJECT],
            isEnabled=False,
        ),
        permission(
            "denied",
            "tool:ignored",
            users=[SUBJECT],
            effect="Deny",
        ),
    ]
    projected = casdoor_grants.project(rows, "alice-id")
    assert projected["models"]["llm"] == [
        {"profile_id": "admin:model:profile", "model_ids": ["model"]},
        {
            "profile_id": "admin:model:profile",
            "model_ids": ["deleted"],
            "available": False,
        },
    ]
    assert projected["knowledge_bases"] == [{"resource_id": "admin:kb:default-kb"}]
    assert projected["skills"] == [{"skill_id": "admin:skill:default-skill"}]
    assert projected["enabled_tools"] is None
    assert projected["mcp_tools"] == ["read"]
    assert projected["exec_enabled"] is False
    assert all(
        item.get("resource_id") != "admin:kb:library" for item in projected["knowledge_bases"]
    )
    administrator = casdoor_grants.project(rows, "alice-id", administrator=True)
    assert administrator["enabled_tools"] is None
    assert administrator["mcp_tools"] is None
    assert administrator["exec_enabled"] is None


@pytest.mark.parametrize(
    ("kind", "canonical"),
    [
        ("model", "admin:model:profile/model"),
        ("model", "account:alice:model:profile/model"),
        ("model", "workspace:course:model:profile/model"),
        ("model", "builtin:model:profile/model"),
        ("knowledge_base", "admin:kb:library"),
        ("knowledge_base", "account:alice:kb:library"),
        ("knowledge_base", "account:alice:workspace:course:kb:library"),
        ("knowledge_base", "workspace:course:kb:library"),
        ("knowledge_base", "builtin:kb:library"),
        ("skill", "admin:skill:review"),
        ("skill", "account:alice:skill:review"),
        ("skill", "account:alice:workspace:course:skill:review"),
        ("skill", "workspace:course:skill:review"),
        ("skill", "builtin:skill:review"),
        ("mcp_tool", "_shared:search"),
        ("mcp_tool", "admin:mcp_tool:search"),
        ("mcp_tool", "account:alice:mcp_tool:search"),
        ("mcp_tool", "workspace:course:mcp_tool:search"),
        ("mcp_tool", "builtin:mcp_tool:search"),
    ],
)
def test_projection_and_serialization_preserve_resource_ownership(kind, canonical, monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_available", lambda *_args: True)
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    row = permission("owned-resource", encode(ResourceType(kind), canonical), users=[SUBJECT])
    projected = casdoor_grants.project([row], "alice-id")
    serialized = casdoor_grants._permission_rows("alice-id", projected)
    assert [item["resources"] for item in serialized] == [[row["resources"][0]]]


@pytest.mark.parametrize(
    ("resources", "expected"),
    [
        (["tool:*", "system:tools-default"], None),
        (["tool:%2A", "system:tools-default"], []),
        (["tool:*"], sorted(USER_TOGGLEABLE_TOOL_NAMES)),
        (["system:tools-default"], []),
    ],
)
def test_tools_default_requires_exact_wildcard_and_marker(resources, expected, monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    rows = [
        permission(f"marker-{index}", resource, users=[SUBJECT])
        for index, resource in enumerate(resources)
    ]
    assert casdoor_grants.project(rows, "alice-id")["enabled_tools"] == expected


def test_project_matches_deny_override_enforce_for_tools_and_exec(monkeypatch):
    from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES

    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    rows = [
        permission("default-tools", "tool:*", groups=["gradus/default-standard"]),
        permission(
            "default-tools-marker", "system:tools-default", groups=["gradus/default-standard"]
        ),
        permission("default-exec", "system:exec-enabled", groups=["gradus/default-standard"]),
        permission("removed-tool", "tool:brainstorm", users=[SUBJECT], effect="Deny"),
        permission("exec-off", "system:exec-enabled", users=[SUBJECT], effect="Deny"),
        permission("extra-tool", "tool:reason", users=[SUBJECT]),
    ]
    projected = casdoor_grants.project(rows, "alice-id")
    assert projected["enabled_tools"] == sorted(set(USER_TOGGLEABLE_TOOL_NAMES) - {"brainstorm"})
    assert projected["exec_enabled"] is False
    assert all(
        (name in projected["enabled_tools"])
        == casdoor_grants.evaluate_rows(
            rows,
            SUBJECT,
            "tool:" + name,
            "use",
            groups=("group:gradus/default-standard",),
        )
        for name in USER_TOGGLEABLE_TOOL_NAMES
    )
    assert projected["exec_enabled"] is (
        casdoor_grants.evaluate_rows(
            rows,
            SUBJECT,
            "system:exec-enabled",
            "use",
            groups=("group:gradus/default-standard",),
        )
    )


def test_default_exec_allow_remains_inherited(monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    rows = [
        permission(
            "default-exec",
            "system:exec-enabled",
            groups=["gradus/default-standard"],
        )
    ]
    assert casdoor_grants.project(rows, "alice-id")["exec_enabled"] is None


def test_project_matches_deny_override_for_other_resource_types(monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    monkeypatch.setattr(casdoor_grants, "_available", lambda *_args: True)
    rows = [
        permission(
            "default-model",
            encode(ResourceType.model, "admin:model:profile/model"),
            groups=["gradus/all-users"],
        ),
        permission(
            "remove-model",
            encode(ResourceType.model, "admin:model:profile/model"),
            users=[SUBJECT],
            effect="Deny",
        ),
        permission(
            "default-kb",
            encode(ResourceType.knowledge_base, "admin:kb:base"),
            groups=["gradus/all-users"],
            actions=("read", "use"),
        ),
        permission(
            "remove-kb",
            encode(ResourceType.knowledge_base, "admin:kb:base"),
            users=[SUBJECT],
            effect="Deny",
            actions=("read", "use"),
        ),
        permission(
            "default-skill",
            encode(ResourceType.skill, "admin:skill:base"),
            groups=["gradus/default-standard"],
            actions=("read", "use"),
        ),
        permission(
            "extra-skill",
            encode(ResourceType.skill, "admin:skill:extra"),
            users=[SUBJECT],
            actions=("read", "use"),
        ),
        permission(
            "default-mcp",
            encode(ResourceType.mcp_tool, "_shared:search"),
            groups=["gradus/default-standard"],
        ),
        permission(
            "remove-mcp",
            encode(ResourceType.mcp_tool, "_shared:search"),
            users=[SUBJECT],
            effect="Deny",
        ),
        permission(
            "extra-mcp",
            encode(ResourceType.mcp_tool, "_shared:direct"),
            users=[SUBJECT],
        ),
    ]
    projected = casdoor_grants.project(rows, "alice-id")
    groups = ("group:gradus/all-users", "group:gradus/default-standard")
    assert projected["models"]["llm"] == []
    assert projected["knowledge_bases"] == []
    assert projected["skills"] == [
        {"skill_id": "admin:skill:base"},
        {"skill_id": "admin:skill:extra"},
    ]
    assert projected["mcp_tools"] == ["direct"]
    for resource in (
        "model:admin%3Amodel%3Aprofile%2Fmodel",
        "knowledge_base:admin%3Akb%3Abase",
        "skill:admin%3Askill%3Abase",
        "skill:admin%3Askill%3Aextra",
        "mcp_tool:_shared%3Asearch",
        "mcp_tool:_shared%3Adirect",
    ):
        action = "read" if resource.startswith(("knowledge_base:", "skill:")) else "use"
        allowed = casdoor_grants.evaluate_rows(rows, SUBJECT, resource, action, groups=groups)
        if resource.startswith("model:"):
            projected_allowed = bool(projected["models"]["llm"])
        elif resource.startswith("knowledge_base:"):
            projected_allowed = bool(projected["knowledge_bases"])
        elif resource.startswith("skill:"):
            projected_allowed = any(
                item["skill_id"] == "admin:skill:" + resource.rsplit("%3A", 1)[-1]
                for item in projected["skills"]
            )
        else:
            projected_allowed = "direct" in projected["mcp_tools"] and resource.endswith(
                "_shared%3Adirect"
            )
        assert projected_allowed is allowed


def test_deny_validation_rejects_shared_wildcard_system_and_admin_rows(monkeypatch):
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    target = casdoor_grants._permission_rows(
        "alice-id", grant(enabled_tools=["brainstorm"]), effect="Deny"
    )
    row = target[0]
    casdoor_grants._validate_deny_rows([row], {"role": "user"}, "alice-id")
    for mutate, message in (
        (lambda value: value.update(users=[SUBJECT, "gradus/bob"]), "one user"),
        (lambda value: value.update(roles=["gradus/user"]), "one user"),
        (lambda value: value.update(groups=["gradus/default-standard"]), "one user"),
        (lambda value: value.update(resources=["tool:*"]), "wildcard"),
        (lambda value: value.update(resources=["system:tools-default"]), "system resource"),
    ):
        invalid = deepcopy(row)
        mutate(invalid)
        with pytest.raises(ProvisioningError, match=message):
            casdoor_grants._validate_deny_rows([invalid], {"role": "user"}, "alice-id")
    with pytest.raises(ProvisioningError, match="administrators"):
        casdoor_grants._validate_deny_rows([row], {"role": "admin"}, "alice-id")


def test_default_round_trip_only_adds_personal_marker_and_preserves_shared_library(monkeypatch):
    server = GrantCasdoor(
        [
            permission(
                "default-tools",
                "system:tools-default",
                groups=["gradus/default-standard"],
            ),
            permission(
                "deleted-model",
                encode(ResourceType.model, "admin:model:profile/deleted"),
                groups=["gradus/all-users"],
            ),
            permission(
                "library",
                encode(ResourceType.knowledge_base, "admin:kb:library"),
                groups=["gradus/standard-users"],
                actions=("read", "use"),
            ),
        ]
    )
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    monkeypatch.setattr(
        casdoor_grants,
        "_available",
        lambda _user, kind, value: (kind, value) != ("model", "admin:model:profile/deleted"),
    )
    before = deepcopy(server.permissions)
    loaded = casdoor_grants.load_grant("alice-id")
    assert loaded["models"]["llm"] == [
        {
            "profile_id": "admin:model:profile",
            "model_ids": ["deleted"],
            "available": False,
        }
    ]
    casdoor_grants.save_grant("alice-id", loaded, actor="admin-id")
    assert server.permissions == [
        *before,
        Permission(SUBJECT, "system:grant-personal", ("use",)).object(),
    ]
    assert casdoor_grants.has_individual_grant("alice-id")
    assert server.user["groups"] == ["gradus/all-users", "gradus/default-standard"]


def test_individual_round_trip_keeps_explicit_permissions(monkeypatch):
    server = GrantCasdoor(
        [
            permission(
                "explicit-tool",
                "tool:brainstorm",
                users=[SUBJECT],
            ),
            Permission(SUBJECT, "system:grant-personal", ("use",)).object(),
        ]
    )
    server.user["groups"] = ["gradus/all-users", "gradus/default-standard", "gradus/standard-users"]
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    before = deepcopy(server.permissions)

    loaded = casdoor_grants.load_grant("alice-id")
    casdoor_grants.save_grant("alice-id", loaded, actor="admin-id")

    assert server.permissions == before
    assert not any(
        operation in {"add-permission", "delete-permission", "update-user"}
        for operation, _params in server.calls
    )


def test_write_emits_one_resource_per_permission_and_audit(monkeypatch):
    server = GrantCasdoor()
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    target = grant(
        models={"llm": [{"profile_id": "profile", "model_ids": ["model"]}]},
        knowledge_bases=[{"resource_id": "admin:kb:kb"}],
        skills=[{"skill_id": "skill"}],
        enabled_tools=["brainstorm"],
        mcp_tools=[],
        exec_enabled=True,
    )
    audits = []
    created_writers = []
    monkeypatch.setattr(
        casdoor_grants,
        "_writer",
        lambda: created_writers.append(writer(server)) or created_writers[-1],
    )
    original = casdoor_grants.MigrationWriter.add_permission

    def record(self, value, *, actor):
        audits.append((value, actor))
        return original(self, value, actor=actor)

    monkeypatch.setattr(casdoor_grants.MigrationWriter, "add_permission", record)
    casdoor_grants.save_grant("alice-id", target, actor="admin-id")
    assert len(audits) == 7
    assert audits[0][0]["resources"] == ["system:grant-personal"]
    assert all(len(value["resources"]) == 1 for value, _actor in audits)
    assert {actor for _value, actor in audits} == {"admin-id"}
    assert server.user["groups"] == ["gradus/all-users", "gradus/default-standard"]
    operations = [operation for operation, _params in server.calls]
    assert "update-user" not in operations
    assert created_writers
    events = created_writers[0].audit
    assert len(events) == 7
    assert all(
        event["actor"] == "admin-id"
        and event["time"]
        and event["target"]
        and "credential" not in json.dumps(event)
        for event in events
    )


def test_failed_permission_write_keeps_exec_denied_without_logout(monkeypatch):
    server = GrantCasdoor(
        [
            permission(
                "default-exec-off",
                "system:exec-enabled",
                groups=["gradus/default-standard"],
            )
        ]
    )
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))

    def fail_write(_self, _permission, *, actor):
        raise ProvisioningError("write failed")

    monkeypatch.setattr(MigrationWriter, "add_permission", fail_write)
    with pytest.raises(ProvisioningError, match="write failed"):
        casdoor_grants.save_grant(
            "alice-id",
            grant(enabled_tools=["brainstorm"], exec_enabled=False),
            actor="admin-id",
        )
    assert not any(
        operation in {"update-user", "delete-permission"} for operation, _ in server.calls
    )


@pytest.mark.parametrize(
    ("phase", "method_name", "effect"),
    [
        ("deny", "add_permission", "deny"),
        ("remove_allow", "delete_permission", "allow"),
        ("allow", "add_permission", "allow"),
        ("remove_deny", "delete_permission", "deny"),
    ],
)
def test_failed_reconciliation_phases_follow_deny_override_safety_order(
    monkeypatch, phase, method_name, effect
):
    defaults = [
        permission(
            "default-wildcard",
            "tool:*",
            groups=["gradus/default-standard"],
        ),
        permission(
            "default-tools-marker",
            "system:tools-default",
            groups=["gradus/default-standard"],
        ),
    ]
    old_model = permission(
        "old-model",
        encode(ResourceType.model, "admin:model:profile/old"),
        users=[SUBJECT],
    )
    old_deny = permission(
        "old-tool-deny",
        "tool:brainstorm",
        users=[SUBJECT],
        effect="Deny",
    )
    server = GrantCasdoor([*defaults, old_model, old_deny])
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    target = grant(
        models={"llm": [{"profile_id": "profile", "model_ids": ["new"]}]},
        enabled_tools=["brainstorm"],
    )
    desired = casdoor_grants._grant_rows("alice-id", target, defaults)
    old_rows = deepcopy(server.permissions)
    target_rows = [*defaults, *desired]
    injected = False
    snapshots = []

    def observe(method):
        def run(self, row, *, actor):
            result = method(self, row, actor=actor)
            snapshots.append((injected, deepcopy(server.permissions)))
            return result

        return run

    monkeypatch.setattr(MigrationWriter, "add_permission", observe(MigrationWriter.add_permission))
    monkeypatch.setattr(
        MigrationWriter, "delete_permission", observe(MigrationWriter.delete_permission)
    )
    original = getattr(MigrationWriter, method_name)

    def fail_at_phase(self, row, *, actor):
        nonlocal injected
        if (
            not injected
            and str(row.get("effect") or "").lower() == effect
            and row["resources"] != ["system:grant-personal"]
        ):
            injected = True
            raise ProvisioningError("injected phase failure")
        return original(self, row, actor=actor)

    monkeypatch.setattr(MigrationWriter, method_name, fail_at_phase)
    with pytest.raises(ProvisioningError, match="injected phase failure"):
        casdoor_grants.save_grant("alice-id", target, actor="admin-id")
    assert injected, phase

    groups = ("group:gradus/all-users", "group:gradus/default-standard")
    universe = [
        *(("tool:" + name, "use") for name in USER_TOGGLEABLE_TOOL_NAMES),
        ("model:admin%3Amodel%3Aprofile%2Fold", "use"),
        ("model:admin%3Amodel%3Aprofile%2Fnew", "use"),
    ]
    for resource, action in universe:
        old_allowed = casdoor_grants.evaluate_rows(
            old_rows, SUBJECT, resource, action, groups=groups
        )
        new_allowed = casdoor_grants.evaluate_rows(
            target_rows, SUBJECT, resource, action, groups=groups
        )
        for repairing, snapshot in snapshots:
            actual_allowed = casdoor_grants.evaluate_rows(
                snapshot, SUBJECT, resource, action, groups=groups
            )
            assert not actual_allowed or old_allowed or new_allowed, (phase, resource)
            if not repairing and phase in {"deny", "remove_allow"}:
                assert not actual_allowed or old_allowed, (phase, resource)
            if repairing and phase in {"allow", "remove_deny"}:
                assert not actual_allowed or new_allowed, (phase, resource)
        assert (
            casdoor_grants.evaluate_rows(
                server.permissions, SUBJECT, resource, action, groups=groups
            )
            is new_allowed
        ), (phase, resource)


def test_shared_permission_is_rejected_before_mutation(monkeypatch):
    server = GrantCasdoor(
        [
            permission(
                "shared-tool",
                "tool:brainstorm",
                users=[SUBJECT, "gradus/bob"],
            )
        ]
    )
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    with pytest.raises(ProvisioningError, match="shared with another subject"):
        casdoor_grants.save_grant(
            "alice-id",
            grant(enabled_tools=[]),
            actor="admin-id",
        )
    assert server.permissions[0]["users"] == [SUBJECT, "gradus/bob"]
    assert not any(
        operation in {"add-permission", "delete-permission", "update-user"}
        for operation, _ in server.calls
    )


@pytest.mark.parametrize("endpoint", ["get", "put", "delete", "get-default", "put-default"])
def test_grant_editor_checks_live_casdoor_management_before_provisioning(monkeypatch, endpoint):
    calls = []

    def respond(request):
        operation = request.url.path.removeprefix("/api/")
        calls.append(operation)
        if operation == "get-user":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "owner": "gradus",
                        "id": "operator-id",
                        "name": "operator",
                        "isForbidden": False,
                        "isDeleted": False,
                    },
                },
            )
        assert operation == "enforce"
        assert json.loads(request.content) == ["gradus/operator", "system:*", "manage"]
        return httpx.Response(200, json={"status": "ok", "data": [False]})

    config = Config("http://casdoor.invalid", "gradus", "app", "client", "secret", MODEL)
    client = CasdoorClient(
        config,
        transport=httpx.MockTransport(respond),
        async_transport=httpx.MockTransport(respond),
    )
    backend = CasdoorBackend(client, account_reader=lambda _principal: "operator")

    async def run_local_read(deadline, function, *args):
        deadline.remaining()
        return function(*args)

    monkeypatch.setattr("deeptutor.access.casdoor_backend.LOCAL_READS.arun", run_local_read)
    monkeypatch.setattr("deeptutor.access.entry._CASDOOR_BACKEND", backend)

    def assignable(_user_id):
        pytest.fail("provisioning must not be reached after Casdoor denial")

    monkeypatch.setattr(multi_user_router, "_require_assignable_user", assignable)
    editor_checks = []
    original_editor_check = multi_user_router._require_casdoor_editor

    async def record_editor_check(principal):
        editor_checks.append(principal)
        await original_editor_check(principal)

    monkeypatch.setattr(multi_user_router, "_require_casdoor_editor", record_editor_check)
    payload = Principal("operator-id", "Local Admin")

    async def run_route():
        try:
            with pytest.raises(multi_user_router.HTTPException) as error:
                if endpoint == "get":
                    await multi_user_router.get_user_grants("alice-id", payload)
                elif endpoint == "delete":
                    await multi_user_router.DefaultGrantEndpoints(
                        multi_user_router.APIRouter()
                    ).reset_user_grant("alice-id", payload)
                elif endpoint == "get-default":
                    await multi_user_router.DefaultGrantEndpoints(
                        multi_user_router.APIRouter()
                    ).get_default_grant(payload)
                elif endpoint == "put-default":
                    await multi_user_router.DefaultGrantEndpoints(
                        multi_user_router.APIRouter()
                    ).put_default_grant(multi_user_router.GrantPayload(grant=grant()), payload)
                else:
                    await multi_user_router.put_user_grants(
                        "alice-id",
                        multi_user_router.GrantPayload(grant=grant()),
                        payload,
                    )
            assert error.value.status_code == 403
            assert calls == ["get-user", "enforce"]
            assert editor_checks == [payload]
        finally:
            await client.aclose()
            client.close()

    asyncio.run(run_route())





@pytest.mark.parametrize(
    ("enabled", "marker", "expected"),
    [
        (False, False, None),
        (True, False, None),
        (True, True, True),
        (False, True, False),
    ],
)
def test_exec_override_uses_runtime_decision_client_not_provisioning(
    monkeypatch, enabled, marker, expected
):
    calls = []

    def respond(request):
        operation = request.url.path.removeprefix("/api/")
        calls.append(operation)
        if operation == "get-user":
            return httpx.Response(
                200,
                json={
                    "status": "ok",
                    "data": {
                        "owner": "gradus",
                        "id": "alice-id",
                        "name": "alice",
                        "isForbidden": False,
                        "isDeleted": False,
                    },
                },
            )
        if operation == "get-permissions":
            assert request.url.params["value"] == SUBJECT
            rows = [permission("marker", "system:exec-override", users=[SUBJECT])] if marker else []
            return httpx.Response(200, json={"status": "ok", "data": rows, "data2": len(rows)})
        assert operation == "batch-enforce"
        resource = json.loads(request.content)[0][1]
        assert resource in {"system:exec-enabled", "system:exec-default"}
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "data": [[enabled if resource == "system:exec-enabled" else False]],
            },
        )

    client = CasdoorClient(
        Config("http://casdoor.invalid", "gradus", "app", "client", "secret", MODEL),
        transport=httpx.MockTransport(respond),
    )
    selected = CasdoorBackend(client, account_reader=lambda _principal: "alice")
    principal = Principal("alice-id", "alice")
    monkeypatch.setattr(casdoor_adapters, "current_principal", lambda: principal)
    monkeypatch.setattr(
        casdoor_grants,
        "_writer",
        lambda: pytest.fail("runtime exec decisions must not open provisioning"),
    )
    try:
        assert casdoor_adapters.dispatch(
            selected, "deeptutor.multi_user.tool_access", "exec_override", (), {}
        ) == (True, expected)
        assert calls == ["get-user", "get-permissions", "batch-enforce", "batch-enforce"]
    finally:
        client.close()


def test_read_error_denies_without_unrestricted_projection(monkeypatch):
    server = GrantCasdoor()
    server.fail_reads = True
    monkeypatch.setattr(casdoor_grants, "_writer", lambda: writer(server))
    monkeypatch.setattr(casdoor_grants, "_account", lambda _uid: ("alice", {"role": "user"}))
    with pytest.raises(ProvisioningError):
        casdoor_grants.load_grant("alice-id")


def test_facade_turns_permission_read_errors_into_forbidden(monkeypatch):
    def fail(_user_id):
        raise ProvisioningError("read failed")

    monkeypatch.setattr(casdoor_grants, "load_grant", fail)
    with pytest.raises(Forbidden):
        casdoor_adapters.dispatch(
            object(),
            "deeptutor.multi_user.grants",
            "load_grant",
            ("alice-id",),
            {},
        )
