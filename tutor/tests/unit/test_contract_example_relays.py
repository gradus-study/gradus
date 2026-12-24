"""Published learning-event examples remain stable when internal turn routing changes."""

import json
from pathlib import Path

import pytest

import contracts_examples as examples
import test_tm_service as svc


def test_move_examples_match_published_bytes_through_the_real_relay():
    harness = svc.TmServiceTests()
    declared = harness._bound_course_block()
    declared["learning_ingest"] = {"schema": "tm.learning_event.v3"}
    request = harness._request(deeptutor=declared)
    events = examples._move_examples(request)
    assert [event["event_type"] for event in events] == ["validator_result", "move_executed"]
    root = Path(__file__).resolve().parents[3] / "contracts/examples"
    for event in events:
        event["created_at"] = 1800000000.5
        path = root / f"tm.learning_event.v3/event.{event['event_type']}.json"
        assert examples.render_example(event) == path.read_text(encoding="utf-8")
    stream = {"type": "learning_event", "data": events[-1]}
    path = root / "tm.stream_event.v6/event.learning_event.json"
    assert examples.render_example(stream) == path.read_text(encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8")) == stream


def test_the_hint_example_matches_its_published_bytes():
    harness = svc.TmServiceTests()
    declared = harness._bound_course_block()
    declared["learning_ingest"] = {"schema": "tm.learning_event.v3"}
    request = harness._request(deeptutor=declared)
    event = examples._d167_hint_example(request)
    path = Path(__file__).resolve().parents[3] / (
        "contracts/examples/tm.learning_event.v3/event.hint_given_d167.json")
    assert examples.render_example(event) == path.read_text(encoding="utf-8")


@pytest.mark.parametrize("case,options", [
    ("teach_complete", dict(relation="teach", action="continue", current="kp-synthetic")),
    ("teach_partial_qa", dict(relation="teach", action="continue", current="kp-synthetic", mixed=True)),
    ("qa", dict(relation="qa", action="return", current="kp-synthetic-next")),
    ("off_syllabus", dict(relation="teach", action="off_syllabus", current="kp-synthetic")),
])
def test_focus_examples_match_bytes_through_accepted_arc_and_real_relay(case, options):
    harness = svc.TmServiceTests()
    declared = harness._bound_course_block()
    declared["learning_ingest"] = {"schema": "tm.learning_event.v3"}
    event = examples._turn_focus_example(harness._request(deeptutor=declared), **options)
    path = Path(__file__).resolve().parents[3] / (
        f"contracts/examples/tm.learning_event.v3/event.turn_focus_{case}.json")
    assert examples.render_example(event) == path.read_text(encoding="utf-8")
