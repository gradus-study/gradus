"""Learning-event payload whitelist regressions."""
from types import SimpleNamespace

from service.tm_service.learning import LearningEventRelay


def _relay() -> LearningEventRelay:
    turn = SimpleNamespace(session_id="s", turn_id="t",
                           metadata={"deeptutor": {"course_id": "crs-synthetic",
                                                  "learning_ingest": {"schema": "tm.learning_event.v5"}}})
    return LearningEventRelay(turn)


VALIDATOR_PAYLOAD = {"validator": "d45.v2", "outcome": "pass", "passed": True, "attempt_index": 0,
                     "failure_codes": [], "candidate_moves": ["explain_concept"], "kind": "single_concept_explain",
                     "source": "jev", "signal_source": "jev"}


def test_validator_result_may_carry_the_validator_keys() -> None:
    relay = _relay()
    assert relay.add({"type": "learning_event",
                      "data": {"event_type": "validator_result", "payload": VALIDATOR_PAYLOAD}}) is True
    (event,) = relay.flush()
    assert event.data["course_id"] == "crs-synthetic"
    assert event.data["payload"] == VALIDATOR_PAYLOAD


def test_move_executed_may_not_carry_validator_keys() -> None:
    data = {"event_type": "move_executed", "phase": "performance", "move": "think_aloud_demo",
            "payload": {"kind": "worked_example", "source": "jev", "signal_source": "jev"}}
    assert _relay().add({"type": "learning_event", "data": data}) is False


def test_validator_result_still_rejects_text_keys() -> None:
    data = {"event_type": "validator_result", "payload": {**VALIDATOR_PAYLOAD, "content": "正文"}}
    assert _relay().add({"type": "learning_event", "data": data}) is False
