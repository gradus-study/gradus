"""Shared path setup, network guard and Pipe fixture for the writer-structure acceptance tests."""

from __future__ import annotations

import importlib
import socket
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLUGIN = ROOT / "plugin"
RUNTIME = PLUGIN / "runtime"
PROMPTS = RUNTIME / "prompts"
for _p in (str(ROOT), str(PLUGIN)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    attempts: list = []

    def _blocked(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("network blocked by this gate")

    monkeypatch.setattr(socket.socket, "connect", _blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    monkeypatch.setattr(socket, "getaddrinfo", _blocked)
    yield attempts
    assert attempts == [], f"real network was attempted: {attempts!r}"


@pytest.fixture
def pipe():
    """A real teaching_pipe.Pipe whose runtime prompts point at the repo (not /app)."""
    tp = importlib.import_module("teaching_pipe")
    p = tp.Pipe()
    p.valves.runtime_dir = str(RUNTIME)
    return p
