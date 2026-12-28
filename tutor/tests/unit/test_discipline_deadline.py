"""The discipline judgment opens every unbound turn, so the student waits for it at most JUDGE_SECONDS."""
from __future__ import annotations

import asyncio
import json
import socket
import struct
import threading
import time
from types import SimpleNamespace

import pytest

import teaching_pipe
from tm.infra.judge import JevClient
from tm.infra.prompt_registry import PromptRegistry
from tm.services import discipline
from tm.services.discipline import DisciplineResolver, DisciplineVerdict

# Real sockets and threads, and half a second of slack.
pytestmark = pytest.mark.wall_clock

SLACK = 0.5
MATH_TEXT = "求矩阵的特征值"
JUDGED = {"answers": {"discipline": {"probabilities": {"medical": 0.9, "math": 0.05}}}}


def _response(status: str, body: bytes = b"{}") -> bytes:
    return (f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n").encode() + body


class Endpoint:
    """A loopback judge; ``answer(connection, n)`` runs per request after the request was read."""

    def __init__(self, answer):
        self.answer, self.requests, self.done = answer, [], threading.Event()
        self._socket = socket.create_server(("127.0.0.1", 0))
        self.url = "http://127.0.0.1:%d/judge" % self._socket.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                connection, _ = self._socket.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(connection,), daemon=True).start()

    def _one(self, connection):
        with connection:
            data = b""
            while b"\r\n\r\n" not in data:
                data += connection.recv(65536)
            head, body = data.split(b"\r\n\r\n", 1)
            size = next(int(row.split(b":")[1]) for row in head.lower().split(b"\r\n")
                        if row.startswith(b"content-length"))
            while len(body) < size:
                body += connection.recv(65536)
            self.requests.append(json.loads(body))
            try:
                self.answer(connection, len(self.requests))
            except OSError:
                pass

    def close(self):
        self.done.set()
        self._socket.close()


@pytest.fixture
def judged_by(monkeypatch):
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    endpoints = []

    def make(answer):
        endpoint = Endpoint(answer)
        endpoints.append(endpoint)
        pipe = teaching_pipe.Pipe.__new__(teaching_pipe.Pipe)
        pipe.valves = teaching_pipe.Pipe.Valves(debug=False, runtime_dir=PromptRegistry.DEFAULT_RUNTIME_DIR)
        pipe._judge = JevClient({}, SimpleNamespace(
            systemone_provider="jev", systemone_endpoint=endpoint.url, systemone_model="m",
            systemone_api_key="synthetic", systemone_timeout=45.0, openrouter_api_key=""))
        logs = []
        pipe._log = lambda level, code, **fields: logs.append(code)
        pipe._disc = DisciplineResolver(pipe)
        return SimpleNamespace(pipe=pipe, resolver=pipe._disc, endpoint=endpoint, logs=logs)

    yield make
    for endpoint in endpoints:
        endpoint.close()


async def _timed(rig, text=MATH_TEXT):
    """The wait is measured inside the loop: closing the loop would join the abandoned thread."""
    started = time.monotonic()  # noqa: TID251 -- wall_clock measures the actual socket and worker timeout.
    picked, _source = await rig.resolver.kev_discipline(text)
    return picked, time.monotonic() - started  # noqa: TID251 -- wall_clock verifies the real deadline bounds student wait.


def _reset(connection, _n):
    connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))


def test_the_limit_is_four_seconds():
    assert discipline.JUDGE_SECONDS == 4.0


def test_a_disconnecting_endpoint_costs_at_most_the_limit(judged_by):
    rig = judged_by(_reset)
    picked, seconds = asyncio.run(_timed(rig))
    assert seconds < discipline.JUDGE_SECONDS + SLACK
    assert picked == "math" and rig.resolver.last_verdict == DisciplineVerdict("math", "keyword")
    # One retry fits the limit (it follows after three seconds), a second one does not.
    assert len(rig.endpoint.requests) == 2


def test_a_retry_within_the_limit_still_decides(judged_by):
    rig = judged_by(lambda connection, n: _reset(connection, n) if n == 1 else connection.sendall(
        _response("200 OK", json.dumps(JUDGED).encode())))
    picked, seconds = asyncio.run(_timed(rig))
    assert picked == "medical" and seconds < discipline.JUDGE_SECONDS


def test_a_silent_endpoint_costs_at_most_the_limit(judged_by, monkeypatch):
    monkeypatch.setattr(discipline, "JUDGE_SECONDS", 0.6)
    rig = judged_by(lambda _connection, _n: rig.endpoint.done.wait(10))
    picked, seconds = asyncio.run(_timed(rig))
    assert 0.5 < seconds < 0.6 + SLACK
    assert picked == "math" and rig.resolver.last_verdict == DisciplineVerdict("math", "keyword")
    assert rig.resolver.retrieval_candidates == ()


def test_a_slow_answer_within_the_limit_decides(judged_by):
    def answer(connection, _n):
        time.sleep(1.0)  # noqa: TID251 -- wall_clock verifies a real delayed socket response arrives within the limit.
        connection.sendall(_response("200 OK", json.dumps(JUDGED).encode()))

    rig = judged_by(answer)
    picked, seconds = asyncio.run(_timed(rig))
    assert picked == "medical" and 1.0 <= seconds < 1.0 + SLACK
    assert rig.resolver.last_verdict == DisciplineVerdict("medical", "jev", confidence=0.9)
    assert [v.main for v in rig.resolver.retrieval_candidates] == ["medical", "math"]
    # The request is the one sent without a limit.
    (request,) = rig.endpoint.requests
    assert set(request) == {"model", "state", "questions"} and request["state"] == MATH_TEXT


def test_a_rate_limit_falls_back_at_once(judged_by):
    # The client waits six seconds after a 429, which is past the limit, so it does not wait at all.
    rig = judged_by(lambda connection, _n: connection.sendall(_response("429 Too Many Requests")))
    picked, seconds = asyncio.run(_timed(rig))
    assert picked == "math" and seconds < SLACK and len(rig.endpoint.requests) == 1


def test_a_late_answer_changes_neither_this_turn_nor_the_next(judged_by, monkeypatch):
    monkeypatch.setattr(discipline, "JUDGE_SECONDS", 0.5)
    finish, finished, late = threading.Event(), threading.Event(), []

    def drip(connection, n):
        """Every byte restarts httpx's read timeout: this request outlives any timeout it was given."""
        if n > 1:
            connection.sendall(_response("429 Too Many Requests"))
            return
        answer = _response("200 OK", json.dumps(JUDGED).encode())
        for index in range(len(answer) - 1):
            connection.sendall(answer[index:index + 1])
            if finish.wait(0.02):
                connection.sendall(answer[index + 1:])
                return

    rig = judged_by(drip)
    score = rig.pipe._judge.score

    def scoring(*args, **kwargs):
        result = score(*args, **kwargs)
        if result:
            late.append(result)
            finished.set()
        return result

    rig.pipe._judge.score = scoring

    def state():
        return rig.resolver.last_verdict, rig.resolver.retrieval_candidates

    async def turns():
        picked, seconds = await _timed(rig)
        assert picked == "math" and seconds < 0.5 + SLACK and not late
        first = state()
        next_picked, _ = await _timed(rig, "操作系统的进程和线程")
        second = state()
        finish.set()
        assert await asyncio.to_thread(finished.wait, 5)
        await asyncio.sleep(0)
        return first, next_picked, second, state()

    first, next_picked, second, after = asyncio.run(turns())
    assert late == [JUDGED], "the abandoned request must really have been answered"
    assert first == (DisciplineVerdict("math", "keyword"), ())
    assert next_picked == "cs" and second == after == (DisciplineVerdict("cs", "keyword"), ())
    assert rig.logs == ["kev_discipline_timeout"]
