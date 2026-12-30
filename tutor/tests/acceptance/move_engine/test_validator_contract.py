"""The published x-validator-codes annotation equals the engine's codes, and the shipped validator_result example
is a valid learning_event produced under d45.v2.

Annotation shape (the coder must publish exactly this; it mirrors x-move-vocab, keyed by validator version):
    "x-validator-codes": {"d45.v2": {"codes": [V1, V2, V4 .. V7 in order]}}
It sits on the LearningEvent definition in contracts/tm.learning_event.v5.json and in the pydantic model's
json_schema_extra (service/tm_service/contracts.py).
"""

from __future__ import annotations

import json

from contracts_helpers import CONTRACTS, load_schema
import learning_harness as L

from tm.services import moves as E

EXAMPLE = CONTRACTS / "examples" / "tm.learning_event.v5" / "event.validator_result.json"


def _expected() -> dict:
    return {E.VALIDATOR_VERSION: {"codes": list(E.VALIDATOR_CODES)}}


def test_schema_file_annotation_equals_the_engine_codes() -> None:
    """contracts/tm.learning_event.v5.json annotates LearningEvent with x-validator-codes equal to the constants."""
    definition = load_schema(L.LEARNING_SCHEMA)["$defs"]["LearningEvent"]
    assert "x-validator-codes" in definition, "tm.learning_event.v5 must annotate x-validator-codes"
    assert definition["x-validator-codes"] == _expected()


def test_pydantic_model_annotation_equals_the_engine_codes() -> None:
    """The model that generates the schema file carries the same annotation (the drift test compares the two)."""
    from service.tm_service.contracts import LearningEvent

    assert LearningEvent.model_config["json_schema_extra"]["x-validator-codes"] == _expected()


def test_shipped_validator_result_example_is_a_valid_event() -> None:
    """event.validator_result.json exists, is a valid learning_event, names d45.v2 and a legal outcome."""
    assert EXAMPLE.exists(), EXAMPLE
    example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
    assert example["event_type"] == "validator_result", example
    assert example["schema"] == "tm.learning_event.v5", example
    assert L.schema_errors(L.LEARNING_SCHEMA, "event", example) == []
    payload = example["payload"]
    assert payload["validator"] == "d45.v2", payload
    assert payload["outcome"] in ("pass", "retry_pass", "template_fallback", "shadow_block"), payload
    assert isinstance(payload["passed"], bool), payload
    assert isinstance(payload["attempt_index"], int), payload
    assert set(payload) <= {"validator", "outcome", "passed", "attempt_index", "failure_codes",
                            "candidate_moves", "kind", "source", "reason", "signal_source",
                            "final_move"}, payload
