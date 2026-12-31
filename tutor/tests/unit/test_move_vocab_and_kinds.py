"""d44.v2 adds two production moves; d44.v1 events stay readable."""

from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path
import re

from prompt_layout import PromptLayout

from plugin.tm.services.move_engine import PRODUCTION_MOVES
from plugin.tm.services.moves import MOVE_VOCAB_VERSIONS, MOVES, MOVES_D44_V1
from service.tm_service.contracts import LearningEvent

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- d44.v2


def test_the_two_new_moves_are_production_moves() -> None:
    assert {"complete_step", "near_transfer"} <= PRODUCTION_MOVES
    assert MOVES["complete_step"] == MOVES["near_transfer"] == "performance"


# ---------------------------------------------------------------- the five retired kinds


# ---------------------------------------------------------------- d44.v1 stays readable


def test_x_move_vocab_publishes_v1_and_v2() -> None:
    document = json.loads((ROOT.parent / "contracts" / "tm.learning_event.v6.json").read_text(encoding="utf-8"))
    vocab = document["$defs"]["LearningEvent"]["x-move-vocab"]
    assert set(vocab) == {"d44.v1", "d44.v2"}
    assert vocab["d44.v1"]["moves"] == MOVES_D44_V1
    assert vocab["d44.v2"]["moves"] == MOVES
    assert MOVE_VOCAB_VERSIONS == {"d44.v1": MOVES_D44_V1, "d44.v2": MOVES}


def test_a_v1_event_round_trips_unchanged() -> None:
    event = LearningEvent.model_validate({
        "schema": "tm.learning_event.v6",
        "session_id": "s1",
        "turn_id": "t1",
        "course_id": "course-synthetic",
        "seq": 0,
        "event_type": "move_executed",
        "phase": "performance",
        "move": "think_aloud_demo",
        "move_vocab_version": "d44.v1",
    })
    wire = event.to_wire()
    assert wire["move"] == "think_aloud_demo"
    assert wire["phase"] == "performance"
    assert wire["move_vocab_version"] == "d44.v1"
    assert LearningEvent.model_validate(wire).to_wire() == wire


def test_a_legacy_event_vocab_alias_round_trips_unchanged() -> None:
    event = LearningEvent.model_validate({
        "schema": "tm.learning_event.v6",
        "session_id": "s1",
        "turn_id": "t1",
        "course_id": "course-synthetic",
        "seq": 0,
        "event_type": "move_executed",
        "phase": "performance",
        "move": "ask_prediction",
        "move_vocab_version": "v1",
    })
    wire = event.to_wire()
    assert wire["move"] == "ask_prediction"
    assert wire["move_vocab_version"] == "v1"
    assert LearningEvent.model_validate(wire).to_wire() == wire
