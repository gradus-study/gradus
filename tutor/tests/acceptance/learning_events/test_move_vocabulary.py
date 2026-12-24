"""The move vocabulary is append-only, published in the learning_event schema and used by the example."""

from __future__ import annotations

import json

import learning_harness as L
from contracts_helpers import CONTRACTS, load_schema
from tm.services.move_engine import PRODUCTION_MOVES
from tm.services.moves import (MOVE_SUBTYPES, MOVE_VOCAB_VERSIONS, MOVE_VOCAB_VERSION, MOVES,
                               MOVES_D44_V1)

EXAMPLE = CONTRACTS / "examples" / "tm.learning_event.v3" / "event.move_executed.json"


def test_vocabulary_v1_stays_the_frozen_sixteen_move_vocabulary() -> None:
    """d44.v1 is unchanged: sixteen moves, each filed under one of three phases."""
    assert len(MOVES_D44_V1) == 16, sorted(MOVES_D44_V1)
    assert set(MOVES_D44_V1.values()) == {"forethought", "performance", "reflection"}
    assert {m for m, p in MOVES_D44_V1.items() if p == "forethought"} == {
        "activate_prior", "clarify_goal", "predict", "plan_strategy",
    }
    assert {m for m, p in MOVES_D44_V1.items() if p == "reflection"} == {
        "classify_error", "compare_before_after", "learner_summary", "plan_next",
    }


def test_vocabulary_v2_adds_two_performance_moves() -> None:
    """d44.v2 = d44.v1 + complete_step + near_transfer, both in the performance phase."""
    assert MOVE_VOCAB_VERSION == "d44.v2"
    assert len(MOVES) == 18, sorted(MOVES)
    assert set(MOVES.values()) == {"forethought", "performance", "reflection"}
    assert set(MOVES) - set(MOVES_D44_V1) == {"complete_step", "near_transfer"}
    assert MOVES["complete_step"] == MOVES["near_transfer"] == "performance"
    assert {m for m, p in MOVES.items() if p == "performance"} == {
        "explain_concept", "explain_method", "think_aloud_demo", "give_hint", "probe_gap",
        "self_explain", "feedback_correct", "switch_representation", "complete_step", "near_transfer",
    }
    assert MOVE_VOCAB_VERSIONS == {"d44.v1": MOVES_D44_V1, "d44.v2": MOVES}


def test_both_new_moves_are_production_moves() -> None:
    """complete_step and near_transfer ask for a gradable answer, so the one-production-move-last rule covers them."""
    assert {"complete_step", "near_transfer"} <= PRODUCTION_MOVES


def test_only_two_moves_carry_subtypes_with_five_each() -> None:
    """Exactly explain_concept and explain_method have subtypes, five each, and all are valid moves."""
    assert set(MOVE_SUBTYPES) == {"explain_concept", "explain_method"}
    assert tuple(MOVE_SUBTYPES["explain_concept"]) == (
        "definition_breakdown", "mechanism", "boundary_counterexample", "contrast", "connect_prior",
    )
    assert tuple(MOVE_SUBTYPES["explain_method"]) == (
        "applicability", "steps", "rationale", "common_misuse", "variation_transfer",
    )
    for move, subtypes in MOVE_SUBTYPES.items():
        assert move in MOVES, move
        assert len(subtypes) == 5, (move, subtypes)


def test_schema_annotation_equals_the_vocabulary_constants() -> None:
    """The schema carries x-move-vocab for d44.v1 and d44.v2, equal to the constants."""
    definition = load_schema(L.LEARNING_SCHEMA)["$defs"]["LearningEvent"]
    assert "x-move-vocab" in definition, "tm.learning_event.v3 must annotate x-move-vocab"
    expected = {
        version: {
            "moves": dict(moves),
            "move_subtypes": {move: list(values) for move, values in MOVE_SUBTYPES.items()},
        }
        for version, moves in MOVE_VOCAB_VERSIONS.items()
    }
    assert definition["x-move-vocab"] == expected


def test_shipped_move_example_uses_the_frozen_vocabulary() -> None:
    """The shipped move_executed example names a teaching move and the current d44.v2 vocabulary version."""
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    assert example["event_type"] == "move_executed"
    assert example["move"] in MOVES, example["move"]
    assert example["phase"] == MOVES[example["move"]]
    assert example["move_vocab_version"] == MOVE_VOCAB_VERSION
