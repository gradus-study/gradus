"""Shared fixtures for the structured teaching event acceptance tests (offline, loopback only)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, Callable, List

import pytest

_HERE = Path(__file__).resolve().parent
_COURSE_CONTEXT = _HERE.parent / "course_context"
for _p in (str(_HERE), str(_COURSE_CONTEXT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import course_harness as H  # noqa: E402


@pytest.fixture(autouse=True)
def _loopback_only(monkeypatch: pytest.MonkeyPatch) -> Any:
    attempts = H.guard_sockets(monkeypatch)
    yield attempts
    assert attempts == [], f"non-loopback network was attempted: {attempts!r}"


@pytest.fixture
def stub_factory() -> Any:
    started: List[H.StubBackend] = []

    def make(**kwargs: Any) -> H.StubBackend:
        backend = H.StubBackend(**kwargs).start()
        started.append(backend)
        return backend

    yield make
    for backend in started:
        backend.stop()


@pytest.fixture
def make_rig(tmp_path: Path, stub_factory: Callable[..., H.StubBackend]) -> Callable[..., H.Rig]:
    def make(name: str = "rig", *, discipline: str = "cs",
             valves: Any = None) -> H.Rig:
        backend = stub_factory(discipline=discipline)
        return H.Rig(tmp_path / name, backend=backend, valves=valves)

    return make
