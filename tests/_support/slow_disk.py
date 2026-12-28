# MIT-licensed project file (not derived from DeepTutor sources).
"""A disk that does not answer until the test lets it."""

from __future__ import annotations

import asyncio
from pathlib import Path
import threading
from typing import Any

import pytest

from tests._support.timing import HANG_GUARD_S, eventually


class SlowDisk:
    """Hangs the reading of chosen files, each time one is read, and reads them for real after."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        #: The held files, in the order in which somebody began to read them.
        self.begun: list[Path] = []
        self._held: set[Path] = set()
        self._gates: list[threading.Event] = []
        self._lock = threading.Lock()
        self._answers = False
        read_text = Path.read_text

        def slow(path: Path, *args: Any, **kwargs: Any) -> str:
            if path in self._held:
                self._gate(path).wait(HANG_GUARD_S)
            return read_text(path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", slow)

    def _gate(self, path: Path) -> threading.Event:
        gate = threading.Event()
        with self._lock:
            self.begun.append(path)
            self._gates.append(gate)
            if self._answers:
                gate.set()
        return gate

    def hold(self, *paths: Path) -> None:
        """Let every reading of these files hang from now on."""
        for path in paths:
            # Indexing has read a parsed file already, and it is read again only when it is newer.
            path.touch()
            self._held.add(path)

    def answer(self, reading: int) -> None:
        """End one reading, by its place in ``begun``."""
        self._gates[reading].set()

    def answer_all(self) -> None:
        """End all of them, and hang none any more."""
        with self._lock:
            self._answers = True
            for gate in self._gates:
                gate.set()


async def only_one_catalog_worker() -> None:
    """Wait for the end of a thread that nobody awaits, and for what it handed to the loop."""

    def workers() -> int:
        return sum(thread.name == "book-catalog-worker" for thread in threading.enumerate())

    await eventually(lambda: workers() == 1)
    # The worker schedules its loop callback before exiting; yielding lets that
    # already-enqueued callback run before callers inspect the handed-off result.
    await asyncio.sleep(0)
