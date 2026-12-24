"""The notices of a tool are written in the language of its conversation."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from deeptutor.core.tool_protocol import ToolResult
from deeptutor.runtime.agentic.tool_dispatch import execute_tool_call
from deeptutor.runtime.stream_bus import StreamBus
from deeptutor.services import i18n
from deeptutor.services.public_errors import failed_tool_result


@pytest.fixture(autouse=True)
def _chinese_interface(monkeypatch) -> None:
    monkeypatch.setattr(
        "deeptutor.services.settings.interface_settings.get_ui_language",
        lambda default="en": "zh",
    )


async def _call(registry: Any, language: str | None) -> str:
    outcome = await execute_tool_call(
        registry=registry,
        tool_name="read_file",
        tool_args={},
        stream=StreamBus(),
        source="chat",
        stage="responding",
        retrieve_meta=None,
        language=language,
    )
    return outcome["public_result"]["content"]


class _Failing:
    """Returns or raises its failure once ``parties`` calls are under way."""

    def __init__(self, raises: bool, parties: int = 1) -> None:
        self.raises = raises
        self.barrier = asyncio.Barrier(parties)

    async def execute(self, _name: str, **_kwargs: Any) -> ToolResult:
        await self.barrier.wait()
        if self.raises:
            raise RuntimeError("x")
        return failed_tool_result(RuntimeError("x"), tool="read_file")


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_a_failure_is_told_in_the_language_of_the_conversation(raises) -> None:
    before = i18n.t("turn.failed")
    assert "(Reference: " in await _call(_Failing(raises), "en")
    assert "（编号：" in await _call(_Failing(raises), "zh")
    assert i18n.t("turn.failed") == before


@pytest.mark.asyncio
@pytest.mark.parametrize("raises", [False, True])
async def test_calls_at_the_same_time_keep_their_own_language(raises) -> None:
    registry = _Failing(raises, parties=4)
    texts = await asyncio.gather(*(_call(registry, code) for code in ("en", "zh", "en", "zh")))
    assert ["(Reference: " in text for text in texts] == [True, False, True, False]
    assert ["（编号：" in text for text in texts] == [False, True, False, True]
