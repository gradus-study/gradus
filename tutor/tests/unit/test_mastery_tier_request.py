"""Retired fields in open v4 metadata are discarded at the edge."""

from __future__ import annotations

from service.tm_service.app import _RequestMetadata
from service.tm_service.schemas import TurnRequest


def _request(tier):
    return TurnRequest.model_validate({
        "schema_version": "tm.turn_request.v6", "attachments": [], "earlier_turns": [],
        "session_id": "session-1",
        "turn_id": "turn-1",
        "user": {"id": "user-1"},
        "messages": [{"role": "user", "content": "这道题怎么做"}],
        "style_card": {"description": "", "example": ""},
        "metadata": {
            "explanation_prefs": {"secret": "old"},
            "about_me": {"secret": "old"},
            "mastery_tier": tier,
            "deeptutor": {"course_id": "course-1"},
        },
    })


def test_declared_mastery_tier_is_dropped_at_the_edge() -> None:
    """The tier is a teaching conclusion from academic affairs; the explanation side does not read it."""
    request = _request("high")
    metadata = _RequestMetadata.of(request)
    assert "mastery_tier" not in metadata
    assert "explanation_prefs" not in metadata
    assert "about_me" not in metadata
    assert metadata["deeptutor"] == {"course_id": "course-1"}


def test_missing_mastery_tier_stays_absent() -> None:
    metadata = _RequestMetadata.of(_request(None))
    assert "mastery_tier" not in metadata
