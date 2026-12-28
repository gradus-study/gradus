"""Mocked tests for the Jina-backed page reader."""

from __future__ import annotations

import logging

import pytest

from deeptutor.services.search.page_reader import fetch_url_as_markdown


class _Response:
    def __init__(self, status=200, text="## Article\nReadable content", headers=None):
        self.status_code = status
        self.text = text
        self.headers = headers or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def aiter_bytes(self):
        yield self.text.encode()


class _Client:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    def stream(self, method, url, **kwargs):
        assert method == "GET"
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def _factory(client):
    return lambda **_: client


async def _no_sleep(_delay):
    return None


@pytest.mark.asyncio
async def test_keyless_success_uses_jina_and_original_citation_url(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    client = _Client([_Response(headers={"x-usage-tokens": "9"})])
    result = await fetch_url_as_markdown(
        "https://example.org/a", client_factory=_factory(client), host_validator=lambda _: False
    )
    assert result.ok and result.url == "https://example.org/a"
    target, kwargs = client.calls[0]
    assert target == "https://r.jina.ai/https://example.org/a"
    assert kwargs["headers"] == {"X-Retain-Images": "none", "X-Retain-Links": "none"}


@pytest.mark.asyncio
async def test_429_then_success_waits_exponentially(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    client = _Client([_Response(429), _Response(200, "ok")])
    waits = []

    async def sleep(value):
        waits.append(value)

    result = await fetch_url_as_markdown(
        "https://example.org",
        client_factory=_factory(client),
        host_validator=lambda _: False,
        sleep=sleep,
        jitter=lambda *_: 0,
    )
    assert result.ok and waits == [2]


@pytest.mark.asyncio
async def test_exhausted_429_retries_once_with_key_without_logging_key(monkeypatch, caplog):
    import logging

    monkeypatch.setenv("JINA_API_KEY", "secret-test-key")
    client = _Client(
        [_Response(429), _Response(429), _Response(429), _Response(429), _Response(200)]
    )
    with caplog.at_level(logging.INFO, logger="deeptutor.services.search.page_reader"):
        result = await fetch_url_as_markdown(
            "https://example.org",
            client_factory=_factory(client),
            host_validator=lambda _: False,
            sleep=_no_sleep,
            jitter=lambda *_: 0,
        )
    assert result.ok
    assert "Authorization" not in client.calls[0][1]["headers"]
    assert client.calls[-1][1]["headers"]["Authorization"] == "Bearer secret-test-key"
    assert "used_key=True" in caplog.text
    assert "secret-test-key" not in caplog.text


@pytest.mark.asyncio
async def test_429_without_key_returns_rate_limit_error(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    client = _Client([_Response(429)] * 4)
    result = await fetch_url_as_markdown(
        "https://example.org",
        client_factory=_factory(client),
        host_validator=lambda _: False,
        sleep=_no_sleep,
        jitter=lambda *_: 0,
    )
    assert not result.ok and "rate limit" in result.error.lower()


@pytest.mark.asyncio
async def test_retry_after_zero_retries_immediately_once(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    client = _Client([_Response(429, headers={"Retry-After": "0"}), _Response(200, "ok")])
    waits = []

    async def sleep(delay):
        waits.append(delay)

    result = await fetch_url_as_markdown(
        "https://example.org",
        client_factory=_factory(client),
        host_validator=lambda _: False,
        sleep=sleep,
        jitter=lambda *_: 0,
    )
    assert result.ok and waits == [0]


@pytest.mark.asyncio
async def test_large_retry_after_skips_wait_and_uses_reserved_key_budget(monkeypatch):
    monkeypatch.setenv("JINA_API_KEY", "key")
    client = _Client(
        [
            _Response(429, headers={"Retry-After": "99999"}),
            _Response(200, "Title: Example\n\nbody"),
        ]
    )
    waits = []
    now = [0.0]

    async def sleep(delay):
        waits.append(delay)
        now[0] += delay

    result = await fetch_url_as_markdown(
        "https://example.org",
        timeout_s=4,
        client_factory=_factory(client),
        host_validator=lambda _: False,
        sleep=sleep,
        clock=lambda: now[0],
        jitter=lambda *_: 0,
    )
    assert result.ok and waits == []
    assert len(client.calls) == 2
    assert client.calls[1][1]["headers"]["Authorization"] == "Bearer key"


@pytest.mark.asyncio
async def test_http_date_retry_after_is_honoured(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from email.utils import format_datetime

    from deeptutor.services.search import page_reader as wf

    monkeypatch.delenv("JINA_API_KEY", raising=False)
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now if tz is not None else now.replace(tzinfo=None)

    monkeypatch.setattr(wf, "datetime", FrozenDatetime)
    retry_at = format_datetime(now + timedelta(seconds=3))
    client = _Client([_Response(429, headers={"Retry-After": retry_at}), _Response(200, "ok")])
    waits = []

    async def sleep(delay):
        waits.append(delay)

    result = await fetch_url_as_markdown(
        "https://example.org",
        client_factory=_factory(client),
        host_validator=lambda _: False,
        sleep=sleep,
        jitter=lambda *_: 0,
    )
    assert result.ok and 2 <= waits[0] <= 4


@pytest.mark.asyncio
async def test_private_host_is_refused_before_jina():
    client = _Client([_Response()])
    result = await fetch_url_as_markdown("http://127.0.0.1", client_factory=_factory(client))
    assert not result.ok and client.calls == []


@pytest.mark.asyncio
async def test_max_chars_truncation():
    client = _Client([_Response(text="abcdefghij")])
    result = await fetch_url_as_markdown(
        "https://example.org",
        max_chars=4,
        client_factory=_factory(client),
        host_validator=lambda _: False,
    )
    assert result.truncated and result.markdown.startswith("abcd")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "https://example.org/a/../../../../x?y=1",
        "https://example.org/a/%2e%2e/x",
    ],
)
async def test_dot_segments_are_rejected_before_jina(url):
    client = _Client([_Response()])
    result = await fetch_url_as_markdown(
        url,
        client_factory=_factory(client),
        host_validator=lambda _: False,
    )
    assert not result.ok and "dot segments" in result.error
    assert client.calls == []


@pytest.mark.asyncio
async def test_userinfo_is_rejected_before_jina():
    client = _Client([_Response()])
    result = await fetch_url_as_markdown(
        "https://user:pass@example.org/page",
        client_factory=_factory(client),
        host_validator=lambda _: False,
    )
    assert not result.ok and client.calls == []


@pytest.mark.asyncio
async def test_fragment_is_encoded_and_unicode_hostname_is_idna_encoded():
    client = _Client([_Response()])
    result = await fetch_url_as_markdown(
        "https://例え.テスト/path#section",
        client_factory=_factory(client),
        host_validator=lambda _: False,
    )
    assert result.ok
    assert client.calls[0][0] == ("https://r.jina.ai/https://xn--r8jz45g.xn--zckzah/path%23section")


@pytest.mark.asyncio
async def test_logs_numeric_usage_without_logging_key(monkeypatch, caplog):
    monkeypatch.setenv("JINA_API_KEY", "never-log-this")
    client = _Client([_Response(headers={"x-usage-tokens": "12"})])
    with caplog.at_level(logging.INFO, logger="deeptutor.services.search.page_reader"):
        await fetch_url_as_markdown(
            "https://example.org", client_factory=_factory(client), host_validator=lambda _: False
        )
    assert "used_key=False" in caplog.text
    assert "usage_tokens=12" in caplog.text
    assert "rate_limits=0" in caplog.text
    assert "backoff_seconds=0.000" in caplog.text
    assert "status=200" in caplog.text
    assert "never-log-this" not in caplog.text


@pytest.mark.asyncio
async def test_a_slow_trickle_cannot_outlast_the_fetch_deadline(monkeypatch) -> None:
    import asyncio as _asyncio

    from deeptutor.services.search import page_reader as wf
    from tests._support.timing import HeldAsyncioTimers

    timers = HeldAsyncioTimers(monkeypatch, 0.2)
    chunks = _asyncio.Queue()
    consumed = _asyncio.Queue()

    class _SlowStream:
        status_code = 200
        headers: dict = {}

        async def aiter_bytes(self):
            while True:
                yield await chunks.get()
                consumed.put_nowait(True)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class _Client:
        def stream(self, *args, **kwargs):
            return _SlowStream()

    pending = _asyncio.create_task(
        wf._jina_request(_Client(), "https://r.jina.ai/https://example.org/", {}, 0.2)
    )
    deadline = await timers.next()
    for _ in range(3):
        chunks.put_nowait(b"x")
        await _asyncio.wait_for(consumed.get(), timeout=5)
        assert not pending.done()
    timers.fire(deadline)
    with pytest.raises(TimeoutError):
        await _asyncio.wait_for(pending, timeout=5)
