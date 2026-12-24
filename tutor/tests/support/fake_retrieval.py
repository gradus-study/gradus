"""In-memory retrieval port for service tests."""

from __future__ import annotations

from typing import Any, Dict, Mapping, Optional, Sequence


class FakeRetrieval:
    def __init__(self, *, query_result: Any = None, bridge_user_id: str | None = None) -> None:
        self.query_result = query_result if query_result is not None else []
        self.queries: list[Dict[str, Any]] = []
        if bridge_user_id is not None:
            self.bridge = FakeBridge(self, bridge_user_id)

    async def search_knowledge(
        self,
        *,
        query: str,
        kb_ids: Optional[Sequence[str]],
        count: int,
        user: Mapping[str, Any],
    ) -> Any:
        self.queries.append(
            {
                "query": query,
                "kb_ids": list(kb_ids or []),
                "count": count,
                "user": dict(user),
            }
        )
        return self.query_result


class FakeBridge:
    """In-memory bridge fixture; local search_knowledge is never invoked."""

    def __init__(self, retrieval: FakeRetrieval, user_id: str) -> None:
        self.retrieval = retrieval
        self.user_id = user_id

    def set_discipline(self, discipline: Any) -> None:
        self.discipline = discipline

    async def search(self, *, query: str, intent: Mapping[str, Any], top_k: int,
                     **kwargs: Any) -> Any:
        self.retrieval.queries.append({"query": query, "intent": dict(intent), "top_k": top_k})
        return {
            "schema_version": "dt.retrieval_search.v5",
            "outcome": "results" if self.retrieval.query_result else "weak",
            "reason_code": "retrieved" if self.retrieval.query_result else "no_sources",
            "notes": [],
            "sources": [
                {"chunk_id": f"fixture-{index}", "text": row["content"],
                 "title": row.get("source") or "Synthetic textbook", "source": row.get("source"),
                 "chunk_types": ["定义"], "source_identity": "course_material",
                 "material_role": "none"}
                for index, row in enumerate(self.retrieval.query_result, 1)
            ],
        }

    async def figures(self, **kwargs: Any) -> Any:
        return {"figures": [], "status": "ok", "viz_suggested": False}
