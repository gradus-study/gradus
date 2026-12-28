from __future__ import annotations

import asyncio
from contextlib import contextmanager
import logging
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from redis import connection as sync_connection
from redis.asyncio import Redis as AsyncRedis

from deeptutor.runtime.coordination import (
    LeaderLease,
    MemoryCoordinator,
    RedisCoordinator,
    TurnLease,
)
from deeptutor.runtime.coordination import heartbeat as heartbeat_module
from deeptutor.runtime.coordination.heartbeat import LeaseHeartbeat
from deeptutor.runtime.coordination.redis import _RENEW_LEADER_LUA, _RENEW_TURN_LUA
from tests._support.timing import (
    HANG_GUARD_S,
    ManualClock,
    ObservedCoordinator,
    eventually,
)


@pytest.mark.parametrize("kind", ["turn", "leader"])
@pytest.mark.parametrize("url_timeout", [None, 0.25, 600, 0])
def test_redis_thread_client_uses_existing_fencing_script_and_closes(
    monkeypatch, kind, url_timeout
):
    lease = TurnLease("t", "s", "owner", 42, 10) if kind == "turn" else LeaderLease("owner", 42, 10)
    client = Mock()
    client.__enter__ = Mock(return_value=client)
    client.__exit__ = Mock(return_value=False)
    factory = Mock(return_value=client)
    monkeypatch.setattr("redis.Redis", factory)
    url = "redis://unused"
    if url_timeout is not None:
        url += f"?socket_timeout={url_timeout}&socket_connect_timeout={url_timeout}"
    coordinator = RedisCoordinator(url, client=Mock(), key_prefix="test", lease_ttl_seconds=30)
    client.eval.side_effect = [40000, None, RuntimeError("unavailable")]
    with pytest.raises(RuntimeError, match="unavailable"):
        with coordinator.lease_renewal(lease) as renew:
            result = renew()
            assert result.expires_at == 40
            assert result.fencing_token == lease.fencing_token
            assert result.owner_id == lease.owner_id
            assert renew() is None
            renew()
    client.__exit__.assert_called_once()
    args = client.eval.call_args.args
    if kind == "turn":
        assert args == (
            _RENEW_TURN_LUA,
            3,
            "test:lease:turn:t",
            "test:lease:session:s",
            "test:leases:turns",
            "t",
            "s",
            "owner",
            42,
            30000,
        )
    else:
        assert args == (_RENEW_LEADER_LUA, 1, "test:lease:leader", "owner", 42, 30000)
    options = factory.call_args.kwargs["connection_pool"].connection_kwargs
    expected_timeout = min(url_timeout or 5, 5)
    assert options["socket_timeout"] == expected_timeout
    assert options["socket_connect_timeout"] == expected_timeout
    assert client.auto_close_connection_pool is True


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["lost", "unavailable"])
async def test_thread_heartbeat_failure_notifies_loop_and_closes(monkeypatch, failure):
    coordinator = MemoryCoordinator()
    lease = await coordinator.acquire_turn("t", "s", "owner")
    assert lease is not None
    closed = threading.Event()

    @contextmanager
    def renewal(lease):
        def renew():
            if failure == "unavailable":
                raise RuntimeError("synthetic connection failure")
            return None

        try:
            yield renew
        finally:
            closed.set()

    monkeypatch.setattr(coordinator, "lease_renewal", renewal)
    lost = asyncio.Event()
    heartbeat = LeaseHeartbeat(coordinator, lease, 0.01, lost.set)
    heartbeat.start()
    try:
        await asyncio.wait_for(lost.wait(), HANG_GUARD_S)
        assert heartbeat.lost.is_set()
        assert closed.is_set()
    finally:
        await heartbeat.close()
    assert not heartbeat._thread.is_alive()


@pytest.mark.asyncio
async def test_thread_heartbeat_cannot_revive_expired_or_successor_lease(monkeypatch):
    now = [1_700_000_000.0]
    monkeypatch.setattr(
        heartbeat_module,
        "time",
        SimpleNamespace(monotonic=lambda: now[0]),
    )
    monkeypatch.setattr(
        "deeptutor.runtime.coordination.memory.time",
        SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]),
    )
    coordinator = MemoryCoordinator()
    old = await coordinator.acquire_turn("old", "s", "owner")
    now[0] += coordinator.lease_ttl_seconds + 1
    successor = await coordinator.acquire_turn("new", "s", "other")
    assert old is not None and successor is not None
    with coordinator.lease_renewal(old) as renew:
        assert renew() is None
    assert await coordinator.get_lease("new") == successor


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["turn", "leader"])
async def test_stalled_loop_loses_ownership_and_allows_takeover(monkeypatch, caplog, kind):
    budget = 0.25
    monkeypatch.setenv("GRADUS_LEASE_MAX_LOOP_STALL_SECONDS", str(budget))
    clock = ManualClock()
    clock.install(monkeypatch, heartbeat_module)
    coordinator = ObservedCoordinator(lease_ttl_seconds=0.2)
    turn_id = "t" if kind == "turn" else None
    lease = (
        await coordinator.acquire_turn("t", "s", "owner")
        if kind == "turn"
        else await coordinator.acquire_leader("owner")
    )
    assert lease is not None
    lost = Mock()
    heartbeat = LeaseHeartbeat(coordinator, lease, 0.01, lost)
    heartbeat.start()

    def advance(seconds):
        coordinator.advance(seconds)
        clock.advance(seconds)

    try:
        # Several budgets may pass while the loop is healthy.
        for _ in range(8):
            advance(0.1)
            await eventually(lambda: heartbeat._last_loop_progress == clock.monotonic())
            coordinator.wait_until_renewed(turn_id)
        assert not heartbeat.lost.is_set()
        with caplog.at_level(logging.WARNING):
            # From here the loop is blocked: only the heartbeat thread can make progress.
            # Within the budget it keeps the lease.
            for _ in range(2):
                advance(0.1)
                coordinator.wait_until_renewed(turn_id)
            assert not heartbeat.lost.is_set()
            advance(0.1)  # 0.3 s without loop progress: past the budget
            assert heartbeat.lost.wait(HANG_GUARD_S)
            expired_lease = heartbeat.lease
            coordinator.expire_leases()
            heartbeat._thread.join(HANG_GUARD_S)
            assert not heartbeat._thread.is_alive()
            assert heartbeat.lease == expired_lease
        lost.assert_not_called()
        assert "event loop made no progress" in caplog.text
        if kind == "turn":
            assert await coordinator.get_lease("t") is None
            successor = await coordinator.acquire_turn("new", "s", "successor")
        else:
            assert await coordinator.leader_id() is None
            successor = await coordinator.acquire_leader("successor")
        assert successor is not None
        assert successor.fencing_token > lease.fencing_token
        await eventually(lambda: lost.called)
        lost.assert_called_once_with()
        assert heartbeat.lost.is_set()
        with coordinator.lease_renewal(lease) as renew:
            assert renew() is None
    finally:
        await heartbeat.close()
    assert not heartbeat._thread.is_alive()
    assert heartbeat._probe.cancelled()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value,expected",
    [
        (None, 120),
        ("45.5", 45.5),
        ("bad", 120),
        ("nan", 120),
        ("inf", 120),
        ("0", 120),
        ("-1", 120),
    ],
)
async def test_heartbeat_stall_budget_environment(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("GRADUS_LEASE_MAX_LOOP_STALL_SECONDS", raising=False)
    else:
        monkeypatch.setenv("GRADUS_LEASE_MAX_LOOP_STALL_SECONDS", value)
    heartbeat = LeaseHeartbeat(MemoryCoordinator(), LeaderLease("owner", 1, 0), 1, Mock())
    assert heartbeat._max_loop_stall_seconds == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["turn", "leader"])
@pytest.mark.parametrize("with_url", [False, True])
@pytest.mark.parametrize(
    "url,connection_class,endpoint",
    [
        (
            "redis://user:secret@redis.invalid:6380/3",
            sync_connection.Connection,
            {"host": "redis.invalid", "port": 6380},
        ),
        (
            "rediss://user:secret@redis.invalid:6380/3?ssl_cert_reqs=none",
            sync_connection.SSLConnection,
            {"host": "redis.invalid", "port": 6380, "cert_reqs": 0},
        ),
        (
            "unix://user:secret@/tmp/lease-test.sock?db=3",
            sync_connection.UnixDomainSocketConnection,
            {"path": "/tmp/lease-test.sock"},
        ),
    ],
)
async def test_heartbeat_renews_with_independent_sync_connection(
    monkeypatch, kind, with_url, url, connection_class, endpoint
):
    separator = "&" if "?" in url else "?"
    url += f"{separator}socket_timeout=600&socket_connect_timeout=600"
    injected = AsyncRedis.from_url(url, decode_responses=True)
    original_options = dict(injected.connection_pool.connection_kwargs)
    coordinator = RedisCoordinator(url if with_url else "", client=injected, lease_ttl_seconds=0.3)
    lease = (
        TurnLease("t", "s", "owner", 42, 1_700_000_000.0)
        if kind == "turn"
        else LeaderLease("owner", 42, 1_700_000_000.0)
    )
    commands = []
    connections = []
    renewed = threading.Event()
    disconnected = threading.Event()

    def connect(connection):
        connections.append(connection)

    def send_command(connection, *args, **kwargs):
        commands.append((threading.current_thread(), args))

    def read_response(connection, **kwargs):
        if len(commands) > 1:
            renewed.set()  # the first renewal was applied before the second was sent
        return round((1_700_000_000.0 + coordinator.lease_ttl_seconds) * 1000)

    monkeypatch.setattr(connection_class, "connect", connect)
    monkeypatch.setattr(connection_class, "can_read", lambda self: False)
    monkeypatch.setattr(connection_class, "send_command", send_command)
    monkeypatch.setattr(connection_class, "read_response", read_response)
    monkeypatch.setattr(connection_class, "disconnect", lambda self: disconnected.set())
    lost = Mock()
    heartbeat = LeaseHeartbeat(coordinator, lease, 0.01, lost)
    heartbeat.start()
    try:
        assert await asyncio.to_thread(renewed.wait, HANG_GUARD_S)
        assert heartbeat.lease.expires_at > lease.expires_at
        assert not heartbeat.lost.is_set()
        lost.assert_not_called()
        assert len(commands) > 1
        script = _RENEW_TURN_LUA if kind == "turn" else _RENEW_LEADER_LUA
        assert all(
            thread is heartbeat._thread and args[:2] == ("EVAL", script)
            for thread, args in commands
        )
        connection = connections[0]
        assert type(connection) is connection_class
        assert connection.username == "user"
        assert connection.password == "secret"
        assert connection.db == 3
        assert connection.encoder.decode_responses is False
        assert connection.socket_timeout == pytest.approx(0.1)
        assert connection.socket_connect_timeout == pytest.approx(0.1)
        for name, value in endpoint.items():
            assert getattr(connection, name) == value
        assert injected.connection_pool.connection_kwargs == original_options
    finally:
        await heartbeat.close()
        await injected.aclose()
    assert disconnected.is_set()
    assert not heartbeat._thread.is_alive()


def test_injected_client_without_connection_settings_fails_at_construction():
    with pytest.raises(ValueError, match="connection pool for lease renewal"):
        RedisCoordinator("", client=object())
