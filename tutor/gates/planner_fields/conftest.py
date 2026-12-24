"""Path setup, network guard, pipe and HTTP fixtures for the frozen planner-fields gate.

This directory is outside ``tests/`` because each gate has its own conftest; CI runs it in its own pytest.
"""

from __future__ import annotations

import importlib
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "plugin", ROOT / "tests" / "support", ROOT / "tests" / "integration", ROOT / "tests" / "stubs"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "testserver"}


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch):
    attempts: list = []
    real_connect = socket.socket.connect

    def guarded(self, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else address
        if str(host) not in _LOOPBACK:
            attempts.append(host)
            raise OSError("non-loopback network blocked by the planner-fields gate")
        return real_connect(self, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield attempts
    assert attempts == [], f"non-loopback network was attempted: {attempts!r}"


@pytest.fixture
def pipe():
    """A real teaching_pipe.Pipe whose runtime prompts point at the repo runtime."""
    tp = importlib.import_module("teaching_pipe")
    p = tp.Pipe()
    p.valves.runtime_dir = str(ROOT / "plugin" / "runtime")
    return p


@pytest.fixture
def http():
    """The real tm service on the local stub backend (same harness as the provider contract tests)."""
    import test_tm_service as svc

    svc.TmServiceTests.setUpClass()
    case = svc.TmServiceTests("test_full_turn_streams_ordered_events_and_calls_real_pipe")
    case.setUp()
    try:
        yield case
    finally:
        case.tearDown()
        svc.TmServiceTests.tearDownClass()
