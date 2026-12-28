"""Searches while JEV hangs, drops connections, recovers or limits the rate (local fake server)."""
# MIT-licensed project file (not derived from DeepTutor sources).

from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import threading
import time
from types import SimpleNamespace

import pytest

from deeptutor.services.jev import cooldown as cooldown_module
from deeptutor.services.jev.client import JevClient, JevTransportError
from deeptutor.services.jev.cooldown import COOLDOWN_SECONDS, JevCooldown, shared_cooldown
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.judge import JevJudge
from deeptutor.services.rag.pipelines.library_search.lanes import JudgeLedger
from deeptutor.services.rag.pipelines.library_search.web_fallback import (
    FallbackJevClient,
    FallbackWebSearch,
)
from tests.adapters.test_tm_retrieval_search_v5_runtime import harness  # noqa: F401

#: Limit of one attempt in these tests. The machine may be busy, so the assertions on elapsed time
#: only tell "waited once" from "waited each time".
LIMIT = 2.0


class FakeJev:
    """``mode``: ok, slow, hang, drop, or an HTTP status."""

    def __init__(self) -> None:
        self.mode: str | int = "ok"
        self.received = 0
        self.answer_later = threading.Event()
        self.closing = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                mode = fake.mode
                fake.received += 1
                self.close_connection = True
                if mode == "hang":
                    fake.closing.wait(30)
                    return
                if mode == "drop":
                    return
                if mode == "slow":
                    fake.answer_later.wait(30)
                answers = {key: {"noul": 0.9} for key in body["questions"]}
                data = json.dumps(
                    {"answers": answers, "usage": {"input_tokens": 5, "cost": 0.01}}
                ).encode()
                self.send_response(mode if isinstance(mode, int) else 200)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.block_on_close = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/decisions"

    def close(self) -> None:
        self.closing.set()
        self.answer_later.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def jev(monkeypatch):
    fake = FakeJev()
    monkeypatch.setenv("DEEPTUTOR_JEV_URL", fake.url)
    monkeypatch.setenv("DEEPTUTOR_JEV_API_KEY_ENV", "TEST_JEV_KEY")
    monkeypatch.setenv("TEST_JEV_KEY", "synthetic")
    monkeypatch.setenv("DEEPTUTOR_JEV_TIMEOUT_SECONDS", str(LIMIT))
    try:
        yield fake
    finally:
        fake.close()


@pytest.fixture
def clock(jev, monkeypatch):
    """Control the time of the cooldown that the searches share."""
    value = Clock()
    monkeypatch.setitem(cooldown_module._SHARED, jev.url, JevCooldown(clock=value))
    return value


_real_web_search = FallbackWebSearch.search


@pytest.fixture
def search(harness, jev, monkeypatch):  # noqa: F811
    """A whole search whose library result is weak, so the web supplement asks JEV."""
    harness.search.return_value["retrieval"]["hybrid_failure"] = "hybrid_request_failed"
    monkeypatch.setattr(FallbackWebSearch, "search", _real_web_search)
    monkeypatch.setenv("EXA_API_KEY", "synthetic")

    async def fetch(*_args):
        page = {"url": "https://example.edu/a", "title": "Page", "snippet": "Text"}
        return {"search_results": [page]}, None

    monkeypatch.setattr(FallbackWebSearch, "_fetch", staticmethod(fetch))
    return lambda: harness.service.handle(harness.request)


def figures():
    ledger = JudgeLedger(JevJudge(LibrarySearchConfig.from_env()), request_budget=4)
    figure = SimpleNamespace(caption="Pole-zero plot", page_context="", visual_kind="figure")
    return ledger, ledger.select_figures([figure], query="Where are the poles?")


async def web_judgment():
    client = FallbackJevClient(LibrarySearchConfig.from_env())
    item = {"title": "Page", "url": "https://example.edu/a", "summary": "Text"}
    try:
        await client.judge_web(query="q", intent=None, items=[item], timeout_seconds=20)
        return client, None
    except Exception as exc:  # noqa: BLE001 - the tests look at it
        return client, exc


async def timed(awaitable):
    started = time.monotonic()  # noqa: TID251 -- verifies real cooldown latency
    result = await awaitable
    return result, time.monotonic() - started  # noqa: TID251 -- verifies real cooldown latency


async def received(jev, count):
    async with asyncio.timeout(20):
        while jev.received < count:
            await asyncio.sleep(0)


def starts(caplog) -> int:
    return sum("jev_cooldown_started" in record.getMessage() for record in caplog.records)


@pytest.mark.wall_clock
def test_searches_wait_for_a_silent_jev_only_until_the_second_fault(search, jev, caplog):
    jev.mode = "hang"

    async def run():
        first = [await search() for _ in range(2)]
        later, seconds = await timed(asyncio.gather(*(search() for _ in range(5))))
        return first, later, seconds

    first, later, seconds = asyncio.run(run())
    assert jev.received == 2
    assert seconds < LIMIT * 0.9
    # The skipped searches say exactly what a search says that waited for the timeout.
    assert all(response == first[0] for response in [*first, *later])
    assert (first[0].outcome, first[0].reason_code) == ("weak", "match_unmeasured")
    assert first[0].sources
    assert any("judge_unavailable" in note for note in first[0].notes)
    assert starts(caplog) == 1


@pytest.mark.wall_clock
def test_three_searches_at_once_wait_side_by_side_and_the_next_does_not_wait(search, jev, caplog):
    jev.mode = "hang"

    async def run():
        together, waited = await timed(asyncio.gather(*(search() for _ in range(3))))
        after, skipped = await timed(search())
        return together, waited, after, skipped

    together, waited, after, skipped = asyncio.run(run())
    assert LIMIT * 0.9 <= waited < LIMIT * 2
    assert skipped < LIMIT * 0.9
    assert jev.received == 3
    assert all(response == after for response in together)
    assert starts(caplog) == 1


def test_a_dropped_connection_counts_as_a_fault(jev):
    jev.mode = "drop"

    async def run():
        return [await web_judgment() for _ in range(3)]

    results = asyncio.run(run())
    assert jev.received == 2
    assert {str(error) for _client, error in results} == {"JEV request failed"}
    assert [error.requests_used for _client, error in results] == [1, 1, 0]
    assert [client.requests_issued for client, _error in results] == [1, 1, 0]
    # A request that was sent has an unknown price; one that was not sent has none.
    assert [client.cost for client, _error in results] == [None, None, 0.0]


@pytest.mark.wall_clock
def test_one_silent_figure_request_with_its_retry_starts_the_cooldown(jev):
    jev.mode = "hang"

    async def run():
        ledger, selection = figures()
        first = await selection
        skipped_ledger, selection = figures()
        skipped, seconds = await timed(selection)
        return ledger, first, skipped_ledger, skipped, seconds

    ledger, first, skipped_ledger, skipped, seconds = asyncio.run(run())
    assert jev.received == ledger.requests_used == 2
    assert seconds < LIMIT * 0.9
    for result in (first, skipped):
        assert (result.complete, result.reason) == (False, "unavailable")
        assert result.probabilities == [None]
    assert (ledger.cost, skipped_ledger.cost, skipped_ledger.requests_used) == (None, 0.0, 0)


def test_after_the_cooldown_one_request_tests_jev_and_success_ends_it(jev, clock, caplog):
    caplog.set_level(logging.INFO)
    jev.mode = "drop"

    async def run():
        for _ in range(2):
            await web_judgment()
        clock.now += COOLDOWN_SECONDS - 1
        await web_judgment()
        assert jev.received == 2

        clock.now += 1
        jev.mode = "slow"
        test = asyncio.create_task(web_judgment())
        await received(jev, 3)
        others = await asyncio.gather(*(web_judgment() for _ in range(3)))
        assert jev.received == 3
        assert all(error.requests_used == 0 for _client, error in others)
        jev.answer_later.set()
        client, error = await test
        assert error is None and client.cost == 0.01

        assert (await web_judgment())[1] is None
        assert jev.received == 4

    asyncio.run(run())
    assert starts(caplog) == 1
    assert sum("jev_cooldown_ended" in record.getMessage() for record in caplog.records) == 1


def test_a_failed_test_request_is_not_repeated_and_starts_the_next_cooldown(jev, clock):
    jev.mode = "drop"

    async def run():
        for _ in range(2):
            await web_judgment()
        clock.now += COOLDOWN_SECONDS
        ledger, selection = figures()
        await selection
        assert ledger.requests_used == 1
        await web_judgment()

    asyncio.run(run())
    assert jev.received == 3


def test_a_cancelled_test_request_leaves_the_test_to_the_next_one(jev, clock):
    jev.mode = "drop"

    async def run():
        for _ in range(2):
            await web_judgment()
        clock.now += COOLDOWN_SECONDS
        jev.mode = "hang"
        test = asyncio.create_task(web_judgment())
        await received(jev, 3)
        test.cancel()
        await asyncio.gather(test, return_exceptions=True)
        jev.mode = "ok"
        assert (await web_judgment())[1] is None

    asyncio.run(run())


@pytest.mark.parametrize("status,sent", [(400, 4), (401, 4), (402, 4), (429, 4), (503, 2)])
def test_only_server_errors_among_the_answers_start_a_cooldown(jev, status, sent):
    jev.mode = status

    async def run():
        for _ in range(4):
            await web_judgment()

    asyncio.run(run())
    assert jev.received == sent


def test_faults_with_an_answer_or_a_long_time_between_them_do_not_add_up(jev, clock):
    async def run():
        for mode in ("drop", "ok", "drop"):
            jev.mode = mode
            await web_judgment()
        clock.now += COOLDOWN_SECONDS + 1
        await web_judgment()
        jev.mode = "ok"
        assert (await web_judgment())[1] is None

    asyncio.run(run())
    assert jev.received == 5


def test_a_slow_trickle_cannot_stretch_an_attempt_beyond_its_limit(monkeypatch):
    """The timeout of httpx limits each read; the limit here is for the whole attempt."""

    async def trickle(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\ncontent-length: 1000\r\n\r\n")
            while True:
                writer.write(b" ")
                await writer.drain()
                await asyncio.sleep(0.1)  # noqa: TID251 -- bytes must arrive slowly enough to exercise the real HTTP read timeout
        except (OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    async def run():
        server = await asyncio.start_server(trickle, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("TEST_JEV_KEY", "synthetic")
        monkeypatch.setenv("DEEPTUTOR_JEV_API_KEY_ENV", "TEST_JEV_KEY")
        monkeypatch.setenv("DEEPTUTOR_JEV_URL", f"http://127.0.0.1:{port}/")
        monkeypatch.setenv("DEEPTUTOR_JEV_TIMEOUT_SECONDS", "0.5")
        try:
            return await asyncio.wait_for(web_judgment(), 20)
        finally:
            server.close()

    _client, error = asyncio.run(run())
    assert str(error) == "JEV request failed"


def test_callers_without_a_cooldown_are_not_affected(jev):
    """Grading and course matching keep their own rules."""
    jev.mode = "drop"

    async def run():
        async with JevClient(jev.url, "synthetic", timeout=LIMIT) as client:
            for _ in range(4):
                with pytest.raises(JevTransportError) as caught:
                    await client.post({"questions": {}})
                assert caught.value.attempts == 1

    asyncio.run(run())
    assert jev.received == 4
    assert shared_cooldown(jev.url).admit() is not None


def test_only_one_of_many_threads_gets_the_test_request():
    clock = Clock()
    cooldown = JevCooldown(clock=clock)
    for _round in range(50):
        for _ in range(2):
            cooldown.faulted(cooldown.admit(), "timeout")
        clock.now += COOLDOWN_SECONDS
        barrier = threading.Barrier(8)
        tickets = []

        def ask(barrier=barrier, tickets=tickets):
            barrier.wait(20)
            tickets.append(cooldown.admit())

        threads = [threading.Thread(target=ask) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(20)
        assert [ticket.test for ticket in tickets if ticket is not None] == [True]
        cooldown.answered()
