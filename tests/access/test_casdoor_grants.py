"""Casdoor grant projection and provisioning writes over an in-process fake."""

import asyncio
import base64
from copy import deepcopy
import json
import logging

import httpx
import pytest

from deeptutor.access import casdoor_adapters, casdoor_grants
from deeptutor.access.account import account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import CasdoorClient, Config
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import Forbidden, Principal, ResourceType
from deeptutor.access.provisioning import MigrationWriter, ProvisioningError
from deeptutor.api.routers import multi_user as multi_user_router
from deeptutor.tools.builtin import USER_TOGGLEABLE_TOOL_NAMES
from tests.access.grant_casdoor import MODEL, SUBJECT, grant, permission

GROUPS = ["gradus/user", "gradus/all-users", "gradus/default-standard", "gradus/standard-users"]


@pytest.fixture(autouse=True)
def isolated_grant_locks(mu_isolated_root, make_user):
    make_user("alice-id", username="alice")
    make_user("bob-id", username="bob")
    make_user("operator-id", username="operator", role="admin")
    from deeptutor.multi_user import paths

    root = paths.ADMIN_WORKSPACE_ROOT
    catalog = root / "user" / "settings" / "model_catalog.json"
    catalog.parent.mkdir(parents=True)
    profile = {
        "id": "profile",
        "name": "Synthetic",
        "models": [{"id": "model", "model": "synthetic"}],
    }
    catalog.write_text(
        json.dumps({"services": {"llm": {"profiles": [profile]}}}),
        encoding="utf-8",
    )
    kb = root / "knowledge_bases"
    kb.mkdir()
    (kb / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    name: {"path": name} for name in ("default-kb", "base", "kb", "library")
                }
            }
        ),
        encoding="utf-8",
    )
    for name in ("default-kb", "base", "kb", "library"):
        (kb / name).mkdir()
    for name in ("default-skill", "base", "extra"):
        skill = root / "user" / "workspace" / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Synthetic skill\n---\nSynthetic instructions.",
            encoding="utf-8",
        )


@pytest.fixture
def server(monkeypatch, isolated_grant_locks):
    from tests.casdoor_fake import install

    # Reuse the shared HTTP service without its legacy internal substitutions.
    with pytest.MonkeyPatch.context() as setup:
        client = install(setup)
        transport = client._sync._transport
    state = GrantServer(transport)
    original_sync = httpx.Client.__init__
    original_async = httpx.AsyncClient.__init__

    def sync_init(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(state)
        original_sync(self, *args, **kwargs)

    def async_init(self, *args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(state)
        original_async(self, *args, **kwargs)

    monkeypatch.setattr(httpx.Client, "__init__", sync_init)
    monkeypatch.setattr(httpx.AsyncClient, "__init__", async_init)
    for key, value in {
        "INTERNAL_URL": "http://casdoor.test",
        "ORGANIZATION": "gradus",
        "APPLICATION": "app",
        "CLIENT_ID": "reader",
        "CLIENT_SECRET": "synthetic-reader",
        "MODEL_ID": MODEL,
        "PROVISION_APPLICATION": "provisioning",
        "PROVISION_CLIENT_ID": "writer",
        "PROVISION_CLIENT_SECRET": "credential",
    }.items():
        monkeypatch.setenv("CASDOOR_" + key, value)
    state.seed([])
    yield state
    client.close()


class GrantServer:
    """HTTP fault injection around the shared in-memory Casdoor service."""

    def __init__(self, transport):
        self.transport = transport
        self.calls = []
        self.fail_reads = False
        self.failure = None
        self.injected = False
        self.snapshots = []
        self.runtime_only = False
        self.ignored_removal = None
        self.roles = []

    def read(self, operation, **params):
        return self.transport.handle_request(
            httpx.Request("GET", "http://casdoor.test/api/" + operation, params=params)
        ).json()

    @property
    def permissions(self):
        return self.read("get-permissions")["data"]

    @property
    def user(self):
        return self.read("get-user", userId="alice-id")["data"]

    def seed(self, rows):
        for operation, values in (
            ("delete-permission", self.permissions),
            ("add-permission", rows),
        ):
            for row in values:
                self.transport.handle_request(
                    httpx.Request("POST", "http://casdoor.test/api/" + operation, json=row)
                )
        self.calls.clear()
        self.snapshots.clear()

    def __call__(self, request):
        operation = request.url.path.removeprefix("/api/")
        self.calls.append((operation, dict(request.url.params)))
        if self.runtime_only:
            expected = "Basic " + base64.b64encode(b"reader:synthetic-reader").decode()
            assert request.headers["authorization"] == expected
        if self.fail_reads:
            if self.fail_reads == "timeout":
                raise httpx.ReadTimeout("synthetic timeout", request=request)
            return httpx.Response(503, json={"status": "error"})
        if operation == "get-roles":
            return httpx.Response(200, json={"status": "ok", "data": deepcopy(self.roles)})
        if operation == self.ignored_removal:
            row = json.loads(request.content)
            if operation != "delete-permission" or row["name"] == "allow":
                return httpx.Response(200, json={"status": "ok", "data": "Affected"})
        if operation == "get-permissions":
            params = request.url.params
            rows = self.read(
                operation, field=params.get("field", ""), value=params.get("value", "")
            )["data"]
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
        if operation in {"add-permission", "delete-permission"}:
            row = json.loads(request.content)
            if operation == "delete-permission":
                row = next(item for item in self.permissions if item["name"] == row["name"])
            if self.failure and not self.injected and self.failure(operation, row):
                self.injected = True
                return httpx.Response(503, json={"status": "error"})
        response = self.transport.handle_request(request)
        if operation in {"add-permission", "delete-permission"}:
            self.snapshots.append((self.injected, deepcopy(self.permissions)))
        return response


@pytest.mark.parametrize("operation", ["delete-permission", "update-permission", "update-role"])
def test_account_deletion_keeps_denials_if_casdoor_lies_about_removal(server, caplog, operation):
    allowed = permission(
        "allow",
        "tool:web_search",
        users=[SUBJECT, "gradus/bob"] if operation == "update-permission" else [SUBJECT],
    )
    denied = permission("deny", "tool:web_search", users=[SUBJECT], effect="Deny")
    server.seed([denied] if operation == "update-role" else [allowed, denied])
    if operation == "update-role":
        server.roles = [{"owner": "gradus", "name": "admin", "users": [SUBJECT, "gradus/operator"]}]
    before = deepcopy(server.permissions)
    roles_before = deepcopy(server.roles)
    server.ignored_removal = operation

    with pytest.raises(ProvisioningError, match="removal could not be verified") as caught:
        casdoor_grants._clear_account("alice-id", actor="operator-id")

    assert server.permissions == before
    assert server.roles == roles_before
    assert str(caught.value) == "Allow or role removal could not be verified"
    assert "allow permissions or roles of a deleted account remain" in caplog.text
    # A denial must really be deletable, or its survival would not prove the ordering.
    current = writer(server)
    try:
        current.delete_permission(denied, actor="operator-id")
    finally:
        current.close()
    assert all(row["name"] != "deny" for row in server.permissions)


def writer(server):
    config = Config(
        "http://casdoor.test", "gradus", "provisioning", "writer-id", "credential", MODEL
    )
    return MigrationWriter(config, transport=httpx.MockTransport(server))


def test_permission_read_filters_exact_subject_and_pages(server):
    rows = [
        permission("one", "tool:one", users=[SUBJECT]),
        permission("two", "tool:two", users=["gradus/alice-extra"]),
        permission("three", "tool:three", users=[SUBJECT]),
    ]
    server.seed(rows)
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


def test_default_grant_does_not_match_a_group_name_by_substring(server):
    server.seed(
        [
            permission(
                "lookalike-default",
                "tool:reason",
                groups=["gradus/all-users-archive"],
            )
        ]
    )

    loaded = casdoor_grants.load_default_grant()

    assert loaded["configured"] is False
    assert loaded["grant"]["enabled_tools"] == []


def test_default_grant_includes_permission_to_create_a_library(server):
    casdoor_grants.save_default_grant(grant(enabled_tools=[]), actor="operator-id")

    assert any(
        row["resources"] == ["system:create-knowledge-base"]
        and row["groups"] == ["gradus/all-users"]
        and row["actions"] == ["use"]
        for row in server.permissions
    )


def projection_rows():
    everyone = ["gradus/all-users"]
    defaults = ["gradus/default-standard"]
    return [
        permission("default-model", "model:admin%3Amodel%3Aprofile%2Fmodel", groups=everyone),
        permission("deleted-model", "model:admin%3Amodel%3Aprofile%2Fdeleted", groups=everyone),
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
        permission("tools", "system:tools-default", groups=defaults),
        permission("legacy-tool-wildcard", "tool:*", groups=defaults),
        permission("mcp", "mcp_tool:_shared%3Aread", groups=defaults),
        permission("exec-off", "system:exec-enabled", users=[SUBJECT], effect="Deny"),
        permission("wrong-model", "tool:ignored", users=[SUBJECT], model="other/model"),
        permission("disabled", "tool:ignored", users=[SUBJECT], isEnabled=False),
        permission("denied", "tool:ignored", users=[SUBJECT], effect="Deny"),
    ]


def test_projection_ignores_invalid_rows_and_preserves_defaults_and_markers(server):
    rows = projection_rows()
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


@pytest.mark.parametrize("invalid", [{"isEnabled": False}, {"model": "other/model"}])
def test_invalid_permission_cannot_enable_known_tool(server, invalid):
    row = permission("invalid", "tool:reason", users=[SUBJECT], **invalid)
    assert casdoor_grants.project([row], "alice-id")["enabled_tools"] == []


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
def test_projection_and_serialization_preserve_resource_ownership(kind, canonical, server):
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
def test_tools_default_requires_exact_wildcard_and_marker(resources, expected, server):
    rows = [
        permission(f"marker-{index}", resource, users=[SUBJECT])
        for index, resource in enumerate(resources)
    ]
    assert casdoor_grants.project(rows, "alice-id")["enabled_tools"] == expected


def test_project_matches_deny_override_enforce_for_tools_and_exec(server):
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
            rows, SUBJECT, "tool:" + name, "use", groups=("group:gradus/default-standard",)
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


def test_default_exec_allow_remains_inherited(server):
    rows = [permission("default-exec", "system:exec-enabled", groups=["gradus/default-standard"])]
    assert casdoor_grants.project(rows, "alice-id")["exec_enabled"] is None


def override_rows():
    everyone = {"groups": ["gradus/all-users"]}
    defaults = {"groups": ["gradus/default-standard"]}
    direct = {"users": [SUBJECT]}
    deny = {"users": [SUBJECT], "effect": "Deny"}
    return [
        permission("default-model", "model:admin%3Amodel%3Aprofile%2Fmodel", **everyone),
        permission("remove-model", "model:admin%3Amodel%3Aprofile%2Fmodel", **deny),
        permission(
            "default-kb", "knowledge_base:admin%3Akb%3Abase", actions=("read", "use"), **everyone
        ),
        permission(
            "remove-kb", "knowledge_base:admin%3Akb%3Abase", actions=("read", "use"), **deny
        ),
        permission(
            "default-skill", "skill:admin%3Askill%3Abase", actions=("read", "use"), **defaults
        ),
        permission("extra-skill", "skill:admin%3Askill%3Aextra", actions=("read", "use"), **direct),
        permission("default-mcp", "mcp_tool:_shared%3Asearch", **defaults),
        permission("remove-mcp", "mcp_tool:_shared%3Asearch", **deny),
        permission("extra-mcp", "mcp_tool:_shared%3Adirect", **direct),
    ]


def test_project_matches_deny_override_for_other_resource_types(server):
    rows = override_rows()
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


def test_deny_validation_rejects_shared_wildcard_system_and_admin_rows(server):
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


def test_default_round_trip_only_adds_personal_marker_and_preserves_shared_library(server):
    server.seed(
        [
            permission("default-tools", "system:tools-default", groups=["gradus/default-standard"]),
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
    assert server.user["groups"] == GROUPS


def test_individual_round_trip_keeps_explicit_permissions(server):
    server.seed(
        [
            permission("explicit-tool", "tool:brainstorm", users=[SUBJECT]),
            Permission(SUBJECT, "system:grant-personal", ("use",)).object(),
        ]
    )
    before = deepcopy(server.permissions)

    loaded = casdoor_grants.load_grant("alice-id")
    casdoor_grants.save_grant("alice-id", loaded, actor="admin-id")

    assert server.permissions == before
    assert not any(
        operation in {"add-permission", "delete-permission", "update-user"}
        for operation, _params in server.calls
    )


def test_write_emits_one_resource_per_permission_and_audit(server, caplog):
    server.seed([])
    target = grant(
        models={"llm": [{"profile_id": "profile", "model_ids": ["model"]}]},
        knowledge_bases=[{"resource_id": "admin:kb:kb"}],
        skills=[{"skill_id": "skill"}],
        enabled_tools=["brainstorm"],
        mcp_tools=[],
        exec_enabled=True,
    )
    with caplog.at_level(logging.INFO, logger="deeptutor.access.provisioning"):
        result = casdoor_grants.save_grant("alice-id", target, actor="admin-id")
    rows = server.permissions
    assert result == target
    assert len(rows) == 7
    assert rows[0]["resources"] == ["system:grant-personal"]
    assert all(len(value["resources"]) == 1 for value in rows)
    assert all(value["users"] == [SUBJECT] for value in rows)
    assert {row["resources"][0] for row in rows} == {
        "system:grant-personal",
        "model:admin%3Amodel%3Aprofile%2Fmodel",
        "knowledge_base:admin%3Akb%3Akb",
        "skill:admin%3Askill%3Askill",
        "tool:brainstorm",
        "system:exec-enabled",
        "system:exec-override",
    }
    assert server.user["groups"] == GROUPS
    operations = [operation for operation, _params in server.calls]
    assert "update-user" not in operations
    events = [record for record in caplog.records if record.name == "deeptutor.access.provisioning"]
    assert len(events) == 7
    assert all(
        event.args[0] == "admin-id"
        and event.args[3]
        and event.args[2] in {"gradus/" + row["name"] for row in rows}
        and "credential" not in event.getMessage()
        for event in events
    )


def test_failed_permission_write_keeps_exec_denied_without_logout(server):
    server.seed(
        [permission("default-exec-off", "system:exec-enabled", groups=["gradus/default-standard"])]
    )

    before_groups = server.user["groups"]
    server.failure = lambda operation, row: operation == "add-permission"
    with pytest.raises(ProvisioningError, match="HTTP failure"):
        casdoor_grants.save_grant(
            "alice-id",
            grant(enabled_tools=["brainstorm"], exec_enabled=False),
            actor="admin-id",
        )
    assert not any(
        operation in {"update-user", "delete-permission"} for operation, _ in server.calls
    )
    assert server.user["groups"] == before_groups
    assert casdoor_grants.load_grant("alice-id")["exec_enabled"] is False
    assert any(
        row["resources"] == ["system:exec-enabled"] and row["effect"] == "Deny"
        for row in server.permissions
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
    server, phase, method_name, effect
):
    defaults = [
        permission("default-wildcard", "tool:*", groups=["gradus/default-standard"]),
        permission(
            "default-tools-marker", "system:tools-default", groups=["gradus/default-standard"]
        ),
    ]
    old_model = permission("old-model", "model:admin%3Amodel%3Aprofile%2Fold", users=[SUBJECT])
    old_deny = permission("old-tool-deny", "tool:brainstorm", users=[SUBJECT], effect="Deny")
    server.seed([*defaults, old_model, old_deny])
    target = grant(
        models={"llm": [{"profile_id": "profile", "model_ids": ["new"]}]},
        enabled_tools=["brainstorm"],
    )
    old_rows = deepcopy(server.permissions)
    server.failure = lambda operation, row: (
        operation == method_name.replace("_", "-")
        and str(row.get("effect") or "").lower() == effect
        and row["resources"] != ["system:grant-personal"]
    )
    with pytest.raises(ProvisioningError, match="HTTP failure"):
        casdoor_grants.save_grant("alice-id", target, actor="admin-id")
    assert server.injected, phase
    assert_transition_safety(server, old_rows, phase)


def assert_transition_safety(server, old_rows, phase):
    universe = [
        *(("tool:" + name, "use") for name in USER_TOGGLEABLE_TOOL_NAMES),
        ("model:admin%3Amodel%3Aprofile%2Fold", "use"),
        ("model:admin%3Amodel%3Aprofile%2Fnew", "use"),
    ]
    for resource, action in universe:
        old_allowed = resource not in {"tool:brainstorm", "model:admin%3Amodel%3Aprofile%2Fnew"}
        new_allowed = resource in {"tool:brainstorm", "model:admin%3Amodel%3Aprofile%2Fnew"}
        assert remote_allows(old_rows, resource, action) is old_allowed
        for repairing, snapshot in server.snapshots:
            actual_allowed = remote_allows(snapshot, resource, action)
            assert not actual_allowed or old_allowed or new_allowed, (phase, resource)
            if not repairing and phase in {"deny", "remove_allow"}:
                assert not actual_allowed or old_allowed, (phase, resource)
            if repairing and phase in {"allow", "remove_deny"}:
                assert not actual_allowed or new_allowed, (phase, resource)
        assert remote_allows(server.permissions, resource, action) is new_allowed, (phase, resource)
    final = casdoor_grants.load_grant("alice-id")
    assert final["enabled_tools"] == ["brainstorm"]
    assert final["models"]["llm"] == [
        {
            "profile_id": "admin:model:profile",
            "model_ids": ["new"],
            "available": False,
        }
    ]


def remote_allows(rows, resource, action):
    from tests.access.test_casdoor import FakeCasdoor

    remote = FakeCasdoor.__new__(FakeCasdoor)
    remote.policies = {
        "permissions": rows,
        "memberships": [
            (SUBJECT, "group:gradus/all-users"),
            (SUBJECT, "group:gradus/default-standard"),
        ],
    }
    return remote.enforce([SUBJECT, resource, action])


def test_shared_permission_is_rejected_before_mutation(server):
    server.seed([permission("shared-tool", "tool:brainstorm", users=[SUBJECT, "gradus/bob"])])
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


def test_grant_writer_refuses_to_assign_an_administrator(server):
    before = deepcopy(server.permissions)

    with pytest.raises(ProvisioningError, match="administrators cannot receive grants"):
        casdoor_grants.save_grant(
            "operator-id",
            grant(enabled_tools=["brainstorm"]),
            actor="admin-id",
        )

    assert server.permissions == before
    assert not any(operation in {"add-permission", "delete-permission"} for operation, _ in server.calls)


def test_grant_save_rejects_a_changed_casdoor_account_identity(server, monkeypatch):
    from deeptutor.multi_user import identity

    real_lookup = identity.get_user_by_id

    def renamed(user_id):
        result = real_lookup(user_id)
        if user_id == "alice-id":
            return "different-name", result[1]
        return result

    monkeypatch.setattr(identity, "get_user_by_id", renamed)
    before = deepcopy(server.permissions)

    with pytest.raises(ProvisioningError, match="account identity mismatch"):
        casdoor_grants.save_grant(
            "alice-id",
            grant(enabled_tools=["brainstorm"]),
            actor="admin-id",
        )

    assert server.permissions == before
    assert not any(operation in {"add-permission", "delete-permission"} for operation, _ in server.calls)


def test_permission_deletion_audit_keeps_the_calling_actor(server, caplog):
    row = permission("remove-me", "tool:reason", users=[SUBJECT])
    server.seed([row])
    selected = writer(server)
    try:
        with caplog.at_level(logging.INFO, logger="deeptutor.access.provisioning"):
            selected.delete_permission(row, actor="operator-id")
    finally:
        selected.close()

    assert all(item["name"] != "remove-me" for item in server.permissions)
    event = next(
        record for record in caplog.records if "operation=delete-permission" in record.message
    )
    assert event.args[0] == "operator-id"
    assert event.args[1] == "delete-permission"
    assert event.args[2] == "gradus/remove-me"


def test_unconfirmed_permission_write_raises_and_is_audited(server, monkeypatch):
    selected = writer(server)
    monkeypatch.setattr(selected, "_request", lambda *_args, **_kwargs: None)

    try:
        with pytest.raises(ProvisioningError, match="unconfirmed permission write") as caught:
            selected.add_permission(
                permission("unconfirmed", "tool:reason", users=[SUBJECT]),
                actor="operator-id",
            )
    finally:
        selected.close()

    assert caught.value.category == "uncertain_write"
    assert selected.audit[0]["actor"] == "operator-id"
    assert selected.audit[0]["outcome"] == "uncertain_write"


async def editor_route(endpoint, user_id="alice-id"):
    principal = Principal("operator-id", "Local Admin")
    endpoints = multi_user_router.DefaultGrantEndpoints(multi_user_router.APIRouter())
    if endpoint == "get":
        return await multi_user_router.get_user_grants(user_id, principal)
    if endpoint == "delete":
        return await endpoints.reset_user_grant(user_id, principal)
    if endpoint == "get-default":
        return await endpoints.get_default_grant(principal)
    payload = multi_user_router.GrantPayload(grant=grant(enabled_tools=["brainstorm"]))
    if endpoint == "put-default":
        return await endpoints.put_default_grant(payload, principal)
    return await multi_user_router.put_user_grants(user_id, payload, principal)


@pytest.mark.parametrize("endpoint", ["get", "put", "delete", "get-default", "put-default"])
@pytest.mark.parametrize("failure", [False, "http", "timeout"])
def test_grant_editor_checks_live_casdoor_management_before_provisioning(server, endpoint, failure):
    server.seed([permission("existing", "tool:reason", users=[SUBJECT])])
    before = deepcopy(server.permissions)
    server.fail_reads = failure
    with pytest.raises(multi_user_router.HTTPException) as error:
        asyncio.run(editor_route(endpoint))
    assert error.value.status_code == 403
    assert error.value.detail == "Casdoor management authorization denied"
    assert server.permissions == before
    assert server.user["groups"] == GROUPS


@pytest.mark.parametrize("endpoint", ["get", "put", "delete"])
@pytest.mark.parametrize("user_id", ["no-such-id", "operator-id"])
def test_refusal_does_not_tell_which_accounts_exist(server, endpoint, user_id):
    with pytest.raises(multi_user_router.HTTPException) as error:
        asyncio.run(editor_route(endpoint, user_id))
    assert error.value.status_code == 403
    assert error.value.detail == "Casdoor management authorization denied"


def test_grant_route_rejects_an_administrator_after_editor_authorization(server):
    management = permission("editor", "system:*", users=["gradus/operator"], actions=("manage",))
    server.seed([management])

    with pytest.raises(multi_user_router.HTTPException) as error:
        asyncio.run(editor_route("put", user_id="operator-id"))

    assert error.value.status_code == 403
    assert error.value.detail == (
        "Admin users use the main workspace and cannot receive assignments."
    )
    assert server.permissions == [management]
    assert not any(operation in {"add-permission", "delete-permission"} for operation, _ in server.calls)


@pytest.mark.parametrize("endpoint", ["get", "put", "delete", "get-default", "put-default"])
def test_authorized_editor_receives_persisted_grant(server, endpoint):
    management = permission("editor", "system:*", users=["gradus/operator"], actions=("manage",))
    server.seed([management])
    with account_context("operator-id"):
        response = asyncio.run(editor_route(endpoint))
    assert response["grant"]["user_id"] == (
        "__default__" if endpoint.endswith("default") else "alice-id"
    )
    assert response["grant"]["enabled_tools"] == (
        ["brainstorm"] if endpoint in {"put", "put-default"} else []
    )
    assert management in server.permissions
    if endpoint in {"put", "put-default"}:
        assert any(row["resources"] == ["tool:brainstorm"] for row in server.permissions)
    elif endpoint in {"get", "delete"}:
        assert response["uses_default_grant"] is True
        assert server.permissions == [management]
    else:
        assert response["configured"] is False


def test_grant_route_records_the_admin_action(server):
    from deeptutor.multi_user import audit

    server.seed(
        [permission("editor", "system:*", users=["gradus/operator"], actions=("manage",))]
    )
    with account_context("operator-id"):
        response = asyncio.run(editor_route("put"))

    rows = [json.loads(line) for line in audit._audit_file().read_text().splitlines()]
    event = next(row for row in rows if row["action"] == "grant_set")
    assert response["grant"]["enabled_tools"] == ["brainstorm"]
    assert event["actor_id"] == "operator-id"
    assert event["target_user_id"] == "alice-id"


def test_replacing_and_resetting_grants_preserves_other_accounts_and_libraries(server):
    management = permission("editor", "system:*", users=["gradus/operator"], actions=("manage",))
    other = permission(
        "bob-library",
        "knowledge_base:admin%3Akb%3Alibrary",
        users=["gradus/bob"],
        actions=("read", "use"),
    )
    server.seed([management, other])
    principal = Principal("operator-id", "Operator")
    with account_context("operator-id"):
        for name in ("kb", "base"):
            target = grant(knowledge_bases=[{"resource_id": "admin:kb:" + name}])
            response = asyncio.run(
                multi_user_router.put_user_grants(
                    "alice-id", multi_user_router.GrantPayload(grant=target), principal
                )
            )
            assert response == {"grant": target}
            loaded = asyncio.run(editor_route("get"))
            assert loaded["grant"]["knowledge_bases"] == target["knowledge_bases"]
            assert loaded["uses_default_grant"] is False
            assert other in server.permissions
            assigned = [row for row in server.permissions if row.get("users") == [SUBJECT]]
            assert {tuple(row["resources"]) for row in assigned} == {
                ("system:grant-personal",),
                ("knowledge_base:admin%3Akb%3A" + name,),
            }
        response = asyncio.run(editor_route("delete"))
    assert response["uses_default_grant"] is True
    assert response["grant"]["knowledge_bases"] == []
    assert server.permissions == [management, other]


def test_resetting_one_account_keeps_what_everyone_gets(server):
    management = permission("editor", "system:*", users=["gradus/operator"], actions=("manage",))
    default = permission("default-tool", "tool:reason", groups=["gradus/default-standard"])
    server.seed([management, default])
    with account_context("operator-id"):
        asyncio.run(editor_route("put"))
        assert len(server.permissions) > 2
        asyncio.run(editor_route("delete"))
    assert server.permissions == [management, default]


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
    server, enabled, marker, expected
):
    rows = []
    if marker:
        rows.append(permission("marker", "system:exec-override", users=[SUBJECT]))
    if enabled:
        rows.append(permission("exec", "system:exec-enabled", users=[SUBJECT]))
    server.seed(rows)
    server.runtime_only = True
    client = CasdoorClient.from_env()
    selected = CasdoorBackend(client)
    try:
        with account_context("alice-id"):
            assert casdoor_adapters.dispatch(
                selected, "deeptutor.multi_user.tool_access", "exec_override", (), {}
            ) == (True, expected)
        assert server.permissions == rows
        assert not any(
            operation in {"add-permission", "delete-permission", "update-user"}
            for operation, _ in server.calls
        )
    finally:
        client.close()


def test_an_account_without_its_own_setting_may_run_code_when_everyone_may(server):
    everyone = ["gradus/default-standard"]
    server.seed(
        [
            permission("default", "system:exec-default", groups=everyone),
            permission("exec", "system:exec-enabled", groups=everyone),
        ]
    )
    client = CasdoorClient.from_env()
    try:
        with account_context("alice-id"):
            decision = casdoor_adapters.dispatch(
                CasdoorBackend(client), "deeptutor.multi_user.tool_access", "exec_override", (), {}
            )
    finally:
        client.close()
    assert decision == (True, True)


@pytest.mark.parametrize("failure", ["http", "timeout"])
def test_read_error_denies_without_unrestricted_projection(server, failure):
    server.seed([])
    server.fail_reads = failure
    with pytest.raises(ProvisioningError, match="Casdoor provisioning"):
        casdoor_grants.load_grant("alice-id")
    assert server.permissions == []


@pytest.mark.parametrize("failure", ["http", "timeout"])
def test_facade_turns_permission_read_errors_into_forbidden(server, failure):
    server.fail_reads = failure
    with pytest.raises(Forbidden, match="Grant configuration unavailable"):
        casdoor_adapters.dispatch(
            object(),
            "deeptutor.multi_user.grants",
            "load_grant",
            ("alice-id",),
            {},
        )
