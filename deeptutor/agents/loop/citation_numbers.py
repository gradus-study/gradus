"""Turn-global citation numbering for rows shown to the chat model.

Retrieval text reaches the model as one block per call, and each block may
carry explicit ``[i]`` markers written by its own formatter. Several calls run
concurrently (parallel tools in one round, one KB seed per attached knowledge
base), so a number cannot be taken while a call runs: completion order is not
the order the ``sources`` event uses.

The ledger therefore has one numbering pass, run when a turn *collects* the
finished results in prepared/aggregation order:

* rows of one call receive one contiguous global range, in row order;
* every explicit ``[i]`` with ``1 <= i <= k`` (``k`` = rows in that call) is
  rewritten in the text to the global number of row ``i``;
* markers outside ``1..k`` are not ours and stay unchanged;
* a marker/row count mismatch still gets the rows numbered globally, so the
  text never keeps a per-call ``[1]..[k]`` next to global numbers.

Tools whose formatter prints those markers take a per-call local counter from
``local_numberer``. The counter starts at 1 for every call; the ledger rewrites
the local numbers to global ones at collect time. Everything else — JSON or
structured results, tools outside the marker allow-list, and
capabilities that keep their own numbering — stays byte-identical and
unnumbered.

The ``typescript-native`` chat engine is also outside this ledger: that
runtime owns the model transcript and runs legacy tool calls concurrently, so
Python cannot write a prefix in transcript order. Source rows emitted on that
path carry no ``n``; the client numbers them itself.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import itertools
import json
import logging
import re
import threading
from typing import Any

logger = logging.getLogger(__name__)


class TurnCitationLedger:
    """One contiguous ``[n]`` range per call, assigned at collect time."""

    #: Tools whose own formatter already writes per-row ``[i]`` markers.
    MARKER_TOOLS = frozenset({"web_search"})
    #: ``rag`` pipelines whose formatter writes one explicit ``[i]`` per row.
    MARKER_RAG_PROVIDERS = frozenset({"kiwix", "ima", "library_search", "weknora"})
    #: Results whose markers may come from an LLM merge rather than a row
    #: formatter. Their markers must be exactly ``1..k`` in first-appearance
    #: order before they are trusted as a clean row-indexed document.
    ORDERED_MARKER_TOOLS = frozenset({"web_search"})
    #: Metadata flags a tool can set when its content is a structured payload
    #: even if the text itself is not valid JSON (for example an error body).
    STRUCTURED_RESULT_FLAGS = ("structured", "structured_result", "is_structured", "is_json")
    STRUCTURED_CONTENT_TYPES = frozenset({"application/json", "json", "text/json"})

    #: Any explicit numeric marker. Kept broad on purpose: an LLM-merged web
    #: answer cites inline (``fact [1]``), not only at the start of a line.
    _MARKER = re.compile(r"\[(?P<n>\d+)\]")
    #: ``[i]`` written at the start of a line, optionally behind a markdown
    #: bullet, heading, or bold marker: ``[1]``, ``- [1]``, ``## [1]``,
    #: ``**[1]``. Row formatters put exactly one of these in front of a row.
    _LINE_MARKER = re.compile(
        r"^[ \t]*(?:[-*+][ \t]+)?(?:#{1,6}[ \t]*)?(?:\*\*)?\[(?P<n>\d+)\]",
        re.MULTILINE,
    )

    def __init__(self) -> None:
        self._next = 1
        self._lock = threading.Lock()

    @property
    def next_number(self) -> int:
        """First number the next collected call will receive (read-only)."""
        with self._lock:
            return self._next

    def local_numberer(self) -> Callable[[], int]:
        """A fresh ``1..k`` counter for one call's own row formatter.

        The turn-global number is not taken here. Formatting happens while
        calls run concurrently, so each call numbers its rows locally and the
        ledger rewrites them in collect order.
        """
        return itertools.count(1).__next__

    def _reserve(self, count: int) -> int:
        """Reserve *count* contiguous numbers and return the first one."""
        with self._lock:
            first = self._next
            self._next += count
        return first

    def number_tool_result(
        self,
        *,
        tool_name: str,
        text: str,
        sources: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any] | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Number one finished result, in the caller's prepared order.

        Everything else is returned unchanged: a structured/JSON payload or a
        tool outside the marker allow-list consumes no numbers and its rows
        keep no ``n``.
        """
        rows = [dict(source) for source in sources if isinstance(source, Mapping)]
        if not rows:
            return text, rows
        if self._is_structured(text, metadata):
            return text, self._without_number(rows)
        if not self.accepts_marked_rows(tool_name, metadata):
            return text, self._without_number(rows)
        return self.number_marked_rows(
            text,
            rows,
            ordered=tool_name in self.ORDERED_MARKER_TOOLS,
            # RAG rows quote source text, which may carry its own ``[i]``
            # footnotes (including at the start of a line). Only the row
            # prefixes this pipeline wrote may be rewritten. ``web_search``
            # markers are generated, not quoted, so they stay broad.
            line_markers_only=tool_name == "rag",
        )

    @classmethod
    def accepts_marked_rows(
        cls,
        tool_name: str,
        metadata: Mapping[str, Any] | None,
    ) -> bool:
        """Whether this result's text was indexed by one of our row formatters."""
        if tool_name in cls.MARKER_TOOLS:
            return True
        if tool_name != "rag":
            return False
        provider = str((metadata or {}).get("provider") or "")
        return provider in cls.MARKER_RAG_PROVIDERS

    def number_marked_rows(
        self,
        text: str,
        sources: Sequence[Mapping[str, Any]],
        *,
        ordered: bool = False,
        line_markers_only: bool = False,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Assign the call's global range and rewrite its explicit markers.

        Marker value ``i`` belongs to row ``i`` (1-based), so a reordered or
        repeated citation still points at the same row. A count mismatch does
        not stop numbering: every row gets its global number and every
        in-range marker is rewritten, which is what keeps a per-call ``[1]``
        from surviving next to a global ``[n]``.

        ``ordered`` additionally requires the distinct marker values, in first
        appearance order, to be exactly ``1..k``. That is the shape an LLM
        merge should produce; anything else is logged as a mismatch and still
        rendered with the same global numbering.

        ``line_markers_only`` narrows the rewrite to the row prefixes the
        pipeline emitted (``[i]`` at the start of a row, in row order). RAG
        rows quote arbitrary source text, so an inline ``[i]`` — or a body
        line that happens to start with one — belongs to the source and is
        never rewritten.
        """
        rows = [dict(source) for source in sources if isinstance(source, Mapping)]
        body = text or ""
        k = len(rows)
        if k == 0:
            return body, rows
        first = self._reserve(k)
        numbered = [{**row, "n": first + index} for index, row in enumerate(rows)]
        local_numbers = self._local_row_numbers(rows)
        if line_markers_only:
            markers = self._emitted_row_markers(body, rows)
            target = {local: first + index for index, local in enumerate(local_numbers)}
        else:
            markers = list(self._MARKER.finditer(body))
            target = {value: first + value - 1 for value in range(1, k + 1)}

        seen: set[int] = set()
        first_seen: list[int] = []
        for marker in markers:
            value = int(marker.group("n"))
            if value not in seen:
                seen.add(value)
                first_seen.append(value)
        if len(markers) != k:
            logger.debug(
                "Citation markers (%d) do not match source rows (%d); numbering rows by call order",
                len(markers),
                k,
            )
        if ordered and first_seen != list(range(1, k + 1)):
            logger.debug(
                "Merged citation markers %s are not 1..%d in first-appearance order; "
                "treating them as a mismatch",
                first_seen,
                k,
            )

        pieces: list[str] = []
        cursor = 0
        outside: set[int] = set()
        for marker in markers:
            value = int(marker.group("n"))
            if value not in target:
                outside.add(value)
                continue
            pieces.append(body[cursor : marker.start("n")])
            pieces.append(str(target[value]))
            cursor = marker.end("n")
        pieces.append(body[cursor:])
        if outside:
            logger.debug(
                "Citation markers %s are outside rows 1..%d; leaving them unchanged",
                sorted(outside),
                k,
            )
        return "".join(pieces), numbered

    def rows_shown_in(
        self,
        text: str,
        sources: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        """Rows whose line-start marker still appears in a truncated text.

        Row formatters write one marker per row in row order, so after
        truncation the first ``m`` rows are exactly the ones behind the ``m``
        markers left in the text. Only the rows the pipeline actually emitted
        count: a quoted body line that starts with ``[n]`` is source text, not
        another row.
        """
        rows = [dict(source) for source in sources if isinstance(source, Mapping)]
        shown = len(self._emitted_row_markers(text, rows))
        return rows[:shown]

    @staticmethod
    def _local_row_numbers(rows: Sequence[Mapping[str, Any]]) -> list[int]:
        """The per-call marker value of each row, in row order.

        Markerless pipelines (Kiwix, IMA) enumerate their rows from 1, which is
        the same sequence the turn numberer hands out. A row that carries
        ``n`` keeps that local value.
        """
        numbers: list[int] = []
        for index, row in enumerate(rows, start=1):
            value = row.get("n")
            numbers.append(value if isinstance(value, int) else index)
        return numbers

    def _emitted_row_markers(
        self,
        text: str,
        rows: Sequence[Mapping[str, Any]],
    ) -> list[re.Match[str]]:
        """Line-start markers the row formatter wrote, in emitted row order.

        Match content after the marker's space or one header line, then skip it.
        Truncated content matches its visible prefix. Empty content accepts the
        next marker with the expected number.
        """
        body = (text or "").removesuffix("\n...[truncated]")
        matches: list[re.Match[str]] = []
        expected = self._local_row_numbers(rows)
        next_expected = 0
        body_end = 0
        for marker in self._LINE_MARKER.finditer(body):
            if next_expected >= len(expected):
                break
            if marker.start() < body_end or int(marker.group("n")) != expected[next_expected]:
                continue
            row = rows[next_expected]
            content = str(row.get("text") or row.get("content") or "").rstrip()
            if content:
                starts: list[int] = []
                if body.startswith(" ", marker.end()):
                    starts.append(marker.end() + 1)
                newline = body.find("\n", marker.end())
                if newline != -1:
                    starts.append(newline + 1)
                for start in starts:
                    visible = body[start : start + len(content)]
                    if visible and content.startswith(visible):
                        body_end = start + len(visible)
                        break
                else:
                    continue
            matches.append(marker)
            next_expected += 1
        return matches

    @staticmethod
    def _is_json(text: str) -> bool:
        """A JSON payload is a structured result, never row-per-line prose."""
        body = (text or "").strip()
        if not body or body[0] not in "{[":
            return False
        try:
            json.loads(body)
        except (TypeError, ValueError):
            return False
        return True

    @classmethod
    def _is_structured(
        cls,
        text: str,
        metadata: Mapping[str, Any] | None,
    ) -> bool:
        """Whether this result is structured data rather than numbered rows."""
        if cls._is_json(text):
            return True
        if not metadata:
            return False
        if any(metadata.get(key) is True for key in cls.STRUCTURED_RESULT_FLAGS):
            return True
        return any(
            str(metadata.get(key) or "").strip().lower() in cls.STRUCTURED_CONTENT_TYPES
            for key in ("content_type", "mime_type", "result_format")
        )

    @staticmethod
    def _without_number(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Structured rows never claim a number the model did not see."""
        return [{key: value for key, value in row.items() if key != "n"} for row in rows]


__all__ = ["TurnCitationLedger"]
