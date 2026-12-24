from __future__ import annotations

import asyncio
import logging
import threading
from unittest.mock import Mock

import pytest

from deeptutor.runtime.loop_lag_watchdog import LoopLagWatchdog


def test_watchdog_threshold_rate_limit_and_recovery(caplog) -> None:
    now = [0.0]
    loop = Mock()
    watchdog = LoopLagWatchdog(loop, clock=lambda: now[0])
    with caplog.at_level(logging.WARNING):
        now[0] = 5.0
        watchdog._check()
        assert not caplog.records
        now[0] = 5.1
        watchdog._check()
        assert len(caplog.records) == 1
        now[0] = 65.0
        watchdog._check()
        assert len(caplog.records) == 1
        now[0] = 65.2
        watchdog._check()
        assert len(caplog.records) == 2
        watchdog._heartbeat()
        now[0] = 66.0
        watchdog._check()
        assert len(caplog.records) == 2
    assert "Thread " in caplog.records[0].message
    assert "test_watchdog_threshold_rate_limit_and_recovery" in caplog.records[0].message
    assert loop.call_soon_threadsafe.call_count == 2


@pytest.mark.asyncio
async def test_watchdog_dumps_while_loop_is_blocked_and_stops() -> None:
    dumped = threading.Event()
    records = []

    class SignalDump(logging.Handler):
        def emit(self, record):
            if record.msg.startswith("Event loop lag"):
                records.append(record)
                dumped.set()

    logger = logging.getLogger("deeptutor.runtime.loop_lag_watchdog")
    handler = SignalDump()
    logger.addHandler(handler)
    watchdog = LoopLagWatchdog(asyncio.get_running_loop(), dump_seconds=0.03, interval_seconds=0.01)
    watchdog.start()
    try:
        # Waiting on the thread Event deliberately blocks asyncio. The dump
        # must arrive before the loop gets a chance to process its heartbeat.
        assert dumped.wait(2.0)
        assert len(records) == 1
        await asyncio.sleep(0.03)
    finally:
        watchdog.stop()
        logger.removeHandler(handler)
    assert not watchdog._thread.is_alive()


@pytest.mark.parametrize("value,expected", [("2.5", 2.5), ("bad", 5), ("nan", 5), ("0", 5)])
def test_watchdog_environment_threshold(monkeypatch, value, expected) -> None:
    monkeypatch.setenv("GRADUS_LOOP_LAG_DUMP_SECONDS", value)
    assert LoopLagWatchdog(Mock()).dump_seconds == expected
