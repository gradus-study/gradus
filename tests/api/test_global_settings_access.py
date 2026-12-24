# MIT-licensed project file (not derived from DeepTutor sources).
"""Ordinary accounts neither change deployment settings nor drive server agents."""

import asyncio
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.services.path_service import PathService

from deeptutor.api.routers import capabilities_settings, marginnote4, subagents, system
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.services.auth import create_token
from deeptutor.services.subagent.types import ConsultResult, DetectResult
from tests._knowledge_router_import import import_knowledge_router

KB = "/api/knowledge-bases"
STUDENTS = ("alice", "bob")


@pytest.fixture
def site(make_user, monkeypatch, mu_isolated_root):
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.services.config import capabilities_settings as capability_store
    from deeptutor.services.config import get_runtime_settings_service
    from deeptutor.services.config.model_catalog import ModelCatalogService

    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in (*STUDENTS, "operator")
    }
    calls = []
    agents_yaml = mu_isolated_root / "agents.yaml"
    monkeypatch.setattr(capability_store, "_agents_yaml_path", lambda: agents_yaml)

    runtime = get_runtime_settings_service()
    runtime.save_ima({"client_id": "site-client", "api_key": "site-ima-key"})
    runtime.save_lightrag_server(
        {"server_url": "http://lightrag.internal:9621", "api_key": "site-lightrag-key"}
    )
    catalog = ModelCatalogService.get_instance(
        get_admin_path_service().get_settings_file("model_catalog")
    )
    models = [
        {"id": "m1", "name": "One", "model": "one"},
        {"id": "m2", "name": "Two", "model": "two"},
    ]
    catalog.save(
        {
            "version": 1,
            "services": {
                "llm": {
                    "active_profile_id": "p1",
                    "active_model_id": "m1",
                    "profiles": [
                        {
                            "id": "p1",
                            "name": "Site",
                            "binding": "openai",
                            "base_url": "http://models.internal/v1",
                            "api_key": "site-model-key",
                            "models": models,
                        }
                    ],
                }
            },
        }
    )

    class Backend:
        local_cli = True

        async def consult(self, message, *, cwd=None, on_event=None, **kwargs):
            calls.append(("consult", message, cwd))
            return ConsultResult(success=True, final_text="ran", session_id="s")

    async def detect():
        calls.append(("detect",))
        return [DetectResult("codex", "Codex", available=True, version="1")]

    async def options(*args):
        calls.append(("options", *args))
        return [] if not args else SimpleNamespace(to_dict=lambda: {"kind": args[0]})

    async def probe(*args, **kwargs):
        calls.append(("probe", *args))
        return SimpleNamespace(
            ok=True, base_url=args[0], error="", name="Site library", to_dict=lambda: {"ok": True}
        )

    async def compat(*args):
        calls.append(("paid-model", *args))
        return {"compatible": True}

    async def complete(**kwargs):
        calls.append(("paid-llm", kwargs["model"]))
        return "OK"

    monkeypatch.setattr(subagents, "detect_all", detect)
    monkeypatch.setattr("deeptutor.services.subagent.get_backend", lambda kind: Backend())
    monkeypatch.setattr("deeptutor.services.subagent.models.list_backend_options", options)
    monkeypatch.setattr("deeptutor.services.subagent.models.sync_backend_options", options)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.lightrag_server.probe.probe_server", probe
    )
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.ima.probe.probe_knowledge_base",
        lambda client_id, api_key, library: probe(client_id, api_key, library),
    )

    class Ima:
        def __init__(self, config):
            self.config = config

        async def search_knowledge_bases(self, **kwargs):
            calls.append(("ima-list", self.config.client_id, self.config.api_key))
            return {"knowledge_bases": [], "next_cursor": "", "is_end": True}

    monkeypatch.setattr(knowledge, "ImaClient", Ima)
    monkeypatch.setattr(knowledge, "_probe_graphrag_model_compatibility", compat)
    monkeypatch.setattr(system, "llm_complete", complete)
    monkeypatch.setattr(
        system,
        "get_llm_config",
        lambda: SimpleNamespace(
            model="one", base_url="http://models.internal/v1", api_key="k", binding="openai"
        ),
    )

    def broken(*args, **kwargs):
        calls.append(("site-service",))
        raise RuntimeError("http://models.internal refused")

    monkeypatch.setattr(system, "get_embedding_config", broken)
    monkeypatch.setattr(system, "resolve_search_runtime_config", broken)

    app = FastAPI()
    signed_in = [Depends(require_auth)]
    app.include_router(knowledge.router, prefix="/api", dependencies=signed_in)
    app.include_router(subagents.router, prefix="/api/subagents", dependencies=signed_in)
    app.include_router(system.router, prefix="/api/system", dependencies=signed_in)
    app.include_router(marginnote4.router, prefix="/api/marginnote4")
    app.include_router(
        capabilities_settings.router, prefix="/api/capabilities", dependencies=signed_in
    )

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user, method, path, **kwargs):
        account = users[user]
        token = create_token(account.username, account.role, account.id)
        return client.request(method, path, headers={"Authorization": "Bearer " + token}, **kwargs)

    def state():
        return (
            runtime.load_ima(include_process_overrides=False),
            runtime.load_graphrag(),
            catalog.load()["services"]["llm"]["active_model_id"],
            agents_yaml.read_text() if agents_yaml.exists() else "",
        )

    yield SimpleNamespace(call=call, state=state, calls=calls, users=users, client=client)
    client.close()


SETTINGS = {
    "ima": ("PUT", f"{KB}/rag-pipelines/ima/config", {"client_id": "x", "api_key": "y"}),
    "graphrag": ("PUT", f"{KB}/rag-pipelines/graphrag/config", {"community_level": 4}),
    "active-model": (
        "PUT",
        f"{KB}/rag-pipelines/active-model",
        {"kind": "llm", "profile_id": "p1", "model_id": "m2"},
    ),
    "capabilities": ("PUT", "/api/capabilities/settings", {"chat": {"max_rounds": 1}}),
}
SITE_CALLS = {
    "graphrag-model": (
        "POST",
        f"{KB}/rag-pipelines/graphrag/model-compatibility",
        {"profile_id": "p1", "model_id": "m1"},
    ),
    "test-llm": ("POST", "/api/system/test/llm", None),
    "test-embeddings": ("POST", "/api/system/test/embeddings", None),
    "test-search": ("POST", "/api/system/test/search", None),
}
AGENTS = {
    "detect": ("GET", "/api/subagents/detect", None),
    "options": ("GET", "/api/subagents/backends/options", None),
    "sync": ("POST", "/api/subagents/backends/codex/sync", None),
    "connect": ("POST", "/api/subagents/connections", {"name": "cli", "agent_kind": "codex"}),
    "message": ("POST", "/api/subagents/connections/old/message", {"message": "ls"}),
}


def _old_connection(user):
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    root = user.scope.root / "knowledge_bases"
    KnowledgeBaseManager(str(root)).register_subagent_connection("old", "codex")


@pytest.mark.parametrize("student", STUDENTS)
@pytest.mark.parametrize("name", [*SETTINGS, *SITE_CALLS, *AGENTS])
def test_students_are_refused_and_nothing_happens(site, student, name):
    _old_connection(site.users[student])
    method, path, body = {**SETTINGS, **SITE_CALLS, **AGENTS}[name]
    before = site.state()
    response = site.call(student, method, path, json=body)
    assert response.status_code == 403, (response.status_code, response.text, site.calls)
    assert "internal" not in response.text
    assert site.state() == before
    assert site.calls == []


@pytest.mark.parametrize("name", SETTINGS)
def test_admin_still_changes_settings(site, name):
    method, path, body = SETTINGS[name]
    before = site.state()
    response = site.call("operator", method, path, json=body)
    assert response.status_code == 200, response.text
    assert site.state() != before


@pytest.mark.parametrize("name", [*SITE_CALLS, *AGENTS])
def test_admin_still_runs_site_tests_and_agents(site, name):
    _old_connection(site.users["operator"])
    method, path, body = {**SITE_CALLS, **AGENTS}[name]
    response = site.call("operator", method, path, json=body)
    assert response.status_code == 200, response.text
    assert name == "connect" or site.calls


def test_a_student_can_still_list_and_remove_an_old_connection(site):
    _old_connection(site.users["alice"])
    rows = site.call("alice", "GET", "/api/subagents/connections").json()["connections"]
    assert [row["name"] for row in rows] == ["old"]
    assert site.call("alice", "DELETE", "/api/subagents/connections/old").status_code == 200
    assert site.call("alice", "GET", "/api/subagents/connections").json()["connections"] == []


@pytest.mark.parametrize("user, runs", [("alice", False), ("operator", True)])
def test_chat_turns_follow_the_same_agent_rule(site, user, runs):
    """The WebSocket turn reaches an agent by selecting it or by handing over the turn."""
    from deeptutor.access.account import account_context
    from deeptutor.capabilities.handoff.capability import HandoffCapability, HandoffError
    from deeptutor.capabilities.subagent.binding import connection_for_turn
    from deeptutor.core.context import UnifiedContext

    _old_connection(site.users[user])

    class Stream:
        def __getattr__(self, name):
            async def record(*args, **kwargs):
                pass

            return record

    async def hand_over():
        context = UnifiedContext(user_message="ls", knowledge_bases=["old"])
        assert (connection_for_turn(context) is not None) is runs
        await HandoffCapability()._subagent(context, Stream(), "old")

    with account_context(user):
        if runs:
            asyncio.run(hand_over())
        else:
            with pytest.raises(HandoffError):
                asyncio.run(hand_over())
    assert [call[0] for call in site.calls] == (["consult"] if runs else [])


def test_students_never_use_or_see_site_retrieval_credentials(site):
    config = site.call("alice", "GET", f"{KB}/rag-pipelines/ima/config")
    assert config.json() == {"client_id": "", "api_key_set": False, "configured": False}
    assert site.call("alice", "POST", f"{KB}/list-ima", json={}).status_code == 400
    site.call("alice", "POST", f"{KB}/probe-ima", json={"knowledge_base_id": "k"})
    site.call("alice", "POST", f"{KB}/connect-ima", json={"name": "a", "knowledge_base_id": "k"})
    url = "http://lightrag.internal:9621"
    site.call(
        "alice",
        "POST",
        f"{KB}/probe-lightrag-server",
        json={"server_url": url, "use_saved_api_key": True},
    )
    site.call(
        "alice", "POST", f"{KB}/connect-lightrag-server", json={"name": "b", "server_url": url}
    )
    stored = site.call("alice", "GET", f"{KB}/configs").text
    assert "site-" not in json.dumps(site.calls) + stored


def test_student_credentials_and_admin_defaults_still_connect(site):
    own = {"client_id": "own", "api_key": "own-key"}
    assert site.call("alice", "POST", f"{KB}/list-ima", json=own).status_code == 200
    assert site.call("operator", "POST", f"{KB}/list-ima", json={}).status_code == 200
    assert site.calls == [
        ("ima-list", "own", "own-key"),
        ("ima-list", "site-client", "site-ima-key"),
    ]
    assert site.call("operator", "GET", f"{KB}/rag-pipelines/ima/config").json()["configured"]


def _manager(user):
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    root = user.scope.root / "knowledge_bases"
    root.mkdir(parents=True, exist_ok=True)
    return KnowledgeBaseManager(str(root))


def _assign(student, library):
    """Let ``student`` read one of the administrator's libraries."""
    from tests.casdoor_fake import load_grant, save_grant

    grant = load_grant(student)
    grant["knowledge_bases"] = [
        *grant["knowledge_bases"],
        {"resource_id": f"admin:kb:{library}"},
    ]
    save_grant(student, grant)


@pytest.fixture
def ima_clients(monkeypatch):
    """The credentials every IMA request would have been sent with."""
    from deeptutor.services.rag.pipelines.ima import client, inventory

    monkeypatch.setattr(inventory, "_CACHE", {})
    used = []

    class Client:
        def __init__(self, config, **kwargs):
            used.append((config.client_id, config.api_key))

        def __getattr__(self, name):
            async def offline(*args, **kwargs):
                raise RuntimeError("offline")

            return offline

    monkeypatch.setattr(client, "ImaClient", Client)
    return used


@pytest.mark.parametrize(
    "actor, ref, owner, borrowed",
    [
        ("alice", "old", "alice", False),
        ("operator", "account:alice:kb:old", "alice", False),
        ("operator", "old", "operator", True),
        ("alice", "admin:kb:old", "operator", True),
    ],
)
def test_ima_libraries_borrow_the_site_account_only_from_the_admin_store(
    site, ima_clients, actor, ref, owner, borrowed
):
    from deeptutor.access.account import account_context
    from deeptutor.access.knowledge import resolve_for_rag, resolve_kb_manifest
    from deeptutor.capabilities.ima.binding import resolve_client
    from deeptutor.services.rag.pipelines.ima.config import ImaNotConfiguredError
    from deeptutor.services.rag.pipelines.ima.pipeline import ImaPipeline

    _manager(site.users[owner]).register_ima_kb("old", "", "", "library")
    if owner != actor and owner == "operator":
        _assign(actor, "old")
    with account_context(actor):
        resource = resolve_for_rag(ref)
        answer = asyncio.run(
            ImaPipeline(kb_base_dir=str(resource.base_dir)).search("q", resource.name)
        )
        resolve_kb_manifest(ref)
        if borrowed:
            assert set(ima_clients) == {("site-client", "site-ima-key")}
            assert len(ima_clients) == 2
            resolve_client(ref)
            return
        assert ima_clients == []
        assert answer["error_type"] == "not_configured"
        assert "your own IMA client ID and API key" in json.dumps(answer)
        for write in (False, True):
            with pytest.raises(ImaNotConfiguredError, match="your own"):
                resolve_client(ref, for_write=write)


def test_an_ima_library_with_its_own_credentials_still_works(site, ima_clients):
    from deeptutor.access.account import account_context
    from deeptutor.capabilities.ima.binding import resolve_client

    _manager(site.users["alice"]).register_ima_kb("own", "own", "own-key", "library")
    with account_context("alice"):
        resolve_client("own", for_write=True)
    assert ima_clients == [("own", "own-key")]


@pytest.mark.parametrize("user, allowed", [("alice", False), ("bob", False), ("operator", True)])
def test_the_github_tool_belongs_to_administrators(site, monkeypatch, user, allowed):
    from deeptutor.access.account import account_context
    from deeptutor.agents._shared.tool_composition import ToolMountFlags, compose_enabled_tools
    from deeptutor.runtime.registry.tool_registry import get_tool_registry
    from deeptutor.tools import github_query

    ran = []

    async def run(argv, timeout_s):
        ran.append(argv)
        return 0, "private repositories", ""

    monkeypatch.setattr(github_query, "_default_gh_available", lambda: True)
    monkeypatch.setattr(github_query, "_default_command_runner", run)
    registry = get_tool_registry()
    with account_context(user):
        tools = compose_enabled_tools(
            registry=registry,
            requested_tools=["github"],
            optional_whitelist=[],
            mount_flags=ToolMountFlags(),
        )
        result = asyncio.run(registry.execute("github", query_type="api", target="user/repos"))
    assert ("github" in tools) is allowed
    assert {"web_fetch", "ask_user", "cron"} <= set(tools)
    assert result.success is allowed
    assert len(ran) == int(allowed)
    assert ("private repositories" in result.content) is allowed


@pytest.mark.parametrize(
    "actor, ref, writes",
    [("alice", "admin:kb:vault", False), ("alice", "own", True), ("operator", "vault", True)],
)
def test_a_vault_is_written_only_with_write_access(site, tmp_path, actor, ref, writes, monkeypatch):
    from deeptutor.access.account import account_context
    from deeptutor.capabilities.obsidian.capability import ObsidianCapability
    from deeptutor.core.context import UnifiedContext
    from deeptutor.runtime.registry.tool_registry import get_tool_registry

    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "n.md").write_text("course note")
    monkeypatch.setenv("DEEPTUTOR_LINKED_FOLDER_ROOTS", str(vault))
    _manager(site.users["operator"]).register_obsidian_vault("vault", str(vault))
    _manager(site.users["alice"]).register_obsidian_vault("own", str(vault))
    _assign("alice", "vault")
    context = UnifiedContext(user_message="x", knowledge_bases=[ref])
    capability = ObsidianCapability()

    def run(tool, **kwargs):
        # A reference the model makes up never replaces the selected library.
        forged = {"_vault_ref": "own", **kwargs}
        return asyncio.run(
            get_tool_registry().execute(tool, **capability.augment_kwargs(tool, forged, context))
        )

    with account_context(actor):
        assert run("obsidian_read", note="n.md").success
        results = [
            run("obsidian_append", note="n.md", content="more"),
            run("obsidian_set_property", note="n.md", key="k", value="v"),
            run("obsidian_create_note", path="new.md", content="text"),
        ]
    assert [result.success for result in results] == [writes] * 3, results
    assert (vault / "new.md").exists() is writes
    assert ((vault / "n.md").read_text() == "course note") is not writes
    assert str(vault) not in "".join(result.content for result in results)


def test_only_writers_manage_marginnote_devices(site, monkeypatch):
    # Devices sync without a session, into the administrator's workspace.
    owner = PathService(workspace_root=site.users["operator"].scope.root)
    monkeypatch.setattr(PathService, "_instance", owner)
    database = owner.user_data_dir / "marginnote4" / "mn.db"
    _manager(site.users["operator"]).register_marginnote4_kb("mn")
    _assign("alice", "mn")
    root = "/api/marginnote4"

    def call(user, method, path, library, **kwargs):
        account = site.users[user]
        token = create_token(account.username, account.role, account.id)
        headers = {"Authorization": "Bearer " + token, "X-MN4-KB": library}
        return site.client.request(method, root + path, headers=headers, **kwargs)

    # Reading never creates the administrator's store either.
    assert call("alice", "GET", "/devices", "admin:kb:mn").status_code == 403
    assert not database.exists()
    paired = call("operator", "POST", "/pair", "mn", json={"device_name": "Teacher iPad"})
    assert paired.status_code == 200, paired.text
    assert database.exists()
    device = paired.json()["device_id"]
    refused = {
        "pair": call("alice", "POST", "/pair", "admin:kb:mn", json={"device_name": "evil"}),
        "devices": call("alice", "GET", "/devices", "admin:kb:mn"),
        "revoke": call("alice", "DELETE", f"/devices/{device}", "admin:kb:mn"),
        "status": call("alice", "GET", "/status", "admin:kb:mn"),
    }
    assert {name: r.status_code for name, r in refused.items()} == dict.fromkeys(refused, 403)
    assert "Teacher iPad" not in "".join(r.text for r in refused.values())
    listed = call("operator", "GET", "/devices", "mn").json()
    assert [(row["device_name"], row["active"]) for row in listed] == [("Teacher iPad", True)]
    assert call("operator", "DELETE", f"/devices/{device}", "mn").status_code == 200
    # A library of one's own, or none at all, keeps answering.
    _manager(site.users["alice"]).register_marginnote4_kb("mine")
    for library in ("mine", "default"):
        assert call("alice", "GET", "/devices", library).json() == []


@pytest.mark.parametrize(
    "actor, ref, borrowed",
    [("alice", "k", False), ("operator", "account:alice:kb:k", False), ("operator", "k", True)],
)
def test_github_sync_uses_the_site_token_only_for_admin_libraries(
    site, monkeypatch, actor, ref, borrowed
):
    import httpx

    from deeptutor.services.github_source.client import GitHubClient

    monkeypatch.setenv("GITHUB_TOKEN", "site-github-token")
    for owner in ("alice", "operator"):
        manager = _manager(site.users[owner])
        (manager.base_dir / "k" / "raw").mkdir(parents=True)
        manager.register_knowledge_base("k")
        manager.add_github_source("k", "org/private", "main", "", "*.md")
    sent = []

    def respond(request):
        sent.append(request.headers.get("Authorization"))
        return httpx.Response(404, json={"message": "Not Found"})

    real = GitHubClient.__init__

    def offline(self, **kwargs):
        kwargs["client_factory"] = lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond))
        real(self, **kwargs)

    monkeypatch.setattr(GitHubClient, "__init__", offline)
    response = site.call(actor, "POST", f"{KB}/{ref}/sync-github")
    assert response.status_code == 200, response.text
    assert sent == ["Bearer site-github-token" if borrowed else None]
