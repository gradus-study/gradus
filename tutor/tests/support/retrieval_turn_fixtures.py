"""Synthetic retrieval fixtures shared by service integration tests."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from test_tm_bridge import _LoopbackRetrieval

SEARCH_PATH = "/internal/tm/retrieval/search"
SESSION_SOURCE_PATH = "/internal/tm/session/source"
SOURCE_TEXT_PATH = "/internal/tm/source/text"
NT_DOC = "doc-nt-4e"
REAL_REQUEST = "讲讲斐波那契数列与线性递推。"

def _chunk(chunk_id: str, doc: str | None, page: int | None, page_index: int | None, text: str, **extra: Any):
    row = {"chunk_id": chunk_id, "document_key": doc, "page": page, "page_index": page_index,
           "title": "A Friendly Introduction", "chunk_type": "定理陈述", "text": text,
           "score": 0.8, "jev_score": 2.0, "source_identity": "course_material",
           "material_role": "none", "library_ref": "kb-nt"}
    row.update(extra)
    return row



CHUNKS = [_chunk("nt-327", NT_DOC, 327, 339, "SYNTH textbook: the Binet formula for F_n.")]

def _archive_page(archives, body):
    """The app's session-source answer: compact JSON of the exchange, 16,000 characters a page."""
    messages = (archives or {}).get(body["archive_id"])
    if messages is None:
        return 404, {"error": {"code": "session_source_not_found", "message": "Session source not found"}}
    content = json.dumps({"archive_id": body["archive_id"], "messages": messages},
                         ensure_ascii=False, separators=(",", ":"))
    end = min(body["offset"] + 16_000, len(content))
    return {"schema_version": "dt.session_source.v1", "archive_id": body["archive_id"],
            "content": content[body["offset"]:end], "offset": body["offset"],
            "next_offset": end if end < len(content) else None, "total_chars": len(content)}


def source_text_example(name: str) -> dict[str, Any]:
    """The backend's own example of one dt.source_text.v3 answer."""
    folder = Path(__file__).resolve().parents[3] / "contracts/examples/dt.source_text.v3"
    return json.loads((folder / f"response.{name}.json").read_text(encoding="utf-8"))


def _dt(*, chunks=None, archives=None, attachments=None):
    """``attachments``: ``f(body)`` answering dt.source_text.v3.

    ``chunks``: the rows every search returns, or ``f(body)`` returning rows or a whole response."""
    def responder(path, body):
        if path == SESSION_SOURCE_PATH:
            return _archive_page(archives, body)
        if path == SOURCE_TEXT_PATH and attachments is not None:
            return attachments(body)
        if path == SEARCH_PATH:
            rows = CHUNKS if chunks is None else chunks(body) if callable(chunks) else chunks
            if isinstance(rows, dict):
                return rows
            return {"schema_version": "dt.retrieval_search.v5",
                    "requested_top_k": 10, "returned_count": len(rows),
                    "sources": [dict(r) for r in rows], "outcome": "results" if rows else "weak",
                    "reason_code": "retrieved" if rows else "no_sources", "notes": []}
        return {"schema_version": "dt.retrieval_figures.v4", "figures": [],
                "viz_suggested": False, "status": "ok", "discipline": None, "unresolved_refs": []}
    return _LoopbackRetrieval({}, responder=responder)
