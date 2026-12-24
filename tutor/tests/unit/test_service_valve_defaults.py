"""Service-mode valve defaults that carry privacy or contract weight."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

VALVES = Path(__file__).resolve().parents[2] / "service" / "tm_service" / "valves.json"


def test_service_default_does_not_stream_debug_status_lines() -> None:
    """debug=false: the action and evidence-digest status lines (user-id prefixed) do not reach DeepTutor."""
    assert json.loads(VALVES.read_text(encoding="utf-8"))["debug"] is False


@pytest.mark.parametrize("legacy_value", [True, False])
def test_removed_citation_valve_is_ignored_on_service_load(tmp_path, legacy_value) -> None:
    import teaching_pipe

    from service.tm_service.config import ServiceConfig

    stored = json.loads(VALVES.read_text(encoding="utf-8"))
    stored.update(cite_position_check=legacy_value, debug=False)
    path = tmp_path / "valves.json"
    path.write_text(json.dumps(stored), encoding="utf-8")
    config = ServiceConfig.from_env({
        "TM_SERVICE_TOKEN": "synthetic-token", "TM_VALVES_PATH": str(path),
    })
    pipe = teaching_pipe.Pipe(valves=config.load_valves())
    assert pipe.valves.debug is False
    assert not hasattr(pipe.valves, "cite_position_check")
    assert "cite_position_check" not in pipe.valves.model_dump()
