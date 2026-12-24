# MIT-licensed project file (not derived from DeepTutor sources).
"""Skip JEV for a short time after it stopped answering.

Without this, every search waits for the full timeout again while JEV is down. Only faults count:
a timeout, a connection error or a 5xx status. Any other answer, 429 and 4xx included, shows that JEV
is reachable. One fault alone changes nothing; the second in a row starts the pause. When the pause
is over, one request tests JEV while the others are still skipped.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
import threading
import time

logger = logging.getLogger(__name__)

COOLDOWN_SECONDS = 60.0
#: Faults in a row, each at most ``COOLDOWN_SECONDS`` after the one before.
FAULTS_TO_START = 2


@dataclass(frozen=True, slots=True, eq=False)
class Ticket:
    """Permission to send one request; it reports the result of each attempt to its cooldown."""

    cooldown: JevCooldown
    #: This request finds out whether JEV answers again.
    test: bool


class JevCooldown:
    """Shared by all requests of the process.

    Callers run on several event loops and threads, so a plain lock guards the state. It is held
    only for a few assignments and never across an ``await``.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._faults = 0
        self._last_fault = 0.0
        self._until: float | None = None
        self._test: Ticket | None = None

    def admit(self) -> Ticket | None:
        """Permission for one request, or ``None`` when it must be skipped.

        Every attempt of the request must end in ``answered``, ``faulted`` or ``dropped``.
        """
        with self._lock:
            if self._until is None:
                return Ticket(self, test=False)
            if self._test is not None or self._clock() < self._until:
                return None
            self._test = Ticket(self, test=True)
            return self._test

    def answered(self) -> None:
        """JEV sent a response that is not a server error, to whichever request."""
        with self._lock:
            ended = self._until is not None
            self._faults = 0
            self._until = None
            self._test = None
        if ended:
            logger.info("jev_cooldown_ended")

    def faulted(self, ticket: Ticket, kind: str) -> None:
        """An attempt timed out, lost its connection or got a 5xx status."""
        with self._lock:
            now = self._clock()
            if self._until is not None:
                if ticket is not self._test:
                    return  # sent before the pause began: it must not make the pause longer
                self._test = None
            else:
                recent = now - self._last_fault <= COOLDOWN_SECONDS
                self._faults = self._faults + 1 if recent else 1
                self._last_fault = now
                if self._faults < FAULTS_TO_START:
                    return
            self._faults = 0
            self._until = now + COOLDOWN_SECONDS
        logger.warning(
            "jev_cooldown_started fault=%s seconds=%d: JEV requests are skipped until then",
            kind,
            COOLDOWN_SECONDS,
        )

    def dropped(self, ticket: Ticket) -> None:
        """An attempt ended without telling anything about JEV, for example by cancellation."""
        with self._lock:
            if ticket is self._test:
                self._test = None


_SHARED: dict[str, JevCooldown] = {}
_SHARED_LOCK = threading.Lock()


def shared_cooldown(url: str) -> JevCooldown:
    """The one cooldown of this process for a JEV endpoint."""
    with _SHARED_LOCK:
        return _SHARED.setdefault(str(url), JevCooldown())


__all__ = ["COOLDOWN_SECONDS", "FAULTS_TO_START", "JevCooldown", "Ticket", "shared_cooldown"]
