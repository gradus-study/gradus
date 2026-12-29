# MIT-licensed project file (not derived from DeepTutor sources).
"""The chat engine switch is gone: startup refuses a value that asks for the deleted engine."""

from __future__ import annotations

from fastapi import FastAPI
import pytest

from deeptutor.api import main as api_main

VARIABLE = "DEEPTUTOR_CHAT_ENGINE"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["typescript-native", "typescript", ""])
async def test_startup_stops_when_the_environment_still_picks_another_engine(
    monkeypatch, value
) -> None:
    monkeypatch.setenv(VARIABLE, value)

    with pytest.raises(RuntimeError) as raised:
        async with api_main._application_lifespan(FastAPI()):
            pytest.fail("the application must not start")

    message = str(raised.value)
    assert f"{VARIABLE}={value!r} is retired" in message
    assert "Remove the variable" in message


@pytest.mark.parametrize("value", [None, "python", " Python "])
def test_the_python_loop_or_no_setting_passes_the_check(monkeypatch, value) -> None:
    if value is None:
        monkeypatch.delenv(VARIABLE, raising=False)
    else:
        monkeypatch.setenv(VARIABLE, value)

    assert api_main._reject_retired_chat_engine_setting() is None
