# Modified by the Gradus project, 2026.
"""Keep production retrieval failures out of quality averages."""

from pathlib import Path

import pytest

from deeptutor.services.rag.eval import EvalDataset, evaluate_dataset
from deeptutor.services.rag.pipelines.library_search import pipeline as pipeline_module


@pytest.mark.asyncio
async def test_native_index_read_failure_is_excluded_from_quality_average(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig

    pipeline = pipeline_module.LibrarySearchPipeline(kb_base_dir=str(tmp_path))
    monkeypatch.setattr(pipeline, "_configure", lambda: LibrarySearchConfig())

    async def retrieve(*_, **__):
        raise pipeline_module.storage.FtsStorageError("missing-index.sqlite")

    monkeypatch.setattr(pipeline, "_search_inner", retrieve)

    async def search(query: str, **kwargs):
        if query == "working":
            return {"sources": [{"content": "alpha beta gamma delta"}]}
        return await pipeline.search(query, kwargs["kb_name"], top_k=kwargs["top_k"])

    dataset = EvalDataset.from_cases(
        [
            {"query": "broken", "gold": "alpha beta gamma delta"},
            {"query": "working", "gold": "alpha beta gamma delta"},
        ]
    )
    report = await evaluate_dataset(dataset, kb_name="example", search_fn=search)
    assert report.evaluations[0].failed
    assert "Knowledge base FTS index needs rebuilding." in report.evaluations[0].error
    assert report.aggregate()["queries_failed"] == 1
    assert report.aggregate()["queries_scored"] == 1
    assert report.aggregate()["recall@5"] == 1.0
