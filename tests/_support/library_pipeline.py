"""Shared real-service pipeline fixtures for library-search integration tests."""

from __future__ import annotations

from collections.abc import Callable
import hashlib
from pathlib import Path
from typing import Any

from deeptutor.services.rag.library_search_client import from_env
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.judge import JudgeResult
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries
from tests._support.library_seed import seed_library


def pipeline_config(**overrides: object) -> LibrarySearchConfig:
    values: dict[str, object] = {
        "jev_url": "http://127.0.0.1:1/decisions",
        "jev_api_key_env": "TEST_JEV_KEY",
        "top_k": 5,
        "candidate_pool": 24,
        "max_queries": 4,
        "max_rounds": 2,
        "qgate_threshold": 1.0,
        "qgate_max_calls": 48,
        "judge_max_items": 24,
        "judge_timeout_seconds": 1.0,
        "query_timeout_seconds": 1.0,
        "search_timeout_seconds": 10.0,
        "final_jev_floor": 0.0,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)  # type: ignore[arg-type]


class FakeExpander:
    def __init__(self, responses: list[ExpandedQueries]) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, int]] = []

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        self.calls.append((original, max_queries))
        if self.responses:
            return self.responses.pop(0)
        return ExpandedQueries([original], "fallback")


class FakeJudge:
    configured = True

    def __init__(self, scores_fn: Callable[[str, list[str]], list[float] | Exception]) -> None:
        self.scores_fn = scores_fn
        self.calls: list[tuple[str, list[str]]] = []

    def is_configured(self) -> bool:
        return self.configured

    async def score(
        self,
        query: str,
        candidates: list[str],
        *,
        max_requests: int | None = None,
    ) -> JudgeResult:
        del max_requests
        self.calls.append((query, list(candidates)))
        values = self.scores_fn(query, candidates)
        if isinstance(values, Exception):
            raise values
        return JudgeResult(list(values), requests_used=1)


def build_pipeline(
    tmp_path: Path,
    files: list[str],
    *,
    kb_name: str = "books",
    config: LibrarySearchConfig | None = None,
    expander: FakeExpander | None = None,
    judge: FakeJudge | None = None,
) -> tuple[LibrarySearchPipeline, Path, Path]:
    from_env()
    base = tmp_path / "knowledge_bases"
    kb_dir = base / kb_name
    raw_dir = kb_dir / "raw"
    passages: dict[str, dict[str, Any]] = {}
    for name in files:
        text = f"# Heading\n\n{name} alpha gamma eigenvalue.\n"
        if name == "complex.pdf":
            text = "共形映射保持角度不变。conformal mapping preserves angles."
        elif name == "linear.pdf":
            text = "The eigenvalue is a scalar associated with a linear operator."
        if name == "linear.pdf":
            passages[name] = {
                "text": text,
                "passages": [{"text": text, "page_index": 23, "page": 24, "page_label": "24"}],
            }
        elif name == "guide.md":
            passages[name] = {
                "text": text,
                "passages": [
                    {
                        "text": text,
                        "section": "Detail",
                        "locator_kind": "section",
                        "page_index": None,
                        "page": None,
                        "page_label": None,
                    }
                ],
            }
        else:
            passages[name] = {"text": text, "passages": [{"text": text}]}

    # One service process serves a whole pytest worker, so each test needs its own label.
    label = f"{kb_name}-{hashlib.sha256(str(tmp_path).encode()).hexdigest()[:12]}"
    seed_library(kb_dir, label, passages)
    for name in files:
        if name.endswith(".pdf"):
            (raw_dir / name).write_bytes(b"%PDF-1.4 fake test document")

    pipeline = LibrarySearchPipeline(
        str(base),
        config=config or pipeline_config(),
        expander=expander or FakeExpander([ExpandedQueries(["eigenvalue"], "llm")]),
        judge=judge or FakeJudge(lambda _query, rows: [2.0 for _row in rows]),
    )
    return pipeline, kb_dir, raw_dir
