"""Unit tests for library search helpers, position helpers, and service readers."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.services.rag.library_search_client import (
    LibrarySearchCursorError,
    LibrarySearchServiceError,
)
from deeptutor.services.rag.library_search_readers import (
    ServiceVisualBlockReader,
    read_document_inventory,
    read_document_page_count,
    read_document_passages,
    read_documents_passages,
    read_library_statuses_async,
)
from deeptutor.services.rag.pipelines.library_search import search as library_search
from deeptutor.services.rag.pipelines.library_search.position import (
    PositionRef,
    attach_exercise_headers,
    position_candidates,
)


def _hex_chunk(ch: str) -> str:
    return ch * 64


@pytest.mark.asyncio
async def test_held_contents_reraises_non_404_during_single_fallback(monkeypatch) -> None:
    calls = 0

    class Client:
        async def read(self, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise LibrarySearchServiceError("read_http_404_document_not_found")
            raise LibrarySearchServiceError("read_http_503_unavailable")

    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_client.from_env", lambda **_kwargs: Client()
    )
    result = await library_search._held_contents({_hex_chunk("a"), _hex_chunk("b")}, ["lib-1"])
    assert result is None
    assert calls == 2


@pytest.mark.asyncio
async def test_all_held_contents_and_passage_hashes_edge_cases(tmp_path: Path, monkeypatch) -> None:
    assert await library_search._all_held_contents({_hex_chunk("a")}, []) == (frozenset(), False)

    bad_dir = tmp_path / "bad"
    bad_dir.mkdir()
    (bad_dir / "metadata.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "deeptutor.services.rag.pipelines.library_search.search._held_contents",
        lambda _ids, _labels: _async_value(set()),
    )
    assert await library_search._all_held_contents({_hex_chunk("a")}, [bad_dir]) == (
        frozenset(),
        False,
    )

    unlabeled_dir = tmp_path / "unlabeled"
    unlabeled_dir.mkdir()
    assert await library_search.library_passage_hashes([unlabeled_dir], [_hex_chunk("a")]) == (
        frozenset(),
        False,
    )


def test_read_document_passages_rejects_a_non_advancing_cursor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "metadata.json").write_text(
        json.dumps({"library_search_label": "synthetic-library"}), encoding="utf-8"
    )

    class Client:
        calls = 0

        async def read(self, _payload: dict[str, Any]) -> dict[str, Any]:
            self.calls += 1
            return {
                "source_digest": "digest-1",
                "passages": [],
                "truncated": True,
                "next_start_ordinal": 0,
            }

    monkeypatch.setattr("deeptutor.services.rag.library_search_readers.from_env", lambda: Client())
    with pytest.raises(LibrarySearchCursorError, match="read_cursor_not_advancing"):
        read_document_passages(library, "doc-1")


def test_read_document_passages_returns_all_pages_without_duplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    library = tmp_path / "library"
    library.mkdir()
    (library / "metadata.json").write_text(
        json.dumps({"library_search_label": "synthetic-library"}), encoding="utf-8"
    )
    starts: list[int | None] = []

    def passage(ordinal: int) -> dict[str, Any]:
        return {
            "row_id": ordinal + 1,
            "document_key": "doc-1",
            "passage": {
                "chunk_id": f"chunk-{ordinal}",
                "file_name": "synthetic.pdf",
                "source_digest": "digest-1",
                "page": ordinal + 1,
                "page_label": str(ordinal + 1),
                "page_index": ordinal,
                "section": None,
                "locator_kind": "page",
                "text": f"synthetic passage {ordinal}",
                "block_ids": [],
                "page_source": None,
                "alignment_score": None,
                "alignment_method": None,
                "reference_text": "",
                "ordinal": ordinal,
            },
        }

    class Client:
        async def read(self, payload: dict[str, Any]) -> dict[str, Any]:
            starts.append(payload["start_ordinal"])
            if payload["start_ordinal"] is None:
                return {
                    "source_digest": "digest-1",
                    "passages": [passage(0), passage(1)],
                    "truncated": True,
                    "next_start_ordinal": 2,
                }
            return {
                "source_digest": "digest-1",
                "passages": [passage(2), passage(3)],
                "truncated": False,
                "next_start_ordinal": None,
            }

    monkeypatch.setattr("deeptutor.services.rag.library_search_readers.from_env", lambda: Client())
    rows = read_document_passages(library, "doc-1")
    assert [row["chunk_id"] for row in rows] == [f"chunk-{index}" for index in range(4)]
    assert len({row["chunk_id"] for row in rows}) == 4
    assert starts == [None, 2]


async def _async_value(value: Any) -> Any:
    return value


def _setup_search_kb(tmp_path: Path) -> tuple[Path, str]:
    kb_dir = tmp_path / "book"
    (kb_dir / "raw").mkdir(parents=True)
    (kb_dir / "raw" / "ch1.md").write_text("Chapter 1 text.", encoding="utf-8")
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_label": "book-label",
                "library_search_documents": {
                    "ch1.md": {"document_id": "doc-1", "path": "ch1.md"},
                },
            }
        ),
        encoding="utf-8",
    )
    return kb_dir, "book"


def _fake_pipeline(tmp_path: Path, *, attach_error: bool = False) -> Any:
    config = SimpleNamespace(
        search_timeout_seconds=10.0,
        max_queries=1,
        discipline_backfill_min=10,
        secondary_label_weight=0.5,
        qgate_max_calls=0,
        trace_enabled=False,
    )

    def _attach_headers(_dir: Path, _selected: list[dict[str, Any]]) -> None:
        if attach_error:
            raise RuntimeError("headers failed")

    async def _retrieve_figures(*_args, **_kwargs):
        return {
            "figures": [],
            "figure_candidates_count": 0,
            "figure_selection": {},
            "warnings": [],
        }

    return SimpleNamespace(
        kb_base_dir=tmp_path,
        CONCEPT_ACTIVE_STATUSES=(),
        _configure=lambda: config,
        _lane_writer_map=lambda _cfg: ({}, []),
        _scope_setup=lambda _cfg, _kb, _docs, _given: (None, None),
        _public_concept_coverage=lambda _planned, _extra, _ranked, _selected: {},
        _attach_section_headers=_attach_headers,
        _source=lambda row: {"chunk_id": row["chunk_id"], "document_key": row["document_key"]},
        _judge_client=lambda _cfg: None,
        _skipped_figures_result=lambda reason="": {
            "figures": [],
            "figure_candidates_count": 0,
            "figure_selection": {},
            "warnings": [],
            "reason": reason,
        },
        _retrieve_figures=_retrieve_figures,
        _content_from_sources=lambda _sources, next_number=None: "synthetic answer",
    )


@pytest.mark.asyncio
async def test_search_kb_service_fallback_query_and_service_failure_cancels_own(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir, kb_name = _setup_search_kb(tmp_path)
    own_dir = tmp_path / "own"
    own_dir.mkdir()
    held_chunk = _hex_chunk("f")
    pipeline = _fake_pipeline(tmp_path)

    async def noop_run_queries(_lanes, _executor, _deadline):
        return None

    async def fake_concept_plan(_p, _q, _intent, _cfg, _writers):
        return SimpleNamespace(
            status="skipped",
            concepts=(),
            to_public=lambda: {},
            usage_public=lambda: {},
        )

    async def fake_book_langs(_p, _dir, _keys):
        return []

    async def fake_locator(_p, _dir, _q, _keys):
        return (
            [{"document_key": "doc-1", "chunk_id": held_chunk, "content": "held"}],
            None,
            None,
        )

    async def slow_own(*_args, **_kwargs):
        await asyncio.Event().wait()
        return {"own": None}

    class FailingClient:
        async def search(self, payload: dict[str, Any]) -> dict[str, Any]:
            assert payload["plan"]["keyword_queries"][0]["lane"] == "fallback"
            raise LibrarySearchServiceError("search_http_503")

    monkeypatch.setattr(
        library_search, "read_library_statuses", lambda dirs: {kb_dir: {"usable": True}}
    )
    monkeypatch.setattr(
        library_search,
        "audit_kb_coverage",
        lambda _dir, **_kwargs: {"status": "complete", "stale_document_count": 0},
    )
    monkeypatch.setattr(library_search, "can_search", lambda _cov: True)
    monkeypatch.setattr(
        library_search,
        "_all_held_contents",
        lambda _ids, _dirs: _async_value((frozenset(), False)),
    )
    monkeypatch.setattr(library_search, "_run_queries", noop_run_queries)
    monkeypatch.setattr(library_search, "concept_plan", fake_concept_plan)
    monkeypatch.setattr(library_search, "book_languages", fake_book_langs)
    monkeypatch.setattr(library_search, "locator_hits", fake_locator)
    monkeypatch.setattr(library_search, "search_own_libraries", slow_own)
    monkeypatch.setattr(library_search, "library_search_client", lambda: FailingClient())

    result = await library_search._search_kb_service(
        pipeline,
        "synthetic question",
        kb_name,
        top_k=3,
        document_keys=None,
        intent=None,
        exclude_chunk_ids=[held_chunk],
        exclude_asset_ids=None,
        citation_numberer=None,
        row_scope=None,
        learner_hint=None,
        discipline="other",
        own_libraries={"own": own_dir},
        held_hashes=(),
    )
    assert result["error_type"] == "library_search_service_failed"


@pytest.mark.asyncio
async def test_search_kb_service_warns_when_section_headers_fail(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir, kb_name = _setup_search_kb(tmp_path)
    pipeline = _fake_pipeline(tmp_path, attach_error=True)

    async def noop_run_queries(_lanes, _executor, _deadline):
        return None

    async def fake_concept_plan(_p, _q, _intent, _cfg, _writers):
        return SimpleNamespace(
            status="skipped",
            concepts=(),
            to_public=lambda: {},
            usage_public=lambda: {},
        )

    async def fake_book_langs(_p, _dir, _keys):
        return []

    async def fake_locator(_p, _dir, _q, _keys):
        return [], None, None

    class OkClient:
        async def search(self, _payload: dict[str, Any]) -> dict[str, Any]:
            return {
                "schema_version": "lib.search.v2",
                "results": [
                    {
                        "library_id": "book-label",
                        "document_key": "doc-1",
                        "visual_asset_ids": [],
                        "passage": {
                            "chunk_id": "c-1",
                            "text": "Synthetic content.",
                            "page_index": 0,
                            "source_digest": "d",
                            "file_name": "ch1.md",
                            "page": 1,
                            "page_label": "1",
                            "locator_kind": "page",
                            "block_ids": [],
                            "page_source": None,
                            "alignment_score": None,
                            "alignment_method": None,
                            "reference_text": "",
                            "section": None,
                            "ordinal": 0,
                            "metadata": {},
                        },
                        "keyword_rank": 1,
                        "vector_rank": None,
                        "match_score": 0.9,
                    }
                ],
                "degradations": [],
            }

    monkeypatch.setattr(
        library_search, "read_library_statuses", lambda dirs: {kb_dir: {"usable": True}}
    )
    monkeypatch.setattr(
        library_search,
        "audit_kb_coverage",
        lambda _dir, **_kwargs: {"status": "complete", "stale_document_count": 0},
    )
    monkeypatch.setattr(library_search, "can_search", lambda _cov: True)
    monkeypatch.setattr(
        library_search,
        "_all_held_contents",
        lambda _ids, _dirs: _async_value((frozenset(), False)),
    )
    monkeypatch.setattr(library_search, "_run_queries", noop_run_queries)
    monkeypatch.setattr(library_search, "concept_plan", fake_concept_plan)
    monkeypatch.setattr(library_search, "book_languages", fake_book_langs)
    monkeypatch.setattr(library_search, "locator_hits", fake_locator)
    monkeypatch.setattr(library_search, "library_search_client", lambda: OkClient())
    monkeypatch.setattr(
        library_search,
        "indexed_and_unread_documents",
        lambda _dir: (["ch1.md"], 0, 0),
    )

    result = await library_search._search_kb_service(
        pipeline,
        "synthetic question",
        kb_name,
        top_k=3,
        document_keys=None,
        intent=None,
        exclude_chunk_ids=None,
        exclude_asset_ids=None,
        citation_numberer=None,
        row_scope=None,
        learner_hint=None,
        discipline="other",
        own_libraries=None,
        held_hashes=(),
    )
    assert "optional_metadata_unavailable" in result["retrieval"]["warnings"]


@pytest.mark.asyncio
async def test_search_kb_service_passes_id_keyed_document_weights(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir, kb_name = _setup_search_kb(tmp_path)
    (kb_dir / "doc_meta.json").write_text(
        json.dumps(
            {
                "doc-1": {"tags": ["priority"]},
                "unregistered-doc": {"tags": ["priority"]},
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / "kb_config.json").write_text(
        json.dumps({"knowledge_bases": {kb_name: {"tag_weights": {"priority": 2.5}}}}),
        encoding="utf-8",
    )
    pipeline = _fake_pipeline(tmp_path)

    async def noop_run_queries(_lanes, _executor, _deadline):
        return None

    async def fake_concept_plan(_p, _q, _intent, _cfg, _writers):
        return SimpleNamespace(
            status="skipped",
            concepts=(),
            to_public=lambda: {},
            usage_public=lambda: {},
        )

    async def fake_book_langs(_p, _dir, _keys):
        return []

    async def fake_locator(_p, _dir, _q, _keys):
        return [], None, None

    monkeypatch.setattr(
        library_search, "read_library_statuses", lambda dirs: {kb_dir: {"usable": True}}
    )
    monkeypatch.setattr(
        library_search,
        "audit_kb_coverage",
        lambda _dir, **_kwargs: {"status": "complete", "stale_document_count": 0},
    )
    monkeypatch.setattr(library_search, "can_search", lambda _cov: True)
    monkeypatch.setattr(
        library_search,
        "_all_held_contents",
        lambda _ids, _dirs: _async_value((frozenset(), False)),
    )
    monkeypatch.setattr(library_search, "_run_queries", noop_run_queries)
    monkeypatch.setattr(library_search, "concept_plan", fake_concept_plan)
    monkeypatch.setattr(library_search, "book_languages", fake_book_langs)
    monkeypatch.setattr(library_search, "locator_hits", fake_locator)
    sent: list[dict[str, Any]] = []

    class RecordingClient:
        async def search(self, payload: dict[str, Any]) -> dict[str, Any]:
            sent.append(payload)
            return {"schema_version": "lib.search.v2", "results": [], "degradations": []}

    monkeypatch.setattr(library_search, "library_search_client", lambda: RecordingClient())
    monkeypatch.setattr(
        library_search,
        "indexed_and_unread_documents",
        lambda _dir: (["ch1.md"], 0, 0),
    )

    result = await library_search._search_kb_service(
        pipeline,
        "synthetic question",
        kb_name,
        top_k=3,
        document_keys=None,
        intent=None,
        exclude_chunk_ids=None,
        exclude_asset_ids=None,
        citation_numberer=None,
        row_scope=None,
        learner_hint=None,
        discipline="other",
        own_libraries=None,
        held_hashes=(),
    )

    assert "error_type" not in result
    assert sent, "the service was not asked to search"
    assert sent[0]["plan"]["keyword_queries"][0]["document_weights"] == {"doc-1": 2.5}
    assert "optional_metadata_unavailable" in result["retrieval"]["warnings"]


def test_position_candidates_and_attach_exercise_headers_window_row() -> None:
    section_row = {
        "ordinal": 1,
        "file_name": "book.pdf",
        "document_key": "doc-1",
        "source_digest": "d",
        "page": 10,
        "page_label": "10",
        "page_index": 9,
        "section": "Chapter 2 Exercises",
        "locator_kind": "page",
        "content": "Exercise 2.1 Find the limit.",
        "block_ids": [],
        "page_source": None,
        "alignment_score": None,
        "alignment_method": None,
        "reference_text": "",
    }
    ref = PositionRef(chapter=2, section=None, number="1")
    candidates = position_candidates([section_row], ref)
    assert len(candidates) == 1
    assert candidates[0]["document_key"] == "doc-1"
    assert candidates[0]["ordinal"] == 1
    assert candidates[0]["content"] == "Exercise 2.1 Find the limit."

    heading_row = {
        **section_row,
        "ordinal": 10,
        "section": None,
        "content": "Exercises\n1. Compute the derivative.",
    }
    item_row = {
        **section_row,
        "ordinal": 11,
        "section": None,
        "content": "1. Find the limit.\n2. Evaluate the integral.",
    }
    empty_target = dict(item_row)
    attach_exercise_headers([], [empty_target])
    assert "exercise_section_header" not in empty_target

    window_candidate = {
        **item_row,
        "window_of": "parent",
        "_window_members": [item_row],
    }
    attach_exercise_headers([heading_row, item_row], [window_candidate])
    assert window_candidate["exercise_section_header"] == "Exercises"


@pytest.mark.asyncio
async def test_library_search_readers_async_status_empty_and_invalid(
    tmp_path: Path, monkeypatch
) -> None:
    assert await read_library_statuses_async([]) == {}

    kb_dir = tmp_path / "lib"
    kb_dir.mkdir()
    (kb_dir / "metadata.json").write_text(
        json.dumps({"library_search_label": "lib-1"}), encoding="utf-8"
    )

    class BadStatusClient:
        async def status(self, _payload: dict[str, Any]) -> dict[str, Any]:
            return {"libraries": []}

    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_readers.from_env", lambda: BadStatusClient()
    )
    with pytest.raises(LibrarySearchServiceError, match="status_response_libraries_invalid"):
        await read_library_statuses_async([kb_dir])


def test_library_search_readers_pagination_and_visual_filtering(
    tmp_path: Path, monkeypatch
) -> None:
    kb_dir = tmp_path / "lib"
    kb_dir.mkdir()
    (kb_dir / "metadata.json").write_text(
        json.dumps(
            {
                "library_search_label": "lib-1",
                "library_search_documents": {
                    "a.pdf": {"document_id": "doc-1", "path": "a.pdf"},
                },
            }
        ),
        encoding="utf-8",
    )
    assert read_documents_passages(kb_dir, []) == []

    sample_passage = {
        "row_id": 1,
        "document_key": "doc-1",
        "passage": {
            "chunk_id": "c-1",
            "file_name": "a.pdf",
            "source_digest": "digest-1",
            "page": 5,
            "page_label": "5",
            "page_index": 4,
            "section": "S",
            "locator_kind": "page",
            "text": "text",
            "block_ids": [],
            "page_source": None,
            "alignment_score": None,
            "alignment_method": None,
            "reference_text": "",
            "ordinal": 0,
        },
    }
    doc_calls = 0
    inv_calls = 0
    vis_calls = 0

    class PagingClient:
        async def read(self, payload: dict[str, Any]) -> dict[str, Any]:
            nonlocal doc_calls, inv_calls, vis_calls
            kind = payload["kind"]
            if kind == "document_passages":
                doc_calls += 1
                if doc_calls % 2 == 1:
                    return {
                        "source_digest": "digest-1",
                        "passages": [sample_passage],
                        "truncated": True,
                        "next_start_ordinal": 0,
                    }
                return {
                    "source_digest": "digest-1",
                    "passages": [],
                    "truncated": False,
                    "next_start_ordinal": None,
                }
            if kind == "documents":
                inv_calls += 1
                if inv_calls == 1:
                    return {
                        "documents": [{"document_key": "doc-1"}],
                        "truncated": True,
                        "next_document_key": "doc-1",
                    }
                return {
                    "documents": [{"document_key": "doc-2"}],
                    "truncated": False,
                    "next_document_key": None,
                }
            vis_calls += 1
            if vis_calls == 1:
                return {
                    "visual_blocks": [
                        {
                            "document_key": "doc-1",
                            "visual": {
                                "source_digest": "other-digest",
                                "block_id": "b-1",
                                "labels": [{"kind": "figure", "label_key": "1.1"}],
                            },
                        },
                        {
                            "document_key": "doc-1",
                            "visual": {
                                "source_digest": "digest-1",
                                "block_id": "b-2",
                                "labels": [{"kind": "figure", "label_key": "9.9"}],
                            },
                        },
                    ],
                    "next_offset": 2,
                }
            return {"visual_blocks": [], "next_offset": None}

    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_readers.from_env", lambda: PagingClient()
    )
    assert len(read_document_passages(kb_dir, "doc-1")) == 1
    assert read_document_page_count(kb_dir, "doc-1", "digest-1") == 5
    assert [row["document_key"] for row in read_document_inventory(kb_dir)] == ["doc-1", "doc-2"]
    reader = ServiceVisualBlockReader(kb_dir)
    assert (
        reader._read(
            document_keys=["doc-1"],
            source_digest="digest-1",
            labels=[("figure", "1.1")],
        )
        == []
    )
