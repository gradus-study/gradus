"""Pipeline-level figure selection on a synthetic full-text index (no network)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from deeptutor.services.rag.pipelines.library_search import pipeline as pipeline_module
from deeptutor.services.rag.pipelines.library_search.chunk_types import ChunkIdentity
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.figure_refs import ChunkRefReader
from deeptutor.services.rag.pipelines.library_search.figures import (
    DISCIPLINE_FIGURE_ROUTES,
    FigureCandidate,
    FigureCandidateBuilder,
    FigureCandidateSet,
    bbox_longest_side,
)
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from deeptutor.services.rag.pipelines.library_search.judge import FigureJudgeResult
from deeptutor.services.rag.pipelines.library_search.lanes import JudgeLedger
from deeptutor.services.rag.pipelines.library_search.pipeline import LibrarySearchPipeline

KB = "kb"
ANCHOR_TEXT = "As shown in Figure 3-1 the mass moves."


def _chunk(doc: str, page_index: int, content: str) -> dict[str, Any]:
    return {
        "document_key": doc,
        "source_digest": f"sd-{doc}",
        "file_name": f"{doc}.pdf",
        "page_index": page_index,
        "page": page_index + 1,
        "locator_kind": "page",
        "section": None,
        "content": content,
    }


CHUNKS = {
    "anchor": _chunk("doc-a", 3, ANCHOR_TEXT),
    "same": _chunk("doc-a", 20, "Another passage of the same book."),
    "other": _chunk("doc-b", 5, "The brachial plexus supplies the arm."),
}


def _public_id(name: str) -> str:
    return ChunkIdentity.of(CHUNKS[name])[0]


def _visual(
    connection,
    asset_id: str,
    doc: str,
    page_index: int,
    bbox: list[float] | None,
    *,
    label: str | None = None,
    weak: bool = False,
    bound: str = "",
    sha: str | None = None,
) -> None:
    connection.execute(
        """
        INSERT INTO visual_blocks(
            asset_id, document_key, source_digest, parser_signature, file_name,
            block_id, block_order, kind, page_index, page, caption, page_context,
            bbox_json, figure_label_display, image_sha256, mime_type, size
        ) VALUES (?, ?, ?, 'sig', ?, ?, 1, 'image', ?, ?, ?, '', ?, ?, ?, 'image/png', 1)
        """,
        (
            asset_id,
            doc,
            f"sd-{doc}",
            f"{doc}.pdf",
            f"blk-{asset_id}",
            page_index,
            page_index + 1,
            f"{label} caption" if label else "",
            json.dumps(bbox) if bbox is not None else None,
            f"图 {label}" if label else None,
            sha or f"sha-{asset_id}",
        ),
    )
    if label:
        connection.execute(
            """
            INSERT INTO visual_labels(
                document_key, source_digest, asset_id, block_id, kind,
                label_key, label_display, occurrence
            ) VALUES (?, ?, ?, ?, 'figure', ?, ?, 1)
            """,
            (doc, f"sd-{doc}", asset_id, f"blk-{asset_id}", label, f"图 {label}"),
        )
    connection.execute(
        "INSERT INTO visual_extras(asset_id, document_key, bound_caption, weak_candidate) "
        "VALUES (?, ?, ?, ?)",
        (asset_id, doc, bound, 1 if weak else 0),
    )


@pytest.fixture()
def kb(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    base = tmp_path / "knowledge_bases"
    storage_dir = base / KB / "fulltext_index_v1"
    storage_dir.mkdir(parents=True)
    connection = storage.LocatorSchema.create(storage.database_path(storage_dir))
    for chunk in CHUNKS.values():
        connection.execute(
            """
            INSERT INTO chunks(
                document_key, source_digest, file_name, page_index, page, page_label,
                section, locator_kind, content, block_ids, reference_text
            ) VALUES (?, ?, ?, ?, ?, NULL, NULL, 'page', ?, '[]', '')
            """,
            (
                chunk["document_key"],
                chunk["source_digest"],
                chunk["file_name"],
                chunk["page_index"],
                chunk["page"],
                chunk["content"],
            ),
        )
    _visual(connection, "fa1", "doc-a", 3, [0, 0, 200, 150], label="3-1", bound="Bound 3-1")
    _visual(connection, "icon", "doc-a", 3, [0, 0, 10, 12])
    _visual(connection, "weak-small", "doc-a", 4, [0, 0, 30, 30], weak=True)
    _visual(connection, "fa2", "doc-a", 4, [0, 0, 120, 90], label="3-2")
    _visual(connection, "fb1", "doc-b", 5, [0, 0, 300, 200], label="7-1")
    connection.commit()
    connection.close()
    monkeypatch.setattr(
        pipeline_module,
        "latest_ready_provider_version",
        lambda _kb_dir, _provider: {"storage_path": str(storage_dir)},
    )
    return base


class FakeJudge:
    def __init__(
        self, probs: dict[str, float] | None, *, fail_from_call: int | None = None, reason: str = "unavailable"
    ) -> None:
        self.probs = probs
        self.calls: list[list[str]] = []
        self.fail_from_call = fail_from_call
        self.reason = reason

    def is_configured(self) -> bool:
        return True

    async def select_figures(self, query, candidates, *, intent=None, max_requests=2):
        self.calls.append([candidate.asset_id for candidate in candidates])
        if self.fail_from_call is not None and len(self.calls) >= self.fail_from_call:
            return FigureJudgeResult(
                probabilities=[None] * len(candidates), requests_used=1, reason=self.reason
            )
        if self.probs is None:
            return FigureJudgeResult(
                probabilities=[None] * len(candidates), requests_used=1, reason="unavailable"
            )
        return FigureJudgeResult(
            probabilities=[self.probs.get(c.asset_id, 0.0) for c in candidates],
            requests_used=1,
            complete=True,
        )


def _pipeline(base: Path, judge: FakeJudge, classifier=None, **config: Any) -> LibrarySearchPipeline:
    return LibrarySearchPipeline(
        str(base),
        config=LibrarySearchConfig(figure_selection_mode="text", **config),
        judge=judge,
        discipline_classifier=classifier,
    )


def _select(base: Path, judge: FakeJudge, refs: list[str], **kwargs: Any) -> dict[str, Any]:
    classifier = kwargs.pop("classifier", None)
    return asyncio.run(
        _pipeline(base, judge, classifier).select_step_figures(
            kb_name=KB,
            query="question",
            step_text="step",
            ref_chunk_ids=refs,
            **kwargs,
        )
    )


def test_bbox_longest_side_parses_json_and_rejects_unknown() -> None:
    assert bbox_longest_side("[10, 20, 60, 45]") == 50.0
    assert bbox_longest_side([0, 0, 3, 30]) == 30.0
    assert bbox_longest_side(None) is None
    assert bbox_longest_side("not json") is None
    assert bbox_longest_side([0, 0, 0, 0]) is None


def test_chunk_ref_reader_resolves_public_ids_and_flags_unknown(kb: Path) -> None:
    rows = ChunkRefReader.read(kb / KB / "fulltext_index_v1", [_public_id("other"), "f" * 32])
    assert rows[0]["document_key"] == "doc-b"
    assert rows[0]["text"] == CHUNKS["other"]["content"]
    assert rows[1] is None


def test_a_held_figure_and_copies_of_its_image_are_not_candidates(kb: Path) -> None:
    """A search does not offer or judge a figure that the caller already has."""
    storage_dir = kb / KB / "fulltext_index_v1"
    connection = storage.connect_database(storage.database_path(storage_dir))
    _visual(connection, "fa1-copy", "doc-a", 4, [0, 0, 200, 150], label="3-9", sha="sha-fa1")
    connection.commit()
    connection.close()
    sources = ChunkRefReader.read(storage_dir, [_public_id("anchor")])

    def candidates(*held: str) -> set[str]:
        found = LibrarySearchPipeline._figure_candidate_set(storage_dir, sources, held)
        return {figure.asset_id for figure in found.universe}

    assert {"fa1", "fa1-copy", "fa2"} <= candidates()
    assert not {"fa1", "fa1-copy"} & candidates("fa1")
    assert "fa2" in candidates("fa1")


def test_step_anchor_book_only_with_forced_cited_figure_and_size_filter(kb: Path) -> None:
    judge = FakeJudge({"fa1": 0.35, "fa2": 0.9, "fb1": 0.99})
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="math"
    )
    choice = result["choice"]
    assert [c.asset_id for c in choice.chosen] == ["fa1", "fa2"]
    assert choice.forced_asset_ids == frozenset({"fa1"})
    assert choice.chosen[0].bound_caption == "Bound 3-1"
    assert choice.chosen[0].bbox_longest_side_pt == 200.0
    # icons (<25 pt) and small weak candidates never reach the judge; doc-b is never judged
    assert len(judge.calls) == 1
    assert set(judge.calls[0]) == {"fa1", "fa2"}
    assert result["route"] == "math" and result["labels"] == []
    assert choice.viz_suggested is False


def test_step_math_without_figure_suggests_viz_and_never_borrows(kb: Path) -> None:
    judge = FakeJudge({"fa1": 0.1, "fa2": 0.1, "fb1": 0.99})
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="physics"
    )
    assert result["choice"].chosen == ()
    assert result["choice"].viz_suggested is True
    assert len(judge.calls) == 1


def test_step_medicine_borrows_from_other_ref_book(kb: Path) -> None:
    judge = FakeJudge({"fa1": 0.1, "fa2": 0.1, "fb1": 0.8})
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )
    choice = result["choice"]
    assert [c.asset_id for c in choice.chosen] == ["fb1"]
    assert choice.borrowed_asset_ids == frozenset({"fb1"})
    assert choice.viz_suggested is False
    assert judge.calls[1] == ["fb1"]


def test_step_degraded_keeps_only_cited_anchor_figure(kb: Path) -> None:
    judge = FakeJudge(None)
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )
    choice = result["choice"]
    assert choice.status == "degraded"
    assert [c.asset_id for c in choice.chosen] == ["fa1"]
    assert choice.probabilities == (None,)
    assert len(judge.calls) == 1  # no borrowing without a judge score


def test_step_without_any_known_ref_is_an_error(kb: Path) -> None:
    result = _select(kb, FakeJudge({}), ["0" * 32, "1" * 32])
    assert result == {"error_type": "unknown_chunk_id", "unknown_chunk_ids": ["0" * 32]}


def test_step_that_cites_an_own_file_first_takes_the_next_ref_as_anchor(kb: Path) -> None:
    """A passage of the student's own library is not in this index."""
    judge = FakeJudge({"fa1": 0.9, "fb1": 0.9})
    result = _select(kb, judge, ["0" * 32, _public_id("anchor")], discipline_route="math")
    assert result["unresolved_refs"] == ["0" * 32]
    assert [c.asset_id for c in result["choice"].chosen] == ["fa1"]


def test_step_unknown_non_anchor_refs_are_dropped_and_reported(kb: Path) -> None:
    """A window id (no chunk row) after the anchor does not fail the step."""
    judge = FakeJudge({"fa1": 0.9, "fb1": 0.9})
    result = _select(
        kb,
        judge,
        [_public_id("anchor"), "1" * 32, _public_id("other"), "2" * 32],
        discipline_route="math",
    )
    assert result["unresolved_refs"] == ["1" * 32, "2" * 32]
    assert [c.asset_id for c in result["choice"].chosen] == ["fa1"]


def test_step_classifies_question_when_no_route_is_given(kb: Path) -> None:
    (kb / KB / "doc_meta.json").write_text(
        json.dumps(
            {
                "doc-a": {"discipline": "medicine"},
                "doc-b": {"discipline": "electronics"},
            }
        ),
        encoding="utf-8",
    )

    async def classifier(_question, _known):
        return ["medicine", "electronics"]

    judge = FakeJudge({"fa1": 0.9})
    result = _select(kb, judge, [_public_id("anchor")], classifier=classifier)
    assert result["labels"] == ["medicine", "electronics"]
    assert result["route"] == "engineering"


def test_undecided_request_calls_the_classifier_exactly_once(kb: Path) -> None:
    """When verdict is missing or source=none, the classifier runs once before the judge."""
    (kb / KB / "doc_meta.json").write_text(
        json.dumps({"doc-a": {"discipline": "math"}}),
        encoding="utf-8",
    )
    llm_calls: list[Any] = []

    class CountingClient:
        async def complete(self, *args: Any, **kwargs: Any) -> str:
            llm_calls.append(args)
            return '{"disciplines": ["math"]}'

    judge = FakeJudge({"fa1": 0.9})
    pipeline = LibrarySearchPipeline(
        str(kb),
        config=LibrarySearchConfig(figure_selection_mode="text"),
        judge=judge,
        concept_client=CountingClient(),
    )
    route = DISCIPLINE_FIGURE_ROUTES.get("")
    assert route is None
    result = asyncio.run(
        pipeline.select_step_figures(
            kb_name=KB,
            query="question",
            step_text="step",
            ref_chunk_ids=[_public_id("anchor")],
            discipline_route=route,
        )
    )
    assert result["labels"] == ["math"]
    assert result["route"] == "math"
    assert len(llm_calls) == 1
    assert len(judge.calls) == 1


@pytest.mark.parametrize("main", ["math", "cs", "engineering", "physics", "chemistry", "medical"])
def test_a_given_discipline_uses_only_the_judge_call_and_zero_classifier_calls(
    kb: Path, main: str
) -> None:
    """A verdict maps through FigureRouteTable and needs 1 judge call, 0 classifier calls (1 less than before)."""
    (kb / KB / "doc_meta.json").write_text(
        json.dumps({"doc-a": {"discipline": "math"}}),
        encoding="utf-8",
    )
    llm_calls: list[Any] = []

    class CountingClient:
        async def complete(self, *args: Any, **kwargs: Any) -> str:
            llm_calls.append(args)
            return "{}"

    judge = FakeJudge({"fa1": 0.9})
    pipeline = LibrarySearchPipeline(
        str(kb),
        config=LibrarySearchConfig(figure_selection_mode="text"),
        judge=judge,
        concept_client=CountingClient(),
    )
    route = DISCIPLINE_FIGURE_ROUTES[main]
    result = asyncio.run(
        pipeline.select_step_figures(
            kb_name=KB,
            query="question",
            step_text="step",
            ref_chunk_ids=[_public_id("anchor")],
            discipline_route=route,
        )
    )
    assert result["route"] == route
    assert llm_calls == []
    assert len(judge.calls) == 1


def _candidate(asset_id: str, *, label: str | None, doc: str = "doc-a") -> FigureCandidate:
    return FigureCandidate(
        asset_id=asset_id,
        document_key=doc,
        source_hash="h",
        file_name=f"{doc}.pdf",
        visual_kind="image",
        figure_label=label,
        caption="",
        page_context="",
        page=1,
        page_index=0,
        block_id=f"b-{asset_id}",
        block_order=1,
        origins={"explicit_label" if label else "page_window"},
        bbox_longest_side_pt=200.0,
    )


def _whole(
    tmp_path: Path,
    candidates: list[FigureCandidate],
    judge: FakeJudge,
    route: str | None = None,
    **config: Any,
) -> dict[str, Any]:
    pipeline = LibrarySearchPipeline(str(tmp_path), config=LibrarySearchConfig(**config))
    pipeline._figure_candidate_set = lambda *_args: FigureCandidateSet(
        candidates=tuple(candidates), candidate_count=len(candidates)
    )
    sources = [{"document_key": "doc-a", "source_digest": "h", "text": ANCHOR_TEXT}]
    return asyncio.run(
        pipeline._retrieve_figures(
            query="q",
            storage_dir=tmp_path,
            sources=sources,
            ledger=JudgeLedger(judge, request_budget=8),
            config=LibrarySearchConfig(figure_selection_mode="text", **config),
            discipline_route=route,
        )
    )


def test_whole_question_degraded_keeps_cited_anchor_figure_not_first_three(tmp_path: Path) -> None:
    candidates = [
        _candidate("u1", label=None),
        _candidate("u2", label="5-2"),
        _candidate("other", label="3-1", doc="doc-b"),
        _candidate("cited", label="3-1"),
    ]
    result = _whole(tmp_path, candidates, FakeJudge(None))
    assert [f["asset_id"] for f in result["figures"]] == ["cited"]
    assert result["figure_selection"]["status"] == "degraded"
    assert "figure_selection_degraded" in result["warnings"]


def test_whole_question_degraded_without_cited_figure_chooses_nothing(tmp_path: Path) -> None:
    result = _whole(tmp_path, [_candidate("u1", label="5-2")], FakeJudge(None))
    assert result["figures"] == []
    assert result["figure_selection"]["status"] == "degraded"


def test_whole_question_cap_four_and_default_threshold(tmp_path: Path) -> None:
    candidates = [_candidate(f"x{i}", label=f"{i + 10}-1") for i in range(6)]
    probs = {"x0": 0.31, "x1": 0.9, "x2": 0.8, "x3": 0.7, "x4": 0.6, "x5": 0.29}
    result = _whole(tmp_path, candidates, FakeJudge(probs))
    assert [f["asset_id"] for f in result["figures"]] == ["x1", "x2", "x3", "x4"]
    strict = _whole(tmp_path, candidates[:1], FakeJudge(probs), figure_threshold=0.5)
    assert strict["figures"] == []
    kept = _whole(tmp_path, candidates[:1], FakeJudge(probs))
    assert [f["asset_id"] for f in kept["figures"]] == ["x0"]


def test_builder_sets_bbox_and_keeps_truncated_cited_figure_in_universe() -> None:
    rows = [
        {
            "asset_id": f"p{i}",
            "document_key": "doc-a",
            "source_hash": "h",
            "file_name": "a.pdf",
            "kind": "image",
            "page_index": 3,
            "page": 4,
            "block_id": f"b{i}",
            "block_order": i,
            "bbox_json": "[0, 0, 100, 40]",
            "figure_label": None,
        }
        for i in range(10)
    ]
    cited = {
        **rows[0],
        "asset_id": "cited",
        "block_id": "bc",
        "page_index": 40,
        "figure_label": "图 3-1",
        "bound_caption": "Bound",
    }

    class Reader:
        def page_window(self, *_args):
            return rows

        def labels(self, *_args):
            return [cited]

        def block_ids(self, *_args):
            return []

    builder = FigureCandidateBuilder()
    sources = [
        {"document_key": "doc-a", "source_digest": "h", "page_index": 3, "text": ANCHOR_TEXT}
    ]
    candidate_set = builder.build(sources, Reader())
    assert candidate_set.candidates[0].bbox_longest_side_pt == 100.0
    assert {c.asset_id for c in candidate_set.universe} == {"cited", *(r["asset_id"] for r in rows)}
    universe_cited = next(c for c in candidate_set.universe if c.asset_id == "cited")
    assert universe_cited.bound_caption == "Bound"


def test_forced_cited_figure_cut_by_truncation_is_restored_from_universe() -> None:
    from deeptutor.services.rag.pipelines.library_search.figures import with_forced_from_universe

    bounded = [_candidate(f"o{i}", label=f"{i + 10}-1") for i in range(12)]
    cited = _candidate("cited", label="3-1")
    other_book = _candidate("other", label="3-1", doc="doc-b")
    candidate_set = FigureCandidateSet(
        candidates=tuple(bounded),
        candidate_count=14,
        universe=(*bounded, cited, other_book),
    )
    merged = with_forced_from_universe(
        candidate_set, anchor_text=ANCHOR_TEXT, anchor_document_key="doc-a"
    )
    assert [c.asset_id for c in merged] == [*(c.asset_id for c in bounded), "cited"]


# ---- figure reference index (thread-safe prewarm) ------------------------------

import threading

from deeptutor.services.rag.pipelines.library_search import figure_refs as figure_refs_module
from deeptutor.services.rag.pipelines.library_search.figures import (
    JUDGE_INPUT_LIMIT,
    MAX_FORCED,
    choose_figures,
    citable_reference,
    cited_explicit_candidates,
    forced_candidates,
)
from deeptutor.services.rag.source_visuals import FigureLabelParser


def _row(asset_id: str, page_index: int, display: str | None, *, kind: str = "image") -> dict[str, Any]:
    return {
        "asset_id": asset_id,
        "document_key": "doc-a",
        "source_hash": "h",
        "file_name": "a.pdf",
        "kind": kind,
        "page_index": page_index,
        "page": page_index + 1,
        "block_id": f"b-{asset_id}",
        "block_order": 1,
        "bbox_json": "[0, 0, 200, 150]",
        "figure_label": display,
    }


class LabelReader:
    """Fake VisualBlockReader: label rows keyed by (kind, label), with label_matches."""

    def __init__(self, by_key: dict[tuple[str, str], list[dict[str, Any]]], *, matches: bool = True) -> None:
        self.by_key = by_key
        self.wanted: list[list[tuple[str, str]]] = []
        if not matches:
            self.label_matches = None  # type: ignore[assignment]

    def page_window(self, *_args):
        return []

    def block_ids(self, *_args):
        return []

    def labels(self, _doc, _hash, references):
        wanted = list(references)
        self.wanted.append(wanted)
        rows: dict[str, dict[str, Any]] = {}
        for key in wanted:
            for row in self.by_key.get(key, []):
                rows.setdefault(row["asset_id"], row)
        return sorted(rows.values(), key=lambda row: (row["page_index"], row["asset_id"]))

    def label_matches(self, _doc, _hash, references):  # noqa: F811 - may be disabled per instance
        return [
            (row["asset_id"], key[0], key[1])
            for key in references
            for row in self.by_key.get(key, [])
        ]


def _source(text: str, page_index: int, **extra: Any) -> dict[str, Any]:
    return {"document_key": "doc-a", "source_digest": "h", "page_index": page_index, "text": text, **extra}


def _forced(source: dict[str, Any], reader: LabelReader) -> list[FigureCandidate]:
    candidate_set = FigureCandidateBuilder().build([source], reader)
    text = FigureCandidateBuilder._reference_text(source)
    return forced_candidates(candidate_set.universe, anchor_text=text, anchor_document_key="doc-a")


def test_ambiguous_label_forces_only_the_nearest_group_178800_shape() -> None:
    """Shape of chunk 178800 (Lay, page 453): "图 5" matches 16 figures on pages 61-501."""
    pages = [61 + 29 * i for i in range(16)] + [452]
    rows = [_row(f"g{p}", p, "图 5") for p in pages]
    reader = LabelReader({("figure", "5"): rows})
    forced = _forced(_source("由图 5 可见特征值的几何意义。", 453), reader)
    assert [c.asset_id for c in forced] == ["g452"]


def test_ambiguous_label_without_near_group_is_not_forced_but_competes() -> None:
    rows = [_row(f"g{p}", p, "图 5") for p in (61, 91, 121)]
    reader = LabelReader({("figure", "5"): rows})
    source = _source("由图 5 可见。", 453)
    candidate_set = FigureCandidateBuilder().build([source], reader)
    assert _forced(source, reader) == []
    judge_calls: list[list[str]] = []

    def judge(batch):
        judge_calls.append([c.asset_id for c in batch])
        return [0.9] * len(batch)

    choice = choose_figures(
        route="math",
        anchor_candidates=list(candidate_set.candidates),
        anchor_text="由图 5 可见。",
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=4,
    )
    assert set(judge_calls[0]) == {"g61", "g91", "g121"}
    assert choice.forced_asset_ids == frozenset()
    assert len(choice.chosen) == 3


@pytest.mark.parametrize(("asset_page", "forced"), [(380, True), (379, False), (420, True), (421, False)])
def test_unique_label_forced_only_within_20_pages(asset_page: int, forced: bool) -> None:
    """A unique match 20 pages away is forced; 21 pages away it is only judged."""
    reader = LabelReader({("figure", "2-7"): [_row("uniq", asset_page, "图 2-7")]})
    source = _source("回顾图 2-7。", 400)
    assert [c.asset_id for c in _forced(source, reader)] == (["uniq"] if forced else [])
    candidate_set = FigureCandidateBuilder().build([source], reader)
    calls: list[list[str]] = []

    def judge(batch):
        calls.append([c.asset_id for c in batch])
        return [0.9] * len(batch)

    choice = choose_figures(
        route="math",
        anchor_candidates=list(candidate_set.candidates),
        anchor_text="回顾图 2-7。",
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=2,
    )
    assert calls == [["uniq"]]
    assert [c.asset_id for c in choice.chosen] == ["uniq"]
    assert ("uniq" in choice.forced_asset_ids) is forced


def test_unique_label_without_anchor_page_is_not_forced() -> None:
    reader = LabelReader({("figure", "2-7"): [_row("uniq", 40, "图 2-7")]})
    source = {"document_key": "doc-a", "source_digest": "h", "text": "回顾图 2-7。"}
    assert _forced(source, reader) == []


def test_forced_cap_and_judge_batch_limit_include_forced() -> None:
    labels = [f"{i}-1" for i in range(1, 8)]
    cited = [_candidate(f"c{i}", label=label) for i, label in enumerate(labels)]
    for index, candidate in enumerate(cited):
        candidate.explicit_occurrence = index
    others = [_candidate(f"o{i}", label=f"{i + 50}-1") for i in range(12)]
    text = "见" + "、".join(f"图 {label}" for label in labels)
    assert len(forced_candidates(cited, anchor_text=text, anchor_document_key="doc-a")) == MAX_FORCED
    calls: list[list[str]] = []

    def judge(batch):
        calls.append([c.asset_id for c in batch])
        return [0.9] * len(batch)

    choice = choose_figures(
        route="math",
        anchor_candidates=others + cited,
        anchor_text=text,
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=4,
    )
    assert len(calls[0]) == JUDGE_INPUT_LIMIT
    assert calls[0][:MAX_FORCED] == ["c0", "c1", "c2", "c3"]
    assert choice.forced_asset_ids == frozenset({"c0", "c1", "c2", "c3"})


def test_continued_and_unnumbered_references_are_not_citations() -> None:
    refs = FigureLabelParser.references("续表 3-2 与续表，以及图 4-1")
    assert [citable_reference(ref) for ref in refs] == [False, False, True]
    reader = LabelReader(
        {
            ("table", "3-2"): [_row("t", 145, "表 3-2", kind="table")],
            ("figure", "4-1"): [_row("f", 146, "图 4-1")],
        }
    )
    source = _source("下面续表 3-2 的数据，参见图 4-1。", 145)
    forced = _forced(source, reader)
    assert [c.asset_id for c in forced] == ["f"]
    assert reader.wanted == [[("figure", "4-1")]]
    degraded = choose_figures(
        route="medicine",
        anchor_candidates=[_candidate("t2", label="表 3-2")],
        anchor_text="续表 3-2 continued",
        anchor_document_key="doc-a",
        judge=lambda _batch: None,
        threshold=0.3,
        cap=2,
    )
    assert degraded.chosen == ()


@pytest.mark.parametrize("branch", ["block_ids", "text"])
def test_leading_caption_line_is_not_a_citation(branch: str) -> None:
    body = "图 1-49 臂丛的组成\n臂丛由第5-8颈神经前支组成。"
    source = (
        _source("ignored", 60, block_ids=["b1"], reference_text=body)
        if branch == "block_ids"
        else _source(body, 60)
    )
    text = FigureCandidateBuilder._reference_text(source)
    assert "图 1-49" not in text
    reader = LabelReader({("figure", "1-49"): [_row("own", 60, "图 1-49")]})
    assert _forced(source, reader) == []
    assert reader.wanted == [[]] or reader.wanted == []


def test_figure_and_table_citations_force_only_their_kind() -> None:
    table = _candidate("tab", label="3-1")
    table.visual_kind = "table"
    figure = _candidate("fig", label="3-1")
    cited_fig = cited_explicit_candidates(
        [table, figure], anchor_text="见图 3-1", anchor_document_key="doc-a"
    )
    cited_tab = cited_explicit_candidates(
        [table, figure], anchor_text="见表 3-1", anchor_document_key="doc-a"
    )
    assert [c.asset_id for c in cited_fig] == ["fig"]
    assert [c.asset_id for c in cited_tab] == ["tab"]


def test_secondary_label_of_merged_asset_is_forced() -> None:
    """Nilsson shape: asset displayed as 图 4-56 also carries 4-55."""
    merged = _row("merged", 120, "图 4-56")
    reader = LabelReader({("figure", "4-55"): [merged], ("figure", "4-56"): [merged]})
    forced = _forced(_source("如图 4-55 所示的电路。", 119), reader)
    assert [c.asset_id for c in forced] == ["merged"]
    assert ("figure", "4-55") in forced[0].explicit_keys


def test_whole_question_all_filtered_reports_reason(tmp_path: Path) -> None:
    icon = _candidate("icon", label=None)
    icon.bbox_longest_side_pt = 10.0
    result = _whole(tmp_path, [icon], FakeJudge({}))
    assert result["figure_selection"] == {"status": "skipped", "reason": "filtered", "judge_requests": 0}


@pytest.mark.parametrize(("raw", "expected"), [("0.45", 0.45), ("-3", 0.0), ("7", 1.0), ("nan", 0.3)])
def test_threshold_env_override_and_bounds(raw: str, expected: float) -> None:
    config = LibrarySearchConfig.from_env({"DEEPTUTOR_LIBRARY_SEARCH_FIGURE_THRESHOLD": raw})
    assert config.figure_threshold == pytest.approx(expected)


def test_step_cap_two_with_more_passing_figures(kb: Path) -> None:
    connection = storage.connect_database(storage.database_path(kb / KB / "fulltext_index_v1"))
    for index in range(3):
        _visual(connection, f"extra{index}", "doc-a", 3, [0, 0, 150, 150])
    connection.commit()
    connection.close()
    probs = {"fa1": 0.4, "fa2": 0.6, "extra0": 0.95, "extra1": 0.9, "extra2": 0.85}
    result = _select(kb, FakeJudge(probs), [_public_id("anchor")], discipline_route="math")
    assert [c.asset_id for c in result["choice"].chosen] == ["fa1", "extra0"]


@pytest.mark.parametrize("reason", ["unavailable", "deadline"])
def test_borrow_path_judge_failure_borrows_nothing(kb: Path, reason: str) -> None:
    judge = FakeJudge({"fa1": 0.1, "fa2": 0.1, "fb1": 0.99}, fail_from_call=2, reason=reason)
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )
    choice = result["choice"]
    assert len(judge.calls) == 2 and judge.calls[1] == ["fb1"]
    assert choice.chosen == ()
    assert choice.borrowed_asset_ids == frozenset()
    assert choice.status == "degraded"
    assert choice.viz_suggested is False


def _fresh_cache(
    monkeypatch: pytest.MonkeyPatch, scan_release: threading.Event | None = None
) -> list[int]:
    monkeypatch.setattr(ChunkRefReader, "_indexes", {})
    monkeypatch.setattr(ChunkRefReader, "_building", {})
    scans: list[int] = []
    original = ChunkRefReader._scan.__func__

    def counting(cls, connection):
        scans.append(1)
        if scan_release is not None:
            scan_release.wait(timeout=2)
        return original(cls, connection)

    monkeypatch.setattr(ChunkRefReader, "_scan", classmethod(counting))
    return scans


def test_concurrent_cold_calls_scan_once(kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scan_release = threading.Event()
    scans = _fresh_cache(monkeypatch, scan_release)
    storage_dir = kb / KB / "fulltext_index_v1"
    results: list[Any] = []
    barrier = threading.Barrier(8, action=scan_release.set)

    def call() -> None:
        barrier.wait()
        results.append(ChunkRefReader.read(storage_dir, [_public_id("other")])[0]["document_key"])

    threads = [threading.Thread(target=call) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == ["doc-b"] * 8
    assert len(scans) == 1


def test_prewarm_builds_in_background_once(kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans = _fresh_cache(monkeypatch)
    storage_dir = kb / KB / "fulltext_index_v1"
    assert ChunkRefReader.prewarm(storage_dir) is True
    assert ChunkRefReader.read(storage_dir, [_public_id("anchor")])[0] is not None
    assert ChunkRefReader.prewarm(storage_dir) is False
    assert len(scans) == 1
    assert ChunkRefReader.prewarm(kb / "missing") is False


def test_cache_invalidates_on_changed_size_or_mtime(kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    scans = _fresh_cache(monkeypatch)
    storage_dir = kb / KB / "fulltext_index_v1"
    ChunkRefReader.read(storage_dir, [_public_id("anchor")])
    ChunkRefReader.read(storage_dir, [_public_id("anchor")])
    assert len(scans) == 1
    db_path = storage.database_path(storage_dir)
    stat = db_path.stat()
    import os

    os.utime(db_path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    ChunkRefReader.read(storage_dir, [_public_id("anchor")])
    assert len(scans) == 2
    connection = storage.connect_database(db_path)
    connection.execute(
        "INSERT INTO chunks(document_key, source_digest, file_name, page_index, page, locator_kind, content) "
        "VALUES ('doc-c', 'sd-doc-c', 'c.pdf', 0, 1, 'page', ?)",
        ("x" * 50000,),
    )
    connection.commit()
    connection.close()
    ChunkRefReader.read(storage_dir, [_public_id("anchor")])
    assert len(scans) == 3


def test_duplicate_digest_keeps_first_row(kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fresh_cache(monkeypatch)
    storage_dir = kb / KB / "fulltext_index_v1"
    db_path = storage.database_path(storage_dir)
    connection = storage.connect_database(db_path)
    first = connection.execute(
        "SELECT id FROM chunks WHERE content=?", (CHUNKS["other"]["content"],)
    ).fetchone()[0]
    connection.execute(
        "INSERT INTO chunks(document_key, source_digest, file_name, page_index, page, locator_kind, content, reference_text) "
        "VALUES ('doc-b', 'sd-doc-b', 'doc-b.pdf', 5, 6, 'page', ?, 'second copy')",
        (CHUNKS["other"]["content"],),
    )
    connection.commit()
    connection.close()
    row = ChunkRefReader.read(storage_dir, [_public_id("other")])[0]
    assert row["row_id"] == first
    assert row["reference_text"] == ""


def test_search_path_prewarms_the_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Behavioural spy: the search path calls prewarm with its index dir."""
    from tests.services.rag.test_library_search_pipeline import _build

    pipeline, _kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf"])
    calls: list[Path] = []
    monkeypatch.setattr(
        ChunkRefReader, "prewarm", classmethod(lambda cls, storage_dir: calls.append(Path(storage_dir)) or True)
    )
    result = asyncio.run(pipeline.search("eigenvalue", "books"))
    assert result["sources"]
    assert len(calls) == 1
    assert storage.database_path(calls[0]).exists()
    assert figure_refs_module.ChunkRefReader is ChunkRefReader


# ---- concurrent chunk-reference index reads -------------------------------------


def test_scan_failure_reaches_every_waiter_and_next_call_retries(
    kb: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ChunkRefReader, "_indexes", {})
    monkeypatch.setattr(ChunkRefReader, "_building", {})
    original = ChunkRefReader._scan.__func__
    attempts: list[int] = []
    started = threading.Event()
    waiters_ready = threading.Event()
    waiter_lock = threading.Lock()
    waiter_seen = 0
    from concurrent.futures import Future

    original_result = Future.result

    def flaky(cls, connection):
        attempts.append(1)
        if len(attempts) == 1:
            started.set()
            waiters_ready.wait(timeout=2)
            raise RuntimeError("scan failed")
        return original(cls, connection)

    monkeypatch.setattr(ChunkRefReader, "_scan", classmethod(flaky))
    storage_dir = kb / KB / "fulltext_index_v1"
    errors: list[str] = []

    def observed_result(future, *args, **kwargs):
        nonlocal waiter_seen
        if threading.current_thread() is not owner:
            with waiter_lock:
                waiter_seen += 1
                if waiter_seen == 3:
                    waiters_ready.set()
        return original_result(future, *args, **kwargs)

    monkeypatch.setattr(Future, "result", observed_result)

    def call() -> None:
        try:
            ChunkRefReader.read(storage_dir, [_public_id("anchor")])
        except RuntimeError as exc:
            errors.append(str(exc))

    owner = threading.Thread(target=call)
    owner.start()
    started.wait(2)
    waiters = [threading.Thread(target=call) for _ in range(3)]
    for thread in waiters:
        thread.start()
    for thread in [owner, *waiters]:
        thread.join()
    assert len(errors) >= 4
    assert all(error == "scan failed" for error in errors)
    assert len(attempts) == 1
    row = ChunkRefReader.read(storage_dir, [_public_id("anchor")])[0]
    assert row is not None and row["document_key"] == "doc-a"
    assert len(attempts) == 2


def test_medicine_borrow_fills_second_slot_from_other_book(kb: Path) -> None:
    judge = FakeJudge({"fa1": 0.9, "fa2": 0.1, "fb1": 0.7})
    result = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )
    choice = result["choice"]
    assert [c.asset_id for c in choice.chosen] == ["fa1", "fb1"]
    assert choice.borrowed_asset_ids == frozenset({"fb1"})
    assert choice.forced_asset_ids == frozenset({"fa1"})
    assert choice.probabilities == (0.9, 0.7)


def test_medicine_borrow_failure_keeps_anchor_figure(kb: Path) -> None:
    judge = FakeJudge({"fa1": 0.9, "fa2": 0.1, "fb1": 0.99}, fail_from_call=2)
    choice = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )["choice"]
    assert [c.asset_id for c in choice.chosen] == ["fa1"]
    assert choice.status == "degraded"
    assert "figure_selection_degraded" in choice.warnings
    assert choice.borrowed_asset_ids == frozenset()


def test_borrow_pools_built_only_when_borrowing(kb: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    built: list[list[str]] = []
    original = LibrarySearchPipeline._figure_candidate_set

    def spy(storage_dir, sources):
        built.append([str(source["document_key"]) for source in sources])
        return original(storage_dir, sources)

    monkeypatch.setattr(LibrarySearchPipeline, "_figure_candidate_set", staticmethod(spy))
    refs = [_public_id("anchor"), _public_id("other")]
    full = _select(kb, FakeJudge({"fa1": 0.9, "fa2": 0.8}), refs, discipline_route="medicine")
    assert len(full["choice"].chosen) == 2
    assert built == [["doc-a"]]
    built.clear()
    _select(kb, FakeJudge({"fa1": 0.9, "fa2": 0.1, "fb1": 0.7}), refs, discipline_route="medicine")
    assert built == [["doc-a"], ["doc-b"]]
    built.clear()
    _select(kb, FakeJudge({"fa1": 0.1, "fb1": 0.7}), refs, discipline_route="math")
    assert built == [["doc-a"]]


def test_borrowed_duplicate_of_anchor_image_is_dropped(kb: Path) -> None:
    connection = storage.connect_database(storage.database_path(kb / KB / "fulltext_index_v1"))
    _visual(connection, "fb-dup", "doc-b", 5, [0, 0, 300, 200], sha="sha-fa1")
    connection.commit()
    connection.close()
    judge = FakeJudge({"fa1": 0.1, "fa2": 0.1, "fb1": 0.7, "fb-dup": 0.99})
    choice = _select(
        kb, judge, [_public_id("anchor"), _public_id("other")], discipline_route="medicine"
    )["choice"]
    assert judge.calls[1] == ["fb1"]
    assert [c.asset_id for c in choice.chosen] == ["fb1"]


def test_builder_carries_image_sha256(kb: Path) -> None:
    rows = ChunkRefReader.read(kb / KB / "fulltext_index_v1", [_public_id("anchor")])
    candidate_set = LibrarySearchPipeline._figure_candidate_set(kb / KB / "fulltext_index_v1", rows)
    shas = {c.asset_id: c.image_sha256 for c in candidate_set.universe}
    assert shas["fa1"] == "sha-fa1"
    assert all(c.image_sha256 == shas[c.asset_id] for c in candidate_set.candidates)


def test_whole_question_never_judges_weak_and_dedups_images(tmp_path: Path) -> None:
    non_weak = [_candidate(f"n{i}", label=f"{i + 10}-1") for i in range(2)]
    weak = _candidate("w1", label=None)
    weak.weak_candidate = True
    weak.bbox_longest_side_pt = 200.0
    twin = _candidate("twin", label="40-1")
    twin.image_sha256 = "same"
    non_weak[0].image_sha256 = "same"
    judge = FakeJudge({"n0": 0.9, "n1": 0.8, "w1": 0.99, "twin": 0.99})
    result = _whole(tmp_path, [*non_weak, weak, twin], judge, route="math")
    assert judge.calls == [["n0", "n1"]]
    assert [f["asset_id"] for f in result["figures"]] == ["n0", "n1"]


def _weak_mix() -> list[FigureCandidate]:
    weak = _candidate("w1", label=None)
    weak.weak_candidate = True
    return [_candidate("n0", label="10-1"), _candidate("n1", label="11-1"), weak]


@pytest.mark.parametrize(
    ("route", "weak_judged"),
    [("medicine", True), (None, True), ("math", False), ("physics", False), ("other", False)],
)
def test_whole_question_weak_rule_follows_route(
    tmp_path: Path, route: str | None, weak_judged: bool
) -> None:
    judge = FakeJudge({"n0": 0.9, "n1": 0.8, "w1": 0.99})
    _whole(tmp_path, _weak_mix(), judge, route=route)
    assert ("w1" in judge.calls[0]) is weak_judged


def test_whole_question_with_only_weak_candidates_is_filtered(tmp_path: Path) -> None:
    weak = _candidate("w1", label=None)
    weak.weak_candidate = True
    result = _whole(tmp_path, [weak], FakeJudge({"w1": 0.99}), route="math")
    assert result["figure_selection"]["reason"] == "filtered"
    medicine = _whole(tmp_path, [weak], FakeJudge({"w1": 0.99}), route="medicine")
    assert [f["asset_id"] for f in medicine["figures"]] == ["w1"]


def test_medicine_weak_rule_unchanged_and_forced_kept_first_on_dedup() -> None:
    from deeptutor.services.rag.pipelines.library_search.figures import (
        dedup_by_image,
        filter_candidates_for_judging,
    )

    weak = _candidate("w", label=None)
    weak.weak_candidate = True
    few = [_candidate("a", label="1-1"), weak]
    assert [c.asset_id for c in filter_candidates_for_judging(few, route="medicine")] == ["a", "w"]
    assert [c.asset_id for c in filter_candidates_for_judging(few)] == ["a", "w"]
    assert [c.asset_id for c in filter_candidates_for_judging(few, route="physics")] == ["a"]
    cited = _candidate("cited", label="3-1")
    cited.image_sha256 = "img"
    earlier = _candidate("earlier", label="9-1")
    earlier.image_sha256 = "img"
    calls: list[list[str]] = []

    def judge(batch):
        calls.append([c.asset_id for c in batch])
        return [0.9] * len(batch)

    choice = choose_figures(
        route="math",
        anchor_candidates=[earlier, cited],
        anchor_text=ANCHOR_TEXT,
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=2,
    )
    assert calls == [["cited"]]
    assert [c.asset_id for c in choice.chosen] == ["cited"]
    unknown = [_candidate("u1", label=None), _candidate("u2", label=None)]
    assert len(dedup_by_image(unknown)) == 2


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ({"main": ["medical"], "fine": []}, "medicine"),
        ({"main": ["math", "medical"], "fine": []}, "math"),
        (None, None),  # the writer gave no scope object
        ({"main": [], "fine": []}, None),  # no preference
    ],
)
def test_search_path_passes_the_scope_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: dict | None, expected: str | None
) -> None:
    """The figure route comes from the labels of the round's in-scope books (route rule unchanged)."""
    from tests.services.rag.test_discipline_filter import ScopeWriter
    from tests.services.rag.test_library_search_pipeline import FakeJudge, _build

    pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf", "guide.md"])
    (kb_dir / "doc_meta.json").write_text(
        json.dumps(
            {
                "complex.pdf": {"discipline": "math"},
                "linear.pdf": {"discipline": "medicine"},
                "guide.md": {"discipline": "engineering"},
            }
        ),
        encoding="utf-8",
    )
    import dataclasses

    pipeline._config = dataclasses.replace(pipeline._config, discipline_filter="on")
    pipeline._expander = None
    pipeline._lane_writers = {
        "en": ScopeWriter("en", [["eigenvalue"]], [scope]),
        "zh": ScopeWriter("zh", [["特征值"]], [scope]),
    }
    pipeline._judge = FakeJudge(lambda _q, rows: [2.5 for _ in rows])
    seen: list[str | None] = []
    original = pipeline._retrieve_figures

    async def spy(**kwargs):
        seen.append(kwargs.get("discipline_route"))
        return await original(**kwargs)

    monkeypatch.setattr(pipeline, "_retrieve_figures", spy)
    asyncio.run(pipeline.search("eigenvalue", "books"))
    assert seen == [expected]


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        ({"main": "chemistry", "source": "jev"}, "medicine"),
        ({"main": "medical", "sub": "anatomy", "source": "jev"}, "medicine"),
        ({"main": "other", "source": "keyword"}, "skipped"),
        ({"main": "chemistry", "source": "none"}, None),
    ],
)
def test_search_path_uses_figure_route_table_for_given_discipline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verdict: dict[str, Any], expected: str | None
) -> None:
    """Sonnet 2a/2d: search uses FigureRouteTable on given.main; source=none behaves as origin/dev."""
    from tests.services.rag.test_discipline_filter import ScopeWriter
    from tests.services.rag.test_library_search_pipeline import FakeJudge, _build

    pipeline, kb_dir, _raw = _build(tmp_path, ["complex.pdf", "linear.pdf", "guide.md"])
    (kb_dir / "doc_meta.json").write_text(
        json.dumps(
            {
                "complex.pdf": {"discipline": "math"},
                "linear.pdf": {"discipline": "medicine"},
                "guide.md": {"discipline": "engineering"},
            }
        ),
        encoding="utf-8",
    )
    pipeline._expander = None
    pipeline._lane_writers = {
        "en": ScopeWriter("en", [["eigenvalue"]], [None]),
        "zh": ScopeWriter("zh", [["特征值"]], [None]),
    }
    pipeline._judge = FakeJudge(lambda _q, rows: [2.5 for _ in rows])
    seen: list[str | None] = []
    original = pipeline._retrieve_figures

    async def spy(**kwargs):
        seen.append(kwargs.get("discipline_route"))
        return await original(**kwargs)

    monkeypatch.setattr(pipeline, "_retrieve_figures", spy)
    result = asyncio.run(pipeline.search("eigenvalue", "books", discipline=verdict))
    if expected == "skipped":
        assert seen == []
        assert result["figures"] == []
        assert result["retrieval"]["figure_selection"]["status"] == "skipped"
    else:
        assert seen == [expected]


@pytest.mark.parametrize(
    ("entry", "scope", "expected"),
    [
        (
            {"discipline": "medical", "fine_discipline": "anatomy"},
            {"main": ["medical"], "fine": ["anatomy"]},
            "medicine",
        ),
        ({"discipline": "engineering"}, {"main": ["engineering"], "fine": []}, "engineering"),
        (
            {"discipline": "cs", "fine_discipline": "os"},
            {"main": ["cs"], "fine": ["os"]},
            "engineering",
        ),
    ],
)
def test_new_main_discipline_labels_keep_their_route(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: dict,
    scope: dict,
    expected: str,
) -> None:
    """A book labelled with a new main discipline must not route to ``other``.

    ``ScopeCatalog.raw_names`` emits the main label next to the fine label, so the
    figure route rules need ``medical``/``engineering``/``cs`` as well as the old
    fine labels.
    """
    from tests.services.rag.test_discipline_filter import ScopeWriter
    from tests.services.rag.test_library_search_pipeline import FakeJudge, _build

    # A second book keeps the scope meaningful: a scope that names every book states no
    # preference (and gives the figure path no route).
    pipeline, kb_dir, _raw = _build(tmp_path, ["linear.pdf", "complex.pdf"])
    (kb_dir / "doc_meta.json").write_text(
        json.dumps({"linear.pdf": entry, "complex.pdf": {"discipline": "math"}}),
        encoding="utf-8",
    )
    import dataclasses

    pipeline._config = dataclasses.replace(pipeline._config, discipline_filter="on")
    pipeline._expander = None
    pipeline._lane_writers = {
        "en": ScopeWriter("en", [["eigenvalue"]], [scope]),
        "zh": ScopeWriter("zh", [["特征值"]], [scope]),
    }
    pipeline._judge = FakeJudge(lambda _q, rows: [2.5 for _ in rows])
    seen: list[str | None] = []
    original = pipeline._retrieve_figures

    async def spy(**kwargs):
        seen.append(kwargs.get("discipline_route"))
        return await original(**kwargs)

    monkeypatch.setattr(pipeline, "_retrieve_figures", spy)
    asyncio.run(pipeline.search("eigenvalue", "books"))
    assert seen == [expected]


# ---- lazy borrow pools in both drivers ------------------------------------------


def _borrow_setup():
    anchor = [_candidate("a1", label="5-2")]
    pool = [_candidate("b1", label="2-1", doc="doc-b")]
    probs = {"a1": 0.9, "b1": 0.8}

    def judge(batch):
        return [probs.get(c.asset_id) for c in batch]

    async def ajudge(batch):
        return judge(batch)

    return anchor, pool, judge, ajudge


def _kwargs(anchor, judge, pools):
    return dict(
        route="medicine",
        anchor_candidates=anchor,
        anchor_text="no citation here",
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=2,
        borrow_pools=pools,
    )


def test_sync_driver_with_callable_borrow_pools() -> None:
    anchor, pool, judge, _ajudge = _borrow_setup()
    calls: list[int] = []

    def pools():
        calls.append(1)
        return [pool]

    choice = choose_figures(**_kwargs(anchor, judge, pools))
    assert [c.asset_id for c in choice.chosen] == ["a1", "b1"]
    assert choice.borrowed_asset_ids == frozenset({"b1"})
    assert calls == [1]


def test_async_driver_with_sync_callable() -> None:
    from deeptutor.services.rag.pipelines.library_search.figures import achoose_figures

    anchor, pool, _judge, ajudge = _borrow_setup()
    choice = asyncio.run(achoose_figures(**_kwargs(anchor, ajudge, lambda: [pool])))
    assert [c.asset_id for c in choice.chosen] == ["a1", "b1"]


@pytest.mark.parametrize("driver", ["sync", "async"])
def test_borrow_pools_exception_keeps_anchor_result(driver: str) -> None:
    from deeptutor.services.rag.pipelines.library_search.figures import achoose_figures

    anchor, _pool, judge, ajudge = _borrow_setup()

    def broken():
        raise OSError("index gone")

    async def abroken():
        raise OSError("index gone")

    if driver == "sync":
        choice = choose_figures(**_kwargs(anchor, judge, broken))
    else:
        choice = asyncio.run(achoose_figures(**_kwargs(anchor, ajudge, abroken)))
    assert [c.asset_id for c in choice.chosen] == ["a1"]
    assert choice.status == "degraded"
    assert "figure_selection_degraded" in choice.warnings
    assert choice.borrowed_asset_ids == frozenset()


def test_cancellation_from_borrow_pools_propagates() -> None:
    from deeptutor.services.rag.pipelines.library_search.figures import achoose_figures

    anchor, _pool, _judge, ajudge = _borrow_setup()

    async def cancelled():
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(achoose_figures(**_kwargs(anchor, ajudge, cancelled)))


def test_sync_driver_refuses_awaitable_borrow_pools() -> None:
    anchor, pool, judge, _ajudge = _borrow_setup()
    created: list[Any] = []

    async def pools():
        return [pool]

    def factory():
        coroutine = pools()
        created.append(coroutine)
        return coroutine

    with pytest.raises(TypeError, match="achoose_figures"):
        choose_figures(**_kwargs(anchor, judge, factory))
    assert created and created[0].cr_frame is None  # closed, no "never awaited" warning


def test_dedup_happens_before_the_twelve_item_cut() -> None:
    candidates = [_candidate(f"c{i}", label=f"{i + 20}-1") for i in range(14)]
    for index in (1, 2, 3):
        candidates[index].image_sha256 = "dup"
    candidates[0].image_sha256 = "dup"
    calls: list[list[str]] = []

    def judge(batch):
        calls.append([c.asset_id for c in batch])
        return [0.5] * len(batch)

    choose_figures(
        route="math",
        anchor_candidates=candidates,
        anchor_text="none",
        anchor_document_key="doc-a",
        judge=judge,
        threshold=0.3,
        cap=4,
    )
    # dedup first: 11 distinct images all fit, c12/c13 included; a cut-then-dedup
    # order would have judged only 9 (c0, c4..c11).
    assert calls[0] == ["c0", *(f"c{i}" for i in range(4, 14))]
    assert len(calls[0]) == 11 < JUDGE_INPUT_LIMIT


def test_real_sha_reaches_the_projected_payload_and_the_filename_does_not(kb: Path) -> None:
    from deeptutor.adapters.tm_service.retrieval_service import project_figure_response
    from deeptutor.services.rag.pipelines.library_search.figures import FigureResultPresenter

    judge = FakeJudge({"fa1": 0.35, "fa2": 0.9, "fb1": 0.99})
    result = asyncio.run(
        _pipeline(kb, judge).select_step_figures(
            kb_name=KB,
            query="question",
            step_text="step",
            ref_chunk_ids=[_public_id("anchor"), _public_id("other")],
            discipline_route="math",
        )
    )
    # image_sha256 comes from the stored visual_blocks row, not a synthetic attribute
    assert [c.image_sha256 for c in result["choice"].chosen] == ["sha-fa1", "sha-fa2"]
    payload = project_figure_response(
        result["choice"], labels=result["labels"], route=result["route"]
    )
    assert [f["image_sha256"] for f in payload["figures"]] == ["sha-fa1", "sha-fa2"]
    # The title comes from the library's bibliography later, never from the file name.
    assert [f["book_title"] for f in payload["figures"]] == ["", ""]
    assert all("book_title" not in f for f in FigureResultPresenter.present(result["choice"].chosen))


def test_candidates_carry_mime_and_size_from_visual_blocks_rows(kb: Path) -> None:
    result = _select(
        kb, FakeJudge({"fa1": 0.9, "fa2": 0.9}), [_public_id("anchor")], discipline_route="math"
    )
    chosen = result["choice"].chosen
    assert chosen and all(c.mime_type == "image/png" and c.size == 1 for c in chosen)


class _UnconfiguredJudge(FakeJudge):
    def is_configured(self) -> bool:
        return False


@pytest.mark.parametrize("route", ["math", None])
def test_candidates_mode_returns_filtered_anchor_candidates_without_the_judge(
    kb: Path, route: str | None
) -> None:
    """Filters, forced first and image dedupe; no JEV, no classifier, no borrowing."""
    judge = _UnconfiguredJudge({"fa1": 0.0, "fa2": 0.0, "fb1": 0.99})

    async def classifier(_question, _known):
        raise AssertionError("candidates mode never classifies")

    result = _select(
        kb,
        judge,
        [_public_id("anchor"), _public_id("other")],
        discipline_route=route,
        classifier=classifier,
        mode="candidates",
        cap=4,
    )
    choice = result["choice"]
    # icons and small weak candidates are filtered; the other book is never borrowed
    assert [c.asset_id for c in choice.chosen] == ["fa1", "fa2"]
    assert choice.probabilities == (None, None)
    assert choice.forced_asset_ids == frozenset({"fa1"})
    assert judge.calls == []
    assert result["judge_requests"] == 0
    assert result["route"] == (route or "unclassified")


def test_candidates_mode_respects_the_cap(kb: Path) -> None:
    result = _select(
        kb,
        FakeJudge({}),
        [_public_id("anchor")],
        discipline_route="math",
        mode="candidates",
        cap=1,
    )
    assert [c.asset_id for c in result["choice"].chosen] == ["fa1"]
