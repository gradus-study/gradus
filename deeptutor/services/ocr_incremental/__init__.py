"""Incremental OCR intake for DeepTutor.

An in-process wait queue that batches uploads for one minute from the
first enqueue, tracks a status per file and survives restarts through an
on-disk queue file.  Importing this package does not import ``modal`` and never
touches the network.

Logging: the package logger ``deeptutor.services.ocr_incremental`` emits INFO
by default (its key lines start with ``ocr_incremental: ``).  When no handler up the logger
chain would show an INFO record (a root logger or root handlers at WARNING), a package-level
stderr handler shows it; a record some other handler already shows is not printed twice.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import logging
import sys


class _FallbackHandler(logging.StreamHandler):
    """Shows a package record only when no ancestor handler would (no duplicate lines)."""

    def __init__(self) -> None:
        super().__init__(sys.stderr)  # replaced by the current sys.stderr at each emit
        self.setLevel(logging.INFO)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        if not _shown_elsewhere(logging.getLogger(record.name), record.levelno, self):
            self.stream = sys.stderr  # bound per record: a redirected or replaced stderr is followed
            super().emit(record)

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - logging API
        pass  # a closed stderr must never break the runner


def _shown_elsewhere(logger: logging.Logger, levelno: int, own: logging.Handler) -> bool:
    current: logging.Logger | None = logger
    while current is not None:
        for handler in current.handlers:
            if handler is not own and levelno >= handler.level:
                return True
        if not current.propagate:
            return False
        current = current.parent  # type: ignore[assignment]
    return False


def _configure_package_logger() -> None:
    package = logging.getLogger(__name__)
    if package.level == logging.NOTSET or package.level > logging.INFO:
        package.setLevel(logging.INFO)
    if not any(isinstance(h, _FallbackHandler) for h in package.handlers):
        package.addHandler(_FallbackHandler())


_configure_package_logger()
