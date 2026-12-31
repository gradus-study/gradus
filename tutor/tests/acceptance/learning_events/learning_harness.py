"""Helpers for the structured teaching event tests: wire builders, schema checks, a scripted pipe.

The service rig, loopback model/JEV stub and wire helpers come from the course-context harness. A scripted
pipe stands in for ``teaching_pipe.Pipe`` where a test needs exact emitter events.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, Dict, Iterable, List, Sequence, Tuple

_HERE = Path(__file__).resolve().parent
_COURSE_CONTEXT = _HERE.parent / "course_context"
ROOT = _HERE.parents[2]
for _p in (str(_COURSE_CONTEXT), str(ROOT / "tests" / "support"), str(ROOT / "plugin")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from contracts_helpers import CONTRACTS, errors  # noqa: E402
import course_harness as H  # noqa: E402

import teaching_pipe  # noqa: E402

LEARNING_SCHEMA = CONTRACTS / "tm.learning_event.v5.json"
STREAM_SCHEMA = CONTRACTS / "tm.stream_event.v10.json"
SERVICE_VALVES = ROOT / "service" / "tm_service" / "valves.json"

DECLARATION = {"schema": "tm.learning_event.v5"}

# A move event as the teaching pipe hands it to the service (before the relay adds identity fields).
PIPE_MOVE_EVENT: Dict[str, Any] = {
    "event_type": "move_executed",
    "phase": "performance",
    "move": "think_aloud_demo",
    "payload": {"kind": "worked_example", "source": "jev"},
}


def ingest_block(course: Any = None, *, snapshot: bool = False, declared: bool = True,
                 superseded: str = "") -> Dict[str, Any]:
    """metadata.deeptutor for a request that declares (or not) the learning_event receiver."""
    block = H.deeptutor_block(course, snapshot=snapshot, superseded=superseded)
    if declared:
        block["learning_ingest"] = dict(DECLARATION)
    return block


def run(rig: H.Rig, **kwargs: Any) -> List[Dict[str, Any]]:
    """One turn through the service HTTP client; returns the parsed NDJSON lines."""
    with H.ServiceClient(rig) as client:
        return client.turn(**kwargs)


def learning_events(events: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [e for e in events if e.get("type") == "learning_event"]


def error_codes(events: Iterable[Dict[str, Any]]) -> List[str]:
    return [str(e["data"].get("code", "")) for e in events if e.get("type") == "error"]


def schema_errors(path: Path, role: str, instance: Any) -> List[str]:
    return errors(path, role, instance)


def null_paths(node: Any, prefix: str = "") -> List[str]:
    """Dotted paths of every None value inside a JSON-like structure."""
    found: List[str] = []
    if node is None:
        return [prefix or "<root>"]
    if isinstance(node, dict):
        for key, value in node.items():
            found.extend(null_paths(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found.extend(null_paths(value, f"{prefix}[{index}]"))
    return found


def install_scripted_pipe(monkeypatch: Any, script: Sequence[Tuple[str, Any]]) -> None:
    """Replace teaching_pipe.Pipe with a pipe that replays ``script`` through the service's emitter.

    Steps: ("event", data) emits a learning_event with the raw pipe data; ("text", s) yields a content chunk;
    ("raise", exc) raises from the pipe.
    """

    class ScriptedPipe:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def pipe(self, body: Any, __user__: Any = None, __metadata__: Any = None,
                       __request__: Any = None, __event_emitter__: Any = None) -> Any:
            for kind, value in script:
                if kind == "event":
                    await __event_emitter__({"type": "learning_event", "data": dict(value)})
                elif kind == "text":
                    yield value
                elif kind == "raise":
                    raise value
                else:  # pragma: no cover - harness misuse
                    raise AssertionError(f"unknown script step {kind!r}")

    monkeypatch.setattr(teaching_pipe, "Pipe", ScriptedPipe)


def service_valves() -> Dict[str, Any]:
    return dict(json.loads(SERVICE_VALVES.read_text(encoding="utf-8")))
