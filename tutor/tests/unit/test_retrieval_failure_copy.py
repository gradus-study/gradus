"""Retrieval failures are logged; both errors and empty results let the turn continue."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import teaching_pipe

ROOT = Path(__file__).resolve().parents[2]


class _RecordingJournal:
    """Keep the real ``Pipe._log`` signature in the loop; only the sink is replaced."""

    def __init__(self, records: list[tuple]) -> None:
        self.records = records

    def log(self, level: str, code: str, **kv) -> None:
        self.records.append((level, code, kv))


def _pipe(logs: list[tuple] | None = None) -> teaching_pipe.Pipe:
    pipe = teaching_pipe.Pipe()
    pipe.valves.runtime_dir = str(ROOT / "plugin" / "runtime")
    pipe._journal = _RecordingJournal([] if logs is None else logs)
    return pipe


def _bridge_retrieve(pipe: teaching_pipe.Pipe, contract, *, error_code: str | None):
    class Flow:
        last_spec = None

        async def retrieve(self, query):
            del query
            return SimpleNamespace(
                sources=[],
                items=[],
                note=(
                    f"检索桥接失败 retrieval_error:{error_code} → KB 无命中 → 按来源纪律拒答"
                    if error_code
                    else "KB 无命中 → 按来源纪律拒答"
                ),
                error_code=error_code,
            )

    pipe._bridge_flow = lambda emitter: Flow()
    return asyncio.run(
        pipe._bridge_retrieve("q", None, contract)
    )


def test_bridge_error_is_logged_and_the_turn_continues() -> None:
    logs: list[tuple] = []
    pipe = _pipe(logs)
    contract: dict = {}

    sources, _note = _bridge_retrieve(pipe, contract, error_code="user_forbidden")

    assert contract["_retrieval_error"] == "user_forbidden"
    assert (
        "warning",
        "retrieval_bridge_failed",
        {"error_code": "user_forbidden", "sources": 0},
    ) in logs
    assert not hasattr(pipe, "_retrieval_failure_reply")


def test_successful_retrieval_without_sources_clears_stale_error() -> None:
    pipe = _pipe()
    contract: dict = {"_retrieval_error": "stale_code"}

    sources, _note = _bridge_retrieve(pipe, contract, error_code=None)

    assert sources == []
    assert "_retrieval_error" not in contract
