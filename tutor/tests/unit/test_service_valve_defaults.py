"""Service-mode valve defaults that carry privacy or contract weight."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError
import pytest

VALVES = Path(__file__).resolve().parents[2] / "service" / "tm_service" / "valves.json"


def test_service_default_does_not_stream_debug_status_lines() -> None:
    """debug=false: the action and evidence-digest status lines (user-id prefixed) do not reach DeepTutor."""
    assert json.loads(VALVES.read_text(encoding="utf-8"))["debug"] is False


def test_unknown_valve_is_rejected() -> None:
    import teaching_pipe

    stored = json.loads(VALVES.read_text(encoding="utf-8"))
    stored.update(cite_position_check=True, debug=False)
    with pytest.raises(ValidationError, match="cite_position_check"):
        teaching_pipe.Pipe.Valves.model_validate(stored)
