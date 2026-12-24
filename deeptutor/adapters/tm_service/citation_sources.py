# MIT-licensed project file (not derived from DeepTutor sources).
"""Tm-service's ``sources`` event mapped to the host ``sources`` rows the citation reader resolves.

tm numbers the answer's ``[n]`` and its 参考与引用 list itself; each row of its ``sources`` event carries that
``n`` plus the knowledge base, book (``document_key``) and 1-based page. The web resolver
(``web/lib/reader/citation-targets.ts``) opens the reader for a row ``{type: "rag", kb_name, document_key, page}``
and a browser tab for ``{type: "web", url}``, keyed by ``n``. Contract:
``contracts/CONTRACTS.md`` "引用出处的事件", schema ``tm.stream_event.v6``.

The event is optional: a turn without it keeps its markers as reference-list links. A malformed event or row
is dropped with a warning and never fails the turn; the answer is already out when it arrives.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)

EVENT_TYPE = "sources"
#: ``metadata.deeptutor`` key that declares the receiver to tm-service.
DECLARATION_KEY = "citation_sources"
MAX_ROWS = 64
MAX_CHUNK_IDS = 32
_WEB_URL = re.compile(r"^https?://", re.IGNORECASE)


def _text(value: Any, limit: int) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _number(value: Any, *, upper: int | None = None) -> int | None:
    # A bool is not a number on the wire (tm rejects it; ``True`` would read as 1).
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value if upper is None or value <= upper else None


def _row(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    n = _number(raw.get("n"), upper=999)
    kind = raw.get("type")
    if n is None or kind not in ("rag", "web"):
        return None
    title = _text(raw.get("title"), 300)
    if kind == "web":
        row: dict[str, Any] = {"n": n, "type": "web", "title": title}
        url = _text(raw.get("url"), 2000)
        if _WEB_URL.match(url):
            row["url"] = url
        return row
    row = {"n": n, "type": "rag", "title": title}
    for key, limit in (("kb_name", 200), ("document_key", 512), ("chunk_id", 200)):
        value = _text(raw.get(key), limit)
        if value:
            row[key] = value
    page = _number(raw.get("page"))
    if page is not None:
        row["page"] = page
    chunk_ids = raw.get("chunk_ids")
    if isinstance(chunk_ids, list):
        ids = [v for v in (_text(c, 200) for c in chunk_ids) if v]
        if ids:
            row["chunk_ids"] = list(dict.fromkeys(ids))[:MAX_CHUNK_IDS]
    # No ``file_name``: the web resolver and the trace preview read it as a document key when
    # ``document_key`` is missing, so a row without a book would open a book that does not exist. The
    # reader tab's label falls back to ``title``.
    return row


def host_rows(data: Any) -> list[dict[str, Any]]:
    """The event's rows in host shape, ``n`` unique; ``[]`` when the event is unusable."""
    rows = data.get("sources") if isinstance(data, Mapping) else None
    if not isinstance(rows, list):
        logger.warning("tm-service sources event dropped: no sources list")
        return []
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    dropped = 0
    for raw in rows[:MAX_ROWS]:
        row = _row(raw)
        if row is None or row["n"] in seen:
            dropped += 1
            continue
        seen.add(row["n"])
        out.append(row)
    dropped += max(0, len(rows) - MAX_ROWS)
    if dropped:
        logger.warning("tm-service sources event: %d row(s) dropped", dropped)
    return out
