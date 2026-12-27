# MIT-licensed project file (not derived from DeepTutor sources).
"""How often a Chinese question reaches the right page of an English lecture.

The student's libraries have no vectors. The English keywords stand in for what the query writer
adds; without them every English page is given to the reranker. No model is called.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from deeptutor.services.rag.hybrid import search as hybrid
from deeptutor.services.rag.pipelines.library_search.fulltext_index.pipeline import FulltextIndex
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline
from deeptutor.services.rag.pipelines.library_search.query_expander import ExpandedQueries
from tests.services.rag.long_attachment import CROSS_QUESTIONS, EN_FILLER, EN_PAGES
from tests.services.rag.test_library_search_pipeline import _config

FIRST_EN_PAGE = 15
#: Pages that use the words of a subject without explaining it, ten for each page that does.
MENTIONS = [
    f"Exercise {i} of this chapter compares the result with {' '.join(text.split()[: 3 + i % 5])}."
    for text in EN_PAGES
    for i in range(10)
]


class Writer:
    def __init__(self, keywords: str) -> None:
        self.keywords = keywords

    async def expand(self, original: str, *, max_queries: int) -> ExpandedQueries:
        return ExpandedQueries([value for value in (original, self.keywords) if value], "llm")


@pytest.fixture
def lecture(tmp_path) -> Path:
    base = tmp_path / "knowledge_bases"
    raw = base / "notes" / "raw"
    raw.mkdir(parents=True)
    paths = []
    for number, text in enumerate([*EN_PAGES, *MENTIONS]):
        path = raw / f"page{number}.md"
        path.write_text(EN_FILLER.format(text), encoding="utf-8")
        paths.append(str(path))
    assert asyncio.run(FulltextIndex(str(base)).initialize("notes", paths))
    return base


def reached(base: Path, monkeypatch, *, with_keywords: bool) -> list[str]:
    """The questions whose page is among the passages that get a match score."""
    ranked: list[list[str]] = []

    async def record(_query, rows, **_limits):
        ranked.append([row["document_key"] for row in rows])
        return rows, []

    monkeypatch.setattr(hybrid, "rank_passages", record)
    hits = []
    for question, (page, keywords) in CROSS_QUESTIONS.items():
        ranked.clear()
        writer = Writer(keywords if with_keywords else "")
        pipeline = LibrarySearchPipeline(str(base), config=_config(), expander=writer)
        asyncio.run(pipeline.search_own_libraries(question, {"own": base / "notes"}, intent=None))
        if ranked and f"page{page - FIRST_EN_PAGE}.md" in ranked[0]:
            hits.append(question)
    return hits


def test_the_lecture_is_reachable_with_and_without_english_query_words(lecture, monkeypatch):
    alone = reached(lecture, monkeypatch, with_keywords=False)
    helped = reached(lecture, monkeypatch, with_keywords=True)
    print(f"question only {len(alone)}/14, with English query words {len(helped)}/14")
    assert len(alone) == len(helped) == 14
