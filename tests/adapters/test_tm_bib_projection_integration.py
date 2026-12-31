"""Search and figures projection end to end over a runtime home on disk.

The service must take the base directory from the resource the handlers already resolved
(``resolve_for_rag``), with no injected ``bib_index``.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from deeptutor.adapters.tm_service import retrieval_service
from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantVerifier
from deeptutor.adapters.tm_service.retrieval_service import (
    FigureSearchPort,
    KbSearchPort,
    TmRetrievalService,
)
from deeptutor.multi_user.models import KnowledgeResource
from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidate, FigureChoice
from tests.adapters.test_tm_retrieval_endpoint import NOW, SECRET, _headers, _settings, _ticket

KB = "kb_textbooks"
KEY = "synthetic-algebra-4e.pdf"
BIB = {
    "display_label": "Synthetic Linear Algebra（第4版）",
    "kind": "book",
    "title": "Synthetic Linear Algebra",
    "authors": [{"name": "Jane Sample"}],
    "edition_num": 4,
    "year": 2023,
    "sources": {"title": "pdf_meta"},
}


@pytest.fixture()
def home(tmp_path: Path) -> Path:
    root = tmp_path / "home" / "knowledge_bases"
    (root / KB).mkdir(parents=True)
    (root / "kb_config.json").write_text(
        json.dumps(
            {"knowledge_bases": {KB: {"purpose": "textbook", "rag_provider": "library_search"}}}
        ),
        encoding="utf-8",
    )
    (root / KB / "doc_meta.json").write_text(
        json.dumps({KEY: {"discipline": "math", "bib": BIB}, "plain.pdf": {}}), encoding="utf-8"
    )
    (root / KB / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_documents": {
                    "id-key": {"document_id": "id-key", "path": KEY},
                    "id-plain": {"document_id": "id-plain", "path": "plain.pdf"},
                }
            }
        ),
        encoding="utf-8",
    )
    return tmp_path / "home"


@pytest.fixture()
def bound_home(home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The home whose libraries the service resolves names against."""
    root = home / "knowledge_bases"

    def resolve(kb_ref: str | None) -> KnowledgeResource | None:
        if not kb_ref or not (root / kb_ref).is_dir():
            return None
        return KnowledgeResource(
            id=f"admin:kb:{kb_ref}", name=kb_ref, base_dir=root, source="admin"
        )

    monkeypatch.setattr(retrieval_service, "resolve_for_rag", resolve)
    return home


class _Searcher(KbSearchPort):
    async def search(self, *, kb_name: str, query: str, top_k: int, intent: Any) -> dict[str, Any]:
        return {
            "provider": "library_search",
            "sources": [
                {
                    "chunk_id": "c1",
                    "document_id": "id-key",
                    "text": "Synthetic theorem",
                    "document_key": KEY,
                    "title": KEY,
                    "page": 3,
                    "score": 1.0,
                },
                {
                    "chunk_id": "c2",
                    "document_id": "id-plain",
                    "text": "Synthetic example",
                    "document_key": "plain.pdf",
                    "title": "plain.pdf",
                    "page": 1,
                    "score": 0.5,
                },
            ],
            "figures": [{"asset_id": "f0", "document_key": KEY}],
            "retrieval": {"degraded": False, "warnings": [], "qgate": {"status": "passed"}},
        }


class _FigureSearcher(FigureSearchPort):
    async def select(self, **kwargs: Any) -> dict[str, Any]:
        cand = FigureCandidate(
            asset_id="a1",
            document_key=KEY,
            source_hash="h",
            file_name=KEY,
            visual_kind="image",
            figure_label="图 1",
            caption="c",
            page_context="",
            page=4,
            page_index=3,
            block_id="b",
            block_order=1,
            origins={"explicit_label"},
        )
        return {
            "choice": FigureChoice(chosen=(cand,), probabilities=(0.9,)),
            "labels": ["math"],
            "route": "math",
        }


def _client() -> TestClient:
    app = FastAPI()
    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: NOW),
        _Searcher(),
        clock=lambda: NOW,
        figure_searcher=_FigureSearcher(),
    )  # no bib_index injected
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def _grant() -> str:
    return _ticket(kb_names=[KB])


def test_search_sources_and_embedded_figures_carry_bib_from_the_library(bound_home: Path) -> None:
    body = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": _grant(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": [KB],
        "query": "q",
        "top_k": None,
    }
    response = _client().post("/internal/tm/retrieval/search", headers=_headers(), json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    first, second = payload["sources"]
    assert first["book_title"] == "Synthetic Linear Algebra（第4版）"
    assert first["bib"]["title"] == "Synthetic Linear Algebra" and "sources" not in first["bib"]
    assert (
        second["book_title"] == "" and "bib" not in second
    )  # entry without a record: never the filename
    fig = payload["figures"][0]
    assert (
        fig["book_title"] == "Synthetic Linear Algebra（第4版）" and fig["bib"]["edition_num"] == 4
    )


def test_figures_endpoint_carries_bib_from_the_library(bound_home: Path) -> None:
    body = {
        "grant": _grant(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": [KB],
        "query": "q",
        "step_text": "s",
        "ref_chunk_ids": ["c1"],
        "mode": "select",
        "discipline": {"main": "math", "source": "jev"},
    }
    response = _client().post("/internal/tm/retrieval/figures", headers=_headers(), json=body)
    assert response.status_code == 200, response.text
    figure = response.json()["figures"][0]
    assert figure["document_key"] == KEY
    assert figure["book_title"] == "Synthetic Linear Algebra（第4版）"
    assert figure["bib"]["authors"] == [{"name": "Jane Sample"}]


def test_without_the_library_resolution_failure_leaves_labels_empty_not_broken(
    home: Path, monkeypatch
) -> None:
    from deeptutor.adapters.tm_service import retrieval_service as rs

    monkeypatch.setattr(
        rs, "resolve_for_rag", lambda name: (_ for _ in ()).throw(rs.AccessError(403, "no"))
    )
    body = {
        "schema_version": "dt.retrieval_search.v6",
        "material_kind": "reference",
        "grant": _grant(),
        "user_id": "test-admin",
        "workspace": "",
        "turn_id": "turn-1",
        "kb_names": [KB],
        "query": "q",
        "top_k": None,
    }
    response = _client().post("/internal/tm/retrieval/search", headers=_headers(), json=body)
    assert (
        response.status_code == 403
    )  # the handler's own resolution fails first; the projection never masks it
