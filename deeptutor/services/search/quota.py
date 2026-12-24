"""Free search quotas: this month's use, and pauses after a refusal or repeated faults.

The month's numbers are kept in one file for the whole deployment, so they survive a restart, and
in memory, so the limit holds while the file cannot be read or written.
Pauses last at most hours and stay in memory. Everything here blocks (file lock, disk): call it
from a worker thread, never from the event loop.
"""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import math
import os
from pathlib import Path
import threading
import time
from typing import Any

from deeptutor.services.file_io import atomic_write_json, shared_path_lock

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Quota:
    """What a provider gives for free each month, in its own unit."""

    unit: str
    #: Environment variable that replaces ``default_limit``.
    limit_env: str
    #: A little below the free amount, for searches that are running when the limit is met.
    default_limit: float
    #: Counted when the provider may have charged but did not say how much.
    assumed_cost: float

    def limit(self) -> float:
        raw = os.environ.get(self.limit_env, "").strip()
        if not raw:
            return self.default_limit
        try:
            value = float(raw)
        except ValueError:
            value = math.nan
        if not math.isfinite(value) or value < 0:
            logger.warning("%s is not a valid amount; the default is used", self.limit_env)
            return self.default_limit
        return value


#: Free each month: $10 at Exa and 1,000 credits at Tavily, where a basic search costs one credit.
QUOTAS = {
    "exa": Quota("usd", "GRADUS_EXA_MONTHLY_USD", 9.5, 0.004),
    "tavily": Quota("credits", "GRADUS_TAVILY_MONTHLY_CREDITS", 990.0, 1.0),
}
_MONTHS_KEPT = 12

#: Tavily reports a used-up plan as 432 or 433.
_QUOTA_STATUSES = frozenset({402, 432, 433})
_KEY_STATUSES = frozenset({401, 403})
QUOTA_PAUSE_SECONDS = 6 * 3600.0
KEY_PAUSE_SECONDS = 600.0
RATE_PAUSE_SECONDS = 60.0
FAULT_PAUSE_SECONDS = 60.0
#: Timeouts, connection errors and 5xx replies in a row before a pause.
FAULTS_TO_PAUSE = 2


def usage_file() -> Path:
    from deeptutor.multi_user.paths import SYSTEM_ROOT

    return SYSTEM_ROOT / "search_usage.json"


def current_month() -> str:
    """Exa renews its credit on the first day of the month; Tavily names no day. UTC is assumed."""
    return datetime.now(timezone.utc).strftime("%Y-%m")


_Row = tuple[int, float]
#: What this process knows of the current month, by file, month and provider.
_REMEMBERED: dict[tuple[Path, str, str], _Row] = {}
_COUNTING = threading.Lock()


def _larger(first: _Row, second: _Row) -> _Row:
    return max(first[0], second[0]), max(first[1], second[1])


class MonthlyUsage:
    """Requests of each provider and what they used of its quota, by month."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _load(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            months = data["months"]
            if not isinstance(months, dict):
                raise TypeError
            return months
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("search_usage_unreadable: only the use since the last start is known")
            return {}

    @staticmethod
    def _entry(months: dict[str, Any], month_name: str, provider: str) -> _Row:
        month = months.get(month_name)
        row = month.get(provider) if isinstance(month, dict) else None
        if not isinstance(row, dict):
            return 0, 0.0
        try:
            requests, used = int(row.get("requests", 0)), float(row.get("used", 0.0))
        except (TypeError, ValueError, OverflowError):
            return 0, 0.0
        return (requests, used) if math.isfinite(used) else (0, 0.0)

    def _known(self, months: dict[str, Any], month_name: str, provider: str) -> _Row:
        """The larger of the file and the memory: either may have missed some searches."""
        remembered = _REMEMBERED.get((self._path, month_name, provider), (0, 0.0))
        return _larger(self._entry(months, month_name, provider), remembered)

    def this_month(self, provider: str) -> _Row:
        """``(requests, used)``. Reads need no lock: the file is replaced as a whole."""
        return self._known(self._load(), current_month(), provider)

    def add(self, provider: str, cost: float) -> None:
        """Count one search. Raises ``OSError`` if only the memory could be updated."""
        month_name = current_month()
        key = (self._path, month_name, provider)
        with _COUNTING:
            # The memory comes first: the lock and the file may both fail.
            requests, used = self._known(self._load(), month_name, provider)
            total = requests + 1, round(used + cost, 6)
            for old in [entry for entry in _REMEMBERED if entry[1] != month_name]:
                del _REMEMBERED[old]
            _REMEMBERED[key] = total
            with shared_path_lock(self._path):
                months = self._load()
                # Another process may have written since the first look.
                requests, used = self._entry(months, month_name, provider)
                total = _larger(total, (requests + 1, round(used + cost, 6)))
                _REMEMBERED[key] = total
                month = months.get(month_name)
                if not isinstance(month, dict):
                    month = months[month_name] = {}
                month[provider] = {"requests": total[0], "used": total[1]}
                kept = {name: months[name] for name in sorted(months)[-_MONTHS_KEPT:]}
                atomic_write_json(self._path, {"version": 1, "months": kept})


class Pauses:
    """Providers that are skipped for a while. Shared by all threads of the process."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._until: dict[str, float] = {}
        self._faults: dict[str, int] = {}

    def active(self, provider: str) -> bool:
        with self._lock:
            return self._clock() < self._until.get(provider, -math.inf)

    def answered(self, provider: str) -> None:
        with self._lock:
            self._faults.pop(provider, None)

    def failed(self, provider: str, status: int | None) -> None:
        """``status`` is the HTTP status, or ``None`` for a timeout or a lost connection."""
        seconds = 0.0
        if status in _QUOTA_STATUSES:
            seconds = QUOTA_PAUSE_SECONDS
        elif status in _KEY_STATUSES:
            seconds = KEY_PAUSE_SECONDS
        elif status == 429:
            seconds = RATE_PAUSE_SECONDS
        with self._lock:
            if status is None or status >= 500:
                # Kept after the pause: one more fault then starts the next one at once.
                self._faults[provider] = self._faults.get(provider, 0) + 1
                if self._faults[provider] >= FAULTS_TO_PAUSE:
                    seconds = FAULT_PAUSE_SECONDS
            if not seconds:
                return
            now = self._clock()
            started = now >= self._until.get(provider, -math.inf)
            self._until[provider] = max(self._until.get(provider, -math.inf), now + seconds)
        if started:
            logger.warning(
                "search_provider_paused provider=%s cause=%s seconds=%d",
                provider,
                status or "no_answer",
                seconds,
            )


PAUSES = Pauses()


def used_up(provider: str) -> bool:
    return MonthlyUsage(usage_file()).this_month(provider)[1] >= QUOTAS[provider].limit()


def record(provider: str, cost: float | None) -> None:
    """Count one search. A failed write must not cost the student the result."""
    try:
        MonthlyUsage(usage_file()).add(
            provider, QUOTAS[provider].assumed_cost if cost is None else cost
        )
    except OSError as exc:
        logger.error("search_usage_not_saved provider=%s type=%s", provider, type(exc).__name__)


__all__ = [
    "MonthlyUsage",
    "PAUSES",
    "Pauses",
    "QUOTAS",
    "Quota",
    "current_month",
    "record",
    "usage_file",
    "used_up",
]
