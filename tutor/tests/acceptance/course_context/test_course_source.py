"""Course and discipline source in service mode (metadata.deeptutor.course; tm_params.course is ignored)."""

from __future__ import annotations

import pytest

import course_harness as H


def _bound(**fields):
    return H.course_block("bound", **fields)


def test_bound_course_shows_canonical_name_and_never_the_id(make_rig):
    rig = make_rig()
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params=None,
                             deeptutor=H.deeptutor_block(_bound(), snapshot=True))
    assert H.event_types(events)[-1] == "done"
    assert "error" not in H.event_types(events)
    line = H.course_line(events)
    assert line.startswith("② 课程=线性代数"), f"course line was {line!r}"
    assert H.CID_LINEAR not in "\n".join(H.status_lines(events))


@pytest.mark.parametrize("case", ["pending", "declined", "none", "missing_block", "missing_course_key"])
def test_non_bound_or_missing_course_is_none(make_rig, case):
    rig = make_rig()
    deeptutor = {
        "pending": H.deeptutor_block(H.course_block("pending")),
        "declined": H.deeptutor_block(H.course_block("declined")),
        "none": H.deeptutor_block(H.course_block("none")),
        "missing_block": "absent",
        "missing_course_key": H.deeptutor_block(None, snapshot=True),
    }[case]
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params={"course": H.LESSON_COURSE},
                             deeptutor=deeptutor)
    assert H.event_types(events)[-1] == "done"
    assert H.course_line(events).startswith("② 课程=—"), H.course_line(events)
    model_blob = H.request_text(rig.backend.model_requests())
    for marker in H.STALE_COURSE_MARKERS:
        assert marker not in model_blob, f"stale lesson course marker {marker!r} reached the model with course None"


def test_tm_params_course_is_ignored_when_course_is_bound(make_rig):
    rig = make_rig()
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.DEFAULT_TEXT, tm_params={"course": H.LESSON_COURSE},
                             deeptutor=H.deeptutor_block(_bound(), snapshot=True))
    line = H.course_line(events)
    assert line.startswith("② 课程=线性代数"), line
    assert "课程=数学" not in line


def test_bound_discipline_comes_from_block_not_kev(make_rig):
    rig = make_rig(discipline="cs")
    course = _bound(discipline="physics")
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params=None,
                             deeptutor=H.deeptutor_block(course, snapshot=True))
    line = H.discipline_line(events)
    assert line.startswith("① 选科 → physics"), line
    assert rig.backend.discipline_questions() == [], "kev discipline question asked for a bound course"


def test_discipline_sub_is_taken_from_the_block(make_rig):
    rig = make_rig()
    course = _bound(canonical_name="临床医学概论", course_id="crs-p302-clin", discipline="medical",
                    discipline_sub="clinical")
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params=None,
                             deeptutor=H.deeptutor_block(course, snapshot=True))
    line = H.discipline_line(events)
    assert line.startswith("① 选科 → medical"), line
    assert "clinical" in line, f"discipline_sub missing from {line!r}"


def test_empty_discipline_in_block_falls_back_to_kev(make_rig):
    rig = make_rig(discipline="cs")
    course = _bound(discipline="")
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params=None,
                             deeptutor=H.deeptutor_block(course, snapshot=True))
    assert H.course_line(events).startswith("② 课程=线性代数"), H.course_line(events)
    line = H.discipline_line(events)
    assert line.startswith("① 选科 → cs"), line
    assert rig.backend.discipline_questions(), "kev discipline question was not asked for discipline ''"


def test_pending_course_uses_kev_discipline(make_rig):
    """Regression guard: already true at eedc08b (non-bound course, kev discipline). Must stay true."""
    rig = make_rig(discipline="cs")
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.UNBOUND_TEXT, tm_params=None,
                             deeptutor=H.deeptutor_block(H.course_block("pending")))
    line = H.discipline_line(events)
    assert line.startswith("① 选科 → cs"), line
    assert rig.backend.discipline_questions(), "kev discipline question was not asked for a pending course"


def test_course_resolution_makes_no_jev_call(make_rig):
    """The JEV "course" question is never asked."""
    rig = make_rig()
    with H.ServiceClient(rig) as client:
        client.turn(turn_id="g02b-pending", content=H.UNBOUND_TEXT, tm_params=None,
                    deeptutor=H.deeptutor_block(H.course_block("pending")))
        client.turn(turn_id="g02b-bound", content=H.UNBOUND_TEXT, tm_params=None,
                    deeptutor=H.deeptutor_block(_bound(), snapshot=True))
    asked = [key for req in rig.backend.judge_requests() for key in (req["body"].get("questions") or {})]
    assert "course" not in asked, f"JEV course question asked in service mode: {asked}"
