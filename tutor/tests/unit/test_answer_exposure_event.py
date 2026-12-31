"""Hint and answer-exposure events: what the relay accepts, although the service no longer sends any."""

from __future__ import annotations

from typing import Any

import pytest

from service.tm_service.learning import LearningEventRelay
from service.tm_service.schemas import TurnRequest


def _relay() -> LearningEventRelay:
    turn = TurnRequest.model_validate(
        {
            "schema_version": "tm.turn_request.v10",
            "handoff_allowed": False,
            "attachments": [],
            "earlier_turns": [],
            "style_card": {"description": "", "example": ""},
            "session_id": "s",
            "turn_id": "t",
            "user": {"id": "u"},
            "messages": [{"role": "user", "content": "x"}],
            "metadata": {
                "deeptutor": {
                    "learning_ingest": {"schema": "tm.learning_event.v6"},
                    "course_id": "c",
                }
            },
        }
    )
    return LearningEventRelay(turn)


SHOWN = {
    "event_type": "hint_given",
    "phase": "performance",
    "move_subtype": "answer_shown",
    "payload": {"exercise_ids": ["a"], "kind": "answer_shown", "source": "answer_request"},
}
HINT = {
    "event_type": "hint_given",
    "phase": "performance",
    "move": "give_hint",
    "kp_id": "kp-2",
    "payload": {
        "hint_level": 1,
        "kind": "targeted_hint",
        "question_id": "q-1",
        "reason": "open_first",
        "source": "d167",
    },
}


def test_the_relay_accepts_a_hint_and_an_answer_exposure() -> None:
    relay = _relay()
    assert relay.add({"type": "learning_event", "data": HINT})
    wire = relay.flush()[0].data
    assert wire["kp_id"] == "kp-2" and wire["payload"] == HINT["payload"]
    assert relay.add_now({"type": "learning_event", "data": SHOWN}) is not None


@pytest.mark.parametrize(
    "data",
    [
        {
            "event_type": "hint_given",
            "phase": "performance",
            "move_subtype": "answer_shown",
            "payload": {"exercise_ids": ["a"], "kind": "answer_shown", "learner_quote": "x"},
        },  # extra key on hint_given
        {**HINT, "payload": {**HINT["payload"], "answer": "先求导再代值"}},  # answer text
        {
            "event_type": "move_executed",
            "phase": "performance",
            "move": "give_hint",
            "payload": {"kind": "scaffold_hint", "exercise_ids": ["a"]},
        },  # ids on move_executed
        {"event_type": "hint_given", "payload": {"exercise_ids": ["bad id"]}},  # schema pattern
        {
            "event_type": "hint_given",
            "payload": {"exercise_ids": [f"i{n}" for n in range(33)]},
        },  # 33 ids
    ],
)
def test_the_relay_rejects(data: dict[str, Any]) -> None:
    relay = _relay()
    assert relay.add({"type": "learning_event", "data": data}) is False
    assert relay.add_now({"type": "learning_event", "data": data}) is None


def test_immediate_and_buffered_events_share_one_sequence() -> None:
    relay = _relay()
    first = relay.add_now({"type": "learning_event", "data": SHOWN})
    assert relay.add(
        {
            "type": "learning_event",
            "data": {
                "event_type": "move_executed",
                "phase": "performance",
                "move": "give_hint",
                "payload": {"kind": "scaffold_hint"},
            },
        }
    )
    (buffered,) = relay.flush()
    assert (first.data["seq"], buffered.data["seq"]) == (0, 1)


def test_chapter_exposure_relays_the_stable_document_id_without_a_path() -> None:
    event = {
        **SHOWN,
        "payload": {
            "kind": "chapter_answers_seen",
            "document_id": "synthetic-document-1",
            "chapter_key": "chapter-2",
        },
    }
    relay = _relay()
    assert relay.add({"type": "learning_event", "data": event})
    wire = relay.flush()[0].data
    assert wire["schema"] == "tm.learning_event.v6"
    assert wire["payload"] == event["payload"]
    assert relay.add({
        "type": "learning_event",
        "data": {**event, "payload": {
            **event["payload"], "document_key": "old-name.pdf",
        }},
    }) is False
