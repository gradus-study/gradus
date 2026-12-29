# MIT-licensed project file (not derived from DeepTutor sources).
"""The numbers of real search results: the text the model reads and the rows the page lists agree.

The libraries, the web search, the tools and the loop are the product's own. Only the outside
servers and the model answer from memory.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from deeptutor.access.account import account_context
from deeptutor.agents.chat.agentic_pipeline import KB_SEED_CHARS_PER_KB, AgenticChatPipeline
from deeptutor.agents.loop.citation_numbers import TurnCitationLedger
from deeptutor.capabilities.setup.binding import mark_intro_shown
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.runtime.registry.tool_registry import get_tool_registry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.config.provider_runtime import ResolvedLLMConfig
from deeptutor.services.llm import config as llm_config_module
from deeptutor.tools.builtin import RAGTool
from tests._support.answering_sources import (
    ROW_NUMBER,
    OutsideServers,
    number_shown_for,
)
from tests._support.chat import model_catalog
from tests._support.pdf_fixtures import PDFBuilder

pytestmark = pytest.mark.real_llm_resolver

QUESTION = "Compare the sources"
WEB_RESULTS = [
    {
        "title": "Web one",
        "snippet": "First snippet line\nSecond snippet line",
        "link": "https://one.example",
    },
    {"title": "Web two", "snippet": "W2 snippet", "link": "https://two.example"},
]


@pytest.fixture(autouse=True)
def servers(
    library_search, explicit_account, casdoor_models, monkeypatch
) -> Iterator[OutsideServers]:
    """The site's model and web search are set up, and its connected libraries answer."""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    catalog = model_catalog()
    catalog["services"]["search"] = {
        "active_profile_id": "s",
        "profiles": [{"id": "s", "name": "Serper", "provider": "serper", "api_key": "k"}],
    }
    casdoor_models(catalog)
    # The offer to finish the setup would take part in the first conversation.
    mark_intro_shown()
    servers = OutsideServers()
    servers.web_results = WEB_RESULTS
    transport_async = httpx.AsyncHTTPTransport.handle_async_request
    transport_sync = httpx.HTTPTransport.handle_request
    servers.install(monkeypatch)
    outside_async = httpx.AsyncHTTPTransport.handle_async_request
    outside_sync = httpx.HTTPTransport.handle_request
    service_url = httpx.URL(library_search.url)

    # The fake outside servers must leave the real search service reachable.
    async def route_async(transport, request):
        if (request.url.host, request.url.port) == (service_url.host, service_url.port):
            return await transport_async(transport, request)
        return await outside_async(transport, request)

    def route_sync(transport, request):
        if (request.url.host, request.url.port) == (service_url.host, service_url.port):
            return transport_sync(transport, request)
        return outside_sync(transport, request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route_async)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", route_sync)
    yield servers
    assert servers.unserved == []


def book(*pages: str) -> bytes:
    pdf = PDFBuilder()
    for text in pages:
        pdf.add_page().text((72, 72), text)
    return pdf.to_bytes()


def tool_call(call_id: str, name: str, arguments: str) -> SimpleNamespace:
    function = SimpleNamespace(name=name, arguments=arguments)
    return SimpleNamespace(id=call_id, extra_content=None, function=function)


class ScriptedModel:
    """Asks for the tools of each round in turn, then answers "Done."."""

    def __init__(self, *rounds: list[SimpleNamespace]) -> None:
        self._rounds = list(rounds)
        #: The messages of every request.
        self.requests: list[list[dict[str, Any]]] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **request: Any) -> Any:
        self.requests.append(list(request["messages"]))
        calls = self._rounds.pop(0) if self._rounds else None

        async def stream() -> Any:
            for index, call in enumerate(calls or []):
                call.index = index
            delta = SimpleNamespace(content=None if calls else "Done.", tool_calls=calls)
            choice = SimpleNamespace(
                delta=delta,
                finish_reason="tool_calls" if calls else "stop",
                provider_specific_fields=None,
            )
            yield SimpleNamespace(choices=[choice], usage=None)

        return stream()

    def seed(self) -> str:
        """The passages that came with the question."""
        [seed] = [
            message["content"]
            for message in self.requests[0]
            if message["role"] == "user" and "[Knowledge Base Context]" in str(message["content"])
        ]
        return seed

    def tool_text(self, request: int) -> str:
        """The tool results that the given request carried."""
        return "\n\n".join(m["content"] for m in self.requests[request] if m["role"] == "tool")


async def ask(
    model: ScriptedModel, monkeypatch: pytest.MonkeyPatch, *libraries: str, **context: Any
) -> list[dict[str, Any]]:
    """Run a turn, and return the source rows the page got."""
    pipeline = AgenticChatPipeline(language="en")
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: model)
    bus = StreamBus()
    events: list[StreamEvent] = []

    async def read() -> None:
        async for event in bus.subscribe():
            events.append(event)

    page = asyncio.create_task(read())
    await asyncio.sleep(0)
    await pipeline.run(
        UnifiedContext(
            session_id="s1",
            user_message=QUESTION,
            knowledge_bases=list(libraries),
            enabled_tools=["web_search"],
            language="en",
            **context,
        ),
        bus,
    )
    await bus.close()
    await page
    return [
        row
        for event in events
        if event.type == StreamEventType.SOURCES
        for row in event.metadata["sources"]
    ]


@pytest.mark.parametrize("provider", ["library_search"])
@pytest.mark.asyncio
async def test_indexed_pages_are_numbered_as_the_text_is_built(libraries, provider: str) -> None:
    pages = book(
        "Preface", "Contents", "sources ROW-ONE\nsecond line", "sources ROW-TWO\nand\nmore\nlines"
    )
    library = libraries.site("kb", {"book.pdf": pages}, rag_provider=provider)
    await asyncio.to_thread(library.index)
    numberer = TurnCitationLedger().local_numberer()

    result = await RAGTool().execute(query="sources", kb_name="kb", _citation_numberer=numberer)

    assert result.content == (
        "[1] [book.pdf · page 3]\nsources ROW-ONE\nsecond line\n\n"
        "[2] [book.pdf · page 4]\nsources ROW-TWO\nand\nmore\nlines"
    )
    assert [(row["n"], row["page"]) for row in result.sources] == [(1, 3), (2, 4)]


@pytest.mark.asyncio
async def test_weknora_chunks_are_numbered_as_the_text_is_built(servers: OutsideServers) -> None:
    servers.weknora("kb", ("a", "W-ONE"), ("b", "W-TWO"))
    numberer = TurnCitationLedger().local_numberer()

    result = await RAGTool().execute(query="q", kb_name="kb", _citation_numberer=numberer)

    assert result.content == "[1] W-ONE\n\n---\n\n[2] W-TWO"
    assert [(row["n"], row["id"]) for row in result.sources] == [(1, "a"), (2, "b")]
    plain = await RAGTool().execute(query="q", kb_name="kb")
    assert plain.content == "W-ONE\n\n---\n\nW-TWO"
    assert [row["id"] for row in plain.sources] == ["a", "b"]
    assert all("n" not in row for row in plain.sources)


@pytest.mark.asyncio
async def test_agent_loop_numbers_seed_web_and_rag_from_one_counter(
    servers: OutsideServers, libraries, monkeypatch
) -> None:
    servers.kiwix("seed-a", ("Seed A1", "SEED-A1"), ("Seed A2", "SEED-A2"))
    servers.ima("ima-kb", ("IMA one", "IMA-1"), ("IMA two", "IMA-2"))
    pages = book("sources TM-1", "sources TM-2\nand\nmore")
    await asyncio.to_thread(
        libraries.site("tm-kb", {"book.pdf": pages}, rag_provider="library_search").index
    )
    model = ScriptedModel(
        [tool_call("c1", "web_search", '{"query": "web"}')],
        [
            tool_call("c2", "rag", '{"query": "sources", "kb_name": "tm-kb"}'),
            tool_call("c3", "rag", '{"query": "ima", "kb_name": "ima-kb"}'),
        ],
    )

    rows = await ask(model, monkeypatch, "seed-a")

    web_text = model.tool_text(1)
    [_web, tm_text, ima_text] = [m["content"] for m in model.requests[2] if m["role"] == "tool"]
    assert [row["n"] for row in rows] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert [
        (row.get("title") or row["file_name"], number_shown_for(text, passage))
        for row, (text, passage) in zip(
            rows,
            [
                (model.seed(), "SEED-A1"),
                (model.seed(), "SEED-A2"),
                (web_text, "Web one"),
                (web_text, "Web two"),
                (tm_text, "TM-1"),
                (tm_text, "TM-2"),
                (ima_text, "IMA-1"),
                (ima_text, "IMA-2"),
            ],
            strict=True,
        )
    ] == [
        ("Seed A1", 1),
        ("Seed A2", 2),
        ("Web one", 3),
        ("Web two", 4),
        ("book.pdf", 5),
        ("book.pdf", 6),
        ("IMA one", 7),
        ("IMA two", 8),
    ]
    shown = ROW_NUMBER.findall(model.seed() + "\n\n" + model.tool_text(2))
    assert shown == [str(number) for number in range(1, 9)]


class OrderedRag(RAGTool):
    """The product's search, whose answers arrive in the given order of libraries."""

    def __init__(self, *order: str) -> None:
        self._arrived = {name: asyncio.Event() for name in order}
        self.finished: list[str] = []

    async def execute(self, **arguments: Any) -> Any:
        result = await super().execute(**arguments)
        name = arguments["kb_name"]
        async with asyncio.timeout(30):
            for earlier, arrived in self._arrived.items():
                if earlier == name:
                    break
                await arrived.wait()
        self.finished.append(name)
        self._arrived[name].set()
        return result


@pytest.fixture
def reversed_rag() -> Iterator[OrderedRag]:
    registry = get_tool_registry()
    product = registry.get("rag")
    tool = OrderedRag("seed-b", "seed-a", "ima-kb", "tm-kb")
    registry.register(tool)
    yield tool
    registry.register(product)


@pytest.mark.asyncio
async def test_agent_loop_parallel_completion_order_does_not_change_citation_numbers(
    servers: OutsideServers, libraries, reversed_rag: OrderedRag, monkeypatch
) -> None:
    """Two libraries searched with the question and two parallel tools finish reversed."""
    servers.kiwix("seed-a", ("Seed A1", "SEED-A1"), ("Seed A2", "SEED-A2"))
    servers.kiwix("seed-b", ("Seed B1", "SEED-B1"), ("Seed B2", "SEED-B2"))
    servers.ima("ima-kb", ("IMA one", "IMA-1"), ("IMA two", "IMA-2"))
    pages = book("sources TM-1", "sources TM-2\nand\nmore")
    await asyncio.to_thread(
        libraries.site("tm-kb", {"book.pdf": pages}, rag_provider="library_search").index
    )
    model = ScriptedModel(
        [
            tool_call("c1", "rag", '{"query": "sources", "kb_name": "tm-kb"}'),
            tool_call("c2", "rag", '{"query": "ima", "kb_name": "ima-kb"}'),
        ]
    )

    rows = await ask(model, monkeypatch, "seed-a", "seed-b")

    assert reversed_rag.finished == ["seed-b", "seed-a", "ima-kb", "tm-kb"]
    assert [(row["n"], row["kb_name"], row.get("title") or row["file_name"]) for row in rows] == [
        (1, "seed-a", "Seed A1"),
        (2, "seed-a", "Seed A2"),
        (3, "seed-b", "Seed B1"),
        (4, "seed-b", "Seed B2"),
        (5, "tm-kb", "book.pdf"),
        (6, "tm-kb", "book.pdf"),
        (7, "ima-kb", "IMA one"),
        (8, "ima-kb", "IMA two"),
    ]
    visible = model.seed() + "\n\n" + model.tool_text(1)
    passages = ["SEED-A1", "SEED-A2", "SEED-B1", "SEED-B2", "TM-1", "TM-2", "IMA-1", "IMA-2"]
    assert [number_shown_for(visible, passage) for passage in passages] == list(range(1, 9))
    assert ROW_NUMBER.findall(visible) == [str(number) for number in range(1, 9)]


@pytest.mark.asyncio
async def test_a_later_library_keeps_the_footnotes_of_its_source_text(
    servers: OutsideServers, libraries, monkeypatch
) -> None:
    servers.kiwix("seed-a", ("Seed A1", "SEED-A1"), ("Seed A2", "SEED-A2"))
    pages = book("compare the sources, see [1] and [2] in the body", "sources see [2] again")
    await asyncio.to_thread(libraries.site("seed-cite", {"book.pdf": pages}).index)
    model = ScriptedModel()

    rows = await ask(model, monkeypatch, "seed-a", "seed-cite")

    assert (
        "[3] [book.pdf · page 1]\ncompare the sources, see [1] and [2] in the body" in model.seed()
    )
    assert "[4] [book.pdf · page 2]\nsources see [2] again" in model.seed()
    assert [row["n"] for row in rows] == [1, 2, 3, 4]


@pytest.mark.parametrize("provider", ["kiwix", "ima", "weknora"])
@pytest.mark.asyncio
async def test_a_page_of_references_does_not_take_the_number_of_the_next_row(
    servers: OutsideServers, monkeypatch, provider: str
) -> None:
    servers.kiwix("seed-a", ("Seed A1", "SEED-A1"), ("Seed A2", "SEED-A2"))
    references = "References\n[1] Horn, Matrix Analysis\n[2] Strang, Linear Algebra"
    references += "\n[2] Archive / Seed B2\n[2] Seed B2"
    getattr(servers, provider)("seed-b", ("Seed B1", references), ("Seed B2", "SEED-B2"))
    model = ScriptedModel()

    rows = await ask(model, monkeypatch, "seed-a", "seed-b")

    assert [row["n"] for row in rows] == [1, 2, 3, 4]
    seed = model.seed()
    number = number_shown_for(seed, "SEED-B2")
    if number != 4 or "[2] Strang, Linear Algebra" not in seed:
        pytest.fail(f"the model reads [{number}] for the row that the learner sees as 4")
    assert references in seed


@pytest.mark.parametrize("body_number", [2, 3])
@pytest.mark.asyncio
async def test_rows_cut_away_by_the_budget_are_not_listed(
    servers: OutsideServers, monkeypatch, body_number: int
) -> None:
    """A numbered line of the first passage is source text, not another row."""
    servers.kiwix(
        "seed-long",
        ("LONG-FIRST", f"opening\n[{body_number}] " + "x" * (KB_SEED_CHARS_PER_KB + 200)),
        ("SECOND-ROW", "SECOND-BODY"),
        ("THIRD-ROW", "THIRD-BODY"),
    )
    servers.kiwix("seed-b", ("Seed B1", "SEED-B1"))
    model = ScriptedModel()

    rows = await ask(model, monkeypatch, "seed-long", "seed-b")

    # The numbers of the rows that were cut away are not left out.
    assert [(row["title"], row["n"]) for row in rows] == [("LONG-FIRST", 1), ("Seed B1", 2)]
    seed = model.seed()
    assert number_shown_for(seed, "LONG-FIRST") == 1 and number_shown_for(seed, "SEED-B1") == 2
    assert f"\n[{body_number}] xxx" in seed and "xxx\n...[truncated]" in seed
    assert "SECOND-BODY" not in seed and "THIRD-BODY" not in seed


@pytest.mark.asyncio
async def test_a_library_the_student_may_not_read_is_not_searched(
    servers: OutsideServers, libraries, make_user, monkeypatch
) -> None:
    servers.kiwix("hidden", ("Hidden", "HIDDEN-TEXT"))
    servers.kiwix("open", ("Open", "OPEN-TEXT"))
    student = make_user("student-1")
    libraries.grant(student.id, "admin:kb:open")
    calls = [
        tool_call(kb, "rag", f'{{"query": "again", "kb_name": "admin:kb:{kb}"}}')
        for kb in ("hidden", "open")
    ]
    model = ScriptedModel(calls)

    with account_context(student.id):
        mark_intro_shown()
        rows = await ask(model, monkeypatch, "admin:kb:hidden", "admin:kb:open")

    assert servers.asked == [("open", QUESTION), ("open", "again")]
    assert [(row["title"], row["n"]) for row in rows] == [("Open", 1), ("Open", 2)]
    assert number_shown_for(model.seed(), "OPEN-TEXT") == 1
    assert number_shown_for(model.tool_text(1), "OPEN-TEXT") == 2
    assert "HIDDEN-TEXT" not in str(model.requests)


@pytest.mark.asyncio
async def test_non_chat_capability_keeps_tool_text_and_sources_unnumbered(
    servers: OutsideServers, monkeypatch
) -> None:
    """Only plain chat numbers across the turn; other capabilities keep the text of each tool."""
    model = ScriptedModel([tool_call("c1", "web_search", '{"query": "web"}')])

    rows = await ask(model, monkeypatch, active_capability="deep_research")

    assert [(row["title"], "n" in row) for row in rows] == [("Web one", False), ("Web two", False)]
    assert model.tool_text(1) == (
        '\n\n### Search Results for "web"\n\n\n'
        "**[1] Web one**\nFirst snippet line\nSecond snippet line\n\n🔗 https://one.example\n\n\n\n"
        "**[2] Web two**\nW2 snippet\n\n🔗 https://two.example\n\n\n\n\n"
    )


class Engine:
    """The TypeScript engine's process: answers, and keeps the turn that it got."""

    def __init__(self) -> None:
        self.seeds: list[Any] = []

    async def run_native(self, _adapter: Any, seed: Any) -> dict[str, Any]:
        self.seeds.append(seed)
        return {
            "response": "ok",
            "completed": True,
            "state": {"rounds": 1, "settlement_rounds": 0, "tool_steps": 0},
            "sources": [{"type": "web", "title": "Web one"}],
            "usage": [],
            "nativeToolCalls": 0,
            "legacyToolCalls": 0,
            "contextBudget": None,
        }


@pytest.mark.asyncio
async def test_typescript_native_engine_skips_the_python_citation_ledger(
    servers: OutsideServers, monkeypatch
) -> None:
    """That engine writes the transcript, so its rows reach the page without a number."""
    engine, model = Engine(), ScriptedModel()
    monkeypatch.setenv("DEEPTUTOR_CHAT_ENGINE", "typescript-native")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setattr("deeptutor.agents.loop.native_adapter.get_engine_client", lambda: engine)
    # The engine takes only a standard connection. This test locks what the engine does with
    # citations, not which providers reach it, so it builds such a connection itself instead of
    # relying on the shared test config.
    standard = ResolvedLLMConfig(
        model="gpt-4o-mini",
        provider_name="custom",
        provider_mode="standard",
        binding="custom",
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        effective_url="https://api.openai.com/v1",
        context_window=128000,
    )
    monkeypatch.setattr(llm_config_module, "resolve_llm_runtime_config", lambda *_a, **_k: standard)
    monkeypatch.setattr(llm_config_module, "_LLM_CONFIG_CACHE", None)

    rows = await ask(model, monkeypatch)

    [seed] = engine.seeds
    assert QUESTION in str(seed)
    assert rows == [{"type": "web", "title": "Web one"}]
    assert model.requests == [], "the Python loop must not run as well"
