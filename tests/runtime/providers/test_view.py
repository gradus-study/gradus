# Modified by the Gradus project, 2026.
"""build_tool_view: what a turn actually ends up with, end to end."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolResult
from deeptutor.runtime.providers.scope import ToolScope
from deeptutor.runtime.providers.view import build_tool_view
from deeptutor.runtime.registry.scoped_registry import ScopedToolRegistry
from deeptutor.runtime.registry.tool_registry import ToolRegistry

DOCUMENT_PROVIDER = "document"


class _McpTool(BaseTool):
    deferred = True

    def __init__(self, name: str, provider: str) -> None:
        self._name = name
        self.provider_id = provider
        self.provider_kind = "mcp"

    def get_definition(self) -> ToolDefinition:
        return ToolDefinition(
            name=self._name,
            description=f"desc {self._name}",
            raw_parameters={"type": "object", "properties": {}},
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        return ToolResult(content="ok")


class _FakeManager:
    def __init__(self) -> None:
        self.started = 0
        self.scopes: dict[str, list[_McpTool]] = {}
        self.scope_calls: list[str] = []
        self.scope_gate: asyncio.Event | None = None

    async def ensure_started(self) -> None:
        self.started += 1

    async def ensure_scope(self, owner: str) -> list[_McpTool]:
        self.scope_calls.append(owner)
        if self.scope_gate is not None:
            await self.scope_gate.wait()
        return self.scopes.get(owner, [])


@pytest.fixture
def registry() -> ToolRegistry:
    reg = ToolRegistry()
    reg.register(_McpTool("mcp_gh_search", "gh"))
    reg.register(_McpTool("mcp_document_search", DOCUMENT_PROVIDER))
    return reg


@pytest.fixture(autouse=True)
def _stub_providers(monkeypatch) -> _FakeManager:
    manager = _FakeManager()
    monkeypatch.setattr("deeptutor.services.mcp.get_mcp_manager", lambda: manager)
    monkeypatch.setattr("deeptutor.services.mcp.load_loaded_tools", lambda session_id: set())
    _grant(monkeypatch, None)
    return manager


def _grant(monkeypatch, value: set[str] | None) -> None:
    async def allowed():
        return value

    monkeypatch.setattr("deeptutor.access.tools.aallowed_mcp_tools", allowed)


@pytest.mark.asyncio
async def test_empty_pool_yields_an_empty_view() -> None:
    view = await build_tool_view(base_registry=ToolRegistry(), scope=ToolScope(session_id="s"))
    assert view.loader is None
    assert view.pool == ()
    assert view.manifest == ""


@pytest.mark.asyncio
async def test_admin_sees_every_configured_mcp_provider(registry, monkeypatch) -> None:
    _grant(monkeypatch, None)
    view = await build_tool_view(base_registry=registry, scope=ToolScope(session_id="s"))
    assert {t.name for t in view.pool} == {"mcp_gh_search", "mcp_document_search"}
    assert view.loader is not None
    assert "MCP server: gh" in view.manifest


@pytest.mark.asyncio
async def test_ungranted_user_gets_no_tools_but_keeps_the_gate(registry, monkeypatch) -> None:
    _grant(monkeypatch, set())
    view = await build_tool_view(base_registry=registry, scope=ToolScope(session_id="s"))
    assert view.pool == ()
    assert view.loader is None
    assert view.manifest == ""
    # Still a scoped view: dispatch must refuse a name the model invents.
    assert isinstance(view.registry, ScopedToolRegistry)
    result = await view.registry.execute("mcp_gh_search")
    assert result.success is False


@pytest.mark.asyncio
async def test_exclusive_capability_suppresses_configured_mcp_tools(registry, monkeypatch) -> None:
    _grant(monkeypatch, None)
    view = await build_tool_view(
        base_registry=registry,
        scope=ToolScope(session_id="s", exclusive_capability=True),
    )
    assert view.manifest == ""
    assert view.pool == ()
    assert view.loader is None


@pytest.mark.asyncio
async def test_a_failing_provider_degrades_instead_of_killing_the_turn(
    registry, monkeypatch
) -> None:
    def _boom() -> Any:
        raise RuntimeError("mcp is down")

    monkeypatch.setattr("deeptutor.services.mcp.get_mcp_manager", _boom)
    view = await build_tool_view(base_registry=registry, scope=ToolScope(session_id="s"))
    assert view.loader is None
    assert view.pool == ()
    assert isinstance(view.registry, ScopedToolRegistry)
    assert not (await view.registry.execute("mcp_gh_search")).success


@pytest.mark.asyncio
async def test_attach_adds_loaded_schemas_and_binds_the_live_list(registry, monkeypatch) -> None:
    _grant(monkeypatch, None)
    monkeypatch.setattr(
        "deeptutor.services.mcp.load_loaded_tools", lambda session_id: {"mcp_gh_search"}
    )
    view = await build_tool_view(base_registry=registry, scope=ToolScope(session_id="s"))
    live: list[dict[str, Any]] = []
    view.attach(live)
    assert [s["function"]["name"] for s in live] == ["mcp_gh_search"]

    # Bound: a later load_tools call reaches the same list the loop re-reads.
    assert view.loader is not None
    view.loader.load(["mcp_document_search"])
    assert [s["function"]["name"] for s in live] == [
        "mcp_gh_search",
        "mcp_document_search",
    ]


@pytest.mark.asyncio
async def test_attach_is_a_no_op_without_a_loader() -> None:
    view = await build_tool_view(base_registry=ToolRegistry(), scope=ToolScope(session_id="s"))
    live: list[dict[str, Any]] = []
    view.attach(live)
    assert live == []


@pytest.mark.asyncio
async def test_self_configured_servers_are_usable_without_an_admin_grant(
    registry, monkeypatch, _stub_providers
) -> None:
    """The headline of self-service: your own server works for you.

    ``grant.mcp_tools`` is deny-by-default, so routing an account's own server
    through it would make configuring one silently pointless.
    """
    _grant(monkeypatch, set())
    owned = _McpTool("mcp_mynotion_search", "mynotion")
    _stub_providers.scopes["u_ada"] = [owned]

    view = await build_tool_view(
        base_registry=registry,
        scope=ToolScope(owner_id="u_ada", session_id="s"),
    )

    assert {t.name for t in view.pool} == {"mcp_mynotion_search"}
    # Deployment servers stay denied — ownership authorises only what it owns.
    assert not any(t.name == "mcp_gh_search" for t in view.pool)


@pytest.mark.asyncio
async def test_owned_tools_live_in_the_overlay_not_the_process_registry(
    registry, monkeypatch, _stub_providers
) -> None:
    """Two accounts may legitimately name a server the same thing.

    The process registry is keyed by tool name and last-writer-wins, so a
    per-user tool published there would resolve one account's call into
    another's session.
    """
    _grant(monkeypatch, set())
    owned = _McpTool("mcp_mynotion_search", "mynotion")
    _stub_providers.scopes["u_ada"] = [owned]

    view = await build_tool_view(
        base_registry=registry,
        scope=ToolScope(owner_id="u_ada", session_id="s"),
    )

    assert view.registry.get("mcp_mynotion_search") is owned
    assert registry.get("mcp_mynotion_search") is None


@pytest.mark.asyncio
async def test_a_slow_personal_server_costs_only_its_own_tools(
    registry, monkeypatch, _stub_providers
) -> None:
    """This runs before the turn's first stream event.

    A third-party host that hangs must not present to the user as DeepTutor
    hanging, so the scope connect is bounded and the turn proceeds without it.
    """
    from deeptutor.runtime.providers import view as view_module
    from tests._support.timing import HeldAsyncioTimers

    timers = HeldAsyncioTimers(monkeypatch, view_module._OWNER_SCOPE_TIMEOUT_S)
    _grant(monkeypatch, None)
    _stub_providers.scope_gate = asyncio.Event()
    _stub_providers.scopes["u_ada"] = [_McpTool("mcp_slow_thing", "slow")]

    pending = asyncio.create_task(
        build_tool_view(
            base_registry=registry,
            scope=ToolScope(owner_id="u_ada", session_id="s"),
        )
    )
    timers.fire(await timers.next())
    view = await asyncio.wait_for(pending, timeout=5)

    assert not any(t.name == "mcp_slow_thing" for t in view.pool)
    # The deployment's tools still made it — the turn is not degraded further.
    assert {t.name for t in view.pool} == {"mcp_gh_search", "mcp_document_search"}


@pytest.mark.asyncio
async def test_workspace_selection_blocks_cached_loading_and_execution(registry, monkeypatch):
    monkeypatch.setattr(
        "deeptutor.services.mcp.load_loaded_tools",
        lambda _: {"mcp_gh_search", "mcp_document_search"},
    )
    view = await build_tool_view(
        base_registry=registry,
        scope=ToolScope(session_id="s", workspace_mcp=frozenset({"deployment:gh"})),
    )
    assert {tool.name for tool in view.pool} == {"mcp_gh_search"}
    assert {s["function"]["name"] for s in view.loader.initial_schemas()} == {"mcp_gh_search"}
    assert view.loader.load(["mcp_document_search"])["unknown"] == ["mcp_document_search"]
    assert not (await view.registry.execute("mcp_document_search")).success
    assert (await view.registry.execute("mcp_gh_search")).success


@pytest.mark.asyncio
async def test_workspace_selection_cannot_expand_account_grant(registry, monkeypatch):
    _grant(monkeypatch, set())
    view = await build_tool_view(
        base_registry=registry, scope=ToolScope(workspace_mcp=frozenset({"deployment:gh"}))
    )
    assert not view.pool
    assert not (await view.registry.execute("mcp_gh_search")).success


@pytest.mark.asyncio
async def test_workspace_can_disable_owned_mcp_without_grant_escalation(registry, _stub_providers):
    own = _McpTool("mcp_owned_search", "owned")
    own.owner = "alice"
    _stub_providers.scopes["alice"] = [own]
    view = await build_tool_view(
        base_registry=registry,
        scope=ToolScope(owner_id="alice", workspace_mcp=frozenset({"account:owned"})),
    )
    assert {tool.name for tool in view.pool} == {"mcp_owned_search"}
    assert not (await view.registry.execute("mcp_gh_search")).success
    disabled = await build_tool_view(
        base_registry=registry, scope=ToolScope(owner_id="alice", workspace_mcp=frozenset())
    )
    assert not disabled.pool
    assert not (await disabled.registry.execute("mcp_gh_search")).success
