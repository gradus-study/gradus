"""Invariants: harness smoke."""

from __future__ import annotations


import course_harness as H


def test_harness_smoke_service_turn_completes(make_rig):
    rig = make_rig()
    with H.ServiceClient(rig) as client:
        events = client.turn(content=H.DEFAULT_TEXT, tm_params={"course": H.LESSON_COURSE})
    assert H.event_types(events)[-1] == "done"
    assert "error" not in H.event_types(events), H.event_types(events)
    assert H.content_text(events)
