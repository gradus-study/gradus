"""Storage isolation and facade routing with the offline Casdoor HTTP server."""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest

from deeptutor.access import entry
from deeptutor.access.account import Principal
from deeptutor.access.casdoor_backend import CasdoorBackend
from deeptutor.access.casdoor_client import Denied
from deeptutor.access.casdoor_resources import resolve
from deeptutor.access.casdoor_translation import Permission, encode
from deeptutor.access.entry import Action, Forbidden, Resource, ResourceType
from tests.access.test_casdoor import client as client
from tests.access.test_casdoor import server as server


@pytest.fixture
def owner_files(mu_isolated_root):
    root = mu_isolated_root / "data"
    from deeptutor.multi_user import identity

    users = {}
    for owner in ("d", "p", "a"):
        users[owner] = {
            "id": owner,
            "hash": "unused-fixture-hash",
            "role": "admin" if owner == "a" else "user",
            "created_at": identity.utc_now(),
            "disabled": False,
            "avatar": "",
        }
        if owner == "a":
            continue
        base = root / "users" / owner
        kb = base / "knowledge_bases" / "own"
        kb.mkdir(parents=True)
        (kb.parent / "kb_config.json").write_text(
            json.dumps(
                {
                    "knowledge_bases": {"own": {"type": "book", "description": owner}},
                }
            )
        )
        for kind, filename in (("skills", "SKILL.md"), ("personas", "PERSONA.md")):
            directory = base / "user" / "workspace" / kind / "mine"
            directory.mkdir(parents=True)
            (directory / filename).write_text("---\nname: mine\n---\nPrivate")
        db = base / "user" / "chat_history.db"
        with sqlite3.connect(db) as conn:
            conn.execute(
                "CREATE TABLE sessions (id TEXT,title TEXT,created_at REAL,updated_at REAL)"
            )
            conn.execute("INSERT INTO sessions VALUES ('same','Private title',0,0)")
    identity._write_users(users)
    shared = root / "knowledge_bases"
    for name in ("visible", "hidden"):
        (shared / name).mkdir(parents=True)
    (shared / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "visible": {"type": "book", "visible_to_students": True},
                    "hidden": {"type": "book", "visible_to_students": False},
                },
            }
        )
    )
    return root


def native_backend(client):
    return CasdoorBackend(
        client,
        account_reader=lambda p: {"d": "default", "a": "operator"}[p.user_id],
    )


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


def test_shared_kb_assignment_and_admin_mutation(owner_files, server, client, monkeypatch):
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
    audits = []
    monkeypatch.setattr("deeptutor.multi_user.audit._write", audits.append)
    value = selected.resolve(
        principal, Action.use, Resource(ResourceType.knowledge_base, "visible")
    )
    assert value.id == "admin:kb:visible" and value.assigned and value.read_only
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
    from pathlib import Path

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


def test_session_cross_account_read_is_explicit_and_audited(
    owner_files, server, client, monkeypatch
):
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
    audits = []
    monkeypatch.setattr("deeptutor.multi_user.audit._write", audits.append)
    assert selected.check(Principal("a", ""), Action.read, resource).allowed
    assert len(audits) == 1
    assert audits[0]["actor_id"] == "a" and audits[0]["resource_id"] == resource.id
    assert "Private title" not in json.dumps(audits)
    for action in (Action.use, Action.write, Action.manage):
        assert not selected.check(Principal("a", ""), action, resource).allowed
    assert len(audits) == 1


def test_admin_scope_session_read_uses_real_owner(owner_files, server, client, monkeypatch):
    from deeptutor.services.workspace.context import WorkspaceScope, workspace_context

    resource = Resource(ResourceType.session, "account:p:session:same")
    server.policies["permissions"] = [
        Permission("gradus/admin", "system:*", ("manage",)).object(),
        Permission("gradus/admin", encode(resource.type, resource.id), ("read",)).object(),
    ]
    selected = native_backend(client)
    audits = []
    monkeypatch.setattr("deeptutor.multi_user.audit._write", audits.append)
    scope = WorkspaceScope("", owner_files.resolve(), owner_files / "user" / "workspace")
    with workspace_context(scope):
        assert selected.check(Principal("a", ""), Action.read, resource).allowed
        assert server.calls[-1] == (
            "enforce",
            ["gradus/operator", encode(resource.type, resource.id), "read"],
        )
        assert len(audits) == 1 and audits[0]["resource_id"] == resource.id
        server.policies["permissions"].pop()
        assert not selected.check(Principal("a", ""), Action.read, resource).allowed
        assert len(audits) == 1


def test_kb_adapters_reuse_cached_manager_per_resolved_root(tmp_path, monkeypatch):
    from deeptutor.access import casdoor_adapters
    from deeptutor.multi_user.knowledge_access import _cached_manager, _manager_for

    created = []

    def manager(*, base_dir):
        value = SimpleNamespace(base_dir=base_dir)
        created.append(value)
        return value

    monkeypatch.setattr("deeptutor.modules.catalog.require_module", lambda _: None)
    monkeypatch.setattr("deeptutor.knowledge.manager.KnowledgeBaseManager", manager)
    monkeypatch.setattr(casdoor_adapters, "_principal", lambda: Principal("d", ""))
    root = tmp_path / "kb"
    root.mkdir()
    selected = SimpleNamespace(
        storage_paths=lambda _, account_only: SimpleNamespace(
            get_knowledge_bases_root=lambda: root if account_only else root / ".",
        )
    )

    def adapter(name):
        handled, value = casdoor_adapters.dispatch(
            selected,
            "deeptutor.multi_user.knowledge_access",
            name,
            (),
            {},
        )
        assert handled
        return value

    _cached_manager.cache_clear()
    try:
        current = adapter("current_kb_manager")
        assert adapter("account_kb_manager") is current
        assert adapter("current_kb_manager") is current
        assert _manager_for(str(root.resolve())) is current
        root = tmp_path / "other-kb"
        assert adapter("account_kb_manager") is not current
        assert len(created) == 2
    finally:
        _cached_manager.cache_clear()


def test_model_availability_credentials_redaction_and_selection(owner_files, server, client):
    def catalog(root, profiles):
        directory = root / "user" / "settings"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "model_catalog.json").write_text(
            json.dumps(
                {
                    "services": {
                        "llm": {
                            "profiles": profiles,
                            "active_profile_id": "team",
                            "active_model_id": "m",
                        }
                    }
                }
            )
        )

    def profile(pid, binding):
        return {
            "id": pid,
            "binding": binding,
            "api_key": "must-not-leak",
            "models": [{"id": "m", "name": "Model", "model": "llm"}],
        }

    catalog(owner_files, [profile("team", "openai"), profile("bound", "codebuddy")])
    selected = native_backend(client)
    principal = Principal("d", "")
    assert not selected.check(principal, Action.use, Resource(ResourceType.model, "llm")).allowed
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.model, "admin:model:team/m"),
            ("use",),
        ).object()
    )
    assert selected.check(principal, Action.use, Resource(ResourceType.model, "llm")).allowed
    assert selected.check(
        principal, Action.use, Resource(ResourceType.model, "admin:model:team/m")
    ).allowed
    assert selected.check(
        Principal("a", ""),
        Action.use,
        Resource(ResourceType.model, "admin:model:bound/m"),
    ).allowed
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.model, "admin:model:bound/m"),
            ("use",),
        ).object()
    )
    assert not selected.check(
        principal,
        Action.use,
        Resource(ResourceType.model, "admin:model:bound/m"),
    ).allowed
    assert selected.models(principal)["llm"][0]["is_active_default"]
    assert "must-not-leak" not in json.dumps(selected.models(principal))
    catalog(owner_files / "users" / "d", [profile("personal", "codebuddy")])
    server.calls.clear()
    assert selected.check(
        principal,
        Action.use,
        Resource(ResourceType.model, "account:d:model:personal/m"),
    ).allowed
    assert [operation for operation, _ in server.calls] == ["get-user"]


def test_mcp_only_discovered_tools_and_owner_overlay(client, server, monkeypatch):
    names = {"d": ["mcp_own_read"], "_shared": ["mcp_live_read"]}
    manager = SimpleNamespace(
        adapters_for=lambda owner: [
            SimpleNamespace(get_definition=lambda name=name: SimpleNamespace(name=name))
            for name in names.get(owner, [])
        ]
    )
    monkeypatch.setattr("deeptutor.services.mcp.manager.get_mcp_manager", lambda: manager)
    selected = native_backend(client)
    principal = Principal("d", "")
    assert selected.check(
        principal, Action.use, Resource(ResourceType.mcp_tool, "mcp_own_read")
    ).allowed
    assert not selected.check(
        principal, Action.use, Resource(ResourceType.mcp_tool, "mcp_live_read")
    ).allowed
    assert selected.check(
        Principal("a", ""), Action.use, Resource(ResourceType.mcp_tool, "mcp_live_read")
    ).allowed
    names.clear()
    assert not selected.check(
        Principal("a", ""), Action.use, Resource(ResourceType.mcp_tool, "mcp_live_read")
    ).allowed


def test_mcp_listing_is_empty_before_start_without_starting_manager(client, monkeypatch):
    from deeptutor.access import casdoor_resources
    from deeptutor.services.mcp.manager import MCPConnectionManager

    manager = MCPConnectionManager()
    monkeypatch.setattr(
        manager, "adapters_for", lambda _owner: pytest.fail("Adapters queried before startup")
    )
    monkeypatch.setattr("deeptutor.services.mcp.manager.get_mcp_manager", lambda: manager)
    assert (
        casdoor_resources.listing_candidates(
            Principal("d", ""),
            ResourceType.mcp_tool,
        )
        == []
    )
    assert not manager._started


def test_live_mcp_listing_scopes_names_and_batches_only_shared(client, server, monkeypatch):
    from deeptutor.access import casdoor_adapters
    from deeptutor.services.mcp.manager import MCPConnectionManager

    manager = MCPConnectionManager()
    manager._started = True
    names = {"d": ["mcp_demo_read"], "_shared": ["mcp_demo_read", "mcp_denied_read"]}
    monkeypatch.setattr(
        manager,
        "adapters_for",
        lambda owner: [
            SimpleNamespace(get_definition=lambda name=name: SimpleNamespace(name=name))
            for name in names.get(owner, [])
        ],
    )
    monkeypatch.setattr("deeptutor.services.mcp.manager.get_mcp_manager", lambda: manager)
    selected = native_backend(client)
    principal = Principal("d", "")
    monkeypatch.setattr(casdoor_adapters, "_principal", lambda: principal)
    assert selected.list_visible(principal, ResourceType.mcp_tool) == {"d:mcp_demo_read"}
    assert casdoor_adapters.dispatch(
        selected,
        "deeptutor.multi_user.tool_access",
        "allowed_mcp_tools",
        (),
        {},
    ) == (True, set())
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(ResourceType.mcp_tool, "_shared:mcp_demo_read"),
            ("use",),
        ).object()
    )
    assert selected.list_visible(principal, ResourceType.mcp_tool) == {
        "d:mcp_demo_read",
        "_shared:mcp_demo_read",
    }
    assert casdoor_adapters.dispatch(
        selected,
        "deeptutor.multi_user.tool_access",
        "allowed_mcp_tools",
        (),
        {},
    ) == (True, {"mcp_demo_read"})
    batches = [body for operation, body in server.calls if operation == "batch-enforce"]
    assert all(
        len(batch) == 2 and all(row[1].startswith("mcp_tool:_shared") for row in batch)
        for batch in batches
    )


@pytest.mark.parametrize(
    "kind", [ResourceType.knowledge_base, ResourceType.skill, ResourceType.persona]
)
def test_real_shared_catalogs_do_not_read_legacy_grants(
    owner_files, client, server, monkeypatch, kind
):
    monkeypatch.setattr(
        "deeptutor.multi_user.grants.load_grant", lambda *_: pytest.fail("retired grant read"),
        raising=False,
    )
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
    for root in (builtin, owner_files / "user" / "workspace" / "skills"):
        directory = root / "same-name"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text("---\nname: same-name\n---\nBody")
    monkeypatch.setattr(service, "BUILTIN_SKILLS_ROOT", builtin)
    assert "same-name" in native_backend(client).list_visible(
        Principal("d", ""), ResourceType.skill
    )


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
    from pathlib import Path

    selected = native_backend(client)
    principal = Principal("d", "")
    if kind is ResourceType.knowledge_base:
        (owner_files / "knowledge_bases" / "kb_config.json").write_text("{invalid")
    elif kind is ResourceType.model:
        directory = owner_files / "user" / "settings"
        directory.mkdir(parents=True)
        (directory / "model_catalog.json").write_text("{invalid")
    elif kind is ResourceType.session:
        (owner_files / "users" / "d" / "user" / "chat_history.db").write_bytes(b"invalid database")
    else:
        original = Path.read_text

        def read(path, *args, **kwargs):
            if path.name == ("SKILL.md" if kind is ResourceType.skill else "PERSONA.md"):
                raise PermissionError("unavailable catalog")
            return original(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", read)
    assert selected.list_visible(principal, kind) == frozenset()


def test_admin_model_gate_survives_empty_catalog(owner_files, client):
    assert native_backend(client).list_visible(Principal("a", ""), ResourceType.model) == {"llm"}


@pytest.mark.parametrize("shared_catalog", [False, True])
def test_direct_llm_grant_matches_check_and_listing(owner_files, client, server, shared_catalog):
    if shared_catalog:
        directory = owner_files / "user" / "settings"
        directory.mkdir(parents=True)
        (directory / "model_catalog.json").write_text(
            json.dumps(
                {
                    "services": {
                        "llm": {
                            "profiles": [
                                {"id": "shared", "binding": "openai", "models": [{"id": "m"}]}
                            ],
                        }
                    }
                }
            )
        )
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
        original = client.call

        def fail_batch(operation, value, deadline):
            if operation == "batch-enforce":
                return [[True, False]]  # Invalid length must discard even the direct grant.
            return original(operation, value, deadline)

        client.call = fail_batch
        assert selected.list_visible(principal, ResourceType.model) == frozenset()


def test_session_listing_probes_once_and_denies_on_probe_failure(owner_files, client, monkeypatch):
    from deeptutor.services.session.sqlite_reader import SQLiteSessionReader

    calls = []

    def probe(self, **kwargs):
        calls.append(kwargs)
        # Never consume the probe's rows or request another page.
        return None

    monkeypatch.setattr(SQLiteSessionReader, "list_sessions", probe)
    selected = native_backend(client)
    assert selected.list_visible(Principal("d", ""), ResourceType.session) == "all"
    assert calls == [{"limit": 1}]

    def fail(self, **kwargs):
        raise OSError("storage unavailable")

    monkeypatch.setattr(SQLiteSessionReader, "list_sessions", fail)
    assert selected.list_visible(Principal("d", ""), ResourceType.session) == frozenset()


def test_reserved_shared_mcp_owner_never_bypasses_policy(monkeypatch):
    from deeptutor.access.casdoor_resources import listing_candidates
    from deeptutor.services.mcp.manager import SHARED_OWNER

    monkeypatch.setattr(
        "deeptutor.services.mcp.manager.get_mcp_manager",
        lambda: pytest.fail("Reserved caller must be rejected before querying shared tools"),
    )
    principal = Principal(SHARED_OWNER, "")
    with pytest.raises(Denied, match="owner_scope"):
        listing_candidates(principal, ResourceType.mcp_tool)
    with pytest.raises(Denied, match="owner_scope"):
        resolve(principal, Action.use, Resource(ResourceType.mcp_tool, "mcp_demo_read"))


def test_knowledge_candidates_expose_only_listing_fields(owner_files):
    from deeptutor.services.path_service import PathService
    from deeptutor.services.workspace.knowledge import knowledge_metadata_candidates

    root = owner_files / "users" / "d"
    (root / "knowledge_bases" / "kb_config.json").write_text(
        json.dumps(
            {
                "knowledge_bases": {
                    "own": {
                        "type": "book",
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





def test_configured_mcp_servers_are_metadata_not_tool_grants(client, monkeypatch):
    from deeptutor.access import tools
    from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig
    from deeptutor.services.mcp.manager import MCPConnectionManager

    manager = MCPConnectionManager()
    monkeypatch.setattr("deeptutor.services.mcp.manager.get_mcp_manager", lambda: manager)
    monkeypatch.setattr(
        "deeptutor.services.mcp.config.load_mcp_config",
        lambda **_: MCPConfig(
            servers={"demo": MCPServerConfig(enabled=True)},
        ),
    )
    monkeypatch.setattr(
        "deeptutor.services.mcp.user_config.load_user_mcp_config", lambda _: (MCPConfig(), [])
    )
    selected = native_backend(client)
    monkeypatch.setattr(entry, "_casdoor", lambda: selected)
    assert tools.mcp_server_metadata("d") == [
        {"id": "deployment:demo", "name": "demo", "source": "deployment", "available": True},
    ]
    assert selected.list_visible(Principal("d", ""), ResourceType.mcp_tool) == frozenset()
    assert not manager._started


@pytest.mark.parametrize("failure", [OSError, ValueError])
def test_mcp_metadata_deployment_failure_keeps_account_rows(monkeypatch, caplog, failure):
    from deeptutor.access import tools
    from deeptutor.services.mcp.config import MCPConfig, MCPServerConfig

    def fail(**kwargs):
        assert kwargs == {"strict": True}
        raise failure("fixture failure")

    monkeypatch.setattr(entry, "_casdoor", lambda: object())
    monkeypatch.setattr("deeptutor.services.mcp.config.load_mcp_config", fail)
    monkeypatch.setattr(
        "deeptutor.services.mcp.user_config.load_user_mcp_config",
        lambda _: (
            MCPConfig(servers={"private": MCPServerConfig(enabled=True)}),
            [],
        ),
    )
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
def test_mcp_metadata_does_not_hide_unrelated_or_account_failures(monkeypatch, source, failure):
    from deeptutor.access import tools
    from deeptutor.services.mcp.config import MCPConfig

    monkeypatch.setattr(entry, "_casdoor", lambda: object())
    monkeypatch.setattr("deeptutor.services.mcp.config.load_mcp_config", lambda **_: MCPConfig())
    monkeypatch.setattr(
        "deeptutor.services.mcp.user_config.load_user_mcp_config",
        lambda _: (
            MCPConfig(),
            [],
        ),
    )

    def fail(*args, **kwargs):
        raise failure("fixture failure")

    target = (
        "deeptutor.services.mcp.config.load_mcp_config"
        if source == "deployment"
        else "deeptutor.services.mcp.user_config.load_user_mcp_config"
    )
    monkeypatch.setattr(target, fail)
    with pytest.raises(failure, match="fixture failure"):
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
        (ResourceType.mcp_tool, {"d:mcp_private_read"}),
        (ResourceType.skill, {"mine"}),
        (ResourceType.session, "all"),
        (ResourceType.persona, {"mine"}),
    ],
)
async def test_async_owner_listings_use_real_catalogs_and_deny_failures(
    owner_files,
    client,
    monkeypatch,
    kind,
    expected,
):
    from deeptutor.access import casdoor_resources
    from deeptutor.services.mcp.manager import MCPConnectionManager

    if kind is ResourceType.model:
        path = owner_files / "users" / "d" / "user" / "settings" / "model_catalog.json"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps(
                {
                    "services": {
                        "llm": {
                            "profiles": [
                                {
                                    "id": "personal",
                                    "binding": "codebuddy",
                                    "models": [{"id": "m", "model": "llm"}],
                                }
                            ]
                        }
                    }
                }
            )
        )
    if kind is ResourceType.mcp_tool:
        manager = MCPConnectionManager()
        manager._started = True
        monkeypatch.setattr(
            manager,
            "adapters_for",
            lambda owner: (
                [
                    SimpleNamespace(
                        get_definition=lambda: SimpleNamespace(name="mcp_private_read")
                    ),
                ]
                if owner == "d"
                else []
            ),
        )
        monkeypatch.setattr("deeptutor.services.mcp.manager.get_mcp_manager", lambda: manager)
    selected = native_backend(client)
    principal = Principal("d", "")
    try:
        visible = await selected.alist_visible(principal, kind)
        if kind is ResourceType.skill:
            assert expected <= visible  # Builtins may also be present.
        else:
            assert visible == expected

        def fail(*args):
            raise OSError("catalog unavailable")

        monkeypatch.setattr(casdoor_resources, "listing_candidates", fail)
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
async def test_async_batch_failure_discards_owned_rows(client, monkeypatch, kind):
    from deeptutor.access import casdoor_resources

    monkeypatch.setattr(casdoor_resources, "administrative_scope", lambda: False)
    monkeypatch.setattr(
        casdoor_resources,
        "listing_candidates",
        lambda *args: [
            ("own", "account:d:own", True),
            ("shared", "admin:shared", False),
        ],
    )
    original = client.acall

    async def fail_batch(operation, value, deadline):
        if operation == "batch-enforce":
            return [[True, False]]
        return await original(operation, value, deadline)

    monkeypatch.setattr(client, "acall", fail_batch)
    try:
        assert await native_backend(client).alist_visible(Principal("d", ""), kind) == frozenset()
    finally:
        await client.aclose()


def test_owner_candidate_catalogs_read_each_callers_store(owner_files, monkeypatch):
    from deeptutor.access.casdoor_resources import listing_candidates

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
                                "binding": "codebuddy",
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
    client, server, monkeypatch, kind, action
):
    from deeptutor.access import casdoor_resources

    candidates = [
        ("private-item", "account:d:private-item", True),
        ("shared-item", "admin:shared-item", False),
    ]
    if kind is ResourceType.session:
        candidates = candidates[:1]  # No cross-account session catalog in this workflow.
    monkeypatch.setattr(casdoor_resources, "administrative_scope", lambda: False)
    monkeypatch.setattr(
        casdoor_resources,
        "listing_candidates",
        lambda *_args: candidates,
    )
    server.policies["permissions"].append(
        Permission(
            "gradus/default",
            encode(kind, "admin:shared-item"),
            (action,),
        ).object()
    )

    visible = native_backend(client).list_visible(Principal("d", ""), kind)

    if kind is ResourceType.session:
        assert visible == "all"
        assert [operation for operation, _ in server.calls] == ["get-user"]
    elif kind is ResourceType.model:
        assert visible == frozenset({"llm"})
        batch = next(body for operation, body in server.calls if operation == "batch-enforce")
        assert batch == [["gradus/default", encode(kind, "admin:shared-item"), action]]
    else:
        assert visible == frozenset({"private-item", "shared-item"})
        batch = next(body for operation, body in server.calls if operation == "batch-enforce")
        assert batch == [["gradus/default", encode(kind, "admin:shared-item"), action]]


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
def test_owner_listing_batch_failure_discards_owned_candidates(client, server, monkeypatch, kind):
    from deeptutor.access import casdoor_resources

    monkeypatch.setattr(casdoor_resources, "administrative_scope", lambda: False)
    monkeypatch.setattr(
        casdoor_resources,
        "listing_candidates",
        lambda *_args: [
            ("private-item", "account:d:private-item", True),
            ("shared-item", "admin:shared-item", False),
        ],
    )
    if kind is ResourceType.model:
        # Let the administrator capability probe complete before failing the batch.
        original = client.call

        def call(operation, value, deadline):
            if operation == "batch-enforce":
                return [[True, True]]
            return original(operation, value, deadline)

        monkeypatch.setattr(client, "call", call)
    else:
        server.reply = {"status": "ok", "data": [[True, True]]}

    assert native_backend(client).list_visible(Principal("d", ""), kind) == frozenset()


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
def test_owner_listing_catalog_failure_denies(kind, client, monkeypatch):
    from deeptutor.access import casdoor_resources

    monkeypatch.setattr(casdoor_resources, "administrative_scope", lambda: False)

    def fail(*_args):
        raise OSError("catalog unavailable")

    monkeypatch.setattr(casdoor_resources, "listing_candidates", fail)
    assert native_backend(client).list_visible(Principal("d", ""), kind) == frozenset()


def test_facade_routes_only_to_casdoor_and_denies_outages(owner_files, client, server, monkeypatch):
    from deeptutor.access import (
        account,
        casdoor_adapters,
        grants,
        knowledge,
        models,
        tools,
    )

    principal = Principal("d", "")
    selected = native_backend(client)
    monkeypatch.setattr(entry, "_CASDOOR_BACKEND", selected)
    monkeypatch.setattr(casdoor_adapters, "current_principal", lambda: principal)
    monkeypatch.setattr(casdoor_adapters, "principal_by_id", lambda _: principal)
    monkeypatch.setattr(
        "deeptutor.multi_user.grants.load_grant", lambda *_: pytest.fail("legacy fallback"), raising=False
    )
    request = Resource(ResourceType.tool, "brainstorm")
    assert entry.check(principal, Action.use, request).allowed
    entry.require(principal, Action.use, request)
    assert "brainstorm" in entry.list_visible(principal, ResourceType.tool)
    assert tools.allowed_optional_tools() is None
    assert tools.allowed_mcp_tools() == set()
    assert tools.exec_override() is None
    assert models.redacted_model_access() == {"llm": []}
    with account.account_context("d"):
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
    from deeptutor.access.casdoor_resources import listing_candidates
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
    assert ("workspace:course:kb:own", "account:d:workspace:course:kb:own", True) in candidates
    with workspace_context(WorkspaceScope("course", root.resolve(), content.resolve())):
        value = selected.resolve(
            Principal("d", ""), Action.read, Resource(ResourceType.knowledge_base, "own")
        )
        assert value.id == "account:d:workspace:course:kb:own"
        assert [operation for operation, _ in server.calls] == ["get-user"]
        # Context inheritance cannot transfer this storage scope to another account.
        assert not selected.check(
            Principal("a", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "own"),
        ).allowed
    with sqlite3.connect(runtime / "workspaces.sqlite3") as conn:
        conn.execute("DELETE FROM workspaces")
    with workspace_context(WorkspaceScope("course", root.resolve(), content.resolve())):
        assert not selected.check(
            Principal("d", ""),
            Action.read,
            Resource(ResourceType.knowledge_base, "own"),
        ).allowed
