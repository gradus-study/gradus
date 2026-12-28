from __future__ import annotations

import os
import threading
from collections.abc import Callable

import pytest


@pytest.fixture
def reset_ocr_service(monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """Reset OCR service process state and restore it after the test."""
    from deeptutor.services.ocr_incremental import service

    def release_leader() -> None:
        # Cleared directly, not through monkeypatch, so that teardown cannot restore a closed
        # descriptor for the next test to close again.
        leader_fd = service._leader_fd
        if leader_fd is not None:
            os.close(leader_fd)
            service._leader_fd = None

    def reset() -> None:
        release_leader()

        for name, value in {
            "_deleted_materials": None,
            "_bib_task": None,
            "_bib_inflight": None,
            "_queue": None,
            "_runner": service.UnconfiguredRunner(),
            "_ticker": None,
            "_state_dir": None,
            "_leader_fd": None,
            "_review": None,
            "_ledger": None,
            "_credentials": None,
            "_inflight": None,
            "_credentials_task": None,
            "_stop": threading.Event(),
        }.items():
            monkeypatch.setattr(service, name, value)

    reset()
    yield reset

    release_leader()
