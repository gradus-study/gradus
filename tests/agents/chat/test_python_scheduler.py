"""The Python scheduler ends a turn whose later round failed without quoting it."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from deeptutor.agents.loop.python_scheduler import run_loop


@pytest.mark.asyncio
@pytest.mark.parametrize(("language", "words"), [("zh", "请重试"), ("en", "try again")])
async def test_the_notice_of_a_failed_round_names_only_its_kind(language, words) -> None:
    finished: list[dict[str, Any]] = []

    class Host:
        pipeline = SimpleNamespace(language=language)

        async def invoke(self, operation: str, args: dict, _state: dict) -> Any:
            if operation == "call_round" and args["first"]:
                return {"hasTools": True}
            if operation == "call_round":
                raise RuntimeError("500 for http://10.0.0.7:8900 while opening /srv/app/data")
            if operation == "forced_finish":
                finished.append(args)
                return {"extraRounds": 1}
            return _Quiet()

    class _Quiet(dict):
        def __missing__(self, _key: str) -> bool:
            return False

    config = {"explorationBudget": 5, "settlementBudget": 1}
    await run_loop(Host(), config)
    assert [args["reason"] for args in finished] == ["error"]
    error = finished[0]["error"]
    assert words in error.lower()
    assert "10.0.0.7" not in error and "/srv/" not in error
