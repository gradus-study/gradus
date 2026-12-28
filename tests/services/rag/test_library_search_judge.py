# MIT-licensed project file (not derived from DeepTutor sources).
from __future__ import annotations

import asyncio
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from deeptutor.services.jev.client import JevClient, JevTransportError
from deeptutor.services.rag.pipelines.library_search.config import LibrarySearchConfig
from deeptutor.services.rag.pipelines.library_search.judge import (
    JevJudge,
    JudgeNotConfigured,
    JudgeUnavailable,
)

KEY = "test-library-search-jev-key-not-a-real-secret"


class _Stub:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.responses: list[tuple[int, Any]] = []
        self.responder = None
        self.hold_response = False
        self.response_started = threading.Event()
        self.release_response = threading.Event()
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return None

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0") or 0)
                raw = self.rfile.read(length)
                try:
                    body = json.loads(raw.decode("utf-8"))
                except Exception:
                    body = {}
                stub.requests.append(
                    {
                        "path": self.path,
                        "authorization": self.headers.get("authorization", ""),
                        "body": body,
                        "raw": raw,
                    }
                )
                if stub.hold_response:
                    stub.response_started.set()
                    stub.release_response.wait(5)
                if stub.responder is not None:
                    status, payload = stub.responder(body)
                else:
                    status, payload = (
                        stub.responses.pop(0)
                        if stub.responses
                        else (200, {"answers": {}})
                    )
                data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("content-type", "application/json")
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        host, port = self.server.server_address[:2]
        return f"http://{host}:{port}/decisions"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=3)


@pytest.fixture
def stub():
    server = _Stub()
    try:
        yield server
    finally:
        server.close()


@pytest.fixture(autouse=True)
def _fast_backoff(monkeypatch):
    async def no_sleep(_attempt: int, _delays: Any) -> None:
        return None

    monkeypatch.setattr(JevClient, "_retry_pause", staticmethod(no_sleep))


def _config(stub: _Stub, **overrides: Any) -> LibrarySearchConfig:
    values = {
        "jev_url": stub.url,
        "jev_api_key_env": "TEST_JEV_KEY",
        "jev_model": "stub/jev",
        "judge_timeout_seconds": 0.5,
    }
    values.update(overrides)
    return LibrarySearchConfig(**values)


def _state_candidates(body: dict[str, Any]) -> list[str]:
    candidates: list[str] = []
    for line in str(body.get("state") or "").splitlines():
        number, separator, text = line.partition(") ")
        if separator and number.isdigit():
            candidates.append(text)
    return candidates


def test_success_sends_state_questions_and_authorization_once(stub) -> None:
    stub.responses = [(200, {"answers": {
        "item1": {"score": 2, "confidence": 1.0},
        "item2": {"score": None},
    }})]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    result = asyncio.run(judge.score("eigenvalue", ["first chunk", "second chunk"]))

    assert result.scores == [2.0, None]
    assert len(stub.requests) == 1
    request = stub.requests[0]
    assert request["authorization"] == f"Bearer {KEY}"
    assert request["body"]["model"] == "stub/jev"
    assert "eigenvalue" in request["body"]["state"]
    sample = request["body"]["questions"]["item1"]
    assert sample["type"] == "score"
    assert "1) first chunk" in request["body"]["state"]
    assert KEY not in json.dumps(request["body"], ensure_ascii=False)


def test_retries_only_transient_statuses_twice(stub) -> None:
    stub.responses = [
        (429, {"error": "rate limit"}),
        (503, {"error": "unavailable"}),
        (200, {"answers": {"item1": {"score": 1.5}}}),
    ]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    result = asyncio.run(judge.score("q", ["candidate"]))
    assert result.scores == [1.5]
    assert len(stub.requests) == 3


def test_batches_complete_700_char_candidates_under_4000_char_state(stub) -> None:
    candidates = [
        f"candidate-{index:02d} " + ("x" * (700 - len(f"candidate-{index:02d} ")))
        for index in range(24)
    ]

    def expected_score(index: int) -> float:
        return 3.0 if index == 23 else (index + 1) / 100

    def respond(body: dict[str, Any]) -> tuple[int, Any]:
        answers = {}
        for index, candidate in enumerate(_state_candidates(body), 1):
            candidate_id = int(candidate.split()[0].rsplit("-", 1)[1])
            answers[f"item{index}"] = {"score": expected_score(candidate_id)}
        return 200, {"answers": answers}

    stub.responder = respond
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    result = asyncio.run(
        judge.score("x" * 900, candidates, max_requests=48)
    )

    expected = [
        3.0 if index == 23 else (index + 1) / 100
        for index in range(24)
    ]
    assert result.scores == expected
    assert result.scores[-1] == max(result.scores)
    assert len(stub.requests) > 1
    assert result.requests_used == len(stub.requests)
    states = [request["body"]["state"] for request in stub.requests]
    assert all(len(state) <= 4000 for state in states)
    observed: list[str] = []
    for request in stub.requests:
        batch = _state_candidates(request["body"])
        observed.extend(batch)
        assert list(request["body"]["questions"]) == [
            f"item{index}" for index in range(1, len(batch) + 1)
        ]
    assert observed == candidates
    assert all(len(candidate) == 700 for candidate in observed)


def test_retry_attempts_share_physical_request_budget(stub) -> None:
    stub.responses = [
        (429, {"error": "rate limit"}),
        (503, {"error": "unavailable"}),
        (200, {"answers": {"item1": {"score": 2}}}),
    ]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    result = asyncio.run(judge.score("q", ["candidate"], max_requests=2))

    assert result.scores == [None]
    assert result.requests_used == 2
    assert result.budget_exhausted is True
    assert len(stub.requests) == 2


def test_non_retryable_4xx_fails_after_one_request(stub) -> None:
    stub.responses = [(403, {"error": "forbidden"})]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    with pytest.raises(JudgeUnavailable) as exc_info:
        asyncio.run(judge.score("q", ["candidate"]))
    assert "403" in str(exc_info.value)
    assert KEY not in str(exc_info.value)
    assert len(stub.requests) == 1


def test_exhausted_retries_fail_without_echoing_body_or_key(stub) -> None:
    stub.responses = [(500, {"error": "server failure " + KEY}) for _ in range(3)]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    with pytest.raises(JudgeUnavailable) as exc_info:
        asyncio.run(judge.score("q", ["candidate"]))
    assert len(stub.requests) == 3
    assert exc_info.value.requests_used == 3
    assert KEY not in str(exc_info.value)
    assert "server failure" not in str(exc_info.value)


def test_malformed_json_is_not_retried(stub) -> None:
    stub.responses = [(200, b"not-json")]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    with pytest.raises(JudgeUnavailable):
        asyncio.run(judge.score("q", ["candidate"]))
    assert len(stub.requests) == 1


def test_timeout_is_bounded_and_safe(stub) -> None:
    stub.hold_response = True
    judge = JevJudge(
        _config(stub, judge_timeout_seconds=0.02),
        environ={"TEST_JEV_KEY": KEY},
    )
    try:
        with pytest.raises(JudgeUnavailable) as exc_info:
            asyncio.run(judge.score("q", ["candidate"]))
    finally:
        stub.release_response.set()
    # A slow machine may not deliver every attempt to the stub, so count what the client made.
    assert exc_info.value.requests_used == 3
    assert "timed out" in str(exc_info.value)
    assert KEY not in str(exc_info.value)


def test_read_timeouts_use_the_same_attempt_budget(monkeypatch) -> None:
    """The transport's timeouts are retried like the old per-attempt httpx call, without a socket."""
    attempts: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(request)
        raise httpx.ReadTimeout("synthetic read timeout", request=request)

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: real_client(
            transport=httpx.MockTransport(handler), **kwargs
        ),
    )
    judge = JevJudge(
        LibrarySearchConfig(
            jev_url="http://127.0.0.1:9/decisions",
            jev_api_key_env="TEST_JEV_KEY",
            jev_model="stub/jev",
            judge_timeout_seconds=0.5,
        ),
        environ={"TEST_JEV_KEY": KEY},
    )
    with pytest.raises(JudgeUnavailable) as exc_info:
        asyncio.run(judge.score("q", ["candidate"]))
    assert len(attempts) == 3
    assert exc_info.value.requests_used == 3
    assert "timed out" in str(exc_info.value)
    assert KEY not in str(exc_info.value)


def test_figure_transport_failure_is_incomplete_unpriced_and_unavailable(monkeypatch) -> None:
    """A dead transport ends the figure batch the way the old client did: no verdict, no cost."""

    async def failing_post(_client, *_args: Any, **_kwargs: Any) -> None:
        raise JevTransportError("transport", 1)

    monkeypatch.setattr(JevClient, "post", failing_post)
    judge = JevJudge(
        LibrarySearchConfig(
            jev_url="http://127.0.0.1:9/decisions",
            jev_api_key_env="TEST_JEV_KEY",
            jev_model="stub/jev",
            judge_timeout_seconds=0.5,
        ),
        environ={"TEST_JEV_KEY": KEY},
    )
    figure = SimpleNamespace(
        caption="矩阵的特征值示意",
        page_context="第 3 页 特征值与特征向量",
        visual_kind="diagram",
    )
    result = asyncio.run(judge.select_figures("特征值怎么求", [figure], max_requests=1))

    assert result.complete is False
    assert result.reason == "unavailable"
    assert result.cost is None
    assert result.requests_used == 1


def test_missing_endpoint_or_key_is_judge_not_configured() -> None:
    judge = JevJudge(LibrarySearchConfig(), environ={})
    with pytest.raises(JudgeNotConfigured):
        asyncio.run(judge.score("q", ["candidate"]))

    judge = JevJudge(
        LibrarySearchConfig(jev_url="http://127.0.0.1:1/decisions", jev_api_key_env="TEST_JEV_KEY"),
        environ={},
    )
    assert judge.is_configured() is False
    with pytest.raises(JudgeNotConfigured):
        asyncio.run(judge.score("q", ["candidate"]))


def test_config_clamps_values_and_never_stores_the_key_value(monkeypatch) -> None:
    monkeypatch.setenv("TEST_JEV_KEY", KEY)
    config = LibrarySearchConfig.from_env({
        "DEEPTUTOR_JEV_URL": "http://127.0.0.1:9/decisions",
        "DEEPTUTOR_JEV_API_KEY_ENV": "TEST_JEV_KEY",
        "DEEPTUTOR_LIBRARY_SEARCH_TOP_K": "999",
        "DEEPTUTOR_LIBRARY_SEARCH_CANDIDATE_POOL": "0",
        "DEEPTUTOR_LIBRARY_SEARCH_MAX_QUERIES": "99",
        "DEEPTUTOR_LIBRARY_SEARCH_MAX_ROUNDS": "0",
        "DEEPTUTOR_LIBRARY_SEARCH_QGATE_THRESHOLD": "9",
        "DEEPTUTOR_LIBRARY_SEARCH_QGATE_MAX_CALLS": "999",
        "DEEPTUTOR_LIBRARY_SEARCH_SEARCH_TIMEOUT_SECONDS": "",
    })
    assert config.top_k == 20
    # The unified cap accepts 1..500; anything else is the default 72.
    assert config.candidate_pool == 72
    assert config.max_queries == 8
    assert config.max_rounds == 1
    assert config.qgate_threshold == 3.0
    assert config.qgate_max_calls == 128
    assert config.search_timeout_seconds == 120.0
    assert config.jev_api_key() == KEY
    assert KEY not in repr(config)

    defaults = LibrarySearchConfig.from_env({})
    assert defaults.qgate_max_calls == 48
    assert defaults.qgate_threshold == 2.0
    assert defaults.max_rounds == 3
    assert defaults.search_timeout_seconds == 120.0

    with pytest.raises(ValueError):
        LibrarySearchConfig.from_env({
            "DEEPTUTOR_JEV_URL": "ftp://127.0.0.1/nope",
            "DEEPTUTOR_JEV_API_KEY_ENV": "TEST_JEV_KEY",
        })


# ---------------------------------------------------------------- Labelled items, aggregate request


def test_a_labelled_item_keeps_its_book_header_when_the_chunk_is_windowed(stub) -> None:
    header = "[书名：Signals and Systems｜学科：engineering/signal] "
    stub.responses = [(200, {"answers": {"item1": {"score": 2}}})]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    asyncio.run(judge.score("eigenvalue", [header + ("y" * 6000)]))
    body = stub.requests[0]["body"]
    assert "书名：Signals and Systems｜学科：engineering/signal]" in body["state"]
    assert len(body["state"]) <= 4000
    assert "适不适合回答这个问题" in body["questions"]["item1"]["instructions"]  # the book-fit sentence rides along


def test_an_unlabelled_item_gets_the_old_instruction(stub) -> None:
    stub.responses = [(200, {"answers": {"item1": {"score": 2}}})]
    judge = JevJudge(_config(stub), environ={"TEST_JEV_KEY": KEY})
    asyncio.run(judge.score("q", ["plain chunk"]))
    assert "适不适合回答这个问题" not in stub.requests[0]["body"]["questions"]["item1"]["instructions"]


class _OneShotClient:
    """A JevClient double: one physical attempt, then this status."""

    def __init__(self, status_code: int) -> None:
        self.posted = SimpleNamespace(
            attempts=1,
            response=SimpleNamespace(status_code=status_code, json=lambda: {}),
        )
        self.calls = 0

    async def post(self, _body, **_kwargs):  # noqa: ANN001, ANN202
        self.calls += 1
        return self.posted


def test_a_4xx_stays_fatal_when_it_consumes_the_last_budgeted_attempt() -> None:
    """Only a retryable status becomes a degraded result when the budget ends."""
    judge = _unit_judge()
    with pytest.raises(JudgeUnavailable, match="403"):
        asyncio.run(
            judge._score_batch(
                _OneShotClient(403),
                query="q",
                candidates=["candidate"],
                type_flags=[False],
                intent=None,
                max_requests=1,
            )
        )


def test_a_retryable_status_degrades_when_it_consumes_the_last_budgeted_attempt() -> None:
    judge = _unit_judge()
    result, attempts, exhausted = asyncio.run(
        judge._score_batch(
            _OneShotClient(503),
            query="q",
            candidates=["candidate"],
            type_flags=[False],
            intent=None,
            max_requests=1,
        )
    )
    assert attempts == 1
    assert exhausted is True
    assert result.scores == [None]


def _unit_judge() -> JevJudge:
    """A judge with no server: the doubles above answer in-process."""
    return JevJudge(
        LibrarySearchConfig(
            jev_url="http://127.0.0.1:9/decisions",
            jev_api_key_env="TEST_JEV_KEY",
            jev_model="stub/jev",
            judge_timeout_seconds=0.5,
        ),
        environ={"TEST_JEV_KEY": KEY},
    )
