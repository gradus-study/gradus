"""Backend search tiers with synthetic account and external retrieval boundaries."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
import json
from types import SimpleNamespace

import pytest

from deeptutor.adapters.tm_service.own_materials import OwnLibrary, OwnMaterials
from deeptutor.adapters.tm_service.retrieval_grant import (
    RetrievalGrantSigner,
    RetrievalGrantVerifier,
)
from deeptutor.adapters.tm_service.retrieval_purpose import KbPurposeResolution
from deeptutor.adapters.tm_service.retrieval_search_v6_contract import RetrievalSearchV6Request
from deeptutor.adapters.tm_service.retrieval_service import TmRetrievalService
from deeptutor.knowledge.document_registry import register_library_document
from deeptutor.services.path_service import PathService
from deeptutor.services.rag import attachment_catalog, attachments
from deeptutor.services.rag.pipelines.library_search.own_libraries import OwnSearchResult
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackWebSearch,
    WebResult,
)

SECRET = "synthetic-search-order-secret-0123456789"
QUESTION = "spectral leakage"


def passage(key, text, score, **extra):
    return {
        # The search adapter still uses the internal path key while projecting;
        # the public v6 result carries the opaque id.
        "document_key": key,
        "document_id": key,
        "chunk_id": f"attachment:{key}:0:0",
        "file_name": f"{key}.pdf",
        "title": f"{key}.pdf",
        "text": text,
        "score": score,
        **extra,
    }


@pytest.fixture
def search_world(tmp_path, monkeypatch):
    """Keep catalog and orchestration real; replace identity and retrieval boundaries only."""
    monkeypatch.setattr(attachment_catalog, "catalog_root", lambda: tmp_path / "catalog")
    monkeypatch.setattr(
        attachment_catalog, "current_principal", lambda: SimpleNamespace(user_id="student")
    )
    monkeypatch.setattr(attachment_catalog, "current_workspace_id", lambda: "")
    monkeypatch.setattr(attachments, "get_path_service", lambda: PathService(tmp_path / "data"))
    monkeypatch.setattr(
        "deeptutor.adapters.tm_service.retrieval_scope.InternalUserScope",
        lambda *_args: nullcontext(),
    )
    (tmp_path / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {"books": {"rag_provider": "library_search"}}})
    )
    own_folder = tmp_path / "own"
    (own_folder / "raw").mkdir(parents=True)
    (own_folder / "raw" / "notes.md").write_text("Synthetic notes.")
    own = OwnMaterials(
        user_id="student",
        libraries={
            "account:kb:own": OwnLibrary(
                "account:kb:own", SimpleNamespace(name="own", base_dir=tmp_path), own_folder
            )
        },
    )
    world = SimpleNamespace(
        own=own,
        own_rows=[],
        sent={},
        book_score=0.7,
        book_searches=0,
        own_searches=0,
        own_in_combined_searches=0,
        web_calls=0,
        tmp_path=tmp_path,
    )

    class SearchBoundary:
        async def search(self, *_args, **options):
            world.book_searches += 1
            world.own_in_combined_searches += int(bool(options.get("own_libraries")))
            return {
                "sources": [
                    passage("book", "Spectral leakage in a synthetic textbook.", world.book_score)
                ],
                "own": OwnSearchResult(sources=world.own_rows)
                if options.get("own_libraries")
                else None,
                "retrieval": {"qgate": {"status": "passed"}},
            }

        async def search_own(self, **_options):
            world.own_searches += 1
            return {"sources": [], "own": OwnSearchResult(sources=world.own_rows)}

    service = TmRetrievalService(
        RetrievalGrantVerifier(SECRET, clock=lambda: 100),
        SearchBoundary(),
        find_own_materials=lambda: world.own,
        course_books=SimpleNamespace(books_for_turn=lambda *_args: []),
    )
    monkeypatch.setattr(
        service,
        "_resolve_route",
        lambda *_args: (
            KbPurposeResolution("books", "purpose", "selected"),
            SimpleNamespace(name="books", base_dir=tmp_path),
        ),
    )
    monkeypatch.setattr(service, "_project", lambda *_args: {})

    def chunks(session_id, _query, *, attachment_ids, **_options):
        documents = attachments._passage_documents(session_id, attachment_ids)
        return [
            dict(world.sent[key], rerank_failed=False) for key in documents if key in world.sent
        ]

    monkeypatch.setattr("deeptutor.services.rag.search_attachment_chunks", chunks)
    monkeypatch.setattr("deeptutor.services.rag.other_language_passages", lambda *_a, **_k: [])

    async def web(*_args, **_kwargs):
        world.web_calls += 1
        return WebResult(
            status="accepted",
            reason="qualified",
            sources=[
                {
                    "chunk_id": "web-synthetic",
                    "text": "Synthetic web explanation.",
                    "url": "https://example.edu/synthetic",
                    "relevance": 0.9,
                    "origin": "web",
                    "source_type": "web",
                }
            ],
        )

    monkeypatch.setattr(FallbackWebSearch, "search", web)

    def ask(kind="from_student", **options):
        token = RetrievalGrantSigner(SECRET, clock=lambda: 100).issue(
            "student", "", ["books"], "turn", 300, session_id="conversation"
        )
        request = RetrievalSearchV6Request.model_validate(
            {
                "schema_version": "dt.retrieval_search.v6",
                "user_id": "student",
                "workspace": "",
                "turn_id": "turn",
                "grant": token,
                "kb_names": ["books"],
                "query": QUESTION,
                "material_kind": kind,
                **options,
            }
        )
        return asyncio.run(service.handle(request))

    def sent(key, *, saved=False, session="conversation"):
        original = tmp_path / f"{key}.pdf"
        original.write_bytes(b"synthetic PDF")
        with attachment_catalog.catalog() as db:
            attachment_catalog.register_original(
                db, session, key, original.name, "application/pdf", 13, key, original
            )
            if saved:
                raw = own_folder / "raw" / original.name
                original.rename(raw)
                metadata = own_folder / "metadata.json"
                if not metadata.exists():
                    metadata.write_text(json.dumps({"library_search_label": "own-label"}))
                register_library_document(metadata, raw.name, document_id=key)
                db.execute(
                    "UPDATE documents SET library_id=?, saved_reference=?, original_path=? "
                    "WHERE document_id=?",
                    ("own-label", "account:kb:own", str(raw), key),
                )
        if not saved:
            with attachments._database() as db:
                db.execute(
                    "INSERT INTO attachment_jobs VALUES (?, ?, ?, ?, ?)",
                    (
                        session,
                        key,
                        original.name,
                        "synthetic",
                        '{"state":"parsed","passage_count":1}',
                    ),
                )
        world.sent[key] = passage(
            key, f"Spectral leakage in the sent {key}.", 0.8, attachment_id=key
        )

    world.ask, world.send = ask, sent
    world.own_rows = [
        passage(
            "notes.md",
            "Spectral leakage in my synthetic notes.",
            0.9,
            library_ref="account:kb:own",
        )
    ]
    return world


def test_conversation_library_matches_stop_before_own_and_textbook_libraries(search_world):
    search_world.send("sheet")
    response = search_world.ask()
    assert response.outcome == "results"
    assert [(row.document_id, row.source_identity) for row in response.sources] == [
        ("sheet", "from_student")
    ]
    assert search_world.web_calls == 0
    assert search_world.book_searches == search_world.own_searches == 0


def test_without_conversation_matches_own_libraries_answer_instead_of_textbooks(search_world):
    response = search_world.ask()
    assert response.outcome == "results"
    assert [(row.document_id, row.source_identity) for row in response.sources] == [
        ("notes.md", "own_material")
    ]
    assert search_world.web_calls == 0
    assert search_world.book_searches == 0
    assert search_world.own_searches == 1


def test_missing_student_material_is_not_replaced_by_a_textbook_or_the_web(search_world):
    search_world.own_rows = []
    response = search_world.ask()
    assert (response.outcome, response.reason_code, response.sources) == ("weak", "no_sources", [])
    assert search_world.web_calls == 0
    assert search_world.book_searches == 0
    assert search_world.own_searches == 1


def test_reference_material_ranks_own_and_textbook_libraries_together(search_world):
    search_world.send("sheet")
    response = search_world.ask("reference")
    assert [(row.document_id, row.source_identity) for row in response.sources] == [
        ("notes.md", "own_material"),
        ("book", "public_reference"),
    ]
    assert search_world.book_searches == search_world.own_in_combined_searches == 1
    assert search_world.web_calls == 0


def test_weak_references_are_supplemented_by_the_web(search_world):
    search_world.own_rows = []
    search_world.book_score = 0.2
    response = search_world.ask("reference")
    assert response.outcome == "results"
    assert response.sources[0].source_identity == "web"
    assert search_world.web_calls == 1


def test_strong_own_references_prevent_web_search_even_when_textbooks_are_weak(search_world):
    search_world.book_score = 0.2
    response = search_world.ask("reference")
    assert response.outcome == "results"
    assert [(row.document_id, row.score) for row in response.sources] == [
        ("notes.md", 0.9),
        ("book", 0.2),
    ]
    assert search_world.web_calls == 0


def test_a_deleted_moved_material_and_another_conversations_files_are_not_returned(search_world):
    search_world.send("large", saved=True)
    search_world.send("foreign", session="another-conversation")
    (search_world.tmp_path / "own" / "raw" / "large.pdf").unlink()
    search_world.own_rows = []
    response = search_world.ask()
    assert (response.outcome, response.reason_code, response.sources) == ("weak", "no_sources", [])
    assert search_world.web_calls == 0
