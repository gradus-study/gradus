# Modified by the Gradus project, 2026.
from __future__ import annotations

import asyncio

import pytest

from deeptutor.runtime.background_leader import BackgroundLeaderSupervisor
from deeptutor.runtime.coordination import MemoryCoordinator
from tests._support.timing import HANG_GUARD_S, ObservedCoordinator, eventually


class _ElectionCoordinator(MemoryCoordinator):
    """Counts refused elections: proof that the other supervisor tried and lost."""

    refused = 0

    async def acquire_leader(self, owner_id):
        lease = await super().acquire_leader(owner_id)
        self.refused += lease is None
        return lease


@pytest.mark.asyncio
async def test_only_one_supervisor_runs_services_and_successor_takes_over() -> None:
    coordinator = _ElectionCoordinator()
    running: set[str] = set()
    max_running = 0

    def callbacks(worker_id: str):
        async def start() -> None:
            nonlocal max_running
            running.add(worker_id)
            max_running = max(max_running, len(running))

        async def stop() -> None:
            running.discard(worker_id)

        return start, stop

    start_a, stop_a = callbacks("a")
    start_b, stop_b = callbacks("b")
    first = BackgroundLeaderSupervisor(
        coordinator,
        "a",
        start_callbacks=[start_a],
        stop_callbacks=[stop_a],
        renew_interval_seconds=0.02,
        election_interval_seconds=0.01,
    )
    second = BackgroundLeaderSupervisor(
        coordinator,
        "b",
        start_callbacks=[start_b],
        stop_callbacks=[stop_b],
        renew_interval_seconds=0.02,
        election_interval_seconds=0.01,
    )
    await first.start()
    await second.start()
    await eventually(lambda: bool(running) and coordinator.refused >= 3)
    assert len(running) == 1
    assert max_running == 1

    leader = next(iter(running))
    await (first if leader == "a" else second).close()
    await eventually(lambda: running == ({"b"} if leader == "a" else {"a"}))
    assert max_running == 1

    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_background_commands_run_once_and_continue_after_leader_transfer() -> None:
    coordinator = _ElectionCoordinator()
    handled: list[tuple[str, str]] = []
    acknowledged = asyncio.Queue()
    acknowledge = coordinator.acknowledge_background_command

    async def observe_acknowledgement(stream_id, lease=None):
        result = await acknowledge(stream_id, lease)
        if result:
            acknowledged.put_nowait(stream_id)
        return result

    coordinator.acknowledge_background_command = observe_acknowledgement

    def callback(worker_id: str):
        async def handle(command) -> None:
            handled.append((worker_id, command.command_id))

        return handle

    first = BackgroundLeaderSupervisor(
        coordinator,
        "a",
        control_callback=callback("a"),
        renew_interval_seconds=0.02,
        election_interval_seconds=0.01,
    )
    second = BackgroundLeaderSupervisor(
        coordinator,
        "b",
        control_callback=callback("b"),
        renew_interval_seconds=0.02,
        election_interval_seconds=0.01,
    )
    await coordinator.submit_background_command("partner_start", command_id="before")
    await first.start()
    await second.start()
    await eventually(lambda: bool(handled) and coordinator.refused >= 3)
    await asyncio.wait_for(acknowledged.get(), HANG_GUARD_S)
    assert [command_id for _, command_id in handled] == ["before"]

    leader = await coordinator.leader_id()
    assert leader in {"a", "b"}
    await (first if leader == "a" else second).close()
    await eventually(lambda: coordinator._leader is not None)
    await coordinator.submit_background_command("partner_start", command_id="after")
    await eventually(lambda: len(handled) > 1)
    await asyncio.wait_for(acknowledged.get(), HANG_GUARD_S)

    assert [command_id for _, command_id in handled] == ["before", "after"]
    assert await coordinator.read_background_commands() == []
    assert handled[-1][0] != leader
    await first.close()
    await second.close()


@pytest.mark.asyncio
async def test_slow_service_start_keeps_leader_lease_alive() -> None:
    coordinator = ObservedCoordinator(lease_ttl_seconds=0.05)
    started = asyncio.Event()
    release_start = asyncio.Event()
    contenders: list[str] = []

    async def slow_start() -> None:
        started.set()
        await release_start.wait()

    supervisor = BackgroundLeaderSupervisor(
        coordinator,
        "leader",
        start_callbacks=[slow_start],
        stop_callbacks=[lambda: asyncio.sleep(0)],
        renew_interval_seconds=0.01,
        election_interval_seconds=0.005,
    )
    await supervisor.start()
    await asyncio.wait_for(started.wait(), HANG_GUARD_S)
    for _ in range(4):  # the start outlasts the lease several times over
        coordinator.advance(0.04)
        coordinator.wait_until_renewed()
    contender = await coordinator.acquire_leader("contender")
    if contender is not None:
        contenders.append(contender.owner_id)

    assert contenders == []
    assert await coordinator.leader_id() == "leader"

    release_start.set()
    await supervisor.close()


@pytest.mark.asyncio
async def test_blocked_loop_keeps_leader_lease_alive() -> None:
    coordinator = ObservedCoordinator()
    started = asyncio.Event()

    async def start() -> None:
        started.set()

    supervisor = BackgroundLeaderSupervisor(
        coordinator, "leader", start_callbacks=[start], renew_interval_seconds=0.02
    )
    await supervisor.start()
    try:
        await asyncio.wait_for(started.wait(), HANG_GUARD_S)
        heartbeat = supervisor._heartbeat
        for _ in range(4):  # nothing here yields to the loop
            coordinator.advance(0.1)
            coordinator.wait_until_renewed()
        assert await coordinator.acquire_leader("contender") is None
        assert await coordinator.leader_id() == "leader"
        assert heartbeat is not None and not heartbeat.lost.is_set()
    finally:
        await supervisor.close()
    assert not heartbeat._thread.is_alive()
    successor = await coordinator.acquire_leader("contender")
    assert successor is not None


@pytest.mark.asyncio
async def test_heartbeat_loss_stops_services_and_does_not_release_successor() -> None:
    coordinator = MemoryCoordinator()
    started, stopped = asyncio.Event(), asyncio.Event()

    async def start() -> None:
        started.set()

    async def stop() -> None:
        stopped.set()

    supervisor = BackgroundLeaderSupervisor(
        coordinator,
        "old",
        start_callbacks=[start],
        stop_callbacks=[stop],
        renew_interval_seconds=0.01,
    )
    await supervisor.start()
    try:
        await asyncio.wait_for(started.wait(), HANG_GUARD_S)
        assert supervisor.lease is not None
        await coordinator.release_leader(supervisor.lease)
        successor = await coordinator.acquire_leader("new")
        assert successor is not None
        await asyncio.wait_for(stopped.wait(), HANG_GUARD_S)
        assert await coordinator.leader_id() == "new"
    finally:
        await supervisor.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", range(20))
async def test_closing_ends_the_loop_whatever_it_is_doing(steps: int) -> None:
    supervisor = BackgroundLeaderSupervisor(MemoryCoordinator(), "a")
    await supervisor.start()
    for _ in range(steps):
        await asyncio.sleep(0)
    loop_task = supervisor._task
    closing = asyncio.create_task(supervisor.close())
    done, _ = await asyncio.wait({closing}, timeout=HANG_GUARD_S / 10)
    if not done:
        loop_task.cancel()
        await closing
    assert done, "the loop went on after it was cancelled"
