"""The optional ``discipline`` verdict of retrieval search and figures (app side).

Requests go through the real router and service; searchers are the existing stubs. No network, no model.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
import json
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import ValidationError
import pytest

from deeptutor.adapters.tm_service.retrieval_search_v5_contract import RetrievalSearchV5Request
from deeptutor.adapters.tm_service.retrieval_service import (
    DisciplineVerdict,
    FigureRetrievalRequest,
)
from deeptutor.services.rag.pipelines.library_search.discipline_scope import (
    BookLabel,
    GivenDiscipline,
    LaneScope,
    ScopeBoard,
    ScopeCatalog,
)
from deeptutor.services.rag.pipelines.library_search.lanes import LLMLaneQueryWriter
from deeptutor.services.rag.pipelines.library_search.language import QueryText
from tests.adapters.test_tm_figures_endpoint import ROUTE as FIGURES_ROUTE
from tests.adapters.test_tm_figures_endpoint import StubFigureSearcher
from tests.adapters.test_tm_figures_endpoint import _body as figures_body
from tests.adapters.test_tm_figures_endpoint import _client as figures_client
from tests.adapters.test_tm_retrieval_endpoint import (  # noqa: F401 - autouse fixture
    _ticket,
    purpose_kb,
)
from tests.adapters.test_tm_retrieval_v3_scope import (
    FIGURES,
    SEARCH,
    RecordingSearcher,
    _client,
    _headers,
    _search,
    no_fallbacks,  # noqa: F401 - fixture
)
from tests.contracts.helpers import CONTRACTS
from tests.prompt_golden_cases import _catalog, _config

ROUTE_TABLE = {
    "math": "math",
    "cs": "engineering",
    "engineering": "engineering",
    "physics": "physics",
    "medical": "medicine",
    "chemistry": "medicine",
}
MAINS = ("math", "cs", "engineering", "physics", "chemistry", "medical", "other")


# ---- schema and examples -------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["dt.retrieval_search.v5", "dt.retrieval_figures.v4"])
def test_schema_declares_the_discipline_verdict_and_drops_the_old_fields(name: str) -> None:
    doc = json.loads((CONTRACTS / f"{name}.json").read_text(encoding="utf-8"))
    verdict = doc["$defs"]["DisciplineVerdict"]
    assert verdict["additionalProperties"] is False
    assert verdict["required"] == ["main", "source"]
    assert verdict["properties"]["main"]["enum"] == list(MAINS)
    assert verdict["properties"]["source"]["enum"] == ["course", "jev", "keyword", "none"]
    assert "enum" in json.dumps(verdict["properties"]["sub"])
    request = doc["$defs"][
        "RetrievalSearchV5Request" if "search" in name else "FigureRetrievalRequest"
    ]
    assert "discipline" in request["properties"] and "discipline" not in request.get("required", [])
    if "search" in name:
        assert "course_discipline" not in doc["$defs"]["LearnerHint"]["properties"]
        assert "learned_disciplines" in doc["$defs"]["LearnerHint"]["properties"]
    else:
        assert "discipline_route" not in request["properties"]


@pytest.mark.parametrize(
    ("schema", "example", "definition"),
    [
        ("dt.retrieval_search.v5", "request.discipline", "RetrievalSearchV5Request"),
        ("dt.retrieval_figures.v4", "request.discipline", "FigureRetrievalRequest"),
        ("dt.retrieval_figures.v4", "request.discipline_other", "FigureRetrievalRequest"),
        ("dt.retrieval_search.v5", "response.discipline", "RetrievalSearchV5Response"),
        ("dt.retrieval_figures.v4", "response.discipline", "RetrievalFiguresResponse"),
        ("dt.retrieval_figures.v4", "response.discipline_other", "RetrievalFiguresResponse"),
    ],
)
def test_discipline_examples_validate_against_the_schema(
    schema: str, example: str, definition: str
) -> None:
    doc = json.loads((CONTRACTS / f"{schema}.json").read_text(encoding="utf-8"))
    if schema == "dt.retrieval_search.v5":
        from tests.contracts.retrieval_search_v5_examples import build_retrieval_search_v5_examples

        payload = build_retrieval_search_v5_examples()[f"{schema}/{example}.json"]
    else:
        payload = json.loads(
            (CONTRACTS / "examples" / schema / f"{example}.json").read_text(encoding="utf-8")
        )
    Draft202012Validator({"$ref": f"#/$defs/{definition}", "$defs": doc["$defs"]}).validate(payload)


@pytest.mark.parametrize(
    "verdict",
    [
        {"main": "neutral", "source": "jev"},
        {"main": "medicine", "source": "jev"},
        {"main": "math", "source": "guess"},
        {"main": "math"},
        {"source": "course"},
        {"main": "math", "source": "jev", "sub": "anatomy"},
        {"main": "medical", "source": "jev", "sub": "dentistry"},
        {"main": "math", "source": "jev", "confidence": 1.5},
        {"main": "math", "source": "jev", "confidence": True},
        {"main": "math", "source": "jev", "confidence": False},
        {"main": "math", "source": "jev", "extra": 1},
    ],
)
def test_the_verdict_accepts_only_the_seven_names_and_known_shapes(verdict: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        DisciplineVerdict.model_validate(verdict)
    assert (
        _client(RecordingSearcher())
        .post(SEARCH, headers=_headers(), json=_search(discipline=verdict))
        .status_code
        == 400
    )
    assert (
        figures_client(StubFigureSearcher())
        .post(FIGURES_ROUTE, headers=_headers(), json=figures_body(_ticket(), discipline=verdict))
        .status_code
        == 400
    )


@pytest.mark.parametrize("bad_confidence", [float("nan"), float("inf"), float("-inf")])
def test_verdict_rejects_nonfinite_confidence_on_models(bad_confidence: float) -> None:
    verdict = {"main": "math", "source": "jev", "confidence": bad_confidence}
    with pytest.raises(ValidationError):
        DisciplineVerdict.model_validate(verdict)
    with pytest.raises(ValidationError):
        RetrievalSearchV5Request.model_validate(_search(discipline=verdict))
    with pytest.raises(ValidationError):
        FigureRetrievalRequest.model_validate(figures_body("g", discipline=verdict))


@pytest.mark.parametrize("confidence", [0, 1, 0.8])
def test_verdict_accepts_int_and_float_confidence_with_medical_sub(confidence: int | float) -> None:
    verdict = {"main": "medical", "sub": "anatomy", "source": "jev", "confidence": confidence}
    searcher = RecordingSearcher()
    assert (
        _client(searcher)
        .post(SEARCH, headers=_headers(), json=_search(discipline=verdict))
        .status_code
        == 200
    )
    assert searcher.calls[0]["discipline"] == {**verdict, "confidence": float(confidence)}
    fig_searcher = StubFigureSearcher()
    assert (
        figures_client(fig_searcher)
        .post(FIGURES_ROUTE, headers=_headers(), json=figures_body(_ticket(), discipline=verdict))
        .status_code
        == 200
    )
    assert fig_searcher.calls[0]["discipline_route"] == "medicine"


def test_medical_accepts_a_sub_and_legacy_inputs_are_dropped_or_rejected() -> None:
    assert (
        DisciplineVerdict(main="medical", sub="anatomy", source="jev", confidence=0.7).sub
        == "anatomy"
    )
    old = RetrievalSearchV5Request.model_validate(
        _search(learner_hint={"course_discipline": "math"})
    )
    assert old.discipline is None and old.learner_hint is not None
    assert old.learner_hint.learned_disciplines == []
    assert "course_discipline" not in old.learner_hint.model_dump()
    with pytest.raises(ValidationError):
        FigureRetrievalRequest.model_validate(figures_body("g", discipline_route="medicine"))
    assert (
        figures_client(StubFigureSearcher())
        .post(
            FIGURES_ROUTE,
            headers=_headers(),
            json=figures_body(_ticket(), discipline_route="medicine"),
        )
        .status_code
        == 400
    )


@pytest.mark.parametrize("name", ["dt.retrieval_search.v5", "dt.retrieval_figures.v4"])
def test_schema_enforces_sub_only_with_medical_main(name: str) -> None:
    from jsonschema import ValidationError as JsonSchemaValidationError

    doc = json.loads((CONTRACTS / f"{name}.json").read_text(encoding="utf-8"))
    validator = Draft202012Validator({"$ref": "#/$defs/DisciplineVerdict", "$defs": doc["$defs"]})
    validator.validate({"main": "medical", "sub": "anatomy", "source": "jev"})
    validator.validate({"main": "math", "sub": None, "source": "jev"})
    with pytest.raises(JsonSchemaValidationError):
        validator.validate({"main": "math", "sub": "anatomy", "source": "jev"})


# ---- search ---------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("no_fallbacks")
@pytest.mark.parametrize("source", ["course", "jev", "keyword"])
def test_a_decided_verdict_reaches_the_provider(source: str) -> None:
    searcher = RecordingSearcher()
    verdict = {"main": "medical", "sub": "anatomy", "source": source, "confidence": 0.8}
    response = _client(searcher).post(SEARCH, headers=_headers(), json=_search(discipline=verdict))
    assert response.status_code == 200, response.text
    assert searcher.calls[0]["discipline"] == verdict


@pytest.mark.usefixtures("no_fallbacks")
@pytest.mark.parametrize("body", [{}, {"discipline": {"main": "math", "source": "none"}}])
def test_source_none_or_a_missing_field_sends_nothing_to_the_provider(body: dict[str, Any]) -> None:
    searcher = RecordingSearcher()
    response = _client(searcher).post(SEARCH, headers=_headers(), json=_search(**body))
    assert response.status_code == 200, response.text
    assert "discipline" not in searcher.calls[0]


@pytest.mark.usefixtures("no_fallbacks")
def test_learner_hint_ignores_course_discipline_and_passes_learned_disciplines() -> None:
    searcher = RecordingSearcher()
    hint = {"course_discipline": "math", "learned_disciplines": ["physics"]}
    body = _search(learner_hint=hint, discipline={"main": "math", "source": "course"})
    assert _client(searcher).post(SEARCH, headers=_headers(), json=body).status_code == 200
    assert searcher.calls[0]["learner_hint"] == {"learned_disciplines": ["physics"]}
    assert searcher.calls[0]["discipline"]["main"] == "math"


def test_course_discipline_hint_has_no_effect_on_scope() -> None:
    board = _board(None, {"course_discipline": "math"})
    assert not board.has_fixed_course()
    assert board.course_mains() == []
    assert "Learner" not in "\n".join(board.prompt_lines(1))


# ---- the query writer, scope board and judge --------------------------------------------------------------------


def _board(given: dict[str, Any] | None, hint: dict[str, Any] | None = None) -> ScopeBoard:
    return ScopeBoard(
        _catalog(), hint, given=GivenDiscipline.of(given) if given is not None else None
    )


@pytest.mark.parametrize("source", ["course", "jev", "keyword"])
def test_a_decided_discipline_leaves_the_writer_only_the_fine_choice(source: str) -> None:
    lines = _board({"main": "math", "source": source}).prompt_lines(1)
    text = "\n".join(lines)
    assert "default main discipline of this question is math" in text
    assert "Always include math in scope.main" in text
    assert "Main disciplines you may name" in text and "Main disciplines present" in text
    assert '"scope": {"main": ["..."], "fine": ["..."], "reason"' in text
    assert "linear algebra (1)" in text and "mechanics (1)" in text


def test_the_prompt_is_the_same_for_every_decided_source_and_unchanged_without_one() -> None:
    texts = {
        source: "\n".join(_board({"main": "physics", "source": source}).prompt_lines(1))
        for source in ("course", "jev", "keyword")
    }
    assert len(set(texts.values())) == 1
    plain = "\n".join(_board(None).prompt_lines(1))
    assert "\n".join(_board({"main": "physics", "source": "none"}).prompt_lines(1)) == plain
    assert "Main disciplines you may name in scope.main" in plain


def test_the_writer_prompt_uses_the_fine_only_protocol_when_the_main_is_given() -> None:
    writer = LLMLaneQueryWriter("en", _config(), None)
    prompt = writer._prompt(
        QueryText("eigenvalues"),
        round_no=1,
        used=[],
        feedback=None,
        limit=2,
        scope_board=_board({"main": "math", "source": "jev"}),
    )
    assert (
        "default main discipline of this question is math" in prompt
        and prompt.count("Return JSON only") == 1
    )


def test_a_main_the_model_returns_is_ignored_and_the_given_main_wins() -> None:
    class Client:
        def __init__(self, reason: str) -> None:
            self.reason = reason

        async def complete(self, prompt: str, **_kw: Any) -> str:
            return json.dumps(
                {
                    "queries": ["q"],
                    "scope": {"main": ["physics"], "fine": ["mechanics"], "reason": self.reason},
                }
            )

    # With a reason, at most 1 extra main is adopted alongside given.main.
    board = _board({"main": "math", "source": "jev"})
    board.begin_round(1, ["en"])
    writer = LLMLaneQueryWriter("en", _config(), Client("cross-disciplinary"))
    proposal = asyncio.run(
        writer.propose(
            QueryText("x"), round_no=1, used=[], feedback=None, limit=2, scope_board=board
        )
    )
    board.post(1, "en", proposal.scope)
    union = asyncio.run(board.settle(1))
    assert union.main == ("math", "physics") and union.fine == ("mechanics",)
    assert board.to_trace()[0]["main_given"] == "math"

    # Without a reason, the extra main and its fine labels are ignored.
    no_reason_board = _board({"main": "math", "source": "jev"})
    no_reason_board.begin_round(1, ["en"])
    no_reason_writer = LLMLaneQueryWriter("en", _config(), Client(""))
    no_reason_proposal = asyncio.run(
        no_reason_writer.propose(
            QueryText("x"), round_no=1, used=[], feedback=None, limit=2, scope_board=no_reason_board
        )
    )
    no_reason_board.post(1, "en", no_reason_proposal.scope)
    no_reason_union = asyncio.run(no_reason_board.settle(1))
    assert no_reason_union.main == ("math",) and no_reason_union.fine == ()


def test_given_main_keeps_in_main_fine_and_drops_out_of_main_fine(
    caplog: pytest.LogCaptureFixture,
) -> None:
    board = _board({"main": "math", "source": "jev"})
    board.begin_round(1, ["en"])
    with caplog.at_level(
        "DEBUG", logger="deeptutor.services.rag.pipelines.library_search.discipline_scope"
    ):
        board.post(
            1,
            "en",
            LaneScope(("physics", "cs"), ("linear algebra", "mechanics", "algorithms"), "r"),
        )
    union = asyncio.run(board.settle(1))
    assert union.main == ("math", "physics")
    assert union.fine == ("linear algebra", "mechanics")
    assert _catalog().keys_for(union) == ["book-a", "book-b"]
    assert "algorithms" in caplog.text


def test_a_failed_writer_still_scopes_to_the_given_main_and_none_keeps_the_old_behaviour() -> None:
    board = _board({"main": "cs", "source": "course"})
    board.begin_round(1, ["en"])
    board.post(1, "en", None)
    assert board.final_scope().main == ("cs",)
    free = _board({"main": "cs", "source": "none"})
    free.begin_round(1, ["en"])
    free.post(1, "en", LaneScope(("physics",), ()))
    assert free.final_scope().main == ("physics",) and "main_given" not in free.to_trace()[0]


def test_judge_fit_takes_the_given_main_for_every_round() -> None:
    board = _board({"main": "other", "source": "keyword"})
    assert board.course_mains() == ["other"] and board.course_discipline() == "other"
    assert board.has_fixed_course()
    # the given main beats a learner hint
    hinted = _board({"main": "physics", "source": "jev"}, {"course_discipline": "math"})
    assert hinted.course_mains() == ["physics"]
    # undecided: the old rule (round-one scope mains)
    undecided = _board({"main": "physics", "source": "none"})
    assert undecided.course_mains() == [] and not undecided.has_fixed_course()


def test_one_label_group_kb_is_usable_with_a_decided_main() -> None:
    single = ScopeCatalog({"a": BookLabel(main="math", fine="")})
    assert not single.usable()
    assert single.usable(GivenDiscipline.of({"main": "math", "source": "jev"}))
    assert not single.usable(GivenDiscipline.of({"main": "math", "source": "none"}))


def test_given_discipline_rejects_unknown_names_and_sources() -> None:
    assert not GivenDiscipline.of({"main": "neutral", "source": "jev"}).decided
    assert not GivenDiscipline.of({"main": "math", "source": "none"}).decided
    assert not GivenDiscipline.of(None).decided
    assert GivenDiscipline.of({"main": "Math", "source": "keyword"}).main == "math"


# ---- figures --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("main", "route"), sorted(ROUTE_TABLE.items()))
def test_the_figure_route_table_through_the_router(main: str, route: str) -> None:
    searcher = StubFigureSearcher()
    body = figures_body(_ticket(), discipline={"main": main, "source": "jev"})
    response = figures_client(searcher).post(FIGURES_ROUTE, headers=_headers(), json=body)
    assert response.status_code == 200, response.text
    assert searcher.calls[0]["discipline_route"] == route


def test_medical_sub_routes_to_medicine() -> None:
    searcher = StubFigureSearcher()
    med_body = figures_body(
        _ticket(), discipline={"main": "medical", "sub": "anatomy", "source": "jev"}
    )
    assert (
        figures_client(searcher).post(FIGURES_ROUTE, headers=_headers(), json=med_body).status_code
        == 200
    )
    assert searcher.calls[0]["discipline_route"] == "medicine"


@pytest.mark.parametrize("source", ["course", "jev", "keyword"])
def test_main_other_selects_no_figures_and_says_why(source: str) -> None:
    searcher = StubFigureSearcher()
    body = figures_body(_ticket(), discipline={"main": "other", "source": source})
    response = figures_client(searcher).post(FIGURES_ROUTE, headers=_headers(), json=body)
    assert response.status_code == 200, response.text
    payload = response.json()
    assert searcher.calls == []
    assert (
        payload["figures"] == [] and payload["status"] == "ok" and payload["unresolved_refs"] == []
    )
    assert payload["discipline"] == {"labels": [], "route": "other", "reason": "discipline_other"}


@pytest.mark.parametrize(
    "extra",
    [
        {"discipline": {"main": "other", "source": "none"}},
        {},
    ],
)
def test_source_none_or_a_missing_field_falls_back_to_the_classifier(extra: dict[str, Any]) -> None:
    searcher = StubFigureSearcher()
    body = figures_body(_ticket(), **extra)
    assert (
        figures_client(searcher).post(FIGURES_ROUTE, headers=_headers(), json=body).status_code
        == 200
    )
    assert searcher.calls[0]["discipline_route"] is None
