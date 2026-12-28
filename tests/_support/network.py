"""Shared network guards for offline tests."""

from contextlib import contextmanager
import socket
import threading
from typing import Any, Iterator


@contextmanager
def offline_network_guard(
    monkeypatch: Any,
    *,
    message: str = "network access attempted",
    block_socket: bool = False,
) -> Iterator[list[tuple[tuple[Any, ...], dict[str, Any]]]]:
    """Block socket operations made by this test and threads it starts.

    Threads already alive when the guard starts are outside the test's ownership.
    Their calls are still blocked, but are omitted from the returned attempts so
    another test's unfinished cleanup cannot fail this test's offline assertion.
    """
    owner = threading.current_thread()
    threads_at_start = set(threading.enumerate())
    attempts: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def blocked(*args: Any, **kwargs: Any) -> None:
        current = threading.current_thread()
        if current is owner or current not in threads_at_start:
            attempts.append((args, kwargs))
        raise OSError(message)

    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setattr(socket, "getaddrinfo", blocked)
    if block_socket:

        class NoSocket:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                blocked(*args, **kwargs)

        monkeypatch.setattr(socket, "socket", NoSocket)
    yield attempts
