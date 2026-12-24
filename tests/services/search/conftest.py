"""Fakes for the web service's sources: scripted HTTP, no DNS, a fake arXiv clock."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
import socket
from types import SimpleNamespace

import httpx
import pytest

from deeptutor.services.search.sources import _http, arxiv, default_specs
from deeptutor.services.search.web_service_impl import WebServiceFacade

# Captured first: a test may replace the class the sources construct.
_REAL_CLIENT = httpx.AsyncClient


class FakeWeb:
    """Answers every request of a service and keeps what was sent."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.handler: Callable[[httpx.Request], httpx.Response] = lambda _r: httpx.Response(500)

    async def _respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.handler(request)
        return await response if inspect.isawaitable(response) else response

    def client(self, **options) -> httpx.AsyncClient:
        return _REAL_CLIENT(transport=httpx.MockTransport(self._respond), **options)

    def answer(self, *args, **kwargs) -> None:
        self.handler = lambda _request: httpx.Response(*args, **kwargs)

    def fail(self, error: Exception) -> None:
        def handler(_request):
            raise error

        self.handler = handler

    def service(self, *, credentials=None, deadline=None) -> WebServiceFacade:
        async def resolver(source_id):
            return (credentials or {}).get(source_id)

        return WebServiceFacade(
            credential_resolver=resolver,
            specs=default_specs(
                self.client,
                lambda source_id: source_id in (credentials or {}),
                deadline=deadline,
            ),
        )


class FakeTimeLoop(asyncio.SelectorEventLoop):
    """Event loop whose timers cost no real time.

    When only timers are pending the clock jumps to the next one. While a worker
    thread runs the clock stands still, so real work never looks like a timeout.
    """

    now = 0.0

    def __init__(self) -> None:
        super().__init__()
        self._threads = 0
        real_select = self._selector.select

        def select(timeout=None):
            if timeout is None or timeout <= 0:
                return real_select(timeout)
            if self._threads:
                return real_select(None)
            events = real_select(0)
            if not events:
                self.now += timeout
            return events

        self._selector.select = select

    def time(self) -> float:
        return self.now

    def run_in_executor(self, executor, func, *args):
        future = super().run_in_executor(executor, func, *args)
        self._threads += 1
        future.add_done_callback(self._thread_done)
        return future

    def _thread_done(self, _future) -> None:
        self._threads -= 1

    async def shutdown_default_executor(self, timeout=None) -> None:
        self._threads += 1
        await super().shutdown_default_executor(timeout)


@pytest.fixture
def fake_time():
    with asyncio.Runner(loop_factory=FakeTimeLoop) as runner:
        yield runner


@pytest.fixture
def clock(monkeypatch):
    """Replace the arXiv pacing clock; sleeping records the delay instead of waiting."""
    state = SimpleNamespace(now=1000.0, sleeps=[])

    async def sleep(delay):
        state.sleeps.append(delay)

    monkeypatch.setattr(arxiv, "_NEXT_API", 0.0)
    monkeypatch.setattr(arxiv, "time", SimpleNamespace(monotonic=lambda: state.now))
    # Only this module's pacing sleep is replaced, not asyncio's.
    monkeypatch.setattr(arxiv, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": sleep}))
    return state


@pytest.fixture
def web(monkeypatch, tmp_path, clock):
    async def allowed(*_args, **_kwargs):
        return True, ""

    monkeypatch.setattr(_http, "validate_mcp_url_async", allowed)
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", ("93.184.216.34", 0))]
    )
    monkeypatch.setattr(
        "deeptutor.services.search.sources.arxiv.get_path_service",
        lambda: SimpleNamespace(get_parse_cache_root=lambda: tmp_path),
    )
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    return FakeWeb()
