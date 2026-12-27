"""One turn-wide ``[n]`` for the source rows the chat model can copy.

Each call renders its rows with local ``[i]`` markers while it runs. The
ledger assigns one global range per call only when the turn collects the
finished results in prepared/aggregation order, and rewrites the markers
there. Anything else — JSON/structured results, tools outside the allow-list,
other capabilities — stays byte-identical and unnumbered.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest

from deeptutor.agents.loop.citation_numbers import TurnCitationLedger
from deeptutor.core.context import UnifiedContext
from deeptutor.core.tool_protocol import BaseTool, ToolDefinition, ToolParameter, ToolResult
from deeptutor.runtime.agentic.tool_dispatch import dispatch_tool_calls
from deeptutor.runtime.registry.tool_registry import ToolRegistry
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services.rag.pipelines.ima.sources import render_context
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from tests._support.answering_sources import number_shown_for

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


class _ScriptedTool(BaseTool):
    """A tool whose results are known by the query."""

    def __init__(self, name: str, **results: ToolResult) -> None:
        self._name = name
        self._results = results

    def get_definition(self) -> ToolDefinition:
        query = ToolParameter(name="query", type="string", required=False)
        return ToolDefinition(name=self._name, description="Scripted", parameters=[query])

    async def execute(self, query: str = "web", **_arguments: Any) -> ToolResult:
        return self._results[query]


def scripted_tools() -> ToolRegistry:
    """Results of a shape that the product's own formatters do not write."""
    web = ToolResult(
        content=_WEB_TEXT,
        sources=[
            {"type": "web", "title": "Web one", "content": "W1"},
            {"type": "web", "title": "Web two", "content": "W2"},
        ],
    )
    mismatch = ToolResult(
        content="[1] Only marker\n\nNO-SECOND-MARKER",
        sources=[
            {"type": "web", "title": "Marker row", "content": "ONLY"},
            {"type": "web", "title": "Unmarked row", "content": "OTHER"},
        ],
    )
    merged = ToolResult(
        content="First section [2]\n\nSecond section [1]",
        sources=[
            {"type": "web", "title": "Web one", "content": "W1"},
            {"type": "web", "title": "Web two", "content": "W2"},
        ],
    )
    page = ToolResult(
        content='[{"page": 1, "title": "Chapter 1", "content": "PAGEINDEX-TEXT"}]',
        sources=[{"type": "pageindex", "title": "Chapter 1"}],
    )
    partial = ToolResult(
        content="[1] Only marker\n\nNO-SECOND-MARKER",
        sources=[
            {"type": "web", "title": "Marker row", "content": "ONLY", "n": 7},
            {"type": "web", "title": "Unmarked row", "content": "OTHER"},
        ],
    )
    registry = ToolRegistry()
    registry.register(_ScriptedTool("web_search", web=web, mismatch=mismatch, merged=merged))
    registry.register(_ScriptedTool("pageindex_cloud_get_page_content", web=page))
    registry.register(_ScriptedTool("partial_search", web=partial))
    return registry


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
    assert number_shown_for(rewritten, "first body line") == 3
    assert number_shown_for(rewritten, "second snippet") == 4
    assert "[Content truncated - many tokens total]" in rewritten
    assert [row["n"] for row in numbered] == [3, 4]


def test_library_search_rag_rows_take_a_local_number_per_call() -> None:
    sources = [
        {"title": "Book", "locator_kind": "page", "page": 3, "text": "PAGE-THREE"},
        {"title": "Book", "locator_kind": "page", "page": 4, "text": "PAGE-FOUR"},
    ]
    ledger = TurnCitationLedger()

    content = LibrarySearchPipeline._content_from_sources(
        sources,
        next_number=ledger.local_numberer(),
    )

    assert content == ("[1] [Book · page 3]\nPAGE-THREE\n\n[2] [Book · page 4]\nPAGE-FOUR")
    assert [source["n"] for source in sources] == [1, 2]
    # Every call starts at 1; the ledger rewrites this range at collect time.
    second = LibrarySearchPipeline._content_from_sources(
        [{"title": "Book", "locator_kind": "page", "page": 5, "text": "PAGE-FIVE"}],
        next_number=ledger.local_numberer(),
    )
    assert second == "[1] [Book · page 5]\nPAGE-FIVE"
    # Without a ledger the formatter is unchanged.
    assert (
        LibrarySearchPipeline._content_from_sources(
            [{"title": "Book", "locator_kind": "page", "page": 3, "text": "X"}]
        )
        == "[Book · page 3]\nX"
    )


@pytest.mark.parametrize("provider", ["library_search", "weknora"])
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
        metadata={"provider": "library_search"},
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


@pytest.mark.parametrize(
    "preamble", ["", "[1] Search summary\nThis is not the source passage.\n\n"]
)
def test_section_with_page_keeps_references_and_the_next_source_number(preamble: str) -> None:
    ledger = TurnCitationLedger()
    ledger.number_marked_rows("[1] Earlier", [{"title": "Earlier"}])
    references = "References\n[2] A cited work\n[2] Second\nSECOND-BODY"
    sources = [
        {
            "title": "Notes",
            "locator_kind": "section",
            "section": "Appendix",
            "page": 7,
            "text": references,
        },
        {"title": "Second", "locator_kind": "page", "page": 8, "text": "SECOND-BODY"},
    ]
    text = preamble + LibrarySearchPipeline._content_from_sources(
        sources, next_number=ledger.local_numberer()
    )

    assert ledger.rows_shown_in(text, sources) == sources
    rewritten, rows = ledger.number_tool_result(
        tool_name="rag", text=text, sources=sources, metadata={"provider": "library_search"}
    )

    assert rewritten == (
        preamble
        + "[2] [Notes · section Appendix]\n"
        + references
        + "\n\n[3] [Second · page 8]\nSECOND-BODY"
    )
    assert [row["n"] for row in rows] == [2, 3]


def test_ima_trimmed_whitespace_does_not_hide_the_next_source() -> None:
    ledger = TurnCitationLedger()
    ledger.number_marked_rows("[1] Earlier", [{"title": "Earlier"}])
    sources = [
        {"title": "First", "content": "FIRST-BODY" + " \t\n" * 20},
        {"title": "Second", "content": "SECOND-BODY"},
    ]
    text = render_context(sources)

    assert ledger.rows_shown_in(text, sources) == sources
    rewritten, rows = ledger.number_tool_result(
        tool_name="rag", text=text, sources=sources, metadata={"provider": "ima"}
    )

    assert rewritten == "[2] First\nFIRST-BODY\n\n[3] Second\nSECOND-BODY"
    assert [row["n"] for row in rows] == [2, 3]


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
        registry=scripted_tools(),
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
        registry=scripted_tools(),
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
        registry=scripted_tools(),
        citation_ledger=TurnCitationLedger(),
    )

    assert outcome.tool_messages[0]["content"] == "[1] Only marker\n\nNO-SECOND-MARKER"
    assert all("n" not in row for row in outcome.sources)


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
                "arguments": '{"query": "merged"}',
            },
        ],
        context=UnifiedContext(session_id="s1", user_message="q"),
        stream=StreamBus(),
        source="chat",
        stage="responding",
        iteration_index=0,
        registry=scripted_tools(),
        citation_ledger=TurnCitationLedger(),
    )

    merged = outcome.tool_messages[1]["content"]
    # The first call owns [1,2], so the merged markers [2],[1] become [4],[3].
    assert merged == "First section [4]\n\nSecond section [3]"
    assert "[1]" not in merged
    assert "[2]" not in merged
    assert [row["n"] for row in outcome.sources] == [1, 2, 3, 4]
    assert "first-appearance order" in caplog.text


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
