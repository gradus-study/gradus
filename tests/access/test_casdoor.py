"""Casdoor parity and denial over a real offline HTTP boundary."""

import asyncio
from contextvars import ContextVar
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from deeptutor.access.account import Principal
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import BoundedReads, CasdoorClient, Config, Deadline, Denied
from deeptutor.access.casdoor_resources import OwnerPlan
from deeptutor.access.casdoor_translation import casdoor_name, encode, translate
from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType
from tests.access.casdoor_fixtures import policy_set


def synthetic_catalog():
    accounts = [
        {"id": "a", "username": "operator", "role": "admin"},
        {"id": "d", "username": "default", "role": "user"},
        {"id": "l", "username": "learner", "role": "user"},
        {"id": "p", "username": "personal", "role": "user"},
        {"id": "r", "username": "restricted", "role": "user"},
        {"id": "e", "username": "empty", "role": "user"},
        {"id": "cjk", "username": "小祥", "role": "user"},
        {"id": "disabled", "username": "disabled", "role": "user", "disabled": True},
    ]
    libraries = [
        {"id": "admin:kb:visible", "visible": True, "connected": False, "type": "book"},
        {"id": "admin:kb:hidden", "visible": False, "connected": False, "type": "book"},
        {"id": "admin:kb:connected", "visible": True, "connected": True, "type": "book"},
    ]
    resources = [
        {"type": "knowledge_base", "id": row["id"], "canonical_id": row["id"]} for row in libraries
    ]
    resources += [
        {
            "type": "mcp_tool",
            "id": "mcp_demo_read",
            "canonical_id": "_shared:mcp_demo_read",
            "actions": ["use"],
        }
    ]
    requests = []
    for account in accounts:
        for kind, ids, actions in [
            ("tool", ["brainstorm", "web_search", "*"], ["use"]),
            ("system", ["*"], ["manage"]),
            ("knowledge_base", [row["id"] for row in libraries], ["read", "use", "write"]),
            ("mcp_tool", ["mcp_demo_read"], ["use"]),
        ]:
            for rid in ids:
                for action in actions:
                    requests.append(
                        {"user_id": account["id"], "type": kind, "id": rid, "action": action}
                    )
    return {
        "accounts": accounts,
        "default_grant": {"enabled_tools": None, "mcp_tools": None, "exec_enabled": None},
        "personal_grants": {
            "p": {
                "enabled_tools": ["brainstorm"],
                "mcp_tools": ["mcp_demo_read"],
                "exec_enabled": True,
                "knowledge_bases": [{"resource_id": "admin:kb:hidden"}],
            },
            "r": {},
            "e": {},
            "cjk": {"enabled_tools": [], "mcp_tools": [], "exec_enabled": False},
        },
        "libraries": libraries,
        "resources": resources,
        "requests": requests,
        "references": {
            "knowledge_base": {"admin:kb:hidden": "admin:kb:hidden"},
            "mcp_tool": {"mcp_demo_read": "_shared:mcp_demo_read"},
        },
    }


class FakeCasdoor:
    def __init__(self, catalog):
        self.catalog = catalog
        self.policies = policy_set(catalog)
        self.calls = []
        self.reply = None
        self.delay = 0

    def enforce(self, request, model_id="gradus/model-gradus"):
        subject, obj, action = request
        reachable = {subject}
        while True:
            updated = reachable | {
                group for member, group in self.policies["memberships"] if member in reachable
            }
            if updated == reachable:
                break
            reachable = updated
        allowed = False
        for permission in self.policies["permissions"]:
            if permission.get("model") != model_id or permission.get("isEnabled") is not True:
                continue
            subjects = set(permission.get("users", []) + permission.get("roles", []))
            subjects |= {"group:" + group for group in permission.get("groups", [])}
            matches = any(
                obj.startswith(pattern.split("*", 1)[0]) if "*" in pattern else obj == pattern
                for pattern in permission.get("resources", [])
            )
            if subjects & reachable and matches and action in permission.get("actions", []):
                if permission.get("effect") == "Deny":
                    return False
                allowed = True
        return allowed


def test_enforce_checks_every_resource_enabled_state_and_requested_model(server):
    subject = "gradus/learner"
    server.policies["permissions"] = [
        {
            "users": [subject],
            "resources": ["tool:unrelated", "tool:allowed"],
            "actions": ["use"],
            "effect": "Allow",
            "isEnabled": True,
            "model": "gradus/model-gradus",
        },
        {
            "users": [subject],
            "resources": ["tool:disabled"],
            "actions": ["use"],
            "effect": "Allow",
            "isEnabled": False,
            "model": "gradus/model-gradus",
        },
        {
            "users": [subject],
            "resources": ["tool:wrong-model"],
            "actions": ["use"],
            "effect": "Allow",
            "isEnabled": True,
            "model": "gradus/another-model",
        },
    ]

    assert server.enforce([subject, "tool:allowed", "use"]) is True
    assert server.enforce([subject, "tool:disabled", "use"]) is False
    assert server.enforce([subject, "tool:wrong-model", "use"]) is False
    assert server.enforce(
        [subject, "tool:wrong-model", "use"], model_id="gradus/another-model"
    ) is True


@pytest.fixture
def server(monkeypatch):
    async def local_read(deadline, function, *args):
        deadline.remaining()
        return function(*args)

    monkeypatch.setattr("deeptutor.access.casdoor_backend.LOCAL_READS.arun", local_read)
    state = FakeCasdoor(synthetic_catalog())
    state.url = "http://casdoor.test"

    def respond(request):
        operation = request.url.path.removeprefix("/api/")
        params = request.url.params
        if operation == "get-user":
            uid = params["userId"]
            state.calls.append((operation, uid))
            row = next((r for r in state.catalog["accounts"] if r["id"] == uid), None)
            data = None if row is None else {
                "id": uid, "owner": "gradus", "name": casdoor_name(uid, row["username"]),
                "isForbidden": row.get("disabled", False),
                "isDeleted": row.get("deleted", False),
            }
        elif operation == "get-permissions":
            rows = [
                r for r in state.policies["permissions"]
                if any(params["value"] in item for item in r.get(params["field"]) or [])
            ]
            page, size = int(params["p"]), int(params["pageSize"])
            return httpx.Response(200, json={
                "status": "ok", "data": rows[(page - 1) * size:page * size],
                "data2": len(rows),
            })
        else:
            body = json.loads(request.content)
            state.calls.append((operation, body))
            if state.delay:
                raise httpx.ReadTimeout("synthetic unavailable Casdoor")
            if state.reply is not None:
                return httpx.Response(200, json=state.reply)
            data = (
                [state.enforce(body, params.get("modelId", ""))] if operation == "enforce"
                else [[state.enforce(row, params.get("modelId", "")) for row in body]]
            )
        return httpx.Response(200, json={"status": "ok", "data": data})

    state.transport = httpx.MockTransport(respond)
    return state


@pytest.fixture
def client(server):
    selected = CasdoorClient(
        Config(server.url, "gradus", "app", "test-id", "test-secret", "gradus/model-gradus"),
        transport=server.transport, async_transport=server.transport,
    )
    yield selected
    selected.close()


def backend(client, owner=None):
    return CasdoorBackend(
        client,
        account_reader=lambda p: {"a": "operator", "d": "default"}[p.user_id],
        owner_resolver=owner or (lambda *_: OwnerPlan("owned", owned=True)),
    )


class AlwaysAllowCasdoor:
    def __init__(self, user_id, username):
        from types import SimpleNamespace

        self.config = SimpleNamespace(organization="gradus")
        self.user_id = user_id
        self.username = username
        self.calls = []

    def call(self, operation, value, _deadline):
        self.calls.append(operation)
        if operation == "get-user":
            return {
                "id": self.user_id,
                "owner": "gradus",
                "name": casdoor_name(self.user_id, self.username),
                "isForbidden": False,
                "isDeleted": False,
            }
        if operation == "enforce":
            return [True]
        raise AssertionError(operation)

    @staticmethod
    def decisions(data, count, *, batch):
        return CasdoorClient.decisions(data, count, batch=batch)






@pytest.mark.parametrize("data", [None, [], [True, False], ["true"], [1], [[True]], {}])
def test_enforce_shape_failure_revokes_allow(server, client, data):
    selected = backend(client)
    request = Resource(ResourceType.tool, "brainstorm")
    assert selected.check(Principal("d", ""), Action.use, request).allowed
    server.reply = {"status": "ok", "data": data}
    assert not selected.check(Principal("d", ""), Action.use, request).allowed
    with pytest.raises(Forbidden):
        selected.require(Principal("d", ""), Action.use, request)


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "error", "data": [[True] * 3]},
        {"status": "ok", "data": []},
        {"status": "ok", "data": [[True] * 3, [True] * 3]},
        {"status": "ok", "data": [[True, True]]},
        {"status": "ok", "data": [[True, True, 1]]},
        {"status": "ok", "data": [True]},
        {"status": "ok", "data": None},
    ],
)
def test_batch_failure_denies_whole_listing(server, client, payload):
    selected = backend(client)
    server.reply = payload
    assert selected.list_visible(Principal("d", ""), ResourceType.tool) == frozenset()


def test_own_scope_no_enforcement_and_disabled_account_denies(server, client):
    selected = backend(client)
    resource = Resource(ResourceType.skill, "own")
    assert selected.check(Principal("d", ""), Action.read, resource).allowed
    assert [operation for operation, _ in server.calls] == ["get-user"]
    next(row for row in server.catalog["accounts"] if row["id"] == "d")["disabled"] = True
    assert not selected.check(Principal("d", ""), Action.read, resource).allowed


@pytest.mark.parametrize(
    ("user_id", "username", "account", "expected_reason"),
    [
        ("disabled", "learner", {"disabled": True}, "account_disabled"),
        ("missing", None, None, "account_unknown"),
        (
            "admin-disabled",
            "operator",
            {"role": "admin", "disabled": True},
            "account_disabled",
        ),
    ],
)
def test_local_enabled_state_denies_before_casdoor_allow(
    monkeypatch,
    caplog,
    user_id,
    username,
    account,
    expected_reason,
):
    from deeptutor.multi_user import identity

    monkeypatch.setattr(
        identity,
        "get_user_by_id",
        lambda requested: (
            (username, account) if requested == user_id and account is not None else None
        ),
    )
    caplog.set_level("INFO", logger="deeptutor.access.casdoor_backend")
    fake = AlwaysAllowCasdoor(user_id, username or "missing")
    selected = CasdoorBackend(fake)
    decision = selected.check(
        Principal(user_id, ""),
        Action.use,
        Resource(ResourceType.tool, "brainstorm"),
    )

    assert not decision.allowed
    assert fake.calls == []
    assert f"category={expected_reason}" in caplog.text
    assert username is None or username not in caplog.text


def test_deleted_account_denies_before_casdoor_allow(
    mu_isolated_root,
    seed_user,
    caplog,
    monkeypatch,
):
    from deeptutor.multi_user import identity

    account = seed_user("deleted-local")
    monkeypatch.setattr("deeptutor.access.provisioning.forbid_account", lambda *a, **kw: None)
    assert identity.delete_user("deleted-local")
    fake = AlwaysAllowCasdoor(account["id"], "deleted-local")
    caplog.set_level("INFO", logger="deeptutor.access.casdoor_backend")

    decision = CasdoorBackend(fake).check(
        Principal(account["id"], ""),
        Action.use,
        Resource(ResourceType.tool, "brainstorm"),
    )

    assert not decision.allowed
    assert fake.calls == []
    assert "category=account_unknown" in caplog.text


def test_enabled_account_reaches_allowing_enforcer(monkeypatch):
    from deeptutor.multi_user import identity

    monkeypatch.setattr(
        identity,
        "get_user_by_id",
        lambda user_id: ("default", {"disabled": False}) if user_id == "d" else None,
    )
    fake = AlwaysAllowCasdoor("d", "default")

    decision = CasdoorBackend(fake).check(
        Principal("d", ""),
        Action.use,
        Resource(ResourceType.tool, "brainstorm"),
    )

    assert decision.allowed
    assert fake.calls == ["get-user", "enforce"]


def test_account_disable_takes_effect_on_next_casdoor_check(mu_isolated_root, seed_user):
    from deeptutor.multi_user import identity

    account = seed_user("freshness-user")
    fake = AlwaysAllowCasdoor(account["id"], "freshness-user")
    selected = CasdoorBackend(fake)
    principal = Principal(account["id"], "")
    resource = Resource(ResourceType.tool, "brainstorm")

    assert selected.check(principal, Action.use, resource).allowed
    users = identity.load_users()
    users["freshness-user"]["disabled"] = True
    identity._write_users(users)

    assert not selected.check(principal, Action.use, resource).allowed
    assert fake.calls == ["get-user", "enforce"]


def test_admin_requires_explicit_role_policy(server, client):
    selected = backend(client)
    assert selected.check(
        Principal("a", ""), Action.manage, Resource(ResourceType.system, "*")
    ).allowed
    server.policies["memberships"] = []
    assert not selected.check(
        Principal("a", ""), Action.manage, Resource(ResourceType.system, "*")
    ).allowed


@pytest.mark.parametrize("name", ["admin", "user", "Admin", "USER"])
def test_reserved_subject_denies_before_remote_or_owned_access(server, client, monkeypatch, name):
    monkeypatch.setattr(
        "deeptutor.multi_user.identity.get_user_by_id",
        lambda _: (name, {"disabled": False}),
    )
    selected = CasdoorBackend(client, owner_resolver=lambda *_: OwnerPlan("own", owned=True))
    principal = Principal("d", "")
    own = Resource(ResourceType.skill, "own")
    assert not selected.check(principal, Action.read, own).allowed
    assert not selected.check(principal, Action.manage, Resource(ResourceType.system, "*")).allowed
    with pytest.raises(Forbidden):
        selected.require(principal, Action.read, own)
    assert selected.list_visible(principal, ResourceType.tool) == frozenset()
    assert selected.exec_override(principal) is False

    async def awaited():
        assert not (await selected.acheck(principal, Action.read, own)).allowed
        with pytest.raises(Forbidden):
            await selected.arequire(principal, Action.read, own)
        assert await selected.alist_visible(principal, ResourceType.tool) == frozenset()

    asyncio.run(awaited())
    assert server.calls == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("username", "renamed"),
        ("deleted", True),
        ("disabled", True),
    ],
)
def test_fresh_account_state_rejects_rename_delete_disable(server, client, field, value):
    selected = backend(client)
    principal = Principal("d", "")
    resource = Resource(ResourceType.skill, "own")
    assert selected.check(principal, Action.read, resource).allowed
    next(row for row in server.catalog["accounts"] if row["id"] == "d")[field] = value
    assert not selected.check(principal, Action.read, resource).allowed
    assert all(operation == "get-user" for operation, _ in server.calls)


def test_missing_identity_and_invalid_configuration_deny_without_fallback(monkeypatch):
    from deeptutor.access import entry

    principal = Principal("d", "")
    resource = Resource(ResourceType.tool, "brainstorm")
    assert not entry.check(principal, Action.use, resource).allowed
    assert entry.list_visible(principal, ResourceType.tool) == frozenset()
    with pytest.raises(Forbidden):
        entry.require(principal, Action.use, resource)
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", None)
    assert not entry.check(None, Action.use, resource).allowed


def test_invalid_exec_projection_and_literal_wildcards(server, client):
    selected = backend(client)
    server.reply = {"status": "ok", "data": [[False, True]]}
    assert selected.exec_override(Principal("d", "")) is False
    server.reply = None
    assert not selected.check(
        Principal("d", ""),
        Action.use,
        Resource(ResourceType.tool, "exec"),
    ).allowed
    assert encode(ResourceType.skill, "*") != encode(ResourceType.skill, "*", whole_type=True)


def test_default_model_changes_do_not_materialize_personal_assignments():
    accounts = synthetic_catalog()["accounts"]
    default = {"models": {"llm": [{"profile_id": "team", "model_ids": ["one"]}]}}
    references = {"model": {"team/one": "admin:model:team/one", "team/two": "admin:model:team/two"}}
    before = translate(accounts, default, {}, references=references)
    default["models"]["llm"][0]["model_ids"] = ["two"]
    after = translate(accounts, default, {}, references=references)
    assert before.memberships == after.memberships
    changed = set(before.permissions) ^ set(after.permissions)
    assert len(changed) == 2
    assert all(row.subject == "group:gradus/all-users" for row in changed)
    assert ("gradus/learner", "group:gradus/all-users") in after.memberships
    assert ("gradus/personal", "group:gradus/all-users") in after.memberships
    assert not any(row.subject == "gradus/personal" for row in after.permissions)


def test_native_async_and_sync_event_loop_denial(server, client):
    async def run():
        selected = backend(client)
        principal = Principal("d", "")
        request = Resource(ResourceType.tool, "brainstorm")
        assert not selected.check(principal, Action.use, request).allowed
        assert server.calls == []
        assert (await selected.acheck(principal, Action.use, request)).allowed
        await selected.arequire(principal, Action.use, request)
        assert "brainstorm" in await selected.alist_visible(principal, ResourceType.tool)
        assert len(client._async) == 1
        server.reply = {"status": "error", "data": [True]}
        assert not (await selected.acheck(principal, Action.use, request)).allowed
        with pytest.raises(Forbidden):
            await selected.arequire(principal, Action.use, request)
        await client.aclose()

    asyncio.run(run())


def test_timeout_has_no_stale_allow(server, client):
    selected = backend(client)
    request = Resource(ResourceType.tool, "brainstorm")
    server.delay = 1.2
    started = time.monotonic()
    assert not selected.check(Principal("d", ""), Action.use, request).allowed
    assert time.monotonic() - started < 1.6
    server.delay = 0
    assert selected.check(Principal("d", ""), Action.use, request).allowed


def test_bounded_local_executor_propagates_context_and_denies_saturation(monkeypatch):
    monkeypatch.setattr("deeptutor.access.casdoor_client.SLOT_WAIT_SECONDS", 0.05)
    reads = BoundedReads(1)
    scope = ContextVar("test_scope", default="missing")
    scope.set("owner")
    assert reads.run(Deadline(), scope.get) == "owner"
    release = threading.Event()
    assert reads.slots.acquire(blocking=False)
    first = reads.submit(release.wait)
    try:
        with pytest.raises(Denied, match="saturated"):
            reads.run(Deadline(), lambda: True)
    finally:
        release.set()
        first.result()
        reads.executor.shutdown()


def test_translation_examples_determinism_and_scope():
    catalog = synthetic_catalog()
    result = translate(
        catalog["accounts"],
        catalog["default_grant"],
        catalog["personal_grants"],
        libraries=catalog["libraries"],
        references=catalog["references"],
    )
    again = translate(
        reversed(catalog["accounts"]),
        catalog["default_grant"],
        catalog["personal_grants"],
        libraries=reversed(catalog["libraries"]),
        references=catalog["references"],
    )
    assert result == again
    memberships = set(result.memberships)
    assert ("gradus/learner", "group:gradus/default-standard") in memberships
    assert ("gradus/personal", "group:gradus/all-users") in memberships
    assert ("gradus/personal", "group:gradus/default-standard") in memberships
    assert ("gradus/personal", "group:gradus/personal-grants") not in memberships
    assert not any(
        member == "gradus/operator" and group.startswith("group:") for member, group in memberships
    )
    rows = {row[:4] for permission in result.permissions for row in permission.rows()}
    assert ("group:gradus/default-standard", "tool:*", "use", "allow") in rows
    assert ("group:gradus/default-standard", "system:tools-default", "use", "allow") in rows
    assert ("gradus/personal", "tool:web_search", "use", "deny") in rows
    assert (
        "group:gradus/standard-users",
        "knowledge_base:admin%3Akb%3Avisible",
        "read",
        "allow",
    ) in rows
    assert not any(
        sub == "group:gradus/standard-users" and "hidden" in obj for sub, obj, _, _ in rows
    )
    assert casdoor_name("cjk", "小祥").startswith("u-")
    assert casdoor_name("same", "CaseSensitive") == "CaseSensitive"
    assert encode(ResourceType.skill, "a:b/c*%\n") == "skill:a%3Ab%2Fc%2A%25%0A"


def test_translation_preserves_inherited_exec_when_personal_exec_is_null():
    catalog = synthetic_catalog()
    default = json.loads(json.dumps(catalog["default_grant"]))
    personal = json.loads(json.dumps(catalog["personal_grants"]))
    default["exec_enabled"] = True
    personal["p"]["exec_enabled"] = None
    result = translate(
        catalog["accounts"],
        default,
        personal,
        libraries=catalog["libraries"],
        references=catalog["references"],
    )
    direct_exec = [
        row
        for permission in result.permissions
        for row in permission.rows()
        if row[0] == "gradus/personal" and row[1] == "system:exec-enabled"
    ]
    assert direct_exec == []
    assert all(len(permission.object()["resources"]) == 1 for permission in result.permissions)
    assert all(len(row) == 6 for permission in result.permissions for row in permission.rows())


@pytest.mark.parametrize(
    "accounts",
    [
        [{"id": "1", "username": "admin"}],
        [{"id": "1", "username": "user"}],
        [{"id": "1", "username": "same"}, {"id": "2", "username": "same"}],
        [{"id": "1", "username": "one", "role": "unknown"}],
    ],
)
def test_invalid_mappings_abort(accounts):
    with pytest.raises(ValueError):
        translate(accounts, {}, {})


def test_transport_never_writes_and_rejects_http_errors():
    def respond(request):
        return httpx.Response(503, json={"status": "ok", "data": [True]})

    client = CasdoorClient(
        Config("http://offline", "gradus", "app", "id", "secret", "gradus/model-gradus"),
        transport=httpx.MockTransport(respond),
    )
    try:
        with pytest.raises(Denied, match="unsupported_rpc"):
            client.call("add-user", {}, Deadline())
        with pytest.raises(Denied, match="http_error"):
            client.call("enforce", [], Deadline())
        assert "secret" not in repr(client.config)
    finally:
        client.close()
