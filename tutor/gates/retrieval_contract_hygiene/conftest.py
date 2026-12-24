"""Fixtures of the retrieval contract gate, consumer side.

This directory is outside ``tests/`` because each gate has its own conftest; CI runs it in its own
pytest. Paths and helpers live in ``gate_support``.
"""

from __future__ import annotations

import importlib
import socket
from typing import Any, Iterator

import pytest

from gate_support import LOOPBACK, ROOT, model_backend, service_files  # noqa: F401  (fixtures)


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Any]]:
    """No test may reach a non-loopback host; the integration harness uses 127.0.0.1."""
    attempts: list[Any] = []
    real_connect = socket.socket.connect

    def guarded(self: Any, address: Any, *args: Any, **kwargs: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if str(host) not in LOOPBACK:
            attempts.append(host)
            raise OSError("non-loopback network blocked by the retrieval-contract gate")
        return real_connect(self, address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", guarded)
    yield attempts
    assert attempts == [], f"non-loopback network was attempted: {attempts!r}"


@pytest.fixture
def pipe():
    """A real ``teaching_pipe.Pipe`` whose runtime prompts point at the repo runtime."""
    tp = importlib.import_module("teaching_pipe")
    instance = tp.Pipe()
    instance.valves.runtime_dir = str(ROOT / "plugin" / "runtime")
    return instance
