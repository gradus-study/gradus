"""The planner runs for every teaching turn, whatever the course."""

from __future__ import annotations

import course_harness as H


def _bound(course_id: str, canonical: str = "线性代数"):
    return H.deeptutor_block(H.course_block("bound", course_id=course_id, canonical_name=canonical,
                                            discipline="math"), snapshot=True)


def test_service_bound_pending_and_absent_each_call_the_planner_once(make_rig):
    counts = {}
    for name, deeptutor in (
        ("bound", _bound("crs-p302-g19")),
        ("pending", H.deeptutor_block(H.course_block("pending"))),
        ("absent", "absent"),
    ):
        rig = make_rig(name)
        with H.ServiceClient(rig) as client:
            events = client.turn(content=H.UNBOUND_TEXT, tm_params=None, deeptutor=deeptutor)
        assert "error" not in H.event_types(events), (name, H.event_types(events))
        counts[name] = (len(rig.backend.planner_requests()), len(rig.backend.writer_requests()))
    assert set(counts.values()) == {(1, 1)}, counts
