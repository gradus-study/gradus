"""Whole-material length agrees with the unserved source-text contract, offline."""

import json
from types import SimpleNamespace

from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.source_text_v2_contract import (
    LibraryMaterialInfo,
    SourceTextTooLong,
)
from tests.contracts.examples_builder import NOW, SEARCH_ROUTE, SECRET, TOKEN, _client


@pytest.fixture(autouse=True)
def synthetic_admin():
    from tests.contracts.examples_builder import example_admin_store

    with example_admin_store():
        yield


@pytest.mark.parametrize("count", [1, 20, 21, 250, None, 0, -1, True, "20"])
def test_same_material_search_and_source_text(monkeypatch, tmp_path, count):
    from deeptutor.adapters.tm_service.retrieval_grant import RetrievalGrantSigner
    from tests.contracts.examples_builder import ScopeAwareSearcher

    class FirstPageSearcher(ScopeAwareSearcher):
        async def search(self, **kwargs):
            result = await super().search(**kwargs)
            for source in result["sources"]:
                source.update(page=1, page_index=0)
            return result

    metadata_dir = tmp_path / "kb-a"
    metadata_dir.mkdir()
    (metadata_dir / "doc_meta.json").write_text(
        json.dumps({"doc-synthetic-a": {"bib": {"page_count": count}}}),
        encoding="utf-8",
    )
    (metadata_dir / "metadata.json").write_text(
        json.dumps({
            "library_search_documents": {
                "doc-synthetic-a": {"document_id": "doc-synthetic-a", "path": "doc-synthetic-a"},
                "doc-synthetic-solutions": {
                    "document_id": "doc-synthetic-solutions",
                    "path": "doc-synthetic-solutions",
                },
            }
        }),
        encoding="utf-8",
    )
    client = _client(monkeypatch, tmp_path, searcher=FirstPageSearcher())
    grant = RetrievalGrantSigner(SECRET, clock=lambda: NOW).issue(
        "local-admin", "", ["kb-a"], "turn-1", 300
    )
    material = {
        "kind": "library",
        "source_type": "textbook",
        "title": "Synthetic notes",
        "document_key": "doc-synthetic-a",
        "page_count": count,
    }
    known = type(count) is int and count > 0
    if known and count <= 20:
        original = LibraryMaterialInfo.model_validate(material)
        expected = (original.page_count, True)
    elif known:
        original = SourceTextTooLong(
            schema_version="dt.source_text.v2",
            outcome="refused",
            reason_code="too_long",
            page_count=count,
            notes=[],
        )
        expected = (original.page_count, False)
        with pytest.raises(ValidationError):
            LibraryMaterialInfo.model_validate(material)
    else:
        expected = (None, None)
        with pytest.raises(ValidationError):
            LibraryMaterialInfo.model_validate(material)
    # Both ordinary and solutions documents remain searchable. Length metadata
    # belongs to the whole document, not the retrieved page or another hit.
    for query in ("mean value theorem", "continuity hypothesis"):
        response = client.post(
            SEARCH_ROUTE,
            headers={"Authorization": f"Bearer {TOKEN}"},
            json={
                "schema_version": "dt.retrieval_search.v6",
                "material_kind": "reference",
                "grant": grant,
                "user_id": "local-admin",
                "turn_id": "turn-1",
                "kb_names": ["kb-a"],
                "query": query,
            },
        )
        assert response.status_code == 200, response.text
        sources = response.json()["sources"]
        assert sources
        material_sources = [
            source for source in sources if source["document_id"] == material["document_key"]
        ]
        assert material_sources
        for source in material_sources:
            assert (source["page_count"], source["is_short"]) == expected
        solutions = [
            source for source in sources if source["document_id"] == "doc-synthetic-solutions"
        ]
        assert solutions
        assert all((source["page_count"], source["is_short"]) == (None, None) for source in solutions)


def test_web_sources_have_explicit_unknown_length():
    from deeptutor.adapters.tm_service.retrieval_search_v6_contract import (
        RetrievalSearchV6Response,
    )
    from deeptutor.adapters.tm_service.retrieval_search_v6_runtime import (
        finalize_search_response,
    )

    response = finalize_search_response(
        kb_response=RetrievalSearchV6Response(
            schema_version="dt.retrieval_search.v6",
            outcome="weak",
            reason_code="no_sources",
            notes=[],
            sources=[],
        ),
        web_result=SimpleNamespace(
            status="accepted",
            held=0,
            sources=[
                {
                    "chunk_id": "synthetic-web",
                    "text": "Synthetic passage",
                    "url": "https://example.invalid/synthetic",
                    "relevance": 0.9,
                    "page_count": 1,
                    "is_short": True,
                }
            ],
        ),
        web_note=None,
        threshold=0.5,
    )
    source = response.model_dump(exclude_unset=True)["sources"][0]
    assert source["page_count"] is None
    assert source["is_short"] is None
