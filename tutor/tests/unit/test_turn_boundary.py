"""Offline ACL tests; fixture data comes from existing synthetic service tests."""

from __future__ import annotations

import asyncio
import copy
from dataclasses import FrozenInstanceError, asdict, replace
import json
from threading import Event
from types import SimpleNamespace

import pytest
import snapshot_v3 as V3
import test_tm_service as service_fixtures
from virtual_time import run_virtual

from tm.services import turn_boundary as boundary
from tm.services.discipline import DisciplineVerdict
from tm.services.retrieval_types import FALLBACK_CONTENT_TYPES
from tm.services.turn_model import (
    RECENT_CONTEXT_MESSAGES,
    DeadlineCancelSearchBudget,
    RequestCriteria,
    RetrievalRefusal,
    RetrievalRequest,
    SessionKey,
    TurnMessage,
)

NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def inline_stub_worker(monkeypatch):
    # Only stub calls run inline. The sandbox cannot wake asyncio's executor via
    # socketpair; production continues to offload the synchronous JEV client.
    async def inline(function, *args, **kwargs):
        return function(*args, **kwargs)

    def now():
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:
            return 1000.0

    monkeypatch.setattr(boundary.asyncio, "to_thread", inline)
    monkeypatch.setattr(boundary, "time", SimpleNamespace(
        monotonic=now, time=lambda: NOW,
    ))


def request(text="请讲解数学中的二次函数并示范"):
    harness = service_fixtures.TmServiceTests()
    result = harness._request(content=text, deeptutor=harness._bound_course_block())
    result["retrieval_grant"] = "synthetic-grant"
    result["workspace"] = "synthetic-workspace"
    result["metadata"]["deeptutor"]["course"]["books"] = ["synthetic-math-textbook"]
    result["metadata"]["deeptutor"]["mastery_snapshot"] = V3.snapshot(
        V3.current("kp1", "复数极限与连续", state="in_progress", level=0.45, objective="会判断复变函数的极限。",
                   recent_turns=[V3.turn(1, learner_said="学生问极限的定义。", taught="讲了 ε-δ 定义。")]),
        [V3.prerequisite("kp0", "复数", state="explained", level=0.9)],
        V3.previous("kp0", "复数", last_turn=V3.turn(0, coverage="complete")),
        module_title="复变函数",
    )
    return result


def need(name="二次函数", *, preferred_books=("synthetic-math-textbook",), types=("定义",)):
    return RetrievalRequest(f"讲解{name}的定义与相关知识", RequestCriteria(
        types, preferred_books, DisciplineVerdict("math", "course"),
    ))


class Generation:
    def __init__(self, result="default", *, error=None, delay=0):
        self.result = (need(),) if result == "default" else result
        self.calls = []
        self.error = error
        self.delay = delay

    async def form_requests(self, inputs, *, budget):
        self.calls.append((inputs, budget))
        if self.delay:
            await asyncio.Event().wait()
        if self.error:
            raise self.error
        return self.result


class Judge:
    def __init__(self, *, action="continue", kp="kp_0", resume="none", practice=False,
                 practice_only=False, answer=False, overrides=None, unavailable=False):
        self.action, self.kp, self.resume = action, kp, resume
        self.practice, self.practice_only, self.answer = practice, practice_only, answer
        self.overrides, self.unavailable = overrides or {}, unavailable
        self.calls = []

    def score(self, state, questions, **kwargs):
        self.calls.append((json.loads(state), copy.deepcopy(questions), kwargs))
        if self.unavailable:
            return None
        choices = {
            "navigation": self.action, "knowledge_point": self.kp, "resume": self.resume,
            "question_type": "unknown", "difficulty": "unknown",
        }
        booleans = {"practice": self.practice, "practice_only": self.practice_only, "explicit_answer": self.answer}
        answers = {}
        for key, question in questions.items():
            assert question["type"] in ("choice", "noul", "score")
            if question["type"] == "choice":
                answers[key] = {"choice": choices[key], "confidence": 0.99}
            else:
                answers[key] = {"noul": 0.99 if booleans.get(key, not key.startswith("restriction_")) else 0.01}
        answers.update(self.overrides)
        return {"answers": answers}


def prepare(req=None, *, generator=None, judge=None, budget=None):
    return run_virtual(boundary.prepare_turn(
        req or request(), judge=judge or Judge(),
        request_former=generator or Generation(),
        budget=budget or DeadlineCancelSearchBudget(deadline=1010.0, cancel_event=Event()),
    ))


def test_realistic_projection_drops_conclusions_and_routes_writer_style_only():
    req = request()
    req["style_card"] = {"description": "writer-private", "example": "private-example"}
    req["messages"] = [
        {"role": "assistant", "content": "我们讨论二次函数。"},
        {"role": "user", "content": [{"type": "text", "text": "  请解释"},
                                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA"}},
                                    {"type": "input_text", "text": "顶点式  "}]},
    ]
    judge, generator = Judge(), Generation()
    budget = DeadlineCancelSearchBudget(deadline=1005.0, cancel_event=Event())
    turn = prepare(req, judge=judge, generator=generator, budget=budget)
    point, = turn.inputs.knowledge_level.prerequisites
    assert (point.id, point.explanation_state, point.mastery.status, point.mastery.level) == (
        "kp0", "explained", "mastered", 0.9)
    assert not {"mastery_tier", "tier", "theta", "threshold"} & asdict(point).keys()
    assert turn.inputs.knowledge_level.previous.last_turn.coverage == "complete"
    current = turn.inputs.current_knowledge_point
    assert (current.knowledge_point_id, current.learning_objective, current.explanation_state) == (
        "kp1", "会判断复变函数的极限。", "in_progress")
    assert [t.taught for t in current.recent_turns] == ["讲了 ε-δ 定义。"]
    assert turn.inputs.course.id == "crs-tm-service-math"
    assert turn.inputs.course.subject.main == "math"
    assert turn.inputs.course.subject.source == "course"
    assert turn.inputs.course_materials.preferred_books == ("synthetic-math-textbook",)
    assert turn.inputs.course_materials.knowledge_bases == ("kb-math",)
    assert turn.inputs.interests_background is None
    assert turn.writer_inputs.style_card is None
    assert "style_card" not in asdict(turn.inputs)
    assert turn.inputs.turn_text == "  请解释\n顶点式  "
    assert len(turn.inputs.history) == 1
    assert turn.inputs.session == SessionKey("u1", "session-1")
    assert turn.budget is generator.calls[0][1] is budget
    assert len(judge.calls) == 1
    state, _, kwargs = judge.calls[0]
    encoded = json.dumps(state, ensure_ascii=False)
    for private in ("synthetic-grant", "writer-private", "mastery_tier", "ignore-this"):
        assert private not in encoded
    assert kwargs["deadline"] == budget.deadline and kwargs["cancel_event"] is budget.cancel_event
    assert kwargs["max_state"] >= len(json.dumps(state, ensure_ascii=False))
    assert "synthetic-grant" not in repr(turn)
    assert "synthetic-grant" not in repr(turn.access)


@pytest.mark.parametrize("grant", [None, ""])
def test_missing_grant_does_not_stop_other_judgments(grant):
    req = request()
    req["retrieval_grant"] = grant
    turn = prepare(req)
    assert turn.judgments.retrieval_requests.unavailable_reason == "missing_grant"
    assert turn.judgments.retrieval_requests.requests == turn.judgments.retrieval_requests.deferred == ()
    assert turn.judgments.navigation.action == "continue"
    refusal = boundary.retrieval_request(turn, need(), origin="retrieval_request")
    assert isinstance(refusal, RetrievalRefusal) and refusal.reason == "missing_grant"
    assert "未取得" in refusal.note and "自身知识" in refusal.note


def test_empty_course_materials_do_not_block_retrieval_and_absent_snapshot_is_unknown():
    req = request()
    req["knowledge_bases"] = []
    req["metadata"]["deeptutor"]["course"]["books"] = []
    req["metadata"]["deeptutor"].pop("mastery_snapshot")
    turn = prepare(req, generator=Generation((need(preferred_books=()),)))
    assert turn.inputs.knowledge_level is turn.inputs.current_knowledge_point is None
    assert turn.judgments.retrieval_requests.unavailable_reason is None
    item, = turn.judgments.retrieval_requests.requests
    wire = boundary.retrieval_request(turn, item, origin="retrieval_request")
    assert wire["kb_names"] == [] and wire["prefer_document_keys"] == []
    assert "scope" not in wire


@pytest.mark.parametrize("mutate", [
    lambda s: s.update(schema="deeptutor.mastery_snapshot.v2"),
    lambda s: s.update(knowledge_points=[]),
    lambda s: s["current"].update(tier="high"),
    lambda s: s["current"]["mastery"].update(level=1.2),
    lambda s: s["current"].update(recent_turns=[V3.turn(i) for i in range(6)]),
    lambda s: s.update(prerequisites=[V3.prerequisite(f"p{i}", "x") for i in range(9)]),
    lambda s: s["prerequisites"].append(copy.deepcopy(s["prerequisites"][0])),
    lambda s: s["prerequisites"].append(V3.prerequisite("kp1", "复数极限与连续")),
    lambda s: s.pop("previous"),
    lambda s: s.update(current={"kp_id": "kp1"}),
])
def test_malformed_ready_snapshots_are_rejected(mutate):
    req = request()
    mutate(req["metadata"]["deeptutor"]["mastery_snapshot"])
    with pytest.raises(ValueError):
        prepare(req)


@pytest.mark.parametrize("name", ["first_point", "mid_course", "off_cursor", "unavailable"])
def test_contract_examples_are_projected(name):
    req = request()
    req["metadata"]["deeptutor"]["mastery_snapshot"] = V3.example(name)
    turn = prepare(req)
    level, current = turn.inputs.knowledge_level, turn.inputs.current_knowledge_point
    if name == "unavailable":
        assert level is current is None
        return
    assert (current is None) == (name == "off_cursor")
    if name == "mid_course":
        assert [p.id for p in level.prerequisites] == ["SYNTH-kp-1", "SYNTH-kp-2"]
        assert level.previous.id == "SYNTH-kp-1" and len(current.recent_turns) == 3
        assert current.mastery.status == "learning" and current.explanation_state == "in_progress"


def test_next_carries_no_point_because_the_slim_view_names_no_successor():
    navigation = prepare(judge=Judge(action="next", kp="kp_0")).judgments.navigation
    assert (navigation.action, navigation.knowledge_point_id) == ("next", None)


def test_continue_keeps_the_current_point_id():
    assert prepare().judgments.navigation.knowledge_point_id == "kp1"


@pytest.mark.parametrize("content,expected", [
    (" a\n b ", " a\n b "),
    ({"type": "text", "text": "原样"}, "原样"),
    (({"type": "input_text", "text": "甲"}, {"type": "text", "text": "乙"}), "甲\n乙"),
    (({"type": "image_url", "text": "not-text"}, {"type": "text", "text": 4}), ""),
])
def test_message_text_is_derived(content, expected):
    assert TurnMessage("user", content).text == expected


def test_no_user_is_a_programmer_error():
    req = request()
    req["messages"] = [{"role": "assistant", "content": "not the question"}]
    with pytest.raises(ValueError):
        prepare(req)


def test_four_initial_searches_plus_one_supplement_and_wire_types():
    needs = tuple(need(f"对象{i}") for i in range(5))
    turn = prepare(generator=Generation(needs),
                   judge=Judge(answer=True))
    assert turn.judgments.retrieval_requests.requests == needs[:4]
    assert len(turn.judgments.retrieval_requests.deferred) == 1
    for n in turn.judgments.retrieval_requests.requests:
        wire = boundary.retrieval_request(turn, n, origin="retrieval_request")
        assert "scope" not in wire and wire["kb_names"] == ["kb-math"]
        assert wire["prefer_document_keys"] == ["synthetic-math-textbook"]
        assert wire["query"] == n.content and wire["intent"]["required_types"] == ["定义"]
        assert wire["discipline"] == {"main": "math", "source": "course"}
    with pytest.raises(ValueError):
        boundary.retrieval_request(turn, turn.judgments.retrieval_requests.deferred[0], origin="retrieval_request")
    with pytest.raises(ValueError):
        boundary.retrieval_request(turn, turn.judgments.retrieval_requests.deferred[0], origin="planner_follow_up")
    follow_up = need("额外内容", types=("例题",))
    assert boundary.retrieval_request(turn, follow_up, origin="planner_follow_up")["intent"]["intent_id"] == "need_more"
    reservations = turn.budget.reserved_requests
    assert reservations == (*needs[:4], follow_up)
    refusal = boundary.retrieval_request(turn, follow_up, origin="planner_follow_up")
    assert refusal == RetrievalRefusal("planner_follow_up_exhausted", "need_more_ignored:already_used")
    assert turn.budget.reserved_requests == reservations
    # A caller that fabricates a fifth admitted item still cannot exceed the cap.
    fabricated = replace(turn, judgments=replace(turn.judgments, retrieval_requests=replace(
        turn.judgments.retrieval_requests, requests=turn.judgments.retrieval_requests.requests + (follow_up,),
    )))
    with pytest.raises(ValueError, match="cap"):
        boundary.retrieval_request(fabricated, follow_up, origin="retrieval_request")


@pytest.mark.parametrize("preferred_books", [(), ("synthetic-math-textbook",)])
def test_empty_or_known_book_preference_dispatches_without_intersection_and_duplicate_is_error(preferred_books):
    turn = prepare()
    n = turn.judgments.retrieval_requests.requests[0]
    wire = boundary.retrieval_request(turn, replace(n, criteria=replace(
        n.criteria, preferred_books=preferred_books)), origin="planner_follow_up")
    assert wire["prefer_document_keys"] == list(preferred_books)
    assert "scope" not in wire
    assert boundary.retrieval_request(turn, n, origin="retrieval_request")["query"] == n.content
    with pytest.raises(ValueError, match="duplicate"):
        boundary.retrieval_request(turn, n, origin="retrieval_request")


@pytest.mark.parametrize("origin", ["retrieval_request", "planner_follow_up"])
@pytest.mark.parametrize("knowledge_bases", [[], ["kb-math", "kb-other-textbooks"]])
def test_book_weights_do_not_narrow_or_require_transport_kb_routing(origin, knowledge_bases):
    req = request()
    req["knowledge_bases"] = knowledge_bases
    req["metadata"]["deeptutor"]["course"]["books"].append("synthetic-second-book")
    turn = prepare(req)
    item, = turn.judgments.retrieval_requests.requests
    wire = boundary.retrieval_request(turn, item, origin=origin)
    assert wire["prefer_document_keys"] == ["synthetic-math-textbook"]
    assert wire["kb_names"] == knowledge_bases
    assert not {"scope", "document_keys", "page_index_start", "page_index_end"} & wire.keys()


def test_book_restrictions_default_to_empty_and_do_not_emit_scope():
    turn = prepare()
    item, = turn.judgments.retrieval_requests.requests
    assert item.criteria.restricted_books == () and not item.restriction_dropped
    assert "scope" not in boundary.retrieval_request(turn, item, origin="retrieval_request")


@pytest.mark.parametrize("origin", ["retrieval_request", "planner_follow_up"])
def test_explicit_known_book_restriction_emits_exact_document_keys_and_no_pages(origin):
    req = request("请只用这两本数学教材中的材料解释二次函数。")
    books = ("synthetic-second-math-book", "synthetic-math-textbook")
    req["metadata"]["deeptutor"]["course"]["books"] = list(books)
    proposed = need()
    proposed = replace(proposed, criteria=replace(proposed.criteria, restricted_books=books))
    judge = Judge(overrides={"restriction_0": {"noul": .99}})
    turn = prepare(req, generator=Generation((proposed,)), judge=judge)
    item, = turn.judgments.retrieval_requests.requests
    assert item.criteria.restricted_books == books and not item.restriction_dropped
    wire = boundary.retrieval_request(turn, item, origin=origin)
    assert wire["scope"] == {"document_keys": list(books)}
    assert wire["prefer_document_keys"] == ["synthetic-math-textbook"]
    assert "restriction_dropped" not in wire
    assert turn.budget.reserved_requests == (item,)
    from pathlib import Path

    from jsonschema import validate
    document = json.loads((Path(__file__).resolve().parents[3] /
        "contracts/dt.retrieval_search.v5.json").read_text())
    validate(wire, {"$ref": "#/$defs/RetrievalSearchV5Request", "$defs": document["$defs"]})


@pytest.mark.parametrize("books", [
    ("invented-book",),
    ("synthetic-math-textbook", "invented-book"),
])
def test_unknown_restricted_book_drops_whole_restriction_and_flags_without_losing_request(books):
    proposed = need()
    proposed = replace(proposed, criteria=replace(proposed.criteria, restricted_books=books))
    judge = Judge(overrides={"restriction_0": {"noul": .99}})
    turn = prepare(request("只用我指定的书"), generator=Generation((proposed,)), judge=judge)
    result = turn.judgments.retrieval_requests
    item, = result.requests
    assert result.status == "generated" and result.unavailable_reason is None
    assert item.content == proposed.content and item.criteria.content_types == proposed.criteria.content_types
    assert item.criteria.restricted_books == () and item.restriction_dropped and not item.fallback
    assert judge.calls[0][0]["proposed_requests"][0]["restriction_dropped"] is True
    wire = boundary.retrieval_request(turn, item, origin="retrieval_request")
    assert "scope" not in wire and "restriction_dropped" not in wire


@pytest.mark.parametrize("answer", [{"noul": .01}, {"noul": .5}, None, {"noul": "invalid"}])
def test_known_books_without_confirmed_explicit_turn_restriction_are_dropped_and_flagged(answer):
    proposed = need()
    proposed = replace(proposed, criteria=replace(
        proposed.criteria, restricted_books=("synthetic-math-textbook",),
    ))
    turn = prepare(generator=Generation((proposed,)),
                   judge=Judge(overrides={"restriction_0": answer}))
    item, = turn.judgments.retrieval_requests.requests
    assert item.criteria.restricted_books == () and item.restriction_dropped
    assert "scope" not in boundary.retrieval_request(turn, item, origin="retrieval_request")


def test_unknown_book_restriction_is_not_recovered_from_history_or_missing_catalog():
    req = request("仅用指定的教材来讲。")
    req["metadata"]["deeptutor"]["course"]["books"] = []
    proposed = need(preferred_books=())
    proposed = replace(proposed, criteria=replace(
        proposed.criteria, restricted_books=("synthetic-math-textbook",),
    ))
    turn = prepare(req, generator=Generation((proposed,)))
    item, = turn.judgments.retrieval_requests.requests
    assert item.restriction_dropped and item.criteria.restricted_books == ()
    assert "scope" not in boundary.retrieval_request(turn, item, origin="retrieval_request")


@pytest.mark.parametrize("books", [
    ("synthetic-math-textbook",),
    ("invented-book",),
    ("synthetic-math-textbook", "invented-book"),
])
def test_follow_up_drops_unconfirmed_or_unknown_restriction_and_records_flag(books):
    turn = prepare()
    proposed = need("补充讲解")
    proposed = replace(proposed, criteria=replace(proposed.criteria, restricted_books=books))
    before = turn.budget.reserved_requests
    wire = boundary.retrieval_request(turn, proposed, origin="planner_follow_up")
    assert "scope" not in wire and "restriction_dropped" not in wire
    assert wire["query"] == proposed.content and wire["intent"]["intent_id"] == "need_more"
    normalized, = turn.budget.reserved_requests
    assert normalized.criteria.restricted_books == () and normalized.restriction_dropped
    assert normalized.content == proposed.content and not normalized.fallback
    assert proposed.criteria.restricted_books == books and not proposed.restriction_dropped
    assert before == ()  # Earlier read-only snapshots do not mutate.
    with pytest.raises(AttributeError):
        turn.budget.reserved_requests = ()
    with pytest.raises(FrozenInstanceError):
        normalized.restriction_dropped = False
    assert boundary.retrieval_request(turn, proposed, origin="planner_follow_up") == RetrievalRefusal(
        "planner_follow_up_exhausted", "need_more_ignored:already_used",
    )
    assert turn.budget.reserved_requests == (normalized,)


@pytest.mark.parametrize("bad_types", [("invented",), ("definition",)])
def test_invalid_follow_up_content_types_do_not_consume_slot(bad_types):
    turn = prepare()
    with pytest.raises(ValueError):
        boundary.retrieval_request(turn, need(types=bad_types), origin="planner_follow_up")
    assert isinstance(boundary.retrieval_request(turn, need(), origin="planner_follow_up"), dict)


@pytest.mark.parametrize("result,error", [
    (None, None), (None, RuntimeError("provider private input")),
    (None, TimeoutError()),
    ("unsupported", None),
    ((need(""), "malformed"), None),
])
def test_generation_failure_is_flagged_raw_query_with_action_defaults(result, error):
    turn = prepare(request("它为什么这样？"), generator=Generation(result, error=error),
                   judge=Judge(overrides={"action": {"choice": "work_proof", "confidence": .99}}))
    result = turn.judgments.retrieval_requests
    assert result.status == "fallback"
    n, = result.requests
    assert n.fallback and n.content == "它为什么这样？"
    assert n.criteria.content_types == FALLBACK_CONTENT_TYPES
    wire = boundary.retrieval_request(turn, n, origin="retrieval_request")
    assert wire["query"] == n.content
    assert wire["prefer_document_keys"] == ["synthetic-math-textbook"] and "scope" not in wire


def test_duplicate_model_requests_fall_back_before_dispatch():
    proposed = need()
    turn = prepare(generator=Generation((proposed, proposed)))
    result = turn.judgments.retrieval_requests
    assert result.status == "fallback" and not result.deferred
    admitted, = result.requests
    assert admitted.fallback and admitted.content == turn.inputs.turn_text
    wire = boundary.retrieval_request(turn, admitted, origin="retrieval_request")
    assert wire["query"] == turn.inputs.turn_text


@pytest.mark.parametrize("book", ["invented-book", "synthetic-math-textbook"])
@pytest.mark.parametrize("restricted_first", [True, False])
def test_dropped_restriction_deduplicates_searches_but_preserves_flag(book, restricted_first):
    unrestricted = need()
    restricted = replace(unrestricted, criteria=replace(
        unrestricted.criteria, restricted_books=(book,),
    ))
    proposed = (restricted, unrestricted) if restricted_first else (unrestricted, restricted)
    turn = prepare(generator=Generation(proposed))
    admitted, = turn.judgments.retrieval_requests.requests
    assert admitted.content == unrestricted.content
    assert admitted.criteria.restricted_books == () and admitted.restriction_dropped
    assert not admitted.fallback and not turn.judgments.retrieval_requests.deferred
    wire = boundary.retrieval_request(turn, admitted, origin="retrieval_request")
    assert wire["query"] == unrestricted.content and "scope" not in wire


def test_generated_query_requires_semantic_validation_not_raw_fallback():
    turn = prepare(judge=Judge(overrides={"criteria_0": {"noul": .01}}))
    assert not turn.judgments.retrieval_requests.requests
    assert turn.judgments.retrieval_requests.unavailable_reason == "jev_uncertain"
    assert boundary.retrieval_request(turn, need(), origin="retrieval_request").reason == "jev_uncertain"
    turn = prepare(judge=Judge(unavailable=True))
    assert turn.judgments.navigation.action is None
    assert turn.judgments.practice.requested is None
    assert turn.judgments.retrieval_requests.unavailable_reason == "jev_unavailable"


def test_unknown_or_low_confidence_navigation_has_no_attachment():
    for answer in ({"choice": "made-up", "confidence": 1},
                   {"probabilities": {"next": .51, "return": .49}},
                   {"choice": "return", "confidence": float("nan")}):
        turn = prepare(judge=Judge(overrides={"navigation": answer}))
        assert turn.judgments.navigation.action is None
        assert turn.judgments.navigation.knowledge_point_id is None
    assert prepare(judge=Judge(action="return", kp="unknown")).judgments.navigation.action is None


def test_deadline_cancel_and_read_only_budget(monkeypatch):
    event = Event()
    budget = DeadlineCancelSearchBudget(deadline=-1.0, cancel_event=event)
    generator, judge = Generation(), Judge()
    turn = prepare(generator=generator, judge=judge, budget=budget)
    assert generator.calls == judge.calls == []
    assert turn.judgments.retrieval_requests.unavailable_reason == "deadline_exceeded"
    assert boundary.retrieval_request(turn, need(), origin="planner_follow_up").reason == "deadline_exceeded"
    for field, value in (("deadline", 1010.0), ("cancel_event", Event())):
        with pytest.raises(AttributeError):
            setattr(budget, field, value)
    for value in (float("inf"), float("nan")):
        with pytest.raises(ValueError):
            DeadlineCancelSearchBudget(deadline=value, cancel_event=event)
    event.set()
    with pytest.raises(asyncio.CancelledError):
        prepare(budget=budget, generator=generator, judge=judge)
    with pytest.raises(asyncio.CancelledError):
        boundary.retrieval_request(turn, need(), origin="planner_follow_up")


def test_generation_timeout_and_inflight_cancellation_stop_new_work():
    generator, judge = Generation(delay=1), Judge()
    budget = DeadlineCancelSearchBudget(deadline=1000.01, cancel_event=Event())
    turn = prepare(generator=generator, judge=judge, budget=budget)
    assert judge.calls == [] and turn.judgments.retrieval_requests.unavailable_reason == "deadline_exceeded"

    async def cancelled():
        event = Event()
        budget = DeadlineCancelSearchBudget(deadline=1001.0, cancel_event=event)
        asyncio.get_running_loop().call_later(.01, event.set)
        with pytest.raises(asyncio.CancelledError):
            await boundary.prepare_turn(
                request(), judge=judge, request_former=Generation(delay=1),
                budget=budget,
            )
    run_virtual(cancelled())
    assert judge.calls == []


def test_practice_and_learning_outputs_use_existing_validators_without_envelopes():
    turn = prepare(judge=Judge(practice=True, practice_only=True))
    payload = {"knowledge_point": "二次函数", "question_type": "short",
               "requirements": "planner supplied", "source_policy": {}, "practice_only": True}
    events = [{"event_type": "hint_given", "payload": {"kind": "targeted_hint"}}]
    outputs = boundary.academic_outputs(turn, practice_request=payload, learning_events=events)
    assert outputs.practice_request["knowledge_point_id"] == "kp1"
    assert outputs.practice_request["requirements"] == turn.judgments.practice.requirements
    assert outputs.learning_events[0]["kp_id"] == "kp1"
    assert "schema" not in outputs.learning_events[0]
    with pytest.raises(ValueError):
        boundary.academic_outputs(turn, practice_request={**payload, "answer": "forbidden"})
    with pytest.raises(ValueError):
        boundary.academic_outputs(turn, learning_events=[{"event_type": "hint_given", "kp_id": "wrong"}])
    with pytest.raises(ValueError):
        boundary.academic_outputs(turn, learning_events=events * 65)
    with pytest.raises(ValueError):
        boundary.academic_outputs(prepare(), practice_request=payload)
    off = prepare(judge=Judge(action="off_syllabus", practice=True))
    outputs = boundary.academic_outputs(off, practice_request=payload, learning_events=events)
    assert "knowledge_point_id" not in outputs.practice_request
    assert "kp_id" not in outputs.learning_events[0]


def test_request_former_only_receives_recent_context_course_materials_():
    req = request()
    req["messages"] = [{"role": "assistant", "content": f"上下文{i}"} for i in range(20)] + req["messages"]
    generator = Generation()
    prepare(req, generator=generator)
    inputs, _ = generator.calls[0]
    assert len(inputs.recent_context) == RECENT_CONTEXT_MESSAGES
    assert inputs.recent_context[-1].text == "上下文19"
    assert set(asdict(inputs)) == {"turn_text", "recent_context", "course", "course_materials"}


def test_semantic_content_types_come_from_requests():
    formed = need("核对概念陈述", types=("定义", "其他"))
    turn = prepare(generator=Generation((formed,)), judge=Judge())
    item, = turn.judgments.retrieval_requests.requests
    wire = boundary.retrieval_request(turn, item, origin="retrieval_request")
    assert wire["intent"]["required_types"] == ["定义", "其他"]
    assert "material_role" not in wire


def test_fallback_uses_generic_material_types():
    turn = prepare(generator=Generation(None), judge=Judge())
    item, = turn.judgments.retrieval_requests.requests
    assert item.fallback and item.criteria.content_types == FALLBACK_CONTENT_TYPES
    assert boundary.retrieval_request(turn, item, origin="retrieval_request")["intent"]["required_types"] == list(FALLBACK_CONTENT_TYPES)


def test_two_objects_form_two_requests_without_student_context_to_evidence():
    req = request("DnaA/B/C 参与复制，反式作用因子参与转录，请分别核对。")
    req["knowledge_bases"] = ["kb-biochemistry"]
    req["metadata"]["deeptutor"]["course"]["books"] = ["synthetic-biochemistry"]
    formed = (
        need("DnaA、DnaB、DnaC在DNA复制中的作用", preferred_books=("synthetic-biochemistry",), types=("定义", "其他")),
        need("转录中反式作用因子的定义与作用", preferred_books=("synthetic-biochemistry",), types=("定义", "其他")),
    )
    formed = tuple(replace(r, criteria=replace(
        r.criteria, discipline=DisciplineVerdict("medical", "course"))) for r in formed)
    turn = prepare(req, generator=Generation(formed))
    wires = [boundary.retrieval_request(turn, r, origin="retrieval_request")
             for r in turn.judgments.retrieval_requests.requests]
    assert len(wires) == 2 and wires[0]["query"] != wires[1]["query"]
    for r, wire in zip(formed, wires):
        assert wire["query"] == r.content and wire["kb_names"] == ["kb-biochemistry"]
        assert wire["prefer_document_keys"] == ["synthetic-biochemistry"] and "scope" not in wire
        assert wire["discipline"] == {"main": "medical", "source": "course"}
        assert not {"learner_hint", "history", "progress", "knowledge_level", "course"} & wire.keys()
        from pathlib import Path

        from jsonschema import ValidationError, validate
        document = json.loads((Path(__file__).resolve().parents[3] /
            "contracts/dt.retrieval_search.v5.json").read_text())
        schema = {"$ref": "#/$defs/RetrievalSearchV5Request", "$defs": document["$defs"]}
        validate(wire, schema)
        with pytest.raises(ValidationError):
            validate({"bogus": 1}, schema)
        with pytest.raises(ValidationError):
            validate({**wire, "query": 123}, schema)


def test_medical_psychology_completes_topic_and_prefers_not_restricts_course_book():
    req = request("讲讲几个重要人物的实验与理论")
    req["messages"].insert(0, {"role": "assistant", "content": "我们刚讲了行为学习理论。"})
    req["knowledge_bases"] = ["kb-medical-psychology"]
    req["metadata"]["deeptutor"]["course"]["books"] = ["synthetic-medical-psychology"]
    completed = RetrievalRequest("讲解医学心理学中行为学习理论的重要人物、实验与理论", RequestCriteria(
        ("定义", "其他"), ("synthetic-medical-psychology",),
        DisciplineVerdict("medical", "course"),
    ))
    generator = Generation((completed,))
    turn = prepare(req, generator=generator)
    assert generator.calls[0][0].recent_context[0].text == "我们刚讲了行为学习理论。"
    wire = boundary.retrieval_request(turn, turn.judgments.retrieval_requests.requests[0], origin="retrieval_request")
    assert "行为学习理论" in wire["query"]
    assert wire["query"] != req["messages"][-1]["content"]
    assert wire["kb_names"] == ["kb-medical-psychology"]
    assert wire["prefer_document_keys"] == ["synthetic-medical-psychology"]
    # Evidence may cite other books: preferences must not become an exclusive scope.
    assert not {"scope", "document_keys", "page_index_start", "page_index_end"} & wire.keys()


def test_practice_is_academic_output_not_textbook_retrieval():
    turn = prepare(request("出一道题考考我"), generator=Generation(()),
                   judge=Judge(practice=True, practice_only=True))
    assert turn.judgments.retrieval_requests.requests == ()
    payload = {"knowledge_point": "二次函数", "question_type": "short",
               "source_policy": {}, "practice_only": True}
    result = boundary.academic_outputs(turn, practice_request=payload)
    assert result.practice_request["requirements"] == "出一道题考考我"
    assert not {"answer", "score", "grading"} & result.practice_request.keys()


@pytest.mark.parametrize("origin", ["retrieval_request", "planner_follow_up"])
def test_practice_only_refuses_every_search_without_reserving(origin):
    turn = prepare(request("出一道题考考我"), judge=Judge(practice=True, practice_only=True))
    assert turn.judgments.practice.practice_only is True
    refusal = boundary.retrieval_request(turn, need(), origin=origin)
    assert refusal == RetrievalRefusal("practice_only", "practice_only:no_retrieval")
    # Reusing this budget on an otherwise eligible turn proves no slot was charged.
    eligible = prepare(budget=turn.budget, judge=Judge(practice=True, practice_only=False))
    item, = eligible.judgments.retrieval_requests.requests
    assert isinstance(boundary.retrieval_request(eligible, item, origin=origin), dict)


def test_mixed_practice_and_explanation_can_dispatch_planner_follow_up():
    turn = prepare(judge=Judge(practice=True, practice_only=False))
    assert turn.judgments.practice.practice_only is False
    assert boundary.retrieval_request(turn, need(), origin="planner_follow_up")["intent"]["intent_id"] == "need_more"


def test_definition_remains_natural_language_request_not_formal_notation():
    item = need("生化课程中反式作用因子的含义及其调节转录的作用", types=("定义", "其他"))
    turn = prepare(request("反式作用因子是什么"), generator=Generation((item,)))
    admitted, = turn.judgments.retrieval_requests.requests
    assert boundary.retrieval_request(turn, admitted, origin="retrieval_request")["query"] == item.content
    assert admitted.criteria.content_types == ("定义", "其他")


def test_planner_follow_up_can_follow_forming_fallback_but_cannot_invent_discipline():
    turn = prepare(generator=Generation(None))
    invalid = need()
    invalid = replace(invalid, criteria=replace(
        invalid.criteria, discipline=DisciplineVerdict("invented", "none"),
    ))
    with pytest.raises(ValueError):
        boundary.retrieval_request(turn, invalid, origin="planner_follow_up")
    assert boundary.retrieval_request(turn, need(), origin="planner_follow_up")["intent"]["intent_id"] == "need_more"


def test_generated_book_preferences_cannot_invent_course_book_identifiers():
    turn = prepare(generator=Generation((need(preferred_books=("invented-book",)),)))
    assert not turn.judgments.retrieval_requests.requests
    assert turn.judgments.retrieval_requests.unavailable_reason == "jev_uncertain"
    result = boundary.retrieval_request(turn, need(preferred_books=("invented-book",)), origin="retrieval_request")
    assert result.reason == "jev_uncertain" and "自身知识" in result.note


@pytest.mark.parametrize("bound", [True, False])
def test_missing_book_list_never_infers_books_from_kb_names_or_blocks_fallback(bound):
    req = request()
    if bound:
        req["metadata"]["deeptutor"]["course"]["books"] = []
    else:
        req["metadata"]["deeptutor"].pop("course")
    turn = prepare(req, generator=Generation(None))
    item, = turn.judgments.retrieval_requests.requests
    assert item.fallback and item.criteria.preferred_books == ()
    wire = boundary.retrieval_request(turn, item, origin="retrieval_request")
    assert wire["kb_names"] == ["kb-math"]
    assert wire["prefer_document_keys"] == [] and "scope" not in wire


def test_explaining_current_exercise_only_retrieves_related_knowledge_without_page_ranges():
    req = request("请讲解学务给我的这道题：求二次函数的顶点。")
    proposed = need("二次函数顶点式及顶点坐标的求法", types=("定义", "例题"))
    turn = prepare(req, generator=Generation((proposed,)), judge=Judge(practice=False))
    admitted, = turn.judgments.retrieval_requests.requests
    for origin in ("retrieval_request", "planner_follow_up"):
        wire = boundary.retrieval_request(turn, admitted, origin=origin)
        assert wire["query"] == proposed.content
        assert not {"scope", "page_index_start", "page_index_end", "document_keys"} & wire.keys()


def test_new_plugin_modules_do_not_import_http_edge_or_private_sibling_helpers():
    import ast
    from pathlib import Path

    for name in (
        "turn_boundary", "turn_model",
        "turn_support", "turn_prompts", "academic_contracts", "snapshot_validation",
    ):
        path = Path(boundary.__file__).with_name(f"{name}.py")
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("service"), path
                assert not any(alias.name.startswith("_") for alias in node.names), path
            elif isinstance(node, ast.Import):
                assert not any(alias.name.startswith("service") for alias in node.names), path


def test_jev_loads_questions_from_runtime_registry(tmp_path, monkeypatch):
    from tm.infra.prompt_registry import PromptRegistry

    questions = json.loads(PromptRegistry().get("turn_boundary/jev_questions.json"))
    questions["navigation"]["instructions"] = "SYNTHETIC-REGISTRY-QUESTION"
    prompts = tmp_path / "prompts" / "turn_boundary"
    prompts.mkdir(parents=True)
    (prompts / "jev_questions.json").write_text(json.dumps(questions), encoding="utf-8")
    monkeypatch.setenv("TM_RUNTIME_DIR", str(tmp_path))
    judge = Judge()
    prepare(judge=judge)
    assert judge.calls[0][1]["navigation"]["instructions"] == "SYNTHETIC-REGISTRY-QUESTION"
    assert judge.calls[0][1]["knowledge_point"]["criteria"]["kp_0"] == "复数"
    assert judge.calls[0][1]["knowledge_point"]["criteria"]["kp_1"] == "复数极限与连续"


def test_shared_validation_preserves_edge_exports_and_contract_schemas():
    from pathlib import Path

    from service.tm_service import contracts, learning, snapshot
    from tm.services import academic_contracts, snapshot_validation

    assert contracts.PIPE_KEYS == academic_contracts.PIPE_KEYS == learning.PIPE_KEYS
    assert contracts.PAYLOAD_KEYS_BY_TYPE == academic_contracts.PAYLOAD_KEYS_BY_TYPE == learning.PAYLOAD_KEYS_BY_TYPE
    assert contracts.PracticeRequestData.model_json_schema() == academic_contracts.PracticeRequestData.model_json_schema()
    assert snapshot.SnapshotChecker.errors(request()["metadata"]) == []
    assert snapshot.SNAPSHOT_SCHEMA == snapshot_validation.SNAPSHOT_SCHEMA
    for name, document in contracts.build_schema_documents().items():
        path = Path(__file__).resolve().parents[3] / "contracts" / name
        assert contracts.render_schema(document) == path.read_text()
