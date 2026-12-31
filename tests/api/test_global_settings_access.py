# MIT-licensed project file (not derived from DeepTutor sources).
"""Ordinary accounts do not change deployment settings or run site checks."""

import asyncio
import json
from types import SimpleNamespace

from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from deeptutor.api.routers import capabilities_settings, system
from deeptutor.api.routers.auth import require_auth
from deeptutor.core.errors import AccessError
from deeptutor.services.path_service import PathService
from tests._knowledge_router_import import import_knowledge_router
from tests._support.auth import signed_session_token

KB = "/api/knowledge-bases"
STUDENTS = ("alice", "bob")


@pytest.fixture
def site(make_user, monkeypatch, mu_isolated_root):
    from deeptutor.multi_user.paths import get_admin_path_service
    from deeptutor.services.config import capabilities_settings as capability_store
    from deeptutor.services.config.model_catalog import ModelCatalogService

    knowledge = import_knowledge_router()
    users = {
        name: make_user(name, role="admin" if name == "operator" else "user")
        for name in (*STUDENTS, "operator")
    }
    calls = []
    agents_yaml = mu_isolated_root / "agents.yaml"
    monkeypatch.setattr(capability_store, "_agents_yaml_path", lambda: agents_yaml)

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
                            "binding": "custom",
                            "base_url": "http://models.internal/v1",
                            "api_key": "site-model-key",
                            "models": models,
                        }
                    ],
                }
            },
        }
    )

    async def complete(**kwargs):
        calls.append(("paid-llm", kwargs["model"]))
        return "OK"

    monkeypatch.setattr(system, "llm_complete", complete)
    monkeypatch.setattr(
        system,
        "get_llm_config",
        lambda: SimpleNamespace(
            model="one", base_url="http://models.internal/v1", api_key="k", binding="custom"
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
    app.include_router(system.router, prefix="/api/system", dependencies=signed_in)
    app.include_router(
        capabilities_settings.router, prefix="/api/capabilities", dependencies=signed_in
    )

    @app.exception_handler(AccessError)
    async def denied(request: Request, exc: AccessError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    client = TestClient(app)

    def call(user, method, path, **kwargs):
        account = users[user]
        token = signed_session_token(account.id)
        return client.request(method, path, headers={"Authorization": "Bearer " + token}, **kwargs)

    def state():
        return (
            catalog.load()["services"]["llm"]["active_model_id"],
            agents_yaml.read_text() if agents_yaml.exists() else "",
        )

    yield SimpleNamespace(call=call, state=state, calls=calls, users=users, client=client)
    client.close()


def _manager(user):
    from deeptutor.knowledge.manager import KnowledgeBaseManager

    root = user.scope.root / "knowledge_bases"
    root.mkdir(parents=True, exist_ok=True)
    return KnowledgeBaseManager(str(root))


SETTINGS = {
    "active-model": (
        "PUT",
        f"{KB}/rag-pipelines/active-model",
        {"kind": "llm", "profile_id": "p1", "model_id": "m2"},
    ),
    "capabilities": ("PUT", "/api/capabilities/settings", {"chat": {"max_rounds": 1}}),
}
SITE_CALLS = {
    "test-llm": ("POST", "/api/system/test/llm", None),
    "test-embeddings": ("POST", "/api/system/test/embeddings", None),
    "test-search": ("POST", "/api/system/test/search", None),
}


@pytest.mark.parametrize("student", STUDENTS)
@pytest.mark.parametrize("name", [*SETTINGS, *SITE_CALLS])
def test_students_are_refused_and_nothing_happens(site, student, name):
    method, path, body = {**SETTINGS, **SITE_CALLS}[name]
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


@pytest.mark.parametrize("name", SITE_CALLS)
def test_admin_still_runs_site_tests(site, name):
    method, path, body = SITE_CALLS[name]
    response = site.call("operator", method, path, json=body)
    assert response.status_code == 200, response.text
    assert site.calls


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
    assert {"web_fetch", "ask_user"} <= set(tools)
    assert result.success is allowed
    assert len(ran) == int(allowed)
    assert ("private repositories" in result.content) is allowed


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
    from tests._support.libraries import create_library

    for owner in ("alice", "operator"):
        manager = _manager(site.users[owner])
        create_library(manager, "k")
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
