"""One turn-wide ``[n]`` for the source rows the chat model can copy.

Each call renders its rows with local ``[i]`` markers while it runs. The
ledger assigns one global range per call only when the turn collects the
finished results in prepared/aggregation order, and rewrites the markers
there. Anything else — JSON/structured results, tools outside the allow-list,
other capabilities — stays byte-identical and unnumbered.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents.chat.agentic_pipeline import AgenticChatPipeline
from deeptutor.agents.loop.citation_numbers import TurnCitationLedger
from deeptutor.core.context import UnifiedContext
from deeptutor.core.stream import StreamEvent, StreamEventType
from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.agentic.tool_dispatch import dispatch_tool_calls
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.rag.pipelines.cheap_first.pipeline import CheapFirstPipeline

_WEB_TEXT = (
    '### Search Results for "web"\n'
    "\n"
    "**[1] Web one**\n"
    "First snippet line\n"
    "Second snippet line\n"
    "🔗 https://one.example\n"
    "\n"
    "**[2] Web two**\n"
    "W2 snippet\n"
    "🔗 https://two.example\n"
    "\n"
    "---\n"
    "*2 results via serper*"
)

_LINE_MARKER = re.compile(r"(?m)^[ \t]*(?:[-*+][ \t]+)?(?:#{1,6}[ \t]*)?(?:\*\*)?\[(\d+)\]")


class _CitationRegistry:
    def __init__(self, delays: dict[str, float] | None = None) -> None:
        self.executed: list[tuple[str, dict[str, Any]]] = []
        self.completed: list[str] = []
        self.delays = delays or {}

    def deferred_tools(self) -> list[Any]:
        return []

    def build_prompt_text(self, *_args: Any, **_kwargs: Any) -> str:
        return "- rag: retrieve from a knowledge base"

    def build_openai_schemas(self, _enabled_tools: Any) -> list[dict[str, Any]]:
        return []

    def get(self, _name: str) -> Any:
        return None

    async def execute(self, name: str, **kwargs: Any) -> ToolResult:
        self.executed.append((name, kwargs))
        kb_name = str(kwargs.get("kb_name") or "")
        delay = self.delays.get(kb_name) or self.delays.get(str(kwargs.get("query") or ""))
        if delay:
            await asyncio.sleep(delay)
        self.completed.append(kb_name or str(kwargs.get("query") or ""))
        if name == "web_search":
            if kwargs.get("query") == "mismatch":
                return ToolResult(
                    content="[1] Only marker\n\nNO-SECOND-MARKER",
                    sources=[
                        {"type": "web", "title": "Marker row", "content": "ONLY"},
                        {"type": "web", "title": "Unmarked row", "content": "OTHER"},
                    ],
                )
            if kwargs.get("query") == "llm-out-of-order":
                return ToolResult(
                    content="First section [2]\n\nSecond section [1]",
                    sources=[
                        {"type": "web", "title": "Web one", "content": "W1"},
                        {"type": "web", "title": "Web two", "content": "W2"},
                    ],
                )
            return ToolResult(
                content=_WEB_TEXT,
                sources=[
                    {"type": "web", "title": "Web one", "content": "W1"},
                    {"type": "web", "title": "Web two", "content": "W2"},
                ],
            )
        if name == "pageindex_cloud_get_page_content":
            payload = '[{"page": 1, "title": "Chapter 1", "content": "PAGEINDEX-TEXT"}]'
            return ToolResult(
                content=payload,
                sources=[{"type": "pageindex", "title": "Chapter 1"}],
            )
        if name == "partial_search":
            return ToolResult(
                content="[1] Only marker\n\nNO-SECOND-MARKER",
                sources=[
                    {"type": "web", "title": "Marker row", "content": "ONLY", "n": 7},
                    {"type": "web", "title": "Unmarked row", "content": "OTHER"},
                ],
            )
        if kb_name == "seed-a":
            return ToolResult(
                content="[1] Seed A1\nSEED-A1\n\n[2] Seed A2\nSEED-A2",
                sources=[
                    {"type": "rag", "kb_name": kb_name, "title": "Seed A1", "content": "SEED-A1"},
                    {"type": "rag", "kb_name": kb_name, "title": "Seed A2", "content": "SEED-A2"},
                ],
                metadata={
                    "provider": "kiwix",
                    "content": "[1] Seed A1\nSEED-A1\n\n[2] Seed A2\nSEED-A2",
                },
            )
        if kb_name == "seed-b":
            return ToolResult(
                content="[1] Seed B1\nSEED-B1\n\n[2] Seed B2\nSEED-B2",
                sources=[
                    {"type": "rag", "kb_name": kb_name, "title": "Seed B1", "content": "SEED-B1"},
                    {"type": "rag", "kb_name": kb_name, "title": "Seed B2", "content": "SEED-B2"},
                ],
                metadata={
                    "provider": "kiwix",
                    "content": "[1] Seed B1\nSEED-B1\n\n[2] Seed B2\nSEED-B2",
                },
            )
        if kb_name == "kiwix-kb":
            return ToolResult(
                content="[1] Archive / K1\nKIWIX-1\n\n[2] Archive / K2\nKIWIX-2",
                sources=[
                    {"type": "rag", "kb_name": kb_name, "title": "K1", "content": "KIWIX-1"},
                    {"type": "rag", "kb_name": kb_name, "title": "K2", "content": "KIWIX-2"},
                ],
                metadata={"provider": "kiwix"},
            )
        if kb_name == "ima-kb":
            return ToolResult(
                content="[1] IMA one\nIMA-1\n\n[2] IMA two\nIMA-2",
                sources=[
                    {"type": "rag", "kb_name": kb_name, "title": "IMA one", "content": "IMA-1"},
                    {"type": "rag", "kb_name": kb_name, "title": "IMA two", "content": "IMA-2"},
                ],
                metadata={"provider": "ima"},
            )
        if kb_name == "tm-kb":
            # A markerless pipeline takes each number as it renders the row.
            numberer = kwargs.get("_citation_numberer")
            assert callable(numberer), "chat dispatch must hand rag the turn counter"
            sources: list[dict[str, Any]] = []
            parts: list[str] = []
            for page, body in ((1, "TM-1"), (2, "TM-2")):
                row = {
                    "type": "rag",
                    "kb_name": kb_name,
                    "title": "book.pdf",
                    "page": page,
                    "content": body,
                }
                row["n"] = numberer()
                sources.append(row)
                parts.append(f"[{row['n']}] [book.pdf · page {page}]\n{body}")
            content = "\n\n".join(parts)
            return ToolResult(
                content=content,
                sources=sources,
                metadata={"provider": "tm_fts", "content": content},
            )
        if kb_name == "seed-cite":
            # Quoted source text keeps its own footnote markers; the row
            # prefixes are the only markers this call wrote.
            numberer = kwargs.get("_citation_numberer")
            assert callable(numberer), "chat dispatch must hand rag the turn counter"
            rows = [
                ("Seed C1", "see [1] and [2] in the body"),
                ("Seed C2", "see [2] again"),
            ]
            sources = []
            parts = []
            for title, body in rows:
                row = {"type": "rag", "kb_name": kb_name, "title": title, "content": body}
                row["n"] = numberer()
                sources.append(row)
                parts.append(f"[{row['n']}] {title}\n{body}")
            content = "\n\n".join(parts)
            return ToolResult(
                content=content,
                sources=sources,
                metadata={"provider": "cheap_first", "content": content},
            )
        if kb_name == "seed-long":
            # First row overruns the per-KB seed budget, so later rows are cut.
            numberer = kwargs.get("_citation_numberer")
            assert callable(numberer), "chat dispatch must hand rag the turn counter"
            from deeptutor.agents.chat.agentic_pipeline import KB_SEED_CHARS_PER_KB

            bodies = [
                # ``[3]`` opens a body line; it is source text, not a row.
                ("LONG-FIRST", "[3] " + "x" * (KB_SEED_CHARS_PER_KB + 200)),
                ("SECOND-ROW", "SECOND-BODY"),
                ("THIRD-ROW", "THIRD-BODY"),
            ]
            sources = []
            parts = []
            for page, (title, body) in enumerate(bodies, start=1):
                row = {
                    "type": "rag",
                    "kb_name": kb_name,
                    "title": title,
                    "page": page,
                    "content": body,
                }
                row["n"] = numberer()
                sources.append(row)
                parts.append(f"[{row['n']}] [book.pdf · page {page}]\n{body}")
            content = "\n\n".join(parts)
            return ToolResult(
                content=content,
                sources=sources,
                metadata={"provider": "cheap_first", "content": content},
            )
        raise AssertionError(f"unexpected tool call: {name} {kb_name}")


def _make_pipeline(
    monkeypatch: pytest.MonkeyPatch, registry: _CitationRegistry
) -> AgenticChatPipeline:
    monkeypatch.setattr(
        "deeptutor.agents.loop.pipeline.get_llm_config",
        lambda: SimpleNamespace(
            binding="openai",
            model="gpt-test",
            api_key="k",
            base_url="u",
            api_version=None,
            extra_headers={},
            reasoning_effort=None,
        ),
    )
    pipeline = AgenticChatPipeline(language="en")
    pipeline.registry = registry
    monkeypatch.setattr(pipeline, "_compose_enabled_tools", lambda _context: ["rag", "web_search"])
    return pipeline


def _llm_chunk(
    *,
    content: str | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    finish_reason: str | None = None,
) -> SimpleNamespace:
    calls = (
        [
            SimpleNamespace(
                index=index,
                id=call.get("id"),
                extra_content=None,
                function=SimpleNamespace(
                    name=call.get("name"),
                    arguments=call.get("arguments"),
                ),
            )
            for index, call in enumerate(tool_calls)
        ]
        if tool_calls is not None
        else None
    )
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                delta=SimpleNamespace(content=content, tool_calls=calls),
                finish_reason=finish_reason,
                provider_specific_fields=None,
            )
        ],
        usage=None,
    )


class _ScriptedChatClient:
    """Two-round scripted model so the real loop (not the ledger) is exercised."""

    def __init__(self, scripted: list[list[SimpleNamespace]]) -> None:
        self._script = list(scripted)
        self.calls: list[dict[str, Any]] = []
        outer = self

        class _Completions:
            async def create(self, **kwargs: Any) -> Any:
                outer.calls.append({**kwargs, "messages": list(kwargs.get("messages") or [])})
                if not outer._script:
                    raise RuntimeError("Scripted client exhausted")
                chunks = outer._script.pop(0)

                async def _stream() -> Any:
                    for chunk in chunks:
                        yield chunk

                return _stream()

        self.chat = SimpleNamespace(completions=_Completions())


@pytest.fixture(autouse=True)
def citation_libraries(casdoor_kbs):
    casdoor_kbs("seed-a", "seed-b", "seed-long")


@pytest.fixture
def _isolated_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from deeptutor.capabilities.setup.binding import mark_intro_shown
    from deeptutor.services.path_service import PathService

    monkeypatch.setenv("DEEPTUTOR_HOME", str(tmp_path))
    paths = PathService(workspace_root=tmp_path / "data")
    monkeypatch.setattr(PathService, "_instance", paths)
    paths.ensure_all_directories()
    mark_intro_shown()


async def _run_pipeline(
    pipeline: AgenticChatPipeline,
    context: UnifiedContext,
) -> list[StreamEvent]:
    bus = StreamBus()
    events: list[StreamEvent] = []

    async def _consume() -> None:
        async for event in bus.subscribe():
            events.append(event)

    consumer = asyncio.create_task(_consume())
    await asyncio.sleep(0)
    await pipeline.run(context, bus)
    await asyncio.sleep(0)
    await bus.close()
    await consumer
    return events


async def _sources_events(bus: StreamBus, run) -> list[StreamEvent]:
    events: list[StreamEvent] = []

    async def _consume() -> None:
        async for event in bus.subscribe():
            events.append(event)

    consumer = asyncio.create_task(_consume())
    await asyncio.sleep(0)
    await run(bus)
    await asyncio.sleep(0)
    await bus.close()
    await consumer
    return [event for event in events if event.type == StreamEventType.SOURCES]


def _block_number(text: str, marker: str) -> int:
    """The citation number written in front of the block holding ``marker``."""
    lines = text.split("\n")
    target = next((index for index, line in enumerate(lines) if marker in line), None)
    assert target is not None, f"marker not shown to the model: {marker}"
    for line in reversed(lines[: target + 1]):
        match = _LINE_MARKER.match(line)
        if match is not None:
            return int(match.group(1))
    raise AssertionError(f"marker has no citation number: {marker}")


def test_json_result_is_left_byte_identical_and_unnumbered() -> None:
    ledger = TurnCitationLedger()
    payload = '[{"page": 1, "title": "Chapter 1", "content": "[1] PAGEINDEX-TEXT"}]'
    text, rows = ledger.number_tool_result(
        tool_name="web_search",
        text=payload,
        sources=[{"title": "Chapter 1", "content": "PAGEINDEX-TEXT"}],
        metadata={"provider": "pageindex"},
    )
    assert text == payload
    assert rows and all("n" not in row for row in rows)
    assert ledger.next_number == 1
    # A PageIndex row is outside the allow-list even when its text is not JSON.
    page_text, page_rows = ledger.number_tool_result(
        tool_name="pageindex_cloud_get_page_content",
        text="[1] Chapter 1",
        sources=[{"title": "Chapter 1"}],
        metadata={"provider": "pageindex"},
    )
    assert page_text == "[1] Chapter 1"
    assert page_rows == [{"title": "Chapter 1"}]
    assert ledger.next_number == 1


@pytest.mark.parametrize(
    "metadata",
    [
        {"structured": True},
        {"result_format": "json"},
        {"mime_type": "application/json"},
    ],
)
def test_declared_structured_result_is_left_unnumbered(metadata: dict[str, Any]) -> None:
    ledger = TurnCitationLedger()
    text = "[1] Structured row\nSTRUCTURED-BODY"
    rows = [{"title": "Structured row", "n": 9}]

    rewritten, numbered = ledger.number_tool_result(
        tool_name="web_search",
        text=text,
        sources=rows,
        metadata=metadata,
    )

    assert rewritten == text
    assert numbered == [{"title": "Structured row"}]
    assert ledger.next_number == 1


def test_marker_count_mismatch_still_numbers_every_row_globally() -> None:
    ledger = TurnCitationLedger()
    # Two rows from an earlier call occupy [1] and [2].
    ledger.number_marked_rows("[1] a\n\n[2] b", [{"title": "a"}, {"title": "b"}])

    text = "[1] Only marker\n\nNO-SECOND-MARKER"
    rewritten, rows = ledger.number_marked_rows(
        text,
        [{"title": "First"}, {"title": "Second"}],
    )
    assert rewritten == "[3] Only marker\n\nNO-SECOND-MARKER"
    assert [row["n"] for row in rows] == [3, 4]
    assert ledger.next_number == 5


def test_markers_outside_the_call_range_are_left_unchanged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="deeptutor.agents.loop.citation_numbers")
    ledger = TurnCitationLedger()
    text = "[1] First row\n\n[4] Not one of these rows"

    rewritten, rows = ledger.number_marked_rows(
        text,
        [{"title": "First"}, {"title": "Second"}],
    )

    assert rewritten == "[1] First row\n\n[4] Not one of these rows"
    assert [row["n"] for row in rows] == [1, 2]
    assert "outside rows 1..2" in caplog.text


def test_multi_line_and_truncated_web_results_keep_marker_row_alignment() -> None:
    ledger = TurnCitationLedger()
    # An earlier call already used [1] and [2].
    ledger.number_marked_rows("[1] a\n\n[2] b", [{"title": "a"}, {"title": "b"}])
    text = (
        '### Search Results for "web"\n'
        "\n"
        "---\n"
        "## [1] First title\n"
        "\n"
        "first body line\n"
        "another body line\n"
        "\n"
        "### Content Preview\n"
        "a long page body\n"
        "[Content truncated - many tokens total]\n"
        "\n"
        "🔗 [https://one.example](https://one.example)\n"
        "\n"
        "---\n"
        "## [2] Second title\n"
        "\n"
        "second snippet\n"
        "\n"
        "🔗 [https://two.example](https://two.example)\n"
    )
    rows = [{"title": "First title"}, {"title": "Second title"}]

    rewritten, numbered = ledger.number_marked_rows(text, rows)

    assert "## [3] First title" in rewritten
    assert "## [4] Second title" in rewritten
    assert _block_number(rewritten, "first body line") == 3
    assert _block_number(rewritten, "second snippet") == 4
    assert "[Content truncated - many tokens total]" in rewritten
    assert [row["n"] for row in numbered] == [3, 4]


def test_cheap_first_rag_rows_take_a_local_number_per_call() -> None:
    sources = [
        {"title": "Book", "locator_kind": "page", "page": 3, "text": "PAGE-THREE"},
        {"title": "Book", "locator_kind": "page", "page": 4, "text": "PAGE-FOUR"},
    ]
    ledger = TurnCitationLedger()

    content = CheapFirstPipeline._content_from_sources(
        sources,
        next_number=ledger.local_numberer(),
    )

    assert content == ("[1] [Book · page 3]\nPAGE-THREE\n\n[2] [Book · page 4]\nPAGE-FOUR")
    assert [source["n"] for source in sources] == [1, 2]
    # Every call starts at 1; the ledger rewrites this range at collect time.
    second = CheapFirstPipeline._content_from_sources(
        [{"title": "Book", "locator_kind": "page", "page": 5, "text": "PAGE-FIVE"}],
        next_number=ledger.local_numberer(),
    )
    assert second == "[1] [Book · page 5]\nPAGE-FIVE"
    # Without a ledger the formatter is unchanged.
    assert (
        CheapFirstPipeline._content_from_sources(
            [{"title": "Book", "locator_kind": "page", "page": 3, "text": "X"}]
        )
        == "[Book · page 3]\nX"
    )


@pytest.mark.parametrize("provider", ["cheap_first", "tm_fts", "weknora"])
def test_construction_pipeline_rows_are_rewritten_at_collect_time(provider: str) -> None:
    ledger = TurnCitationLedger()
    # An earlier call owns [1,2], so the local [1,2] below must become [3,4].
    ledger.number_marked_rows("[1] a\n\n[2] b", [{"title": "a"}, {"title": "b"}])

    rewritten, rows = ledger.number_tool_result(
        tool_name="rag",
        text="[1] [Book · page 3]\nPAGE-THREE\n\n[2] [Book · page 4]\nPAGE-FOUR",
        sources=[
            {"title": "Book", "page": 3, "text": "PAGE-THREE", "n": 1},
            {"title": "Book", "page": 4, "text": "PAGE-FOUR", "n": 2},
        ],
        metadata={"provider": provider},
    )

    assert rewritten == "[3] [Book · page 3]\nPAGE-THREE\n\n[4] [Book · page 4]\nPAGE-FOUR"
    assert [row["n"] for row in rows] == [3, 4]


def test_rag_row_rewrite_leaves_quoted_source_markers_untouched() -> None:
    ledger = TurnCitationLedger()
    # An earlier call owns [1,2]; this call's local [1,2] must become [3,4].
    ledger.number_marked_rows("[1] a\n\n[2] b", [{"title": "a"}, {"title": "b"}])
    text = (
        "[1] [Book · page 3]\n"
        "see [1] and [2] in the body\n"
        "\n"
        "[2] [Book · page 4]\n"
        "a body line [2] and a footnote at line start\n"
        "[3] source text, not a row"
    )

    rewritten, rows = ledger.number_tool_result(
        tool_name="rag",
        text=text,
        sources=[
            {"title": "Book", "page": 3, "n": 1},
            {"title": "Book", "page": 4, "n": 2},
        ],
        metadata={"provider": "cheap_first"},
    )

    assert rewritten == (
        "[3] [Book · page 3]\n"
        "see [1] and [2] in the body\n"
        "\n"
        "[4] [Book · page 4]\n"
        "a body line [2] and a footnote at line start\n"
        "[3] source text, not a row"
    )
    assert [row["n"] for row in rows] == [3, 4]


def test_web_search_still_rewrites_every_inline_marker() -> None:
    ledger = TurnCitationLedger()
    ledger.number_marked_rows("[1] a\n\n[2] b", [{"title": "a"}, {"title": "b"}])

    rewritten, rows = ledger.number_tool_result(
        tool_name="web_search",
        text="[1] First result\nquoted inline [1] and [2]\nsecond [2]",
        sources=[{"title": "First"}, {"title": "Second"}],
    )

    assert rewritten == "[3] First result\nquoted inline [3] and [4]\nsecond [4]"
    assert [row["n"] for row in rows] == [3, 4]


def test_rows_shown_in_ignores_marker_like_body_lines() -> None:
    ledger = TurnCitationLedger()
    rows = [{"title": "First"}, {"title": "Second"}, {"title": "Third"}]

    # ``[3]`` opens a body line of row 1; it must not count as another row.
    assert (
        ledger.rows_shown_in(
            "[1] [Book · page 1]\nBODY\n[3] source line, not a row",
            rows,
        )
        == rows[:1]
    )
    # The real second row marker still counts.
    assert (
        ledger.rows_shown_in(
            "[1] [Book · page 1]\nBODY\n[3] source line\n\n[2] [Book · page 2]\nBODY-TWO",
            rows,
        )
        == rows[:2]
    )


def test_tm_fts_rows_are_numbered_as_the_text_is_built(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from deeptutor.services.rag.pipelines.tm_fts import storage
    from deeptutor.services.rag.pipelines.tm_fts.pipeline import TmFtsPipeline

    rows = [
        {
            "file_name": "book.pdf",
            "document_key": "book.pdf",
            "source_digest": "d" * 64,
            "page": 3,
            "page_label": "3",
            "page_index": 2,
            "section": None,
            "locator_kind": "page",
            "block_ids": "[]",
            "snippet": "one",
            "score": 1.0,
            "page_source": None,
            "content": "ROW-ONE\nsecond line",
        },
        {
            "file_name": "book.pdf",
            "document_key": "book.pdf",
            "source_digest": "d" * 64,
            "page": 4,
            "page_label": "4",
            "page_index": 3,
            "section": None,
            "locator_kind": "page",
            "block_ids": "[]",
            "snippet": "two",
            "score": 0.5,
            "page_source": None,
            "content": "ROW-TWO",
        },
    ]
    monkeypatch.setattr(storage, "search_database", lambda *_args, **_kwargs: rows)
    monkeypatch.setattr(storage, "database_path", lambda _dir: tmp_path / "fts.db")
    monkeypatch.setattr(TmFtsPipeline, "_tm_fts_version", lambda _self, _kb_dir: tmp_path)
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.tm_fts.pipeline.doc_multipliers",
        lambda *_args, **_kwargs: {},
    )

    ledger = TurnCitationLedger()
    pipeline = TmFtsPipeline(str(tmp_path / "knowledge_bases"))
    result = pipeline._search_sync(
        "q",
        "kb",
        top_k=2,
        document_keys=None,
        citation_numberer=ledger.local_numberer(),
    )

    assert result["content"] == (
        "[1] [book.pdf · page 3]\nROW-ONE\nsecond line\n\n[2] [book.pdf · page 4]\nROW-TWO"
    )
    assert [row["n"] for row in result["sources"]] == [1, 2]


@pytest.mark.asyncio
async def test_weknora_chunks_are_numbered_as_the_text_is_built(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from deeptutor.services.rag.pipelines.weknora import pipeline as weknora

    chunks = [{"id": "a", "content": "W-ONE"}, {"id": "b", "content": "W-TWO"}]

    class _Client:
        async def search(self, _query: str) -> list[dict[str, Any]]:
            return [dict(chunk) for chunk in chunks]

    monkeypatch.setattr(weknora, "config_from_entry", lambda _entry: SimpleNamespace())
    monkeypatch.setattr(weknora, "load_kb_config_entry", lambda *_args, **_kwargs: {})
    pipeline = weknora.WeKnoraPipeline(
        "/tmp/knowledge_bases",
        client_factory=lambda _config: _Client(),
    )
    ledger = TurnCitationLedger()

    result = await pipeline.search("q", "kb", citation_numberer=ledger.local_numberer())

    assert result["content"] == "[1] W-ONE\n\n---\n\n[2] W-TWO"
    assert [row["n"] for row in result["sources"]] == [1, 2]
    plain = await pipeline.search("q", "kb")
    assert plain["content"] == "W-ONE\n\n---\n\nW-TWO"
    assert all("n" not in row for row in plain["sources"])


@pytest.mark.asyncio
async def test_structured_result_consumes_no_numbers_for_the_next_tool() -> None:
    outcome = await dispatch_tool_calls(
        tool_calls=[
            {
                "id": "c1",
                "name": "pageindex_cloud_get_page_content",
                "arguments": "{}",
            },
            {"id": "c2", "name": "web_search", "arguments": '{"query": "web"}'},
        ],
        context=UnifiedContext(session_id="s1", user_message="q"),
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=_CitationRegistry(),
        citation_ledger=TurnCitationLedger(),
    )

    assert outcome.tool_messages[0]["content"] == (
        '[{"page": 1, "title": "Chapter 1", "content": "PAGEINDEX-TEXT"}]'
    )
    assert "[1]" not in outcome.tool_messages[0]["content"]
    assert "n" not in outcome.sources[0]
    assert "**[1] Web one**" in outcome.tool_messages[1]["content"]
    assert [row["n"] for row in outcome.sources[1:]] == [1, 2]


@pytest.mark.asyncio
async def test_parallel_mismatch_is_numbered_after_the_prepared_order() -> None:
    outcome = await dispatch_tool_calls(
        tool_calls=[
            {
                "id": "c0",
                "name": "web_search",
                "arguments": '{"query": "web"}',
            },
            {
                "id": "c1",
                "name": "web_search",
                "arguments": '{"query": "mismatch"}',
            },
        ],
        context=UnifiedContext(session_id="s1", user_message="q"),
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=_CitationRegistry(),
        citation_ledger=TurnCitationLedger(),
    )

    # The first call owns [1,2]; the mismatched call still numbers both of its
    # rows [3,4] and the one marker it has points at the first row.
    assert outcome.tool_messages[1]["content"] == "[3] Only marker\n\nNO-SECOND-MARKER"
    assert [row["n"] for row in outcome.sources] == [1, 2, 3, 4]


@pytest.mark.asyncio
async def test_non_allowlisted_tool_result_is_left_unnumbered() -> None:
    outcome = await dispatch_tool_calls(
        tool_calls=[{"id": "c1", "name": "partial_search", "arguments": "{}"}],
        context=UnifiedContext(session_id="s1", user_message="q"),
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=_CitationRegistry(),
        citation_ledger=TurnCitationLedger(),
    )

    assert outcome.tool_messages[0]["content"] == "[1] Only marker\n\nNO-SECOND-MARKER"
    assert all("n" not in row for row in outcome.sources)


@pytest.mark.asyncio
async def test_seed_and_tool_results_share_one_contiguous_sequence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _metadata(ref: str):
        return {"name": ref, "type": None}

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_metadata", _metadata)
    registry = _CitationRegistry()
    pipeline = _make_pipeline(monkeypatch, registry)
    ledger = TurnCitationLedger()

    context = UnifiedContext(
        session_id="s1",
        user_message="Compare the sources",
        knowledge_bases=["seed-a"],
        language="en",
        metadata={"turn_id": "t1"},
    )
    seed_holder: dict[str, str] = {}

    async def _run_seed(bus: StreamBus) -> None:
        seed_holder["text"] = await pipeline._retrieve_kb_seed_block(
            context,
            bus,
            citation_ledger=ledger,
        )

    seed_events = await _sources_events(StreamBus(), _run_seed)

    async def _dispatch(tool_calls: list[dict[str, Any]], sink: dict[str, Any]) -> None:
        outcome = await dispatch_tool_calls(
            tool_calls=tool_calls,
            context=context,
            stream=StreamBus(),
            source="chat",
            stage="responding",
            iteration_index=0,
            registry=registry,
            citation_ledger=ledger,
        )
        sink["outcome"] = outcome

    web_holder: dict[str, Any] = {}
    rag_holder: dict[str, Any] = {}
    await _dispatch(
        [{"id": "c1", "name": "web_search", "arguments": '{"query": "web"}'}],
        web_holder,
    )
    await _dispatch(
        [
            {
                "id": "c2",
                "name": "rag",
                "arguments": '{"query": "tm", "kb_name": "tm-kb"}',
            },
            {
                "id": "c3",
                "name": "rag",
                "arguments": '{"query": "ima", "kb_name": "ima-kb"}',
            },
        ],
        rag_holder,
    )

    seed_rows = [row for event in seed_events for row in event.metadata["sources"]]
    assert [row["n"] for row in seed_rows] == [1, 2]

    web_rows = web_holder["outcome"].sources
    outcome = rag_holder["outcome"]
    model_text = seed_holder["text"]
    tool_text = "\n\n".join(
        str(message["content"])
        for message in [
            *web_holder["outcome"].tool_messages,
            *outcome.tool_messages,
        ]
    )
    visible = model_text + "\n\n" + tool_text

    assert [row["n"] for row in web_rows] == [3, 4]
    assert [row["n"] for row in outcome.sources] == [5, 6, 7, 8]
    assert all(
        row["n"] == _block_number(visible, marker)
        for row, marker in [
            (seed_rows[0], "SEED-A1"),
            (seed_rows[1], "SEED-A2"),
            (web_rows[0], "Web one"),
            (web_rows[1], "Web two"),
            (outcome.sources[0], "TM-1"),
            (outcome.sources[1], "TM-2"),
            (outcome.sources[2], "IMA-1"),
            (outcome.sources[3], "IMA-2"),
        ]
    )
    numbers = [int(match.group(1)) for match in _LINE_MARKER.finditer(visible)]
    assert numbers == list(range(1, 9))


@pytest.mark.asyncio
async def test_second_rag_seed_leaves_its_quoted_markers_untouched(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A turn's later RAG call must not rewrite footnotes quoted in its source."""

    def _metadata(ref: str):
        return {"name": ref, "type": None}

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_metadata", _metadata)
    registry = _CitationRegistry()
    pipeline = _make_pipeline(monkeypatch, registry)
    ledger = TurnCitationLedger()

    async def _seed(kb: str) -> str:
        context = UnifiedContext(
            session_id="s1",
            user_message="Compare the sources",
            knowledge_bases=[kb],
            language="en",
            metadata={"turn_id": "t1"},
        )
        return await pipeline._retrieve_kb_seed_block(
            context,
            StreamBus(),
            citation_ledger=ledger,
        )

    await _seed("seed-a")  # first call owns [1,2]
    text = await _seed("seed-cite")

    assert "[3] Seed C1\nsee [1] and [2] in the body" in text
    assert "[4] Seed C2\nsee [2] again" in text
    assert ledger.next_number == 5


@pytest.mark.asyncio
async def test_seed_truncation_drops_rows_cut_away_by_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only rows whose own marker survived truncation reach the sources event."""

    def _metadata(ref: str):
        return {"name": ref, "type": None}

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_metadata", _metadata)
    registry = _CitationRegistry()
    pipeline = _make_pipeline(monkeypatch, registry)
    ledger = TurnCitationLedger()
    context = UnifiedContext(
        session_id="s1",
        user_message="Compare the sources",
        knowledge_bases=["seed-long"],
        language="en",
        metadata={"turn_id": "t1"},
    )
    holder: dict[str, str] = {}

    async def _run_seed(bus: StreamBus) -> None:
        holder["text"] = await pipeline._retrieve_kb_seed_block(
            context,
            bus,
            citation_ledger=ledger,
        )

    events = await _sources_events(StreamBus(), _run_seed)
    rows = [row for event in events for row in event.metadata["sources"]]

    assert [row["title"] for row in rows] == ["LONG-FIRST"]
    assert [row["n"] for row in rows] == [1]
    assert "SECOND-BODY" not in holder["text"]
    assert "THIRD-BODY" not in holder["text"]


@pytest.mark.asyncio
async def test_out_of_order_completion_still_numbers_in_prepared_and_seed_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two seeds and two tools finish reversed; numbers follow the sources order."""

    def _metadata(ref: str):
        return {"name": ref, "type": None}

    monkeypatch.setattr("deeptutor.access.knowledge.resolve_kb_metadata", _metadata)
    registry = _CitationRegistry(
        delays={"seed-a": 0.05, "seed-b": 0.0, "tm-kb": 0.05, "ima-kb": 0.0}
    )
    pipeline = _make_pipeline(monkeypatch, registry)
    ledger = TurnCitationLedger()
    context = UnifiedContext(
        session_id="s1",
        user_message="Compare the sources",
        knowledge_bases=["seed-a", "seed-b"],
        language="en",
        metadata={"turn_id": "t1"},
    )
    seed_holder: dict[str, str] = {}

    async def _run_seed(bus: StreamBus) -> None:
        seed_holder["text"] = await pipeline._retrieve_kb_seed_block(
            context,
            bus,
            citation_ledger=ledger,
        )

    seed_events = await _sources_events(StreamBus(), _run_seed)
    seed_rows = [row for event in seed_events for row in event.metadata["sources"]]
    assert [row["n"] for row in seed_rows] == [1, 2, 3, 4]
    assert [row["title"] for row in seed_rows] == ["Seed A1", "Seed A2", "Seed B1", "Seed B2"]
    assert registry.completed[:2] == ["seed-b", "seed-a"]

    outcome = await dispatch_tool_calls(
        tool_calls=[
            {
                "id": "c1",
                "name": "rag",
                "arguments": '{"query": "tm", "kb_name": "tm-kb"}',
            },
            {
                "id": "c2",
                "name": "rag",
                "arguments": '{"query": "ima", "kb_name": "ima-kb"}',
            },
        ],
        context=context,
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=registry,
        citation_ledger=ledger,
    )

    assert [row["kb_name"] for row in outcome.sources] == ["tm-kb", "tm-kb", "ima-kb", "ima-kb"]
    assert [row["n"] for row in outcome.sources] == [5, 6, 7, 8]
    assert registry.completed[2:4] == ["ima-kb", "tm-kb"]

    visible = (
        seed_holder["text"]
        + "\n\n"
        + "\n\n".join(str(message["content"]) for message in outcome.tool_messages)
    )
    for row, marker in zip(
        [*seed_rows, *outcome.sources],
        ["SEED-A1", "SEED-A2", "SEED-B1", "SEED-B2", "TM-1", "TM-2", "IMA-1", "IMA-2"],
        strict=True,
    ):
        assert row["n"] == _block_number(visible, marker)
    numbers = [int(match.group(1)) for match in _LINE_MARKER.finditer(visible)]
    assert numbers == list(range(1, 9))


@pytest.mark.asyncio
async def test_agent_loop_parallel_completion_order_does_not_change_citation_numbers(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_runtime: None,
) -> None:
    """Real loop: two seeds and two parallel tools finish reversed."""
    registry = _CitationRegistry(delays={"seed-a": 0.05, "tm-kb": 0.05})
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "rag",
                            "arguments": '{"query": "tm", "kb_name": "tm-kb"}',
                        },
                        {
                            "id": "c2",
                            "name": "rag",
                            "arguments": '{"query": "ima", "kb_name": "ima-kb"}',
                        },
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Done.", finish_reason="stop")],
        ]
    )
    pipeline = _make_pipeline(monkeypatch, registry)
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    monkeypatch.setattr(pipeline, "_coexisting_rag_kbs", lambda _context: ["seed-a", "seed-b"])

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(pipeline, "_prepare_deferred_tools", _noop)
    monkeypatch.setattr(pipeline, "_prepare_kb_manifests", _noop)
    context = UnifiedContext(
        session_id="s1",
        user_message="Compare the sources",
        knowledge_bases=["seed-a", "seed-b"],
        language="en",
        metadata={"turn_id": "t1"},
    )

    events = await _run_pipeline(pipeline, context)

    source_rows = [
        row
        for event in events
        if event.type == StreamEventType.SOURCES
        for row in event.metadata["sources"]
    ]
    assert [row["title"] for row in source_rows] == [
        "Seed A1",
        "Seed A2",
        "Seed B1",
        "Seed B2",
        "book.pdf",
        "book.pdf",
        "IMA one",
        "IMA two",
    ]
    assert [row["n"] for row in source_rows] == list(range(1, 9))
    assert registry.completed == ["seed-b", "seed-a", "ima-kb", "tm-kb"]

    seed_text = next(
        str(message["content"])
        for message in client.calls[0]["messages"]
        if message.get("role") == "user"
        and "[Knowledge Base Context]" in str(message.get("content"))
    )
    tool_text = "\n\n".join(
        str(message["content"])
        for message in client.calls[1]["messages"]
        if message.get("role") == "tool"
    )
    visible = seed_text + "\n\n" + tool_text
    for row, marker in zip(
        source_rows,
        ["SEED-A1", "SEED-A2", "SEED-B1", "SEED-B2", "TM-1", "TM-2", "IMA-1", "IMA-2"],
        strict=True,
    ):
        assert row["n"] == _block_number(visible, marker)
    numbers = [int(match.group(1)) for match in _LINE_MARKER.finditer(visible)]
    assert numbers == list(range(1, 9))


@pytest.mark.asyncio
async def test_web_llm_merge_out_of_order_markers_are_a_mismatch_but_still_numbered(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG, logger="deeptutor.agents.loop.citation_numbers")
    outcome = await dispatch_tool_calls(
        tool_calls=[
            {"id": "c0", "name": "web_search", "arguments": '{"query": "web"}'},
            {
                "id": "c1",
                "name": "web_search",
                "arguments": '{"query": "llm-out-of-order"}',
            },
        ],
        context=UnifiedContext(session_id="s1", user_message="q"),
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=_CitationRegistry(),
        citation_ledger=TurnCitationLedger(),
    )

    merged = outcome.tool_messages[1]["content"]
    # The first call owns [1,2], so the merged markers [2],[1] become [4],[3].
    assert merged == "First section [4]\n\nSecond section [3]"
    assert "[1]" not in merged
    assert "[2]" not in merged
    assert [row["n"] for row in outcome.sources] == [1, 2, 3, 4]
    assert "first-appearance order" in caplog.text


@pytest.mark.asyncio
async def test_agent_loop_numbers_seed_web_and_rag_from_one_counter(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_runtime: None,
) -> None:
    """The real loop host hands one ledger to the seed and every tool dispatch."""
    registry = _CitationRegistry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "web_search",
                            "arguments": '{"query": "web"}',
                        },
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "c2",
                            "name": "rag",
                            "arguments": '{"query": "tm", "kb_name": "tm-kb"}',
                        }
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Done.", finish_reason="stop")],
        ]
    )
    pipeline = _make_pipeline(monkeypatch, registry)
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    monkeypatch.setattr(pipeline, "_coexisting_rag_kbs", lambda _context: ["seed-a"])

    async def _noop(*_args: Any, **_kwargs: Any) -> None:
        return None

    monkeypatch.setattr(pipeline, "_prepare_deferred_tools", _noop)
    monkeypatch.setattr(pipeline, "_prepare_kb_manifests", _noop)
    context = UnifiedContext(
        session_id="s1",
        user_message="Compare the sources",
        knowledge_bases=["seed-a"],
        language="en",
        metadata={"turn_id": "t1"},
    )

    events = await _run_pipeline(pipeline, context)

    source_rows = [
        row
        for event in events
        if event.type == StreamEventType.SOURCES
        for row in event.metadata["sources"]
    ]
    assert [row["n"] for row in source_rows] == [1, 2, 3, 4, 5, 6]

    def _tool_text(call_index: int) -> str:
        return "\n\n".join(
            str(message["content"])
            for message in client.calls[call_index]["messages"]
            if message.get("role") == "tool"
        )

    first_round = _tool_text(1)
    second_round = _tool_text(2)
    seed_text = next(
        str(message["content"])
        for message in client.calls[0]["messages"]
        if message.get("role") == "user"
        and "[Knowledge Base Context]" in str(message.get("content"))
    )
    assert source_rows[0]["n"] == _block_number(seed_text, "SEED-A1") == 1
    assert source_rows[1]["n"] == _block_number(seed_text, "SEED-A2") == 2
    assert source_rows[2]["n"] == _block_number(first_round, "Web one") == 3
    assert source_rows[3]["n"] == _block_number(first_round, "Web two") == 4
    assert source_rows[4]["n"] == _block_number(second_round, "TM-1") == 5
    assert source_rows[5]["n"] == _block_number(second_round, "TM-2") == 6


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capability",
    ["deep_research"],
)
async def test_non_chat_capability_keeps_tool_text_and_sources_byte_identical(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_runtime: None,
    capability: str,
) -> None:
    """Only plain chat owns the turn-wide counter; siblings keep their text."""
    registry = _CitationRegistry()
    client = _ScriptedChatClient(
        [
            [
                _llm_chunk(
                    tool_calls=[
                        {
                            "id": "c1",
                            "name": "web_search",
                            "arguments": '{"query": "web"}',
                        }
                    ],
                    finish_reason="tool_calls",
                )
            ],
            [_llm_chunk(content="Done.", finish_reason="stop")],
        ]
    )
    pipeline = _make_pipeline(monkeypatch, registry)
    monkeypatch.setattr(pipeline, "_build_openai_client", lambda: client)
    context = UnifiedContext(
        session_id="s1",
        user_message="q",
        language="en",
        active_capability=capability,
    )
    assert pipeline._uses_turn_citation_numbers(context) is False

    events = await _run_pipeline(pipeline, context)

    source_rows = [
        row
        for event in events
        if event.type == StreamEventType.SOURCES
        for row in event.metadata["sources"]
    ]
    assert source_rows
    assert all("n" not in row for row in source_rows)
    tool_messages = [m for m in client.calls[1]["messages"] if m.get("role") == "tool"]
    assert tool_messages[0]["content"] == _WEB_TEXT


def test_mastery_loop_pipeline_stays_out_of_turn_citation_numbers() -> None:
    from deeptutor.capabilities.mastery.pipeline import MasteryLoopPipeline

    pipeline = MasteryLoopPipeline(language="en")
    context = UnifiedContext(
        session_id="s1",
        user_message="q",
        active_capability="mastery_path",
    )
    assert pipeline.turn_citation_numbers is False
    assert pipeline._uses_turn_citation_numbers(context) is False


@pytest.mark.asyncio
async def test_typescript_native_engine_skips_the_python_citation_ledger(
    monkeypatch: pytest.MonkeyPatch,
    _isolated_runtime: None,
) -> None:
    """The native engine owns transcript assembly, so no ledger is wired in."""
    from deeptutor.agents.loop import agent_loop as agent_loop_module

    payload = {
        "response": "ok",
        "completed": True,
        "engine": "agent_loop",
        "scheduler": "typescript",
        "rounds": 1,
    }
    calls: list[Any] = []

    async def fake_run_native(pipeline: Any, context: Any, stream: Any, enabled: Any, schemas: Any):
        calls.append((pipeline, context, enabled, schemas))
        return payload

    class _BombLoop:
        def __init__(self, *_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("typescript-native turns must not start the Python loop")

    monkeypatch.setenv("DEEPTUTOR_CHAT_ENGINE", "typescript-native")
    monkeypatch.setattr(
        "deeptutor.runtime.ts_engine.config.compatibility_reason",
        lambda _config: "",
    )
    monkeypatch.setattr(
        "deeptutor.agents.loop.native_adapter.run_native_turn",
        fake_run_native,
    )
    monkeypatch.setattr(agent_loop_module, "AgentLoop", _BombLoop)
    pipeline = _make_pipeline(monkeypatch, _CitationRegistry())
    context = UnifiedContext(session_id="s1", user_message="q", language="en")
    assert pipeline._uses_turn_citation_numbers(context) is True

    assert await pipeline.run(context, StreamBus()) is payload
    assert len(calls) == 1
