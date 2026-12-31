"""Storage isolation and facade routing with the offline Casdoor HTTP server."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import contextvars
import json
from pathlib import Path
import sqlite3
import threading

from anyio.from_thread import start_blocking_portal
import pytest

from deeptutor.access import entry, tools
from deeptutor.access.account import Principal, account_context
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import Denied
from deeptutor.access.casdoor_resources import child, file_resource, listing_candidates, resolve
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType
from deeptutor.services.mcp.config import load_mcp_config, mcp_config_path
from deeptutor.services.mcp.manager import SHARED_OWNER
from deeptutor.services.mcp.user_config import USER_MCP_DIRNAME, user_mcp_path
from tests.access.casdoor_owners_support import (
    MANIFESTS,
    McpServers,
    answer_mcp_requests,
    audit_records,
    break_catalog,
    build_owner_files,
    client_with_wrong_batches,
    model_profile,
    store_private_and_shared,
    write_libraries,
    write_manifest,
    write_models,
)
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server


@pytest.fixture
def owner_files(mu_isolated_root, make_user):
    return build_owner_files(mu_isolated_root, make_user)


def native_backend(client):
    """The server's own checks, over the stored accounts and the offline permission service."""
    return CasdoorBackend(client)


@pytest.fixture
def mcp_servers(owner_files, monkeypatch):
    """MCP servers for the stored accounts; none is configured yet."""
    with start_blocking_portal() as portal:
        servers = McpServers(portal)
        answer_mcp_requests(servers, monkeypatch)
        yield servers
        servers.disconnect()


@pytest.mark.parametrize(
    "kind,rid,action",
    [
        (ResourceType.knowledge_base, "own", Action.write),
        (ResourceType.skill, "mine", Action.read),
        (ResourceType.persona, "mine", Action.write),
        (ResourceType.session, "same", Action.use),
    ],
)
def test_actual_owned_checks_do_not_enforce(owner_files, server, client, kind, rid, action):
    selected = native_backend(client)
    before = {file: file.read_bytes() for file in owner_files.rglob("*") if file.is_file()}
    assert selected.check(Principal("d", ""), action, Resource(kind, rid)).allowed
    assert [operation for operation, _ in server.calls] == ["get-user"]
    after = {file: file.read_bytes() for file in owner_files.rglob("*") if file.is_file()}
    assert before == after
    assert not selected.check(
        Principal("d", ""),
        action,
        Resource(kind, "../p/" + rid),
    ).allowed


def test_shared_kb_assignment_and_admin_mutation(owner_files, server, client):
    selected = native_backend(client)
    principal = Principal("d", "")
    assert selected.check(
        principal, Action.read, Resource(ResourceType.knowledge_base, "visible")
    ).allowed
    assert not selected.check(
        principal, Action.read, Resource(ResourceType.knowledge_base, "hidden")
    ).allowed
    assert not selected.check(
        principal, Action.write, Resource(ResourceType.knowledge_base, "visible")
    ).allowed
    # A shared-library write grant permits adding material, independently of ownership.
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.knowledge_base, "admin:kb:visible"),
            ("write",),
        ).object()
    )
    assert selected.check(
        principal, Action.write, Resource(ResourceType.knowledge_base, "visible")
    ).allowed
    assert selected.check(
        Principal("a", ""), Action.write, Resource(ResourceType.knowledge_base, "visible")
    ).allowed
    value = selected.resolve(
        principal, Action.use, Resource(ResourceType.knowledge_base, "visible")
    )
    assert value.id == "admin:kb:visible" and value.assigned and value.read_only
    audits = audit_records(owner_files)
    assert len(audits) == 1 and audits[0]["resource_id"] == "admin:kb:visible"


@pytest.mark.parametrize(
    "content",
    [
        "{}",
        '{"knowledge_bases": null}',
        '{"knowledge_bases": []}',
        '{"knowledge_bases": "invalid"}',
        "[]",
        "{invalid",
    ],
)
def test_invalid_own_kb_config_continues_shared_resolution(owner_files, server, client, content):
    config = owner_files / "users" / "d" / "knowledge_bases" / "kb_config.json"
    config.write_text(content)
    selected = native_backend(client)
    principal = Principal("d", "")
    for rid in ("visible", "admin:kb:visible"):
        value = selected.resolve(principal, Action.read, Resource(ResourceType.knowledge_base, rid))
        assert value.id == "admin:kb:visible"
    assert not selected.check(
        principal,
        Action.read,
        Resource(ResourceType.knowledge_base, "hidden"),
    ).allowed
    server.calls.clear()
    for rid in ("user:kb:own", "user:kb:visible", "account:d:kb:visible"):
        assert not selected.check(
            principal,
            Action.read,
            Resource(ResourceType.knowledge_base, rid),
        ).allowed
    assert all(operation == "get-user" for operation, _ in server.calls)


def test_unreadable_own_kb_config_continues_shared_resolution(owner_files, client, monkeypatch):
    config = owner_files / "users" / "d" / "knowledge_bases" / "kb_config.json"
    read_text = Path.read_text

    def read(path, *args, **kwargs):
        if path == config:
            raise PermissionError("unreadable")
        return read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    selected = native_backend(client)
    principal = Principal("d", "")
    assert selected.check(
        principal,
        Action.read,
        Resource(ResourceType.knowledge_base, "visible"),
    ).allowed
    assert not selected.check(
        principal,
        Action.read,
        Resource(ResourceType.knowledge_base, "user:kb:visible"),
    ).allowed


def test_student_catalogue_keeps_own_library_when_shared_config_is_corrupt(
    owner_files, client, monkeypatch, make_user, caplog
):
    from fastapi import Depends, FastAPI, Request
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from deeptutor.access import entry
    from deeptutor.api.routers import auth, kb_catalog
    from deeptutor.core.errors import AccessError
    from tests._support.auth import signed_session_token

    student = make_user("d", username="default")
    (owner_files / "knowledge_bases" / "kb_config.json").write_text("{invalid")
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", native_backend(client))

    app = FastAPI()
    app.include_router(kb_catalog.router, prefix="/api", dependencies=[Depends(auth.require_auth)])

    @app.exception_handler(AccessError)
    async def access_error(_request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    token = signed_session_token(student.id)
    with TestClient(app) as http:
        response = http.get(
            "/api/books", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 200, response.text
    assert [row["kb_id"] for row in response.json()["libraries"]] == ["account:d:kb:own"]
    assert "Shared knowledge catalog is unavailable: JSONDecodeError" in caplog.text


def test_malformed_shared_kb_config_still_denies(owner_files, client):
    (owner_files / "knowledge_bases" / "kb_config.json").write_text("{}")
    assert (
        not native_backend(client)
        .check(
            Principal("a", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "admin:kb:visible"),
        )
        .allowed
    )


def test_owner_storage_symlinks_deny(owner_files, server, client):
    own = owner_files / "users" / "d"
    (own / "knowledge_bases" / "redirect").symlink_to(
        owner_files / "users" / "p" / "knowledge_bases" / "own",
        target_is_directory=True,
    )
    write_libraries(own / "knowledge_bases", {"redirect": {}})
    assert (
        not native_backend(client)
        .check(
            Principal("d", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "redirect"),
        )
        .allowed
    )
    # A redirected ancestor must not be reclassified as the caller's own store.
    (own / "user" / "settings").symlink_to(
        owner_files / "users" / "p" / "user", target_is_directory=True
    )
    assert (
        not native_backend(client)
        .check(
            Principal("d", ""),
            Action.read,
            Resource(ResourceType.skill, "mine"),
        )
        .allowed
    )
    assert all(operation == "get-user" for operation, _ in server.calls)


def test_session_cross_account_read_is_explicit_and_audited(owner_files, server, client):
    selected = native_backend(client)
    resource = Resource(ResourceType.session, "account:p:session:same")
    assert not selected.check(Principal("d", ""), Action.read, resource).allowed
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.session, resource.id),
            ("read",),
        ).object()
    )
    assert not selected.check(Principal("d", ""), Action.read, resource).allowed
    assert selected.check(Principal("a", ""), Action.read, resource).allowed
    audits = audit_records(owner_files)
    assert len(audits) == 1
    assert audits[0]["actor_id"] == "a" and audits[0]["resource_id"] == resource.id
    assert "Private title" not in json.dumps(audits)
    for action in (Action.use, Action.write, Action.manage):
        # Not even a permission opens more than reading.
        server.policies["permissions"].append(
            Permission("gradus/admin", encode(resource.type, resource.id), (action.value,)).object()
        )
        assert not selected.check(Principal("a", ""), action, resource).allowed
    assert len(audit_records(owner_files)) == 1


def test_admin_scope_session_read_uses_real_owner(owner_files, server, client):
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    resource = Resource(ResourceType.session, "account:p:session:same")
    server.policies["permissions"] = [
        Permission("gradus/admin", "system:*", ("manage",)).object(),
        Permission("gradus/admin", encode(resource.type, resource.id), ("read",)).object(),
    ]
    selected = native_backend(client)
    scope = WorkspaceScope("", owner_files.resolve(), owner_files / "user" / "workspace")
    with workspace_context(scope):
        assert selected.check(Principal("a", ""), Action.read, resource).allowed
        assert server.calls[-1] == (
            "enforce",
            ["gradus/operator", encode(resource.type, resource.id), "read"],
        )
        audits = audit_records(owner_files)
        assert len(audits) == 1 and audits[0]["resource_id"] == resource.id
        server.policies["permissions"].pop()
        assert not selected.check(Principal("a", ""), Action.read, resource).allowed
        assert len(audit_records(owner_files)) == 1


def test_kb_adapters_reuse_cached_manager_per_resolved_root(owner_files, client, monkeypatch):
    from deeptutor.access.knowledge import account_kb_manager, current_kb_manager
    from deeptutor.multi_user.knowledge_access import _cached_manager, _manager_for

    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", native_backend(client))
    root = owner_files / "users" / "d" / "knowledge_bases"
    together = threading.Barrier(3)

    def ask(function):
        together.wait(5)
        return function()

    _cached_manager.cache_clear()
    try:
        with account_context("d"), ThreadPoolExecutor(3) as pool:
            asked = [
                pool.submit(contextvars.copy_context().run, ask, function)
                for function in (current_kb_manager, account_kb_manager, current_kb_manager)
            ]
            managers = [future.result(timeout=10) for future in asked]
            current = current_kb_manager()
        assert all(manager is current for manager in managers)
        assert current.base_dir == root.resolve()
        assert _manager_for(str(root.resolve())) is current
        with account_context("p"):
            other = account_kb_manager()
            assert other is not current
            assert other is current_kb_manager()
        assert other.base_dir == (owner_files / "users" / "p" / "knowledge_bases").resolve()
        with account_context("d"):
            assert account_kb_manager() is current
    finally:
        _cached_manager.cache_clear()


def test_model_availability_credentials_redaction_and_selection(owner_files, server, client):
    def profile(pid, binding):
        return model_profile(pid, binding) | {"api_key": "must-not-leak"}

    write_models(
        owner_files,
        [profile("team", "custom"), profile("bound", "custom") | {"owner_bound": True}],
        active_profile_id="team",
        active_model_id="m",
    )
    selected = native_backend(client)

    def allowed(account, model):
        resource = Resource(ResourceType.model, model)
        return selected.check(Principal(account, ""), Action.use, resource).allowed

    def grant(model):
        server.policies["permissions"].append(
            Permission("gradus/default", encode(ResourceType.model, model), ("use",)).object()
        )

    assert not allowed("d", "llm")
    grant("admin:model:team/m")
    assert allowed("d", "llm")
    assert allowed("d", "admin:model:team/m")
    assert allowed("a", "admin:model:bound/m")
    grant("admin:model:bound/m")
    assert not allowed("d", "admin:model:bound/m")
    listed = selected.models(Principal("d", ""))
    assert listed["llm"][0]["is_active_default"]
    assert "must-not-leak" not in json.dumps(listed)
    write_models(
        owner_files / "users" / "d",
        [profile("personal", "custom") | {"owner_bound": True}],
    )
    server.calls.clear()
    assert allowed("d", "account:d:model:personal/m")
    assert [operation for operation, _ in server.calls] == ["get-user"]


def test_mcp_only_discovered_tools_and_owner_overlay(client, server, mcp_servers):
    mcp_servers.configure("d", own=["read"])
    mcp_servers.configure("p", other=["read"])
    mcp_servers.configure(SHARED_OWNER, live=["read"])
    selected = native_backend(client)

    def allowed(account, tool):
        resource = Resource(ResourceType.mcp_tool, tool)
        return selected.check(Principal(account, ""), Action.use, resource).allowed

    # A configured server grants nothing until it said which tools it has.
    assert not allowed("d", "mcp_own_read")
    assert not allowed("a", "mcp_live_read")
    mcp_servers.connect("d", "p")
    server.calls.clear()
    assert allowed("d", "mcp_own_read")
    assert [operation for operation, _ in server.calls] == ["get-user"]
    assert not allowed("d", "mcp_live_read")
    assert server.calls[-1] == (
        "enforce",
        ["gradus/default", encode(ResourceType.mcp_tool, "_shared:mcp_live_read"), "use"],
    )
    assert allowed("a", "mcp_live_read")
    assert not allowed("d", "mcp_own_write")
    # Another account's tool is unknown, also to an administrator.
    for tool in ("mcp_other_read", "p:mcp_other_read"):
        assert not allowed("d", tool)
        assert not allowed("a", tool)
    mcp_servers.configure(SHARED_OWNER)
    mcp_servers.connect()
    assert not allowed("a", "mcp_live_read")
    assert allowed("d", "mcp_own_read")


def test_mcp_listing_is_empty_before_start_without_starting_manager(mcp_servers):
    mcp_servers.configure("d", own=["read"])
    mcp_servers.configure(SHARED_OWNER, live=["read"])
    assert listing_candidates(Principal("d", ""), ResourceType.mcp_tool) == []
    assert not mcp_servers.manager._started
    assert not mcp_servers.asked


def test_live_mcp_listing_scopes_names_and_batches_only_shared(
    client, server, mcp_servers, monkeypatch
):
    mcp_servers.configure("d", demo=["read"])
    mcp_servers.configure("p", other=["read"])
    mcp_servers.configure(SHARED_OWNER, demo=["read"], denied=["read"])
    mcp_servers.connect("d", "p")
    selected = native_backend(client)
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", selected)
    principal = Principal("d", "")

    def usable():
        """The deployment's tools that a turn of this student gets."""
        with account_context("d"):
            return tools.allowed_mcp_tools()

    shared = Resource(ResourceType.mcp_tool, "_shared:mcp_demo_read")
    assert selected.list_visible(principal, ResourceType.mcp_tool) == {"d:mcp_demo_read"}
    assert usable() == set()
    # The plain name means the student's own tool, which says nothing about the shared one.
    own = Resource(ResourceType.mcp_tool, "mcp_demo_read")
    assert selected.check(principal, Action.use, own).allowed
    assert not selected.check(principal, Action.use, shared).allowed
    server.policies["permissions"].append(
        Permission("gradus/default", encode(shared.type, shared.id), ("use",)).object()
    )
    assert selected.list_visible(principal, ResourceType.mcp_tool) == {
        "d:mcp_demo_read",
        "_shared:mcp_demo_read",
    }
    assert usable() == {"mcp_demo_read"}
    assert selected.check(principal, Action.use, shared).allowed
    batches = [body for operation, body in server.calls if operation == "batch-enforce"]
    both = [
        ["gradus/default", encode(ResourceType.mcp_tool, "_shared:" + name), "use"]
        for name in ("mcp_demo_read", "mcp_denied_read")
    ]
    assert batches == [both] * 4


@pytest.mark.parametrize(
    "kind", [ResourceType.knowledge_base, ResourceType.skill, ResourceType.persona]
)
def test_real_shared_catalogs_do_not_read_legacy_grants(owner_files, client, server, kind):
    if kind is ResourceType.knowledge_base:
        public = "admin:kb:hidden"
        policy = public
    else:
        filename = "SKILL.md" if kind is ResourceType.skill else "PERSONA.md"
        directory = (
            owner_files
            / "user"
            / "workspace"
            / ("skills" if kind is ResourceType.skill else "personas")
            / "assigned"
        )
        directory.mkdir(parents=True)
        (directory / filename).write_text("---\nname: assigned\n---\nShared")
        public = "assigned"
        policy = f"admin:{kind.value}:assigned"
    principal = Principal("d", "")
    selected = native_backend(client)
    assert public not in selected.list_visible(principal, kind)
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(kind, policy),
            ("read",),
        ).object()
    )
    assert public in selected.list_visible(principal, kind)


def test_denied_admin_skill_does_not_hide_builtin_fallback(owner_files, client, monkeypatch):
    from deeptutor.services.skill import service

    builtin = owner_files.parent / "builtin-skills"
    (builtin / "same-name").mkdir(parents=True)
    (builtin / "same-name" / "SKILL.md").write_text("---\nname: same-name\n---\nBody")
    write_manifest(owner_files, ResourceType.skill, "same-name")
    write_manifest(owner_files, ResourceType.skill, "only-admin")
    monkeypatch.setattr(service, "BUILTIN_SKILLS_ROOT", builtin)
    visible = native_backend(client).list_visible(Principal("d", ""), ResourceType.skill)
    assert visible == {"mine", "same-name"}


def test_file_resource_strips_account_and_builtin_prefixes(owner_files, monkeypatch):
    from deeptutor.services.skill import service

    builtin = owner_files.parent / "builtin-skills"
    (builtin / "builtin-item").mkdir(parents=True)
    (builtin / "builtin-item" / "SKILL.md").write_text(
        "---\nname: builtin-item\n---\nSynthetic"
    )
    monkeypatch.setattr(service, "BUILTIN_SKILLS_ROOT", builtin)

    principal = Principal("d", "")
    account_plan = file_resource(
        principal, Action.read, Resource(ResourceType.skill, "account:d:skill:mine")
    )
    builtin_plan = file_resource(
        principal, Action.read, Resource(ResourceType.skill, "builtin:skill:builtin-item")
    )

    assert account_plan.canonical_id == "account:d:skill:mine"
    assert account_plan.owned
    assert builtin_plan.canonical_id == "builtin:skill:builtin-item"
    assert builtin_plan.owned


@pytest.mark.parametrize(
    "kind",
    [
        ResourceType.knowledge_base,
        ResourceType.model,
        ResourceType.skill,
        ResourceType.persona,
        ResourceType.session,
    ],
)
def test_real_catalog_read_failure_discards_owned(owner_files, client, monkeypatch, kind):
    selected = native_backend(client)
    principal = Principal("d", "")
    if kind is ResourceType.model:
        write_models(
            owner_files / "users" / "d",
            [model_profile("personal", "custom") | {"owner_bound": True}],
        )
    if kind in MANIFESTS:
        # One unreadable item refuses the list, although this one can be read.
        write_manifest(owner_files / "users" / "d", kind, "readable")
    assert selected.list_visible(principal, kind)
    if kind in MANIFESTS:
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path.name == MANIFESTS[kind][1] and path.parent.name == "mine":
                raise PermissionError("unavailable catalog")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    else:
        break_catalog(owner_files, None, kind, monkeypatch)
    assert selected.list_visible(principal, kind) == frozenset()


def test_admin_model_gate_survives_empty_catalog(owner_files, client):
    assert native_backend(client).list_visible(Principal("a", ""), ResourceType.model) == {"llm"}


@pytest.mark.parametrize("shared_catalog", [False, True])
def test_direct_llm_grant_matches_check_and_listing(owner_files, client, server, shared_catalog):
    if shared_catalog:
        write_models(owner_files, [model_profile("shared", "custom")])
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.model, "llm"),
            ("use",),
        ).object()
    )
    selected = native_backend(client)
    principal = Principal("d", "")
    assert selected.check(principal, Action.use, Resource(ResourceType.model, "llm")).allowed
    assert selected.list_visible(principal, ResourceType.model) == {"llm"}
    if shared_catalog:
        assert any(operation == "batch-enforce" for operation, _ in server.calls)
        # Invalid length must discard even the direct grant.
        with closing(client_with_wrong_batches(server, [[True, False]])) as wrong:
            listed = CasdoorBackend(wrong).list_visible(principal, ResourceType.model)
        assert listed == frozenset()


def test_session_listing_probes_once_and_denies_on_probe_failure(owner_files, client, monkeypatch):
    database = owner_files / "users" / "d" / "user" / "chat_history.db"
    with sqlite3.connect(database) as conn:
        conn.executemany(
            "INSERT INTO sessions VALUES (?,'Private title',0,0)", [("two",), ("three",)]
        )
    statements = []
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        conn = connect(*args, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn

    monkeypatch.setattr(sqlite3, "connect", traced)
    selected = native_backend(client)
    assert selected.list_visible(Principal("d", ""), ResourceType.session) == "all"
    # Never consume the probe's rows or request another page.
    reads = [sql for sql in statements if "FROM sessions" in sql]
    assert len(reads) == 1
    assert reads[0].endswith("LIMIT 1 OFFSET 0")
    database.write_bytes(b"storage unavailable")
    assert selected.list_visible(Principal("d", ""), ResourceType.session) == frozenset()


def test_reserved_shared_mcp_owner_never_bypasses_policy(mcp_servers):
    """The deployment's tools would otherwise be this caller's own."""
    mcp_servers.configure(SHARED_OWNER, demo=["read"])
    mcp_servers.connect()
    assert mcp_servers.manager.tool_metadata_candidates() == ("mcp_demo_read",)
    principal = Principal(SHARED_OWNER, "")
    with pytest.raises(Denied, match="owner_scope"):
        listing_candidates(principal, ResourceType.mcp_tool)
    with pytest.raises(Denied, match="owner_scope"):
        resolve(principal, Action.use, Resource(ResourceType.mcp_tool, "mcp_demo_read"))


def test_resource_names_reject_slashes_and_redirected_storage(tmp_path: Path) -> None:
    root = tmp_path / "libraries"
    root.mkdir()

    for name in ("数学/物理", "../outside", "first/../second", "first//second", "first\\second"):
        with pytest.raises(Denied, match="resource_id"):
            child(root, name)

    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "redirect").symlink_to(outside, target_is_directory=True)
    with pytest.raises(Denied, match="owner_scope"):
        child(root, "redirect")


def test_knowledge_candidates_expose_only_listing_fields(owner_files):
    from deeptutor.services.path_service import PathService
    from deeptutor.services.workspace.knowledge import knowledge_metadata_candidates

    root = owner_files / "users" / "d"
    (root / "knowledge_bases" / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "own": {
                        "description": "private",
                        "external_path": "/private/fixture",
                    }
                },
            }
        )
    )
    assert knowledge_metadata_candidates(PathService(workspace_root=root), "d") == [
        {"id": "account:kb:own", "name": "own", "workspace_id": ""},
    ]


def test_configured_mcp_servers_are_metadata_not_tool_grants(client, mcp_servers):
    mcp_servers.configure(SHARED_OWNER, demo=["read"])
    selected = native_backend(client)
    assert tools.mcp_server_metadata("d") == [
        {"id": "deployment:demo", "name": "demo", "source": "deployment", "available": True},
    ]
    assert selected.list_visible(Principal("d", ""), ResourceType.mcp_tool) == frozenset()
    assert not mcp_servers.manager._started
    # Nor does the connected server show its tools to a student without a permission.
    mcp_servers.connect("d")
    assert selected.list_visible(Principal("d", ""), ResourceType.mcp_tool) == frozenset()
    assert mcp_servers.manager.tool_metadata_candidates() == ("mcp_demo_read",)


@pytest.mark.parametrize("failure", [OSError, ValueError])
def test_mcp_metadata_deployment_failure_keeps_account_rows(mcp_servers, caplog, failure):
    mcp_servers.configure("d", private=["read"])
    path = mcp_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if failure is OSError:
        path.mkdir()
    else:
        path.write_text("{invalid")
    with pytest.raises(failure):
        load_mcp_config(strict=True)
    assert tools.mcp_server_metadata("d") == [
        {"id": "account:private", "name": "private", "source": "account", "available": True},
    ]
    assert "Deployment MCP metadata unavailable" in caplog.text


@pytest.mark.parametrize(
    "source,failure",
    [
        ("deployment", RuntimeError),
        ("account", OSError),
        ("account", ValueError),
    ],
)
def test_mcp_metadata_does_not_hide_unrelated_or_account_failures(owner_files, source, failure):
    if source == "deployment":
        path = mcp_config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Nested too deeply to be read, which is neither a missing nor a malformed file.
        # The depth is enough for the default stack of 8 MB.
        path.write_text("[" * 200_000)
    elif failure is OSError:
        (owner_files / "system").mkdir(exist_ok=True)
        (owner_files / "system" / USER_MCP_DIRNAME).write_text("not a folder")
    else:
        user_mcp_path("d").write_bytes(b"\xff not UTF-8")
    with pytest.raises(failure):
        tools.mcp_server_metadata("d")


@pytest.mark.asyncio
async def test_async_owned_listing_uses_same_catalog_and_fail_closed(owner_files, client):
    selected = native_backend(client)
    principal = Principal("d", "")
    try:
        assert "account:kb:own" in await selected.alist_visible(
            principal, ResourceType.knowledge_base
        )
        (owner_files / "knowledge_bases" / "kb_config.json").write_text("{invalid")
        assert await selected.alist_visible(principal, ResourceType.knowledge_base) == frozenset()
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,expected",
    [
        (ResourceType.model, {"llm"}),
        (ResourceType.mcp_tool, {"d:mcp_private_item"}),
        (ResourceType.skill, {"mine"}),
        (ResourceType.session, "all"),
        (ResourceType.persona, {"mine"}),
    ],
)
async def test_async_owner_listings_use_real_catalogs_and_deny_failures(
    owner_files, client, mcp_servers, monkeypatch, kind, expected
):
    if kind is not ResourceType.session:
        store_private_and_shared(owner_files, mcp_servers, kind)
    selected = native_backend(client)
    principal = Principal("d", "")
    try:
        visible = await selected.alist_visible(principal, kind)
        if kind is ResourceType.skill:
            assert expected <= visible  # Builtins may also be present.
            assert "shared-item" not in visible
        else:
            assert visible == expected
        break_catalog(owner_files, mcp_servers, kind, monkeypatch)
        assert await selected.alist_visible(principal, kind) == frozenset()
    finally:
        await client.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind",
    [
        ResourceType.model,
        ResourceType.mcp_tool,
        ResourceType.skill,
        ResourceType.persona,
    ],
)
async def test_async_batch_failure_discards_owned_rows(
    owner_files, client, server, mcp_servers, kind
):
    private, _, _ = store_private_and_shared(owner_files, mcp_servers, kind)
    principal = Principal("d", "")
    wrong = client_with_wrong_batches(server, [[True, False]])
    try:
        assert private in await native_backend(client).alist_visible(principal, kind)
        assert await CasdoorBackend(wrong).alist_visible(principal, kind) == frozenset()
    finally:
        await client.aclose()
        await wrong.aclose()
        wrong.close()


def test_owner_candidate_catalogs_read_each_callers_store(owner_files):
    principal = Principal("d", "")
    kb_rows = listing_candidates(principal, ResourceType.knowledge_base)
    assert ("account:kb:own", "account:d:kb:own", True) in kb_rows
    assert ("admin:kb:visible", "admin:kb:visible", False) in kb_rows

    skill_rows = listing_candidates(principal, ResourceType.skill)
    assert ("mine", "account:d:skill:mine", True) in skill_rows

    persona_rows = listing_candidates(principal, ResourceType.persona)
    assert ("mine", "account:d:persona:mine", True) in persona_rows

    session_rows = listing_candidates(principal, ResourceType.session)
    assert session_rows == []  # Availability probe, not a history catalog.

    personal_catalog = owner_files / "users" / "d" / "user" / "settings" / "model_catalog.json"
    personal_catalog.parent.mkdir(parents=True)
    personal_catalog.write_text(
        json.dumps(
            {
                "services": {
                    "llm": {
                        "profiles": [
                            {
                                "id": "personal",
                                "binding": "custom",
                                "owner_bound": True,
                                "models": [{"id": "m", "model": "llm"}],
                            }
                        ],
                    }
                }
            }
        )
    )
    model_rows = listing_candidates(principal, ResourceType.model)
    assert ("account:d:model:personal/m", "account:d:model:personal/m", True) in model_rows


@pytest.mark.parametrize(
    "kind,action",
    [
        (ResourceType.knowledge_base, "read"),
        (ResourceType.model, "use"),
        (ResourceType.mcp_tool, "use"),
        (ResourceType.skill, "read"),
        (ResourceType.session, "read"),
        (ResourceType.persona, "read"),
    ],
)
def test_owner_listings_batch_shared_candidates_and_keep_owned(
    owner_files, client, server, mcp_servers, monkeypatch, kind, action
):
    from deeptutor.services.skill import service

    monkeypatch.setattr(service, "BUILTIN_SKILLS_ROOT", owner_files / "no-builtin-skills")
    selected = native_backend(client)
    principal = Principal("d", "")
    if kind is ResourceType.session:
        assert selected.list_visible(principal, kind) == "all"
        assert [operation for operation, _ in server.calls] == ["get-user"]
        return
    private, shared, policy = store_private_and_shared(owner_files, mcp_servers, kind)
    assert selected.list_visible(principal, kind) == {private}
    server.policies["permissions"].append(
        Permission("gradus/default", encode(kind, policy), (action,)).object()
    )
    server.calls.clear()
    assert selected.list_visible(principal, kind) == {private, shared}
    batch = next(body for operation, body in server.calls if operation == "batch-enforce")
    assert batch == [["gradus/default", encode(kind, policy), action]]


@pytest.mark.parametrize(
    "kind",
    [
        ResourceType.knowledge_base,
        ResourceType.model,
        ResourceType.mcp_tool,
        ResourceType.skill,
        ResourceType.persona,
    ],
)
def test_owner_listing_batch_failure_discards_owned_candidates(
    owner_files, client, server, mcp_servers, kind
):
    private, _, _ = store_private_and_shared(owner_files, mcp_servers, kind)
    principal = Principal("d", "")
    assert private in native_backend(client).list_visible(principal, kind)
    with closing(client_with_wrong_batches(server, [[True, True]])) as wrong:
        assert CasdoorBackend(wrong).list_visible(principal, kind) == frozenset()


@pytest.mark.parametrize(
    "kind",
    [
        ResourceType.knowledge_base,
        ResourceType.model,
        ResourceType.mcp_tool,
        ResourceType.skill,
        ResourceType.session,
        ResourceType.persona,
    ],
)
def test_owner_listing_catalog_failure_denies(owner_files, client, mcp_servers, monkeypatch, kind):
    selected = native_backend(client)
    principal = Principal("d", "")
    if kind is not ResourceType.session:
        store_private_and_shared(owner_files, mcp_servers, kind)
    assert selected.list_visible(principal, kind)
    break_catalog(owner_files, mcp_servers, kind, monkeypatch)
    assert selected.list_visible(principal, kind) == frozenset()


def test_facade_routes_only_to_casdoor_and_denies_outages(owner_files, client, server, monkeypatch):
    from deeptutor.access import grants, knowledge, models

    principal = Principal("d", "")
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", native_backend(client))
    request = Resource(ResourceType.tool, "brainstorm")
    with account_context("d"):
        assert entry.check(principal, Action.use, request).allowed
        entry.require(principal, Action.use, request)
        assert "brainstorm" in entry.list_visible(principal, ResourceType.tool)
        assert tools.allowed_optional_tools() is None
        assert tools.allowed_mcp_tools() == set()
        assert tools.exec_override() is None
        assert models.redacted_model_access() == {"llm": []}
        assert knowledge.resolve_kb("own").name == "own"
        visible = {row["id"] for row in knowledge.list_visible_knowledge_bases()}
        assert visible == {"user:kb:own", "admin:kb:visible"}
        with pytest.raises(Forbidden):
            grants.load_grant("d")
        server.reply = {"status": "error", "data": [[True] * 8]}
        assert tools.allowed_optional_tools() == set()
        assert tools.exec_override() is False
    with pytest.raises(Forbidden):
        entry.require(principal, Action.use, request)

    async def awaited():
        assert not (await entry.acheck(principal, Action.use, request)).allowed
        assert await entry.alist_visible(principal, ResourceType.tool) == frozenset()
        with pytest.raises(Forbidden):
            await entry.arequire(principal, Action.use, request)
        await client.aclose()

    asyncio.run(awaited())


def test_unavailable_owner_never_calls_enforce(owner_files, client, server):
    selected = native_backend(client)
    assert not selected.check(
        Principal("a", ""),
        Action.read,
        Resource(ResourceType.knowledge_base, "missing"),
    ).allowed
    assert [operation for operation, _ in server.calls] == ["get-user"]
    with pytest.raises(Denied):
        resolve(Principal("d", ""), Action.read, Resource(ResourceType.skill, "../p"))


def test_installed_admin_scope_requires_policy(owner_files, client, server):
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    selected = native_backend(client)
    scope = WorkspaceScope("", owner_files.resolve(), owner_files / "user" / "workspace")
    with workspace_context(scope):
        resource = Resource(ResourceType.knowledge_base, "hidden")
        assert not selected.check(Principal("d", ""), Action.write, resource).allowed
        assert selected.check(Principal("a", ""), Action.write, resource).allowed
        assert selected.resolve(Principal("a", ""), Action.write, resource).id == "admin:kb:hidden"
        server.policies["memberships"] = []
        assert not selected.check(Principal("a", ""), Action.write, resource).allowed


def test_owned_workspace_revalidated_and_ids_scoped(owner_files, client, server):
    from deeptutor.services.workspace import WorkspaceError
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    root = owner_files / "users" / "d"
    content = root / "course"
    private = content / ".deeptutor" / "data"
    (private / "knowledge_bases" / "own").mkdir(parents=True)
    (private / "knowledge_bases" / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {"own": {}},
            }
        )
    )
    runtime = root / "user" / ".runtime"
    runtime.mkdir()
    with sqlite3.connect(runtime / "workspaces.sqlite3") as conn:
        conn.execute("CREATE TABLE workspaces (payload TEXT)")
        conn.execute(
            "INSERT INTO workspaces VALUES (?)",
            (
                json.dumps(
                    {
                        "workspace_id": "course",
                        "owner_id": "d",
                        "kind": "workspace",
                        "path": str(content),
                        "archived": False,
                    }
                ),
            ),
        )
    selected = native_backend(client)
    candidates = listing_candidates(Principal("d", ""), ResourceType.knowledge_base)
    assert ("account:kb:own", "account:d:kb:own", True) in candidates
    assert ("workspace:course:kb:own", "account:d:workspace:course:kb:own", True) not in candidates
    with workspace_context(WorkspaceScope("", root.resolve(), root / "user" / "workspace")):
        value = selected.resolve(
            Principal("d", ""), Action.read, Resource(ResourceType.knowledge_base, "own")
        )
        assert value.id == "account:d:kb:own"
        assert [operation for operation, _ in server.calls] == ["get-user"]
        assert selected.check(
            Principal("d", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "account:d:kb:own"),
        ).allowed
    with sqlite3.connect(runtime / "workspaces.sqlite3") as conn:
        conn.execute("DELETE FROM workspaces")
    with pytest.raises(WorkspaceError, match="no longer supported"):
        with workspace_context(WorkspaceScope("course", root.resolve(), content.resolve())):
            pytest.fail("A removed catalog entry must not become a request scope")
    assert not selected.check(
        Principal("d", ""),
        Action.read,
        Resource(ResourceType.knowledge_base, "workspace:course:kb:own"),
    ).allowed
