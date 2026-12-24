from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
import pytest

from deeptutor.api import main as api_main


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [None, "startup", "shutdown", "request"])
async def test_watchdog_lifespan_always_stops_thread(monkeypatch, failure):
    @asynccontextmanager
    async def inner(app):
        assert app.state.loop_lag_watchdog._thread.is_alive()
        if failure == "startup":
            raise RuntimeError("startup")
        yield
        if failure == "shutdown":
            raise RuntimeError("shutdown")

    monkeypatch.setattr(api_main, "_application_lifespan", inner)
    app = FastAPI()
    try:
        async with api_main.lifespan(app):
            assert app.state.loop_lag_watchdog._thread.is_alive()
            if failure == "request":
                raise RuntimeError("request")
    except RuntimeError as exc:
        assert str(exc) == failure
    assert not app.state.loop_lag_watchdog._thread.is_alive()
