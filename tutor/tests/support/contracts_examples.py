"""Example payloads of the contracts the tutor provides (written to ``contracts/examples``).

Stream events come from the real service (``create_app`` over the local stub backend) and from retained
contract models; the turn request is the service tests' request body. The ``learning_event`` example is the event the
real relay validates for a request that declares the receiver (teaching-move codes). Strings are synthetic.
Layout: ``<schema name>/<role>.<case>.json`` where ``role`` is a key of the schema's ``x-roles``.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
for _path in (
    ROOT,
    ROOT / "plugin",
    ROOT / "tests" / "support",
    ROOT / "tests" / "integration",
    ROOT / "tests" / "stubs",
):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import dialogue_tool_protocol  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
import test_tm_service as svc  # noqa: E402

from service.tm_service.app import create_app  # noqa: E402
from service.tm_service.contracts import HandoffData  # noqa: E402
from service.tm_service.schemas import StreamEvent  # noqa: E402
from service.tm_service.turn_points import TurnPointsRelay  # noqa: E402

#: The tutor's reply whose first chunk is the published content event.
EXAMPLE_REPLY = """# 二次函数的定义

二次函数（quadratic function）的核心，是函数值由一个变量的二次多项式决定。如果二次项系数是 0，它还是二次函数吗？"""

EMPTY_STYLE_CARD = {"description": "", "example": ""}
FILLED_STYLE_CARD = {
    "description": "Calm and plain; short sentences.",
    "example": "Think of a ramp: the steeper, the faster.",
}

#: Synthetic blueprints (tm.blueprint.v2).
MINIMAL_BLUEPRINT = {
    "motivation": "What problem does the idea answer?",
    "no_motivation_reason": "none",
    "mode": "standard",
    "steps": [
        {"id": "s1", "kind": "definition", "text": "State the definition.", "refs": [1]},
        {"id": "s2", "kind": "example", "text": "Work one small example.", "refs": []},
    ],
    "must_say": "the definition",
    "can_say": "none",
    "forbidden": "none",
    "check": {"type": "recall", "goal": "restate"},
    "assumptions": [],
    "metrics": [],
    "table": None,
}
#: ``check`` as ``{type, goal}``, ``steps[].form`` / ``figure``, ``table.rows`` and the
#: ``special_case`` assess check.
ROUND2_BLUEPRINT = {
    "motivation": "",
    "no_motivation_reason": "follow_up",
    "mode": "standard",
    "steps": [
        {
            "id": "s1",
            "kind": "picture",
            "text": "Draw the forces on the block.",
            "refs": [1],
            "figure": {"kind": "spatial", "shows": "free-body diagram of a block on an incline"},
        },
        {
            "id": "s2",
            "kind": "compute",
            "text": "Solve for the acceleration.",
            "refs": [],
            "form": "steps",
        },
        {
            "id": "s3",
            "kind": "assess",
            "text": "Check the unit and the frictionless case.",
            "refs": [],
            "assess": {"checks": ["unit", "special_case"]},
        },
    ],
    "must_say": "the acceleration",
    "can_say": "",
    "forbidden": "",
    "check": {"type": "apply", "goal": "find the acceleration on a steeper incline"},
    "assumptions": [],
    "metrics": [],
    "table": {
        "title": "Cases",
        "columns": ["Case", "Result"],
        "rows": [["no friction", "g sin t"]],
    },
}
MODELLING_BLUEPRINT = {
    "motivation": "",
    "no_motivation_reason": "follow_up",
    "mode": "standard",
    "steps": [
        {"id": "p1", "kind": "problem", "text": "Pose the concrete problem.", "refs": []},
        {"id": "s2", "kind": "assumptions", "text": "List what is assumed.", "refs": []},
        {"id": "s3", "kind": "solve", "text": "Solve the model.", "refs": [2]},
        {
            "id": "s4",
            "kind": "verify",
            "text": "Check against data.",
            "refs": [],
            "verify": {"method": "data"},
        },
        {
            "id": "s5",
            "kind": "revise",
            "text": "Revise the weakest assumption.",
            "refs": [],
            "revise": {"target": "a1"},
        },
        {
            "id": "s6",
            "kind": "summary",
            "text": "Close the opening problem.",
            "refs": [],
            "closes": "p1",
        },
    ],
    "must_say": "the assumption list",
    "can_say": "none",
    "forbidden": "none",
    "check": {"type": "apply", "goal": "justify"},
    "assumptions": [{"id": "a1", "text": "Friction is negligible."}],
    "metrics": [],
    "table": None,
}


def _lines(response: Any) -> list[dict[str, Any]]:
    return [json.loads(line) for line in response.text.splitlines() if line.strip()]


def _attachment_requests(minimal: dict[str, Any]) -> dict[str, Any]:
    """Requests that refer to a photo or a file; the reference carries no content."""
    photo = {
        "attachment_id": "photo-1",
        "kind": "image",
        "filename": "synthetic-exercise.jpg",
        "mime_type": "image/jpeg",
        "turns_ago": 0,
    }
    pdf = {
        "attachment_id": "file-1",
        "kind": "file",
        "filename": "synthetic-notes.pdf",
        "mime_type": "application/pdf",
        "turns_ago": 0,
    }
    ask = "第 2 问怎么做？"

    def request(attachment: dict[str, Any], *contents: str) -> dict[str, Any]:
        roles = ("user", "assistant", "user")
        return {
            **minimal,
            "attachments": [attachment],
            "retrieval_grant": "synthetic-per-turn-grant",
            "messages": [{"role": role, "content": text} for role, text in zip(roles, contents)],
        }

    return {
        "tm.turn_request.v10/request.photo.json": request(photo, ask),
        "tm.turn_request.v10/request.photo_only.json": request(photo, ""),
        "tm.turn_request.v10/request.photo_follow_up.json": request(
            {**photo, "turns_ago": 1}, ask, "合成的上一轮讲解。", "那如果把左边的电阻去掉呢？"
        ),
        "tm.turn_request.v10/request.short_pdf.json": request(pdf, "讲一下这份讲义的第 2 页"),
    }


#: The points of one synthetic turn, with an assumption about the student and one material.
TURN_POINTS = {
    "schema": "tm.turn_points.v2",
    "student": [{"id": "s1", "gist": "知道负数的平方是正数", "basis": "猜的：题目没有写"}],
    "points": [
        {
            "id": "1",
            "gist": "$(x-1)^2$ 不会是负数，最小是 0",
            "from": ["s1"],
            "notes": [
                {"note": "$(x-1)^2 \\ge 0$，见 [2]", "basis": "[material 2]"},
                {"note": "所以只在 $x=1$ 时等于 0", "basis": "[line 1]"},
            ],
        },
        {
            "id": "2",
            "gist": "$x^2+1$ 不小于 $2x$，因为它们的差就是 $(x-1)^2$",
            "from": ["1"],
            "notes": [{"note": "$x^2-2x+1=(x-1)^2$", "basis": "own knowledge"}],
        },
    ],
    "question": {"id": "q1", "gist": "学生能不能自己找出取等号的地方", "from": ["2"], "notes": []},
    "materials": [
        {
            "n": 2,
            "source_identity": "course_material",
            "title": "合成教材",
            "page": 12,
            "chunk_ids": ["chunk-synthetic-1"],
        }
    ],
}


def _earlier_turns_request(minimal: dict[str, Any]) -> dict[str, Any]:
    """The turn before this one is in ``messages``; the one two turns earlier is only in the summary."""
    return {
        **minimal,
        "messages": [
            {"role": "user", "content": "为什么 $x^2+1$ 不小于 $2x$？"},
            {"role": "assistant", "content": "合成的上一轮讲解。"},
            {"role": "user", "content": "第一步没看懂"},
        ],
        "earlier_turns": [
            {
                "turns_ago": 2,
                "archive_id": "hs-tutor-2",
                "reply_index": None,
                "student": "怎么配方？",
                "points": TURN_POINTS,
            },
            {
                "turns_ago": 1,
                "archive_id": "hs-tutor-4",
                "reply_index": 1,
                "student": "",
                "points": TURN_POINTS,
            },
        ],
    }


def build_examples() -> dict[str, Any]:
    """``{relative path under contracts/examples: JSON value}``."""
    svc.TmServiceTests.setUpClass()
    harness = svc.TmServiceTests("test_full_turn_streams_ordered_events_and_calls_real_pipe")
    harness.setUp()
    headers = {"Authorization": f"Bearer {svc.TOKEN}"}
    out: dict[str, Any] = {}
    try:
        request = harness._request(deeptutor=harness._bound_course_block())
        request["metadata"]["deeptutor"]["learner_record"] = {
            "schema": "deeptutor.learner_record.v1",
            "mastery": [],
            "self_reports": [],
            "traits": [
                {
                    "ref": "t1",
                    "situation": "面对条件概率定义时。",
                    "how_to_use": "先列样本空间，再标出条件事件。",
                    "confidence": "confirmed",
                }
            ],
            "conversations": [],
            "truncated": False,
        }
        out["tm.turn_request.v10/request.bound_course.json"] = request
        minimal_request = {
            "schema_version": "tm.turn_request.v10",
            "handoff_allowed": False,
            "session_id": "session-1",
            "turn_id": "turn-1",
            "user": {"id": "u1"},
            "messages": [{"role": "user", "content": "hello"}],
            "style_card": dict(EMPTY_STYLE_CARD),
            "metadata": {},
            "attachments": [],
            "earlier_turns": [],
        }
        out["tm.turn_request.v10/request.minimal.json"] = minimal_request
        out["tm.turn_request.v10/request.handoff_allowed.json"] = {
            **minimal_request,
            "handoff_allowed": True,
        }
        out.update(_attachment_requests(minimal_request))
        out["tm.turn_request.v10/request.earlier_turns.json"] = _earlier_turns_request(
            minimal_request
        )
        relay = TurnPointsRelay()
        assert relay.add({"type": "turn_points", "data": TURN_POINTS})
        out["tm.stream_event.v10/event.turn_points.json"] = relay.flush()[0].model_dump()
        out["tm.turn_request.v10/request.style_card.json"] = {
            **request,
            "style_card": dict(FILLED_STYLE_CARD),
        }
        out["tm.blueprint.v2/blueprint.minimal.json"] = dict(MINIMAL_BLUEPRINT)
        out["tm.blueprint.v2/blueprint.engineering_model.json"] = dict(MODELLING_BLUEPRINT)
        out["tm.blueprint.v2/blueprint.round2.json"] = dict(ROUND2_BLUEPRINT)
        with (
            patch.object(dialogue_tool_protocol, "REPLY", EXAMPLE_REPLY),
            TestClient(create_app(harness._config(), retrieval=harness._retrieval())) as client,
        ):
            stream = _lines(client.post("/v1/turns", json=request, headers=headers))
        for kind in ("status", "content", "done"):
            event = next(e for e in stream if e["type"] == kind)
            out[f"tm.stream_event.v10/event.{kind}.json"] = event
        bad = harness._request()
        bad["metadata"]["tm_params"] = "not-a-mapping"
        with TestClient(create_app(harness._config(), retrieval=harness._retrieval())) as client:
            failed = _lines(client.post("/v1/turns", json=bad, headers=headers))
        out["tm.stream_event.v10/event.error.json"] = next(e for e in failed if e["type"] == "error")
        declared = harness._bound_course_block()
        declared["learning_ingest"] = {"schema": "tm.learning_event.v5"}
        declared_request = harness._request(deeptutor=declared)
        lines = _move_examples(declared_request)
        for kind in ("validator_result", "move_executed"):
            wire = dict(next(d for d in lines if d["event_type"] == kind))
            wire["created_at"] = 1800000000.5  # the only non-deterministic field
            out[f"tm.learning_event.v5/event.{kind}.json"] = wire
            if kind == "move_executed":
                out["tm.stream_event.v10/event.learning_event.json"] = {
                    "type": "learning_event",
                    "data": wire,
                }
        out["tm.learning_event.v5/event.hint_given_answer_shown.json"] = _exposure_example(
            declared_request,
            kind="answer_shown",
            exercise_ids=["item-synthetic-39-1", "item-synthetic-39-4"],
        )
        out["tm.learning_event.v5/event.hint_given_chapter_answers_seen.json"] = _exposure_example(
            declared_request,
            kind="chapter_answers_seen",
            document_key="doc-synthetic-a",
            chapter_key="ch39",
        )
        out["tm.learning_event.v5/event.hint_given_d167.json"] = _d167_hint_example(
            declared_request
        )
        # The turn_focus facts of a delivered turn, built from accepted reports and buffered
        # by the real relay as the last event of the turn (synthetic candidates).
        out["tm.learning_event.v5/event.turn_focus_teach_complete.json"] = _turn_focus_example(
            declared_request, relation="teach", action="continue", current="kp-synthetic"
        )
        out["tm.learning_event.v5/event.turn_focus_teach_partial_qa.json"] = _turn_focus_example(
            declared_request,
            relation="teach",
            action="continue",
            current="kp-synthetic",
            mixed=True,
        )
        out["tm.learning_event.v5/event.turn_focus_qa.json"] = _turn_focus_example(
            declared_request, relation="qa", action="return", current="kp-synthetic-next"
        )
        out["tm.learning_event.v5/event.turn_focus_off_syllabus.json"] = _turn_focus_example(
            declared_request, relation="teach", action="off_syllabus", current="kp-synthetic"
        )
        no_course_request = {
            **minimal_request,
            "metadata": {"deeptutor": {"learning_ingest": {"schema": "tm.learning_event.v5"}}},
        }
        from service.tm_service.learning import LearningEventRelay
        from service.tm_service.schemas import TurnRequest

        no_course_relay = LearningEventRelay(TurnRequest.model_validate(no_course_request))
        assert no_course_relay.add(
            {
                "type": "learning_event",
                "data": {
                    "event_type": "turn_focus",
                    "kp_id": None,
                    "payload": {"points": [], "navigation": "none"},
                },
            }
        )
        no_course_wire = dict(no_course_relay.flush()[0].data)
        no_course_wire["created_at"] = 1800000000.5
        out["tm.learning_event.v5/event.turn_focus_no_course.json"] = no_course_wire
        # The citation rows of an answer, built by the real row builder from a synthetic bundle.
        out["tm.turn_request.v10/request.citation_sources.json"] = {
            **request,
            "metadata": {
                **request["metadata"],
                "deeptutor": {**request["metadata"]["deeptutor"], "citation_sources": True},
            },
        }
        out["tm.stream_event.v10/event.sources.json"] = _sources_example()
        # Written here; tests/integration/test_dialogue_turn.py checks the turns that are really sent.
        handoff = StreamEvent(
            type="handoff",
            data=HandoffData(request="把学过的信号与系统串起来，看看还缺什么").model_dump(),
        )
        out["tm.stream_event.v10/event.handoff.json"] = handoff.model_dump()
        out["tm.stream_event.v10/turn.handoff.json"] = [
            out["tm.stream_event.v10/event.status.json"],
            handoff.model_dump(),
            out["tm.stream_event.v10/event.done.json"],
        ]
    finally:
        harness.tearDown()
        svc.TmServiceTests.tearDownClass()
    return json.loads(json.dumps(out))


#: A synthetic SOURCE_BUNDLE (no book text): two chunks of one page merge into [1], a second book is [2].
SOURCES_BUNDLE = {
    1: {
        "src": "Synthetic Calculus, p.12",
        "chunk_id": "chunk-0001",
        "document_id": "doc-synthetic-a",
        "library_ref": "kb-a",
        "page": 12,
        "title": "Synthetic Calculus",
        "book_title": "Synthetic Calculus",
        "bib": None,
    },
    2: {
        "src": "Synthetic Calculus, p.12",
        "chunk_id": "chunk-0002",
        "document_id": "doc-synthetic-a",
        "library_ref": "kb-a",
        "page": 12,
        "title": "Synthetic Calculus",
        "book_title": "Synthetic Calculus",
        "bib": None,
    },
    3: {
        "src": "Synthetic Algebra, p.40",
        "chunk_id": "chunk-0101",
        "document_id": "doc-synthetic-b",
        "library_ref": "kb-a",
        "page": 40,
        "title": "Synthetic Algebra",
        "book_title": "Synthetic Algebra",
        "bib": None,
    },
}


def _sources_example() -> dict[str, Any]:
    import re
    from types import SimpleNamespace

    from service.tm_service.schemas import SourcesEventData
    from tm.services import citation_sources

    owner = SimpleNamespace(
        _loc_cleanup=lambda loc: (loc or "").strip(" ,;"),
        CIT_MARK_RE=re.compile(r"\[c:\s*(\d+(?:\s*,\s*\d+)*)\s*(?:,\s*([^\]]*?))?\]"),
        _bundle_meta=dict(SOURCES_BUNDLE),
    )
    citation_sources.render_citations(
        owner, "Synthetic claim [c:2]. Another [c:3]. Again [c:1].", "math"
    )
    data = SourcesEventData(sources=citation_sources.rows(owner))
    return {"type": "sources", "data": data.model_dump(exclude_none=True)}


def _move_examples(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Keep the published event examples independent of the turn's internal routing."""
    from service.tm_service.learning import LearningEventRelay
    from service.tm_service.schemas import TurnRequest

    relay = LearningEventRelay(TurnRequest.model_validate(request))
    for data in (
        {
            "event_type": "validator_result",
            "payload": {
                "validator": "d45.v2",
                "outcome": "pass",
                "passed": True,
                "attempt_index": 0,
                "failure_codes": [],
                "candidate_moves": [
                    "explain_concept",
                    "explain_method",
                    "give_hint",
                    "probe_gap",
                    "self_explain",
                    "think_aloud_demo",
                ],
                "kind": "worked_example",
                "source": "jev",
                "signal_source": "jev",
            },
        },
        {
            "event_type": "move_executed",
            "phase": "performance",
            "move": "think_aloud_demo",
            "payload": {"kind": "worked_example", "source": "jev"},
        },
    ):
        assert relay.add({"type": "learning_event", "data": data})
    return [dict(event.data) for event in relay.flush()]


def _hint_example(
    request: dict[str, Any], data: dict[str, Any], *, immediate: bool = False
) -> dict[str, Any]:
    """A ``hint_given`` fact through the real relay (synthetic ids). The service no longer produces
    one; the contract still accepts it."""
    from service.tm_service.learning import LearningEventRelay
    from service.tm_service.schemas import TurnRequest

    relay = LearningEventRelay(TurnRequest.model_validate(request))
    event = {
        "type": "learning_event",
        "data": {"event_type": "hint_given", "phase": "performance", **data},
    }
    if immediate:
        relayed = relay.add_now({**event, "immediate": True})
    else:
        assert relay.add(event)
        relayed = relay.flush()[0]
    assert relayed is not None
    wire = dict(relayed.data)
    wire["created_at"] = 1800000000.5
    return wire


def _exposure_example(request: dict[str, Any], **payload: Any) -> dict[str, Any]:
    """An answer-exposure event, on the relay's immediate path."""
    return _hint_example(
        request,
        {"move_subtype": "answer_shown", "payload": {**payload, "source": "answer_request"}},
        immediate=True,
    )


def _d167_hint_example(request: dict[str, Any]) -> dict[str, Any]:
    """The buffered hint of a first wrong open answer (no answer text in the payload)."""
    return _hint_example(
        request,
        {
            "move": "give_hint",
            "kp_id": "kp-synthetic",
            "payload": {
                "hint_level": 1,
                "kind": "targeted_hint",
                "question_id": "q-synthetic-1",
                "reason": "open_first",
                "source": "d167",
            },
        },
    )


def _turn_focus_example(
    request: dict[str, Any], *, relation: str, action: str, current: str, mixed: bool = False
) -> dict[str, Any]:
    """One ``turn_focus`` event buffered by the real relay after the turn's move event, so it is the
    last learning_event before ``done``."""
    import asyncio
    from types import SimpleNamespace

    from service.tm_service.learning import LearningEventRelay
    from service.tm_service.schemas import TurnRequest
    from tm.services.turn_focus import TurnFocus
    from tm.services.turn_focus_reporting import focus_event

    # Snapshot v3: the current point plus the other synthetic point as its prerequisite.
    other = "kp-synthetic-next" if current == "kp-synthetic" else "kp-synthetic"
    names = {
        "kp-synthetic": "Synthetic knowledge point",
        "kp-synthetic-next": "Synthetic next point",
    }
    snapshot = {
        "schema": "deeptutor.mastery_snapshot.v4",
        "path_id": "p-synthetic",
        "status": "ready",
        "module_id": "m-synthetic",
        "module_title": "Synthetic module",
        "current": {
            "kp_id": current,
            "name": names[current],
            "learning_objective": None,
            "explanation_state": "in_progress",
            "mastery": {"status": "unassessed"},
            "conditions": [],
            "recent_turns": [],
        },
        "prerequisites": [
            {
                "kp_id": other,
                "name": names[other],
                "learning_objective": None,
                "explanation_state": "explained",
                "mastery": {"status": "unassessed"},
            }
        ],
        "previous": None,
    }
    owner = SimpleNamespace(
        valves=SimpleNamespace(emit_learning_events=True), _log=lambda *a, **k: None
    )
    focus = TurnFocus(owner)
    focus.begin_turn({"deeptutor": {"mastery_snapshot": snapshot}})
    # The reported points follow one fixed order, whichever point is current.
    rows = sorted(focus.candidates.values(), key=lambda row: list(names).index(row["id"]))
    reported = [] if action == "off_syllabus" else ["qa", "teach"] if mixed else [relation]
    points = [
        {
            "kp_id": row["id"],
            "relation": kind,
            "coverage": "partial" if kind == "teach" and mixed else "complete",
            "learner_said": "Asked about the synthetic point.",
            "taught": "The synthetic fact and its deciding condition.",
        }
        for row, kind in zip(rows, reported)
    ]
    relay = LearningEventRelay(TurnRequest.model_validate(request))
    assert relay.add(
        {
            "type": "learning_event",
            "data": {
                "event_type": "validator_result",
                "payload": {
                    "validator": "d45.v2",
                    "outcome": "pass",
                    "passed": True,
                    "attempt_index": 0,
                    "failure_codes": [],
                    "candidate_moves": [],
                    "kind": "worked_example",
                    "source": "jev",
                    "signal_source": "unknown",
                },
            },
        }
    )
    assert relay.add(
        {
            "type": "learning_event",
            "data": {
                "event_type": "move_executed",
                "phase": "performance",
                "move": "think_aloud_demo",
                "payload": {"kind": "worked_example", "source": "jev"},
            },
        }
    )

    async def emit(event):
        assert relay.add(event)

    # An off-syllabus turn reports no point, whatever the navigation.
    data = focus_event(points, action, candidate_ids=frozenset(row["id"] for row in rows))
    assert asyncio.run(focus.emit_data(emit, data))
    wire = dict(relay.flush()[2].data)
    wire["created_at"] = 1800000000.5
    return wire


def render_example(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def example_files(contracts: Path) -> dict[str, Path]:
    """The example files on disk that the tutor writes; the backend writes every other family."""
    root = contracts / "examples"
    return {path.relative_to(root).as_posix(): path for path in sorted(root.glob("tm.*/*.json"))}
