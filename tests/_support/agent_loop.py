# Modified by the Gradus project, 2026.
"""A scripted model, offline tools and a set-up site for tests of the agent loop."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.capabilities.mastery import MASTERY_TOOL_NAMES
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.core.trace import ANSWER_BEARING_CALL_KINDS
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.runtime.stream_bus import StreamBus


async def _collect_bus_events(bus: StreamBus) -> tuple[list[StreamEvent], asyncio.Task[Any]]:
    events: list[StreamEvent] = []

    async def _consume() -> None:
        async for event in bus.subscribe():
            events.append(event)

    consumer = asyncio.create_task(_consume())
    await asyncio.sleep(0)
    return events, consumer  # type: ignore[return-value]


def _llm_chunk(
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    usage: Any = None,
    finish_reason: str | None = None,
    reasoning_content: str | None = None,
    provider_specific_fields: dict[str, Any] | None = None,
) -> SimpleNamespace:
    delta_fields: dict[str, Any] = {"content": content}
    if reasoning_content is not None:
        delta_fields["reasoning_content"] = reasoning_content
    if tool_calls is not None:
        delta_fields["tool_calls"] = [
            SimpleNamespace(
                index=tc.get("index", i),
                id=tc.get("id"),
                extra_content=tc.get("extra_content"),
                function=SimpleNamespace(
                    name=tc.get("name"),
                    arguments=tc.get("arguments"),
                ),
            )
            for i, tc in enumerate(tool_calls)
        ]
    else:
        delta_fields["tool_calls"] = None
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(**delta_fields),
                finish_reason=finish_reason,
                provider_specific_fields=provider_specific_fields,
            )
        ],
        usage=usage,
    )


async def _async_llm_stream(chunks: list[SimpleNamespace]):
    for chunk in chunks:
        yield chunk


class _ScriptedChatClient:
    """The model provider's client, which is all that the tests of the loop replace."""

    def __init__(self, scripted: list[list[SimpleNamespace]]) -> None:
        self._script = list(scripted)
        self.call_count = 0
        self.calls: list[dict[str, Any]] = []

        class _Completions:
            def __init__(self, parent: _ScriptedChatClient) -> None:
                self.parent = parent

            async def create(self, **kwargs):
                self.parent.call_count += 1
                self.parent.calls.append({**kwargs, "messages": list(kwargs.get("messages") or [])})
                if not self.parent._script:
                    raise RuntimeError("Scripted client exhausted")
                return _async_llm_stream(self.parent._script.pop(0))

        class _Chat:
            def __init__(self, parent: _ScriptedChatClient) -> None:
                self.completions = _Completions(parent)

        self.chat = _Chat(self)


class _Registry:
    # Protocol scenarios need controlled pause, checkpoint, and source-image results.
    def __init__(self) -> None:
        self.executed: list[dict[str, Any]] = []

    def deferred_tools(self):
        return []

    def get_enabled(self, names):
        return [SimpleNamespace(name=name) for name in names if name in {"web_search", "ask_user"}]

    def build_prompt_text(self, _enabled, **_kwargs):
        return "- `web_search` - Search the web"

    def build_openai_schemas(self, _enabled):
        return [
            {
                "type": "function",
                "function": {
                    "name": "web_search",
                    "description": "Search",
                    "parameters": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "ask_user",
                    "description": "Ask the user",
                    "parameters": {
                        "type": "object",
                        "properties": {"questions": {"type": "array"}},
                        "required": ["questions"],
                    },
                },
            },
        ]

    async def execute(self, name: str, **kwargs):
        self.executed.append({"name": name, "kwargs": kwargs})
        return ToolResult(
            content="tool answer",
            sources=[{"tool": name}],
            metadata={"tool": name},
            success=True,
        )


class _LoopTestTool(BaseTool):
    def __init__(
        self,
        name: str,
        *,
        result: ToolResult | None = None,
        registry: Any = None,
        add_images: bool = False,
    ) -> None:
        self._name = name
        self.result = result or ToolResult(content="tool answer", success=True)
        self.calls: list[dict[str, Any]] = []
        self.registry = registry
        self.add_images = add_images

    def get_definition(self) -> ToolDefinition:
        parameters = [
            ToolParameter(
                name="query",
                type="string",
                description="Synthetic query used by the test.",
                required=False,
            )
        ]
        if self._name == "ask_user":
            parameters = [
                ToolParameter(
                    name="questions",
                    type="array",
                    description="Synthetic questions used by the test.",
                    required=False,
                    items={"type": "object"},
                )
            ]
        return ToolDefinition(
            name=self._name,
            description="Synthetic tool registered for the agent-loop test.",
            parameters=parameters,
        )

    async def execute(self, **kwargs: Any) -> ToolResult:
        self.calls.append(kwargs)
        if self.registry is not None:
            self.registry.executed.append({"name": self._name, "kwargs": kwargs})
        result = ToolResult(
            content=self.result.content,
            sources=list(self.result.sources),
            metadata=dict(self.result.metadata),
            success=self.result.success,
            terminate_turn=self.result.terminate_turn,
            pause_for_user=self.result.pause_for_user,
            model_message=self.result.model_message,
        )
        if self.add_images:
            count = len(self.calls)
            result.model_message = {
                "role": "user",
                "content": [
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{count}{i}"},
                    }
                    for i in range(2)
                ],
            }
        return result


class _TrackingAskUserTool(BaseTool):
    def __init__(self, registry: Any) -> None:
        from deeptutor.tools.builtin import AskUserTool

        self._delegate = AskUserTool()
        self.registry = registry

    def get_definition(self) -> ToolDefinition:
        return self._delegate.get_definition()

    async def execute(self, **kwargs: Any) -> ToolResult:
        self.registry.executed.append({"name": "ask_user", "kwargs": kwargs})
        return await self._delegate.execute(**kwargs)


@pytest.fixture(autouse=True)
def registered_test_tools():
    """Temporarily register offline tools without replacing tool selection."""
    registry = get_tool_registry()
    names = ("web_search", *MASTERY_TOOL_NAMES)
    previous = {name: registry.get(name) for name in names}
    registry.executed = []
    for name in names:
        registry.register(_LoopTestTool(name, registry=registry))
    previous_ask_user = registry.get("ask_user")
    registry.register(_TrackingAskUserTool(registry))
    try:
        yield registry
    finally:
        if previous_ask_user is None:
            registry.unregister("ask_user")
        else:
            registry.register(previous_ask_user)
        for name, tool in previous.items():
            if tool is None:
                registry.unregister(name)
            else:
                registry.register(tool)


@pytest.fixture(autouse=True)
def no_sandbox(monkeypatch: pytest.MonkeyPatch):
    """The same tool list on every machine: running code needs a sandbox, and this one is down."""
    from deeptutor.services.sandbox import reset_sandbox_service
    from deeptutor.services.sandbox.config import RUNNER_URL_ENV

    monkeypatch.setenv(RUNNER_URL_ENV, "http://127.0.0.1:9")
    reset_sandbox_service()
    yield
    reset_sandbox_service()


@pytest.fixture(autouse=True)
def loop_libraries(casdoor_kbs):
    casdoor_kbs("kb-a", "kb-b")


def loop_catalog(model: str = "gpt-test", binding: str = "openai", **fields: Any) -> dict[str, Any]:
    """The administrator's settings with one model."""
    row = {"id": "m-default", "name": "Default", "model": model, **fields}
    profile = {
        "id": "p-default",
        "name": "Default",
        "binding": binding,
        "base_url": "https://models.test/v1",
        "api_key": "k",
        "models": [row],
    }
    llm = {
        "active_profile_id": "p-default",
        "active_model_id": "m-default",
        "profiles": [profile],
    }
    return {"version": 1, "services": {"llm": llm}}


@pytest.fixture(autouse=True)
def _isolated_runtime(casdoor_models) -> None:
    from deeptutor.capabilities.setup.binding import mark_intro_shown

    # First-run onboarding legitimately changes the next turn's system prompt.
    # Replay tests require stable configuration; setup owns onboarding tests.
    mark_intro_shown()
    casdoor_models(loop_catalog())


class LoopPlugin:
    """What every loop extension must have; a test adds the hooks that it is about."""

    name = "loop_probe"
    owned_tools: tuple[str, ...] = ()

    def is_active(self, context: UnifiedContext) -> bool:
        return True

    def system_block(self, context, *, language, prompts):  # noqa: ANN001
        return None

    def augment_kwargs(self, tool_name, kwargs, context):  # noqa: ANN001
        return kwargs

    def pre_loop_seed(self, context: UnifiedContext) -> str:
        return ""


@pytest.fixture(name="install_plugin")
def _install_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Install a package that offers a loop extension, as pip would."""
    from deeptutor.capabilities.registry import (
        EXTENSIONS_GROUP,
        discover_external_loop_capabilities,
    )

    def install(plugin: type[LoopPlugin]) -> None:
        package = tmp_path / "site-packages"
        info = package / "loop_probe-1.0.dist-info"
        info.mkdir(parents=True)
        (info / "METADATA").write_text("Name: loop-probe\nVersion: 1.0\n", encoding="utf-8")
        (info / "entry_points.txt").write_text(
            f"[{EXTENSIONS_GROUP}]\n{plugin.name} = {plugin.__module__}:{plugin.__qualname__}\n",
            encoding="utf-8",
        )
        monkeypatch.syspath_prepend(package)
        discover_external_loop_capabilities.cache_clear()

    yield install
    discover_external_loop_capabilities.cache_clear()


async def _run(pipeline: AgenticChatPipeline, context: UnifiedContext):
    bus = StreamBus()
    events, consumer = await _collect_bus_events(bus)
    await pipeline.run(context, bus)
    await asyncio.sleep(0)
    await bus.close()
    await consumer
    return events


def _contents(events: list[StreamEvent]) -> list[str]:
    return [e.content for e in events if e.type == StreamEventType.CONTENT]


def _answer_text(events: list[StreamEvent]) -> str:
    """Published answer chunks remain visible regardless of completion markers."""
    return "".join(
        event.content
        for event in events
        if event.type == StreamEventType.CONTENT
        and (
            not event.metadata.get("call_id")
            or event.metadata.get("call_kind") in ANSWER_BEARING_CALL_KINDS
        )
    )


def _call_roles(events: list[StreamEvent]) -> list[str]:
    """Ordered list of per-round call_role markers ('narration' | 'finish')."""
    return [
        str(e.metadata.get("call_role"))
        for e in events
        if e.type == StreamEventType.PROGRESS
        and e.metadata.get("call_state") == "complete"
        and "call_role" in e.metadata
    ]


def _result(events: list[StreamEvent]) -> StreamEvent:
    return [e for e in events if e.type == StreamEventType.RESULT][-1]
