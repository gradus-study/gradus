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


@pytest.fixture
def indexed_rows(libraries, library_search):
    async def create(name, *rows, private=False):
        library = libraries.site(name, visible_to_students=not private)
        library.add({f"{title}.txt": body for title, body in rows})
        await asyncio.to_thread(library.index)
        return library

    return create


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
async def test_agent_loop_numbers_seed_web_and_rag_from_one_counter(
    indexed_rows, libraries, monkeypatch
) -> None:
    await indexed_rows("seed-a", ("Seed A1", "sources SEED-A1"), ("Seed A2", "sources SEED-A2"))
    await indexed_rows(
        "extra-kb", ("Extra one", "sources EXTRA-1"), ("Extra two", "sources EXTRA-2")
    )
    pages = book("sources TM-1", "sources TM-2\nand\nmore")
    await asyncio.to_thread(libraries.site("tm-kb", {"book.pdf": pages}).index)
    model = ScriptedModel(
        [tool_call("c1", "web_search", '{"query": "web"}')],
        [
            tool_call("c2", "rag", '{"query": "sources", "kb_name": "tm-kb"}'),
            tool_call("c3", "rag", '{"query": "sources", "kb_name": "extra-kb"}'),
        ],
    )

    rows = await ask(model, monkeypatch, "seed-a")

    web_text = model.tool_text(1)
    [_web, tm_text, extra_text] = [m["content"] for m in model.requests[2] if m["role"] == "tool"]
    assert [row["n"] for row in rows] == list(range(1, 9))
    assert [
        (row["title"], number_shown_for(text, passage))
        for row, (text, passage) in zip(
            rows,
            [
                (model.seed(), "SEED-A1"),
                (model.seed(), "SEED-A2"),
                (web_text, "Web one"),
                (web_text, "Web two"),
                (tm_text, "TM-1"),
                (tm_text, "TM-2"),
                (extra_text, "EXTRA-1"),
                (extra_text, "EXTRA-2"),
            ],
            strict=True,
        )
    ] == [
        ("Seed A1.txt", 1),
        ("Seed A2.txt", 2),
        ("Web one", 3),
        ("Web two", 4),
        ("book.pdf", 5),
        ("book.pdf", 6),
        ("Extra one.txt", 7),
        ("Extra two.txt", 8),
    ]
    shown = ROW_NUMBER.findall(model.seed() + "\n\n" + model.tool_text(2))
    assert shown == [str(number) for number in range(1, 9)]


class OrderedRag(RAGTool):
    """Run real searches, then release their results in a controlled order."""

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
    tool = OrderedRag("seed-b", "seed-a", "extra-kb", "tm-kb")
    registry.register(tool)
    try:
        yield tool
    finally:
        registry.register(product)


@pytest.mark.asyncio
async def test_agent_loop_parallel_completion_order_does_not_change_citation_numbers(
    indexed_rows, libraries, reversed_rag: OrderedRag, monkeypatch
) -> None:
    """Both pre-retrieval and parallel tools finish in reverse of collection order."""
    await indexed_rows("seed-a", ("Seed A1", "sources SEED-A1"), ("Seed A2", "sources SEED-A2"))
    await indexed_rows("seed-b", ("Seed B1", "sources SEED-B1"), ("Seed B2", "sources SEED-B2"))
    await indexed_rows(
        "extra-kb", ("Extra one", "sources EXTRA-1"), ("Extra two", "sources EXTRA-2")
    )
    await asyncio.to_thread(
        libraries.site("tm-kb", {"book.pdf": book("sources TM-1", "sources TM-2")}).index
    )
    model = ScriptedModel(
        [
            tool_call("c1", "rag", '{"query": "sources", "kb_name": "tm-kb"}'),
            tool_call("c2", "rag", '{"query": "sources", "kb_name": "extra-kb"}'),
        ]
    )

    rows = await ask(model, monkeypatch, "seed-a", "seed-b")

    assert reversed_rag.finished == ["seed-b", "seed-a", "extra-kb", "tm-kb"]
    assert [(row["n"], row["kb_name"], row["title"]) for row in rows] == [
        (1, "seed-a", "Seed A1.txt"),
        (2, "seed-a", "Seed A2.txt"),
        (3, "seed-b", "Seed B1.txt"),
        (4, "seed-b", "Seed B2.txt"),
        (5, "tm-kb", "book.pdf"),
        (6, "tm-kb", "book.pdf"),
        (7, "extra-kb", "Extra one.txt"),
        (8, "extra-kb", "Extra two.txt"),
    ]
    visible = model.seed() + "\n\n" + model.tool_text(1)
    passages = ["SEED-A1", "SEED-A2", "SEED-B1", "SEED-B2", "TM-1", "TM-2", "EXTRA-1", "EXTRA-2"]
    assert [number_shown_for(visible, passage) for passage in passages] == list(range(1, 9))
    assert ROW_NUMBER.findall(visible) == [str(number) for number in range(1, 9)]


@pytest.mark.asyncio
async def test_a_later_library_keeps_the_footnotes_of_its_source_text(
    indexed_rows, libraries, monkeypatch
) -> None:
    await indexed_rows("seed-a", ("Seed A1", "sources SEED-A1"), ("Seed A2", "sources SEED-A2"))
    pages = book("compare the sources, see [1] and [2] in the body", "sources see [2] again")
    await asyncio.to_thread(libraries.site("seed-cite", {"book.pdf": pages}).index)
    model = ScriptedModel()

    rows = await ask(model, monkeypatch, "seed-a", "seed-cite")

    assert (
        "[3] [book.pdf · page 1]\ncompare the sources, see [1] and [2] in the body" in model.seed()
    )
    assert "[4] [book.pdf · page 2]\nsources see [2] again" in model.seed()
    assert [(row["n"], row["kb_name"], row.get("page")) for row in rows] == [
        (1, "seed-a", None),
        (2, "seed-a", None),
        (3, "seed-cite", 1),
        (4, "seed-cite", 2),
    ]


@pytest.mark.parametrize("body_number", [2, 3])
@pytest.mark.asyncio
async def test_rows_cut_away_by_the_budget_are_not_listed(
    indexed_rows, monkeypatch, body_number: int
) -> None:
    """A numbered body line must not keep rows that the seed budget cut away."""
    await indexed_rows(
        "seed-long",
        (
            "LONG-FIRST",
            f"Compare the sources opening\n[{body_number}] " + "x" * (KB_SEED_CHARS_PER_KB + 200),
        ),
        ("SECOND-ROW", "sources SECOND-BODY " + "y" * 1200),
        ("THIRD-ROW", "sources THIRD-BODY " + "z" * 1200),
        ("FOURTH-ROW", "sources FOURTH-BODY " + "w" * 1200),
        ("FIFTH-ROW", "sources FIFTH-BODY " + "v" * 1200),
        ("SIXTH-ROW", "sources SIXTH-BODY " + "u" * 1200),
        ("SEVENTH-ROW", "sources SEVENTH-BODY " + "t" * 1200),
        ("EIGHTH-ROW", "sources EIGHTH-BODY " + "s" * 1200),
        ("NINTH-ROW", "sources NINTH-BODY " + "r" * 1200),
        ("TENTH-ROW", "sources TENTH-BODY " + "q" * 1200),
    )
    await indexed_rows("seed-b", ("Seed B1", "sources SEED-B1"))
    model = ScriptedModel()

    rows = await ask(model, monkeypatch, "seed-long", "seed-b")

    assert len(model.seed()) >= KB_SEED_CHARS_PER_KB
    seed = model.seed()
    visible = [row for row in rows if f"[{row['n']}] [{row['title']} ·" in seed]
    assert visible == rows
    assert len(visible) < 11
    assert number_shown_for(seed, "LONG-FIRST") == 1
    assert number_shown_for(seed, "SEED-B1") == rows[-1]["n"]
    assert f"\n[{body_number}] " in seed and "\n...[truncated]" in seed


@pytest.mark.asyncio
async def test_a_library_the_student_may_not_read_is_not_searched(
    indexed_rows, libraries, make_user, monkeypatch
) -> None:
    await indexed_rows("hidden", ("Hidden", "sources again HIDDEN-TEXT"), private=True)
    await indexed_rows("open", ("Open", "sources again OPEN-TEXT"), private=True)
    student = make_user("student-1")
    libraries.grant(student.id, "admin:kb:open")
    searched: list[dict[str, Any]] = []
    from deeptutor.services.rag.library_search_client import LibrarySearchClient

    search = LibrarySearchClient.search

    async def record_search(client, payload):
        searched.append(payload)
        return await search(client, payload)

    monkeypatch.setattr(LibrarySearchClient, "search", record_search)
    model = ScriptedModel(
        [
            tool_call(kb, "rag", f'{{"query": "again", "kb_name": "admin:kb:{kb}"}}')
            for kb in ("hidden", "open")
        ]
    )

    with account_context(student.id):
        mark_intro_shown()
        rows = await ask(model, monkeypatch, "admin:kb:hidden", "admin:kb:open")

    assert len(searched) == 2
    assert all(payload["library_ids"] == [searched[0]["library_ids"][0]] for payload in searched)
    assert [(row["title"], row["n"]) for row in rows] == [("Open.txt", 1), ("Open.txt", 2)]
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
