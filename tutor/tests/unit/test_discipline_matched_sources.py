"""Discipline fallback sources and the last round's sufficiency verdict.

The app does not drop books from another discipline; it keeps the best available
source and marks it ``discipline_fallback`` with ``source_discipline``. When the last
discipline round reports ``sufficient=false`` retained sources are still available.
An empty result requires a labeled own-knowledge explanation.
"""

from __future__ import annotations

import asyncio
from typing import Any

from tm.services.bridge import (
    BridgeRetrievalFlow,
    BridgeSource,
    TopKPolicy,
)


def _row(index: int, title: str, **extra: Any) -> dict[str, Any]:
    return {
        "title": title,
        "page": index,
        "chunk_type": "定理陈述",
        "chunk_id": f"chunk-{index}",
        "document_id": f"{title}-document-id",
        "text": f"第 {index} 条教材正文。",
        **extra,
    }


def _retrieve(
    rows: list[dict[str, Any]],
    *,
    final: str = "kb",
    sufficient: bool | None = None,
    direct_sufficient: bool | None = None,
):
    retrieval: dict[str, Any] = {
        "warnings": ["cross_language_dropped", "no_content"],
        "qgate": {"status": "failed"},
        "fallback": {"final": final, "levels": []},
    }
    if sufficient is not None:
        retrieval["discipline_rounds"] = [
            {"round": 1, "sufficient": not sufficient},
            {"round": 2, "sufficient": sufficient},
        ]
    if direct_sufficient is not None:
        retrieval["sufficient"] = direct_sufficient
    payload = {
        "query": "q",
        "requested_top_k": 10,
        "returned_count": len(rows),
        "sources": rows,
        "retrieval": retrieval,
        "outcome": "weak" if final == "kb_degraded" or not rows else "results",
        "reason_code": "low_match" if rows and final == "kb_degraded" else "retrieved" if rows else "no_sources",
        "notes": [],
    }

    class Port:
        kb_names = ["kb-math"]

        async def search(self, **kwargs: Any) -> dict[str, Any]:
            return payload

    async def emit(text: str) -> None:
        return None

    flow = BridgeRetrievalFlow(Port(), TopKPolicy, emit, lambda *a, **k: None)
    return asyncio.run(flow.retrieve(query="q"))


def test_fallback_mark_and_source_discipline_are_read_from_the_wire_row():
    source = BridgeSource.from_row(
        _row(
            1,
            "医学心理学",
            discipline_fallback=True,
            source_discipline={"main": "medical", "fine": "psychology"},
        )
    )
    assert source is not None
    assert source.discipline_fallback is True
    assert source.source_discipline == {"main": "medical", "fine": "psychology"}
    assert BridgeSource.from_row(_row(1, "x")).discipline_fallback is None
    assert BridgeSource.from_row(_row(1, "x", discipline_fallback="no")).discipline_fallback is None
    assert BridgeSource.from_row(_row(1, "x", source_discipline={"main": 3})).source_discipline is None


def test_fallback_source_is_kept_instead_of_dropped():
    outcome = _retrieve(
        [_row(1, "医学心理学", discipline_fallback=True, source_discipline={"main": "medical"})]
    )
    assert [item.title for item in outcome.items] == ["医学心理学"]
    assert len(outcome.sources) == 1
    assert "off_discipline_sources_dropped" not in outcome.warnings


def test_no_sources_requires_disclosure_and_own_knowledge_explanation():
    outcome = _retrieve([], final="kb_degraded", sufficient=False)
    assert outcome.items == [] and outcome.sources == []
    assert "凭自身知识讲解并注明" in outcome.note


def test_legacy_sufficient_false_is_not_read_and_retained_sources_remain():
    outcome = _retrieve([_row(1, "数学分析")], sufficient=False)
    assert not hasattr(outcome, "sufficient")
    assert outcome.outcome == "results"
    assert "教材里没有找到对口的来源" not in outcome.note


def test_a_legacy_direct_sufficient_field_is_not_read():
    outcome = _retrieve([_row(1, "数学分析")], direct_sufficient=False)
    assert not hasattr(outcome, "sufficient")
    assert "教材里没有找到对口的来源" not in outcome.note
