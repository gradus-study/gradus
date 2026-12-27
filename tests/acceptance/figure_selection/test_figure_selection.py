"""Figure threshold, count caps, degraded fallback, icon/weak filters,
figure-only endpoint behaviour, discipline tie-break and front-matter regression.

Synthetic data and fakes only: no network,
no LLM, no reader.
Imports of new names are lazy, so each test reports its own missing interface.

Required interface (fixed names):

1. deeptutor/services/rag/pipelines/library_search/config.py
   LibrarySearchConfig.figure_threshold: float = 0.3
   env DEEPTUTOR_LIBRARY_SEARCH_FIGURE_THRESHOLD, read in from_env via _bounded_float to [0, 1].

2. deeptutor/services/rag/pipelines/library_search/figures.py
   ICON_MIN_LONGEST_SIDE_PT = 25.0
   WEAK_MIN_LONGEST_SIDE_PT = 50.0
   WEAK_JUDGE_MIN_NON_WEAK = 4
   FigureCandidate.bbox_longest_side_pt: float | None = None
   FigureCandidate.image_sha256: str | None = None   # deduplication; required
   filter_candidates_for_judging(candidates) -> list[FigureCandidate]
       (keeps its signature; the non-medicine weak exclusion is enforced inside choose_figures)
   cited_explicit_candidates(candidates, *, anchor_text, anchor_document_key) -> list[FigureCandidate]
   resolve_discipline_route(labels: Sequence[str]) -> str   # "math" | "engineering" | "physics" | "medicine" | "other"
   ENGINEERING_LABELS: frozenset[str]   # gates use "electronics" as an engineering label
   choose_figures(*, route, anchor_candidates, anchor_text, anchor_document_key,
                  judge, threshold, cap, borrow_pools=()) -> FigureChoice
       judge(candidates: list) -> list[float | None] | None
           aligned with the input list; None = judge incomplete or unavailable.
       FigureChoice fields:
           chosen: tuple[FigureCandidate, ...]
           probabilities: tuple[float | None, ...]   # aligned with chosen; None when degraded
           forced_asset_ids: frozenset[str]
           borrowed_asset_ids: frozenset[str]
           status: str                               # "ok" | "degraded"
           warnings: tuple[str, ...]
           viz_suggested: bool

3. deeptutor/adapters/tm_service/retrieval_service.py
   FigureRetrievalRequest(BaseModel, extra="forbid"):
       grant: str, user_id: str, workspace: str = "", turn_id: str,
       kb_names: list[str], query: str, step_text: str,
       ref_chunk_ids: list[str] (non-empty), discipline: DisciplineVerdict | None = None
   project_figure_response(choice, *, labels, route) -> dict
       {"status", "figures": [ {asset_id, document_key, page, label, caption,
        probability, origin, forced, borrowed, cite_label, book_title, image_sha256} ],
        book_title: str = "" here; the endpoint fills it from the library's bibliography;
        image_sha256: str = candidate.image_sha256, else "";
        "discipline": {"labels": [...], "route": route}, "viz_suggested": bool}

4. deeptutor/adapters/tm_service/retrieval_endpoint.py
   route POST "/internal/tm/retrieval/figures" (same router and auth as "/internal/tm/retrieval/search")
   service method: async handle_figures(request: FigureRetrievalRequest) -> dict
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import importlib

from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.retrieval_endpoint import TmRetrievalEndpoint
from deeptutor.adapters.tm_service.retrieval_service import RetrievalHttpError
from deeptutor.adapters.tm_service.retrieval_settings import TmRetrievalSettings
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.figures import FigureCandidate
from deeptutor.services.rag.tm_blocks.models import TmBlock, TmPage

FIG_MODULE = "deeptutor.services.rag.pipelines.library_search.figures"
SVC_MODULE = "deeptutor.adapters.tm_service.retrieval_service"
CB_MODULE = "deeptutor.services.rag.tm_blocks.caption_binding"
ENV = "DEEPTUTOR_LIBRARY_SEARCH_FIGURE_THRESHOLD"
ROUTE = "/internal/tm/retrieval/figures"
SECRET = "synthetic-secret"
TOKEN = "synthetic-token"
ANCHOR_DOC = "doc-a"
ANCHOR_TEXT = "As shown in Figure 3-1 the mass moves."


def _fig():
    return importlib.import_module(FIG_MODULE)


def _svc():
    return importlib.import_module(SVC_MODULE)


def _cb():
    return importlib.import_module(CB_MODULE)


def _cand(
    asset_id: str,
    *,
    label: str | None = None,
    origin: str = "explicit_label",
    doc: str = ANCHOR_DOC,
    caption: str = "",
    bbox: float | None = 200.0,
    weak: bool = False,
    sha: str | None = None,
) -> FigureCandidate:
    cand = FigureCandidate(
        asset_id=asset_id,
        document_key=doc,
        source_hash=f"hash-{doc}",
        file_name=f"{doc}.pdf",
        visual_kind="image",
        figure_label=label,
        caption=caption,
        page_context="",
        page=10,
        page_index=9,
        block_id=f"blk-{asset_id}",
        block_order=1,
        origins={origin},
        weak_candidate=weak,
    )
    cand.bbox_longest_side_pt = bbox
    cand.image_sha256 = sha
    return cand


class _Judge:
    """Fake JEV: probabilities by asset_id; unscored assets get None; unavailable -> None."""

    def __init__(self, probs: dict[str, float] | None) -> None:
        self.probs = probs
        self.calls: list[list[str]] = []

    def __call__(self, candidates):
        self.calls.append([c.asset_id for c in candidates])
        if self.probs is None:
            return None
        return [self.probs.get(c.asset_id) for c in candidates]


def _choose(**kw):
    kwargs = dict(
        route="math",
        anchor_candidates=[],
        anchor_text=ANCHOR_TEXT,
        anchor_document_key=ANCHOR_DOC,
        judge=_Judge({}),
        threshold=0.3,
        cap=4,
    )
    kwargs.update(kw)
    return _fig().choose_figures(**kwargs)


def _settings() -> TmRetrievalSettings:
    return TmRetrievalSettings(secret=SECRET, token=TOKEN, configured=True)


class _FakeFigureService:
    def __init__(self, *, result=None, error=None) -> None:
        self.result = result if result is not None else {"status": "ok"}
        self.error = error
        self.calls: list = []

    async def handle_figures(self, request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return self.result


def _client(service) -> TestClient:
    app = FastAPI()
    app.include_router(TmRetrievalEndpoint(_settings(), service).build_router())
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def _body(**extra) -> dict:
    body = {
        "grant": "synthetic-grant",
        "user_id": "u1",
        "turn_id": "t1",
        "kb_names": ["kb"],
        "query": "q",
        "step_text": "step",
        "ref_chunk_ids": ["c1"],
        "mode": "select",
    }
    body.update(extra)
    return body


def _request_model():
    return _svc().FigureRetrievalRequest


# ---------------------------------------------------------------- threshold


def test_default_threshold_is_0_3() -> None:
    assert LibrarySearchConfig().figure_threshold == pytest.approx(0.3)
    assert LibrarySearchConfig.from_env({}).figure_threshold == pytest.approx(0.3)


def test_threshold_read_from_env() -> None:
    cfg = LibrarySearchConfig.from_env({ENV: "0.45"})
    assert cfg.figure_threshold == pytest.approx(0.45)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("-1", 0.0), ("2", 1.0), ("0", 0.0), ("1", 1.0), ("abc", 0.3), ("", 0.3)],
)
def test_threshold_is_bounded_and_invalid_falls_back(raw: str, expected: float) -> None:
    cfg = LibrarySearchConfig.from_env({ENV: raw})
    assert cfg.figure_threshold == pytest.approx(expected)


def test_threshold_is_the_cut_point_with_inclusive_bound() -> None:
    cand_04 = _cand("a04", label="3-1")
    cand_03 = _cand("a03", label="5-2")
    cand_029 = _cand("a029", label="6-1")
    judge = _Judge({"a04": 0.4, "a03": 0.3, "a029": 0.29})
    choice = _choose(anchor_candidates=[cand_04, cand_03, cand_029], judge=judge, threshold=0.3)
    ids = {c.asset_id for c in choice.chosen}
    assert ids == {"a04", "a03"}


def test_threshold_from_config_drives_selection() -> None:
    cand = _cand("a04", label="5-2")
    judge = _Judge({"a04": 0.4})
    cfg_default = LibrarySearchConfig.from_env({})
    cfg_strict = LibrarySearchConfig.from_env({ENV: "0.5"})
    kept = _choose(anchor_candidates=[cand], judge=judge, threshold=cfg_default.figure_threshold)
    dropped = _choose(anchor_candidates=[cand], judge=judge, threshold=cfg_strict.figure_threshold)
    assert [c.asset_id for c in kept.chosen] == ["a04"]
    assert dropped.chosen == ()


# ---------------------------------------------------------------- caps


def _five_scored():
    # ANCHOR_TEXT cites only 3-1; no candidate may carry it, or x3 would be forced first.
    labels = ["0-1", "1-1", "2-1", "7-1", "4-1"]
    cands = [_cand(f"x{i}", label=labels[i]) for i in range(5)]
    probs = {f"x{i}": 0.9 - 0.05 * i for i in range(5)}
    return cands, probs


def test_endpoint_cap_is_two_per_call() -> None:
    cands, probs = _five_scored()
    choice = _choose(anchor_candidates=cands, judge=_Judge(probs), cap=2)
    assert len(choice.chosen) == 2
    assert [c.asset_id for c in choice.chosen] == ["x0", "x1"]


def test_whole_question_cap_is_four() -> None:
    cands, probs = _five_scored()
    choice = _choose(anchor_candidates=cands, judge=_Judge(probs), cap=4)
    assert len(choice.chosen) == 4


def test_order_is_forced_first_then_probability_descending() -> None:
    forced = _cand("f1", label="3-1")
    other_hi = _cand("o1", label="8-1")
    other_mid = _cand("o2", label="9-1")
    judge = _Judge({"f1": 0.4, "o1": 0.95, "o2": 0.8})
    choice = _choose(anchor_candidates=[other_hi, other_mid, forced], judge=judge, cap=4)
    assert [c.asset_id for c in choice.chosen] == ["f1", "o1", "o2"]
    assert "f1" in choice.forced_asset_ids


# ---------------------------------------------------------------- degraded fallback


def test_degraded_keeps_only_cited_same_document_explicit_figures() -> None:
    cited = _cand("cited", label="3-1")
    uncited = _cand("uncited", label="5-2")
    other_doc = _cand("other", label="3-1", doc="doc-b")
    page_window = _cand("pw", label="3-1", origin="page_window")
    choice = _choose(
        anchor_candidates=[uncited, other_doc, page_window, cited],
        judge=_Judge(None),
        cap=4,
    )
    assert [c.asset_id for c in choice.chosen] == ["cited"]
    assert choice.status == "degraded"
    assert "figure_selection_degraded" in choice.warnings


def test_degraded_without_cited_figures_chooses_nothing() -> None:
    choice = _choose(
        anchor_candidates=[_cand("u1", label="5-2"), _cand("u2", label="6-1")],
        judge=_Judge(None),
    )
    assert choice.chosen == ()
    assert choice.status == "degraded"
    assert "figure_selection_degraded" in choice.warnings


def test_degraded_respects_cap() -> None:
    cited = [_cand(f"c{i}", label="3-1") for i in range(3)]
    choice = _choose(anchor_candidates=cited, judge=_Judge(None), cap=2)
    assert len(choice.chosen) == 2


def test_degraded_has_no_probabilities_and_no_borrowing() -> None:
    borrow = [_cand("b1", label="3-1", doc="doc-b")]
    choice = _choose(
        route="medicine",
        anchor_candidates=[_cand("u1", label="5-2")],
        borrow_pools=[borrow],
        judge=_Judge(None),
    )
    assert choice.chosen == ()
    assert choice.borrowed_asset_ids == frozenset()


# ---------------------------------------------------------------- icon and weak filters


def test_icon_below_25pt_is_excluded_and_25pt_is_kept() -> None:
    small = _cand("small", label="1-1", bbox=24.9)
    edge = _cand("edge", label="2-1", bbox=25.0)
    kept = _fig().filter_candidates_for_judging([small, edge])
    assert [c.asset_id for c in kept] == ["edge"]


def test_weak_below_50pt_is_excluded_and_50pt_is_kept() -> None:
    weak_small = _cand("ws", bbox=49.0, weak=True)
    weak_edge = _cand("we", bbox=50.0, weak=True)
    kept = _fig().filter_candidates_for_judging([weak_small, weak_edge])
    assert [c.asset_id for c in kept] == ["we"]


def test_weak_enter_only_when_fewer_than_four_non_weak_remain() -> None:
    nonweak3 = [_cand(f"n{i}", label=f"{i}-1") for i in range(3)]
    weak2 = [_cand("w1", bbox=120.0, weak=True), _cand("w2", bbox=120.0, weak=True)]
    kept = _fig().filter_candidates_for_judging(nonweak3 + weak2)
    assert len(kept) == 5
    assert [c.asset_id for c in kept][-2:] == ["w1", "w2"]

    nonweak4 = [_cand(f"m{i}", label=f"{i}-1") for i in range(4)]
    kept4 = _fig().filter_candidates_for_judging(nonweak4 + weak2)
    assert [c.asset_id for c in kept4] == ["m0", "m1", "m2", "m3"]


def test_unknown_bbox_is_not_excluded_by_size() -> None:
    unknown = _cand("unk", label="1-1", bbox=None)
    unknown_weak = _cand("unkw", bbox=None, weak=True)
    kept = _fig().filter_candidates_for_judging([unknown, unknown_weak])
    assert {c.asset_id for c in kept} == {"unk", "unkw"}


def test_candidate_bbox_field_defaults_to_none() -> None:
    cand = FigureCandidate(
        asset_id="x",
        document_key="d",
        source_hash="h",
        file_name="f.pdf",
        visual_kind="image",
        figure_label=None,
        caption="",
        page_context="",
        page=1,
        page_index=0,
        block_id="b",
        block_order=0,
    )
    assert cand.bbox_longest_side_pt is None
    assert cand.image_sha256 is None


# ---------------------------------------------------------------- weak candidates by route


@pytest.mark.parametrize("route", ["math", "engineering", "physics", "other"])
def test_non_medicine_never_sends_weak_to_judge(route: str) -> None:
    # Only 2 non-weak candidates remain (< 4), yet the weak one must not reach the judge.
    anchor = [_cand("n1", label="1-1"), _cand("n2", label="2-1"), _cand("w1", bbox=120.0, weak=True)]
    judge = _Judge({"n1": 0.9, "n2": 0.8, "w1": 0.99})
    choice = _choose(route=route, anchor_candidates=anchor, judge=judge, cap=4)
    assert all("w1" not in call for call in judge.calls)
    assert "w1" not in [c.asset_id for c in choice.chosen]


def test_medicine_weak_still_judged_when_fewer_than_four_non_weak() -> None:
    anchor = [_cand("n1", label="1-1"), _cand("n2", label="2-1"), _cand("w1", bbox=120.0, weak=True)]
    judge = _Judge({"n1": 0.9, "n2": 0.8, "w1": 0.99})
    _choose(route="medicine", anchor_candidates=anchor, judge=judge, cap=4)
    assert any("w1" in call for call in judge.calls)


# ---------------------------------------------------------------- same-image dedup


def test_same_image_sha256_is_judged_and_chosen_once() -> None:
    first = _cand("d1", label="1-1", sha="same-image")
    second = _cand("d2", label="2-1", sha="same-image")
    judge = _Judge({"d1": 0.9, "d2": 0.95})
    choice = _choose(anchor_candidates=[first, second], judge=judge, cap=4)
    judged = [aid for call in judge.calls for aid in call]
    assert "d2" not in judged
    assert judged.count("d1") == 1
    assert [c.asset_id for c in choice.chosen] == ["d1"]


# ---------------------------------------------------------------- figure-only endpoint


def test_route_is_registered_and_requires_bearer() -> None:
    client = _client(_FakeFigureService())
    resp = client.post(ROUTE, json=_body())
    assert resp.status_code == 401


def test_route_success_returns_service_result() -> None:
    service = _FakeFigureService(result={"status": "ok", "figures": []})
    resp = _client(service).post(ROUTE, json=_body(), headers=_headers())
    assert resp.status_code == 200
    # The endpoint stamps the response version; the service result itself is untouched
    # (``test_response_projection_carries_all_fields`` still pins its 4 projected keys).
    assert resp.json() == {
        "schema_version": "dt.retrieval_figures.v4",
        "status": "ok",
        "figures": [],
    }
    assert len(service.calls) == 1


def test_request_rejects_extra_fields_at_route_and_model() -> None:
    service = _FakeFigureService()
    resp = _client(service).post(ROUTE, json=_body(anchor="x"), headers=_headers())
    assert resp.status_code == 400
    assert service.calls == []
    with pytest.raises(ValidationError, match="anchor"):
        _request_model().model_validate(_body(anchor="x"))


def test_request_rejects_empty_ref_chunk_ids() -> None:
    service = _FakeFigureService()
    resp = _client(service).post(
        ROUTE, json=_body(ref_chunk_ids=[]), headers=_headers()
    )
    assert resp.status_code == 400
    assert service.calls == []
    with pytest.raises(ValidationError, match="ref_chunk_ids"):
        _request_model().model_validate(_body(ref_chunk_ids=[]))


def test_request_discipline_is_optional_and_discipline_route_is_rejected() -> None:
    model = _request_model().model_validate(_body())
    assert model.discipline is None
    with pytest.raises(ValidationError, match="discipline_route"):
        _request_model().model_validate(_body(discipline_route="medicine"))
    model3 = _request_model().model_validate(_body(discipline={"main": "medical", "source": "jev"}))
    assert model3.discipline is not None and model3.discipline.main == "medical"


def test_route_maps_service_error_envelope() -> None:
    service = _FakeFigureService(
        error=RetrievalHttpError(503, "judge_not_configured", "Retrieval judge is not configured")
    )
    resp = _client(service).post(ROUTE, json=_body(), headers=_headers())
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "judge_not_configured"


def test_forced_figure_is_sent_to_judge_even_beyond_long_candidate_list() -> None:
    others = [_cand(f"o{i}", label=f"{i + 10}-1") for i in range(12)]
    cited = _cand("cited", label="3-1")
    judge = _Judge({"cited": 0.9})
    _choose(anchor_candidates=others + [cited], judge=judge, cap=2)
    assert "cited" in judge.calls[0]


def test_forced_figure_below_threshold_is_dropped() -> None:
    cited = _cand("cited", label="3-1")
    choice = _choose(anchor_candidates=[cited], judge=_Judge({"cited": 0.2}), threshold=0.3)
    assert choice.chosen == ()
    assert "cited" not in choice.forced_asset_ids


def test_forced_figure_at_threshold_is_kept_and_flagged() -> None:
    cited = _cand("cited", label="3-1")
    choice = _choose(anchor_candidates=[cited], judge=_Judge({"cited": 0.3}), threshold=0.3)
    assert [c.asset_id for c in choice.chosen] == ["cited"]
    assert "cited" in choice.forced_asset_ids


def test_cited_figure_from_other_document_is_not_forced() -> None:
    other = _cand("other", label="3-1", doc="doc-b")
    judge = _Judge({"other": 0.9})
    choice = _choose(anchor_candidates=[other], judge=judge, cap=4)
    assert "other" not in choice.forced_asset_ids
    assert choice.warnings == ()


# ---------------------------------------------------------------- discipline tie-break


@pytest.mark.parametrize(
    ("labels", "route"),
    [
        (["math", "medicine"], "math"),
        (["math", "electronics"], "math"),
        (["medicine", "electronics"], "engineering"),
        (["electronics"], "engineering"),
        (["medicine"], "medicine"),
        (["physics"], "physics"),
        (["chemistry"], "other"),
        (["physics", "medicine"], "physics"),
        ([], "other"),
    ],
)
def test_discipline_tie_break_order(labels: list[str], route: str) -> None:
    assert _fig().resolve_discipline_route(labels) == route


def test_engineering_label_set_contains_electronics() -> None:
    assert "electronics" in _fig().ENGINEERING_LABELS
    assert "math" not in _fig().ENGINEERING_LABELS


# ---------------------------------------------------------------- borrowing and viz_suggested


def _borrow_pool():
    return [
        _cand("b1", label="2-1", doc="doc-b"),
        _cand("b2", label="2-2", doc="doc-b"),
        _cand("b3", label="2-3", doc="doc-b"),
    ]


def test_medicine_borrows_when_anchor_has_no_chosen_figure() -> None:
    anchor = [_cand("a1", label="5-2")]
    judge = _Judge({"a1": 0.1, "b1": 0.9, "b2": 0.8, "b3": 0.1})
    choice = _choose(
        route="medicine",
        anchor_candidates=anchor,
        borrow_pools=[_borrow_pool()],
        judge=judge,
        cap=4,
    )
    assert [c.asset_id for c in choice.chosen] == ["b1", "b2"]
    assert choice.borrowed_asset_ids == frozenset({"b1", "b2"})
    assert choice.viz_suggested is False


def test_borrowed_figures_have_cite_label_false_in_response() -> None:
    judge = _Judge({"b1": 0.9})
    choice = _choose(
        route="medicine",
        anchor_candidates=[],
        borrow_pools=[[_cand("b1", label="2-1", doc="doc-b")]],
        judge=judge,
    )
    projected = _svc().project_figure_response(choice, labels=["medicine"], route="medicine")
    figs = projected["figures"]
    assert len(figs) == 1
    assert figs[0]["borrowed"] is True
    assert figs[0]["cite_label"] is False


def test_medicine_one_anchor_figure_borrow_fills_second_slot() -> None:
    # Anchor chose 1 figure, per-step cap 2 -> one borrowed figure fills the second slot.
    judge = _Judge({"a1": 0.95, "b1": 0.6, "b2": 0.1, "b3": 0.1})
    choice = _choose(
        route="medicine",
        anchor_candidates=[_cand("a1", label="5-2")],
        borrow_pools=[_borrow_pool()],
        judge=judge,
        cap=2,
    )
    assert {c.asset_id for c in choice.chosen} == {"a1", "b1"}
    assert choice.borrowed_asset_ids == frozenset({"b1"})
    assert len(choice.chosen) == 2


def test_medicine_two_anchor_figures_borrow_nothing() -> None:
    # Anchor already fills the per-step cap of 2 -> nothing is borrowed.
    judge = _Judge({"a1": 0.9, "a2": 0.8, "b1": 0.99})
    choice = _choose(
        route="medicine",
        anchor_candidates=[_cand("a1", label="5-2"), _cand("a2", label="6-2")],
        borrow_pools=[_borrow_pool()],
        judge=judge,
        cap=2,
    )
    assert {c.asset_id for c in choice.chosen} == {"a1", "a2"}
    assert choice.borrowed_asset_ids == frozenset()
    assert all("b1" not in call for call in judge.calls)


@pytest.mark.parametrize("route", ["math", "engineering", "physics", "other"])
def test_non_medicine_routes_never_borrow_and_suggest_viz(route: str) -> None:
    judge = _Judge({"b1": 0.99, "b2": 0.99})
    choice = _choose(
        route=route,
        anchor_candidates=[],
        borrow_pools=[_borrow_pool()],
        judge=judge,
    )
    assert choice.chosen == ()
    assert choice.borrowed_asset_ids == frozenset()
    assert choice.viz_suggested is True
    assert all("b1" not in call for call in judge.calls)


def test_math_with_anchor_figure_does_not_suggest_viz() -> None:
    choice = _choose(
        route="math",
        anchor_candidates=[_cand("a1", label="3-1")],
        judge=_Judge({"a1": 0.9}),
    )
    assert [c.asset_id for c in choice.chosen] == ["a1"]
    assert choice.viz_suggested is False


def test_response_projection_carries_all_fields() -> None:
    cited = _cand("cited", label="3-1", caption="Figure 3-1 mass", bbox=200.0)
    choice = _choose(anchor_candidates=[cited], judge=_Judge({"cited": 0.8}))
    projected = _svc().project_figure_response(
        choice, labels=["math", "medicine"], route="math"
    )
    assert set(projected) == {"status", "figures", "discipline", "viz_suggested"}
    assert projected["status"] == "ok"
    assert projected["discipline"] == {"labels": ["math", "medicine"], "route": "math"}
    assert projected["viz_suggested"] is False
    fig = projected["figures"][0]
    assert set(fig) == {
        "asset_id",
        "document_key",
        "source_identity",
        "material_role",
        "page",
        "label",
        "caption",
        "probability",
        "origin",
        "forced",
        "borrowed",
        "cite_label",
        "book_title",
        "image_sha256",
    }
    assert fig["asset_id"] == "cited"
    assert fig["source_identity"] == "public_library"
    assert fig["material_role"] == "none"
    assert fig["label"] == "3-1"
    assert fig["caption"] == "Figure 3-1 mass"
    assert fig["probability"] == pytest.approx(0.8)
    assert fig["origin"] == "explicit_label"
    assert fig["forced"] is True
    assert fig["borrowed"] is False
    assert isinstance(fig["book_title"], str)
    assert isinstance(fig["image_sha256"], str)
    assert fig["image_sha256"] == ""


def test_projected_book_title_is_empty_when_document_has_no_title_entry() -> None:
    # Synthetic document_key "doc-a" has no entry in the title map, so the title is "" (not a filename).
    choice = _choose(anchor_candidates=[_cand("nt", label="3-1")], judge=_Judge({"nt": 0.8}))
    fig = _svc().project_figure_response(choice, labels=["math"], route="math")["figures"][0]
    assert fig["book_title"] == ""


def test_projected_image_sha256_is_candidate_value_or_empty() -> None:
    with_sha = _cand("hs", label="3-1", sha="abc123def456")
    with_sha_choice = _choose(anchor_candidates=[with_sha], judge=_Judge({"hs": 0.8}))
    fig_with = _svc().project_figure_response(with_sha_choice, labels=["math"], route="math")[
        "figures"
    ][0]
    assert fig_with["image_sha256"] == "abc123def456"

    no_sha = _cand("ns", label="3-1")
    no_sha_choice = _choose(anchor_candidates=[no_sha], judge=_Judge({"ns": 0.8}))
    fig_without = _svc().project_figure_response(no_sha_choice, labels=["math"], route="math")[
        "figures"
    ][0]
    assert fig_without["image_sha256"] == ""


# ---------------------------------------------------------------- front matter unchanged


def _block(block_id: str, text: str, *, heading_level: int | None = None) -> TmBlock:
    return TmBlock(
        block_id=block_id,
        kind="heading" if heading_level else "text",
        text=text,
        heading_level=heading_level,
        bbox=None,
        caption=[],
        image_path=None,
        source_kind=None,
        origin="ovisocr",
    )


def test_front_matter_before_chapter_one_is_excluded() -> None:
    pages = [
        TmPage(page_index=0, page_label="i", blocks=[_block("p0", "Cover")], visual_status="present"),
        TmPage(
            page_index=1,
            page_label="ii",
            blocks=[_block("p1", "序言", heading_level=1)],
            visual_status="present",
        ),
        TmPage(
            page_index=2,
            page_label="1",
            blocks=[_block("p2", "第1章 函数", heading_level=1)],
            visual_status="present",
        ),
    ]
    cb = _cb()
    decision = cb.front_matter_boundary(pages)
    assert decision.page_index == 2
    assert decision.reason
    assert cb.is_front_matter_page(0, decision) is True
    assert cb.is_front_matter_page(1, decision) is True
    assert cb.is_front_matter_page(2, decision) is False
