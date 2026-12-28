import socket
import threading

import pytest

from tests._support.network import offline_network_guard


def test_guard_records_calls_from_the_owner_thread(monkeypatch):
    with offline_network_guard(monkeypatch) as attempts:
        with pytest.raises(OSError, match="network access attempted"):
            socket.getaddrinfo("synthetic-owner.example", 443)

    assert [call[0][:1] for call in attempts] == [("synthetic-owner.example",)]


def test_guard_records_calls_from_a_thread_started_during_the_test(monkeypatch):
    with offline_network_guard(monkeypatch) as attempts:

        def child_call() -> None:
            with pytest.raises(OSError, match="network access attempted"):
                socket.getaddrinfo("synthetic-child.example", 443)

        child = threading.Thread(target=child_call)
        child.start()
        child.join(1)
        assert not child.is_alive()

    assert [call[0][:1] for call in attempts] == [("synthetic-child.example",)]


def test_guard_ignores_calls_from_a_thread_alive_at_start(monkeypatch):
    ready = threading.Event()
    release = threading.Event()

    def old_thread_call() -> None:
        ready.set()
        release.wait(1)
        with pytest.raises(OSError, match="network access attempted"):
            socket.getaddrinfo("synthetic-stray.example", 443)

    old_thread = threading.Thread(target=old_thread_call)
    old_thread.start()
    assert ready.wait(1)

    with offline_network_guard(monkeypatch) as attempts:
        release.set()

    old_thread.join(1)
    assert not old_thread.is_alive()
    assert attempts == []
