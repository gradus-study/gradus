"""Tests for the tm-service upstream-only turn deadline."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio

import pytest

from deeptutor.adapters.tm_service.client import TmServiceClient
from deeptutor.adapters.tm_service.config import TmServiceSettings
from deeptutor.adapters.tm_service.errors import TmServiceError
from tests._support.timing import eventually
from tests.adapters.tm_service_stub import SYNTHETIC_TOKEN, TmServiceStub


class _DelayedAwaitable:
    def __init__(self, delay: float, result: str = "ready") -> None:
        self._delay = delay
        self._result = result

    def __await__(self):
        async def resolve() -> str:
            if self._delay > 0.1:
                await asyncio.Future()
            else:
                await asyncio.sleep(0)
            return self._result

        return resolve().__await__()


@pytest.mark.asyncio
async def test_budget_accumulates_only_awaited_upstream_time() -> None:
    from deeptutor.adapters.tm_service.budget import UpstreamWaitBudget

    budget = UpstreamWaitBudget(0.5)

    assert await budget.await_upstream(_DelayedAwaitable(0.02)) == "ready"
    assert await budget.await_upstream(_DelayedAwaitable(0.02)) == "ready"
    with pytest.raises(TimeoutError):
        await budget.await_upstream(_DelayedAwaitable(30))


def _settings(stub: TmServiceStub, *, turn_timeout: float, read_timeout: float) -> TmServiceSettings:
    return TmServiceSettings(
        url=stub.url,
        token=SYNTHETIC_TOKEN,
        connect_timeout_seconds=1.0,
        read_timeout_seconds=read_timeout,
        turn_timeout_seconds=turn_timeout,
    )


def _payload(mode: str) -> dict[str, object]:
    return {
        "session_id": "budget-session",
        "turn_id": "budget-turn",
        "user": {"id": "budget-user", "role": "student", "email": ""},
        "messages": [{"role": "user", "content": "hello"}],
        "metadata": {"tm_params": {"stub_mode": mode}},
        "knowledge_bases": [],
    }


@pytest.mark.asyncio
async def test_slow_consumer_does_not_consume_upstream_budget() -> None:
    with TmServiceStub() as stub:
        client = TmServiceClient(
            _settings(stub, turn_timeout=1.0, read_timeout=2.0)
        )
        events: list[dict[str, object]] = []
        release_consumer = asyncio.Event()

        async def release_after_upstream_finishes() -> None:
            await eventually(lambda: bool(stub.snapshot()) and stub.snapshot()[0].completed)
            release_consumer.set()

        watcher = asyncio.create_task(release_after_upstream_finishes())
        async for event in client.stream(_payload("ok")):
            events.append(event)
            if len(events) == 1:
                await release_consumer.wait()
        await watcher

    assert [event["type"] for event in events] == [
        "status",
        "content",
        "content",
        "done",
    ]


@pytest.mark.asyncio
async def test_stalled_upstream_times_out_and_disconnects() -> None:
    with TmServiceStub() as stub:
        client = TmServiceClient(
            _settings(stub, turn_timeout=0.2, read_timeout=2.0)
        )
        with pytest.raises(TmServiceError) as exc_info:
            async for _event in client.stream(_payload("slow")):
                pass

        assert exc_info.value.error_code == "tm_service_timeout"
        # The client may give up before the stub thread has taken the request; the stub then
        # takes it from the socket and finds the client gone.
        await eventually(lambda: bool(stub.snapshot()) and stub.snapshot()[0].client_disconnected)
        assert stub.snapshot()[0].client_disconnected is True
