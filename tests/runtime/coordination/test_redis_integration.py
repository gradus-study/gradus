# Modified by the Gradus project, 2026.
from __future__ import annotations

import hashlib
import os
import socket

import pytest
import pytest_asyncio

from deeptutor.runtime.coordination import RedisCoordinator
from deeptutor.runtime.coordination.recovery import TurnRecoveryService
from deeptutor.services.session.sqlite_store import SQLiteSessionStore

pytestmark = [pytest.mark.asyncio, pytest.mark.redis_integration]


@pytest_asyncio.fixture
async def coordinator(request: pytest.FixtureRequest):
    url = os.environ.get("DEEPTUTOR_TEST_REDIS_URL", "")
    if not url:
        pytest.skip("DEEPTUTOR_TEST_REDIS_URL is not configured")
    suffix = hashlib.sha256(request.node.nodeid.encode()).hexdigest()[:16]
    # Host name and process id keep concurrent runs against one Redis, including
    # runs in separate containers, out of each other's keys; they never reach an
    # assertion.
    run = hashlib.sha256(f"{socket.gethostname()}:{os.getpid()}".encode()).hexdigest()[:12]
    prefix = f"deeptutor-test-{run}-{suffix}"
    instance = RedisCoordinator(url, key_prefix=prefix, lease_ttl_seconds=10)
    if not await instance.health():
        pytest.skip("test Redis is unavailable")
    # An interrupted earlier run may have left keys under a reused process id.
    stale = [key async for key in instance.client.scan_iter(match=f"{prefix}:*")]
    if stale:
        await instance.client.delete(*stale)
    try:
        yield instance
    finally:
        keys = [key async for key in instance.client.scan_iter(match=f"{prefix}:*")]
        if keys:
            await instance.client.delete(*keys)
        await instance.close()


async def test_redis_lease_event_command_and_leader_contract(coordinator) -> None:
    lease = await coordinator.acquire_turn("turn-a", "session-a", "worker-a")
    assert lease is not None
    assert await coordinator.acquire_turn("turn-b", "session-a", "worker-b") is None
    with coordinator.lease_renewal(lease) as renew:
        assert renew() is not None

    first = await coordinator.publish_event("turn-a", {"type": "content", "content": "hello"})
    assert first["seq"] == 1
    assert await coordinator.publish_event("turn-a", first) == first
    assert await coordinator.read_events("turn-a") == [first]

    command = await coordinator.submit_command("turn-a", "cancel", {}, command_id="command-a")
    assert command is not None
    assert await coordinator.submit_command("turn-a", "cancel", {}, command_id="command-a") is None
    assert (await coordinator.read_commands("turn-a"))[0][1] == command

    background = await coordinator.submit_background_command(
        "partner_start", command_id="background-a"
    )
    assert background is not None
    background_rows = await coordinator.read_background_commands()
    assert background_rows[0][1] == background
    leader = await coordinator.acquire_leader("worker-a")
    assert leader is not None
    with coordinator.lease_renewal(leader) as renew:
        assert renew() is not None
    stale = leader.__class__("worker-b", leader.fencing_token, leader.expires_at)
    assert await coordinator.acknowledge_background_command(background_rows[0][0], stale) is False
    assert await coordinator.acknowledge_background_command(background_rows[0][0], leader) is True
    assert await coordinator.read_background_commands() == []

    assert await coordinator.acquire_leader("worker-b") is None
    assert await coordinator.leader_id() == "worker-a"
    assert await coordinator.release_leader(leader) is True
    assert await coordinator.release_turn(lease) is True


async def test_two_redis_coordinators_share_turn_and_background_streams(coordinator) -> None:
    second = RedisCoordinator(
        coordinator.redis_url,
        key_prefix=coordinator.key_prefix,
        lease_ttl_seconds=coordinator.lease_ttl_seconds,
    )
    try:
        lease = await coordinator.acquire_turn("turn-shared", "session-shared", "worker-a")
        assert lease is not None
        observed = await second.get_lease("turn-shared")
        assert observed is not None
        assert observed.turn_id == lease.turn_id
        assert observed.session_id == lease.session_id
        assert observed.owner_id == lease.owner_id
        assert observed.fencing_token == lease.fencing_token
        assert observed.expires_at == pytest.approx(lease.expires_at, abs=0.05)

        published = await coordinator.publish_event(
            "turn-shared", {"type": "content", "content": "from-a"}
        )
        assert await second.read_events("turn-shared") == [published]

        command = await second.submit_command("turn-shared", "cancel", command_id="cancel-from-b")
        assert command is not None
        assert (await coordinator.read_commands("turn-shared"))[0][1] == command

        background = await second.submit_background_command(
            "partner_reload",
            {"partner_id": "ada"},
            command_id="reload-from-b",
        )
        assert background is not None
        rows = await coordinator.read_background_commands()
        assert rows[0][1] == background
        await coordinator.acknowledge_background_command(rows[0][0])
        assert await second.read_background_commands() == []
        assert await coordinator.release_turn(lease) is True
    finally:
        await second.close()


async def test_recovery_preserves_shared_events_and_live_owner(coordinator, tmp_path) -> None:
    store = SQLiteSessionStore(tmp_path / "recovery.db")
    session = await store.ensure_session(None)
    lease = await coordinator.acquire_turn("recover-me", session["id"], "worker")
    assert lease is not None
    await store.begin_turn(
        session["id"],
        "chat",
        turn_id=lease.turn_id,
        owner_id=lease.owner_id,
        fencing_token=lease.fencing_token,
    )
    content = await coordinator.publish_event(lease.turn_id, {"type": "content", "content": "kept"})
    recovery = TurnRecoveryService(coordinator, store)
    assert await recovery.recover_once() == 0
    assert (await store.get_turn(lease.turn_id))["status"] == "running"
    # Simulate lease expiry, not a graceful release (which removes the
    # expired-candidate index). Keep the shared event stream intact.
    await coordinator.client.delete(coordinator._key("lease", "turn", lease.turn_id))
    await coordinator.client.zadd(coordinator._key("leases", "turns"), {lease.turn_id: 0})
    assert await coordinator.get_lease(lease.turn_id) is None
    assert await recovery.recover_once() == 1
    events = await store.get_events(lease.turn_id)
    assert [event["type"] for event in events] == ["content", "error", "done"]
    assert [event["seq"] for event in events] == [1, 2, 3]
    assert events[0]["content"] == content["content"]
    assert [event["seq"] for event in await coordinator.read_events(lease.turn_id)] == [1, 2, 3]
    assert (await store.get_turn(lease.turn_id))["failure_code"] == "worker_lost"
    assert await recovery.recover_once() == 0


async def test_a_tail_is_shared_and_outlives_the_lease(coordinator) -> None:
    second = RedisCoordinator(coordinator.redis_url, key_prefix=coordinator.key_prefix)
    try:
        lease = await coordinator.acquire_turn("turn-tail", "session-tail", "worker-a")
        assert lease is not None
        await coordinator.open_tail("turn-tail")
        await coordinator.release_turn(lease)
        assert await second.is_tail_open("turn-tail") is True
        await coordinator.close_tail("turn-tail")
        assert await second.is_tail_open("turn-tail") is False

        await coordinator.open_tail("turn-tail")
        tail_key = coordinator._key("tail", "turn-tail")
        # The tail expires on its own; check its TTL, then stand in for the expiry.
        assert 0 < await coordinator.client.pttl(tail_key) <= coordinator.tail_ttl_seconds * 1000
        await coordinator.client.delete(tail_key)
        assert await second.is_tail_open("turn-tail") is False
    finally:
        await second.close()
