"""The default web search asks Exa, then Tavily, within their free quotas."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import json
import logging
import queue
import socket
import threading
from types import SimpleNamespace

import pytest
import requests

from deeptutor.services.config import default_search_chain
from deeptutor.services.config.provider_runtime import resolve_search_runtime_config
from deeptutor.services.config.readiness import catalog_service_rows
from deeptutor.services.search import quota, web_search
from deeptutor.services.search.providers import auto, exa, tavily

QUERY = "synthetic-query-text"
KEYS = {"EXA_API_KEY": "synthetic-exa-key", "TAVILY_API_KEY": "synthetic-tavily-key"}
EMPTY_CATALOG = {"services": {"search": {"active_profile_id": None, "profiles": []}}}


def reply(status: int = 200, **payload):
    return SimpleNamespace(status_code=status, json=lambda: payload, text=json.dumps(payload))


def exa_reply(*rows, total: float | None = 0.004):
    costs = {} if total is None else {"costDollars": {"total": total}}
    rows = rows or ({"url": "https://a.example/1", "title": "A", "highlights": ["Exa excerpt"]},)
    return reply(results=list(rows), **costs)


def tavily_reply():
    row = {"url": "https://b.example/1", "title": "B", "content": "Tavily summary", "score": 0.5}
    return reply(results=[row], usage={"credits": 1})


@pytest.fixture
def net(monkeypatch):
    """Both providers behind fake HTTP. An answer may be a reply, an error or a function."""
    state = SimpleNamespace(calls=[], exa=exa_reply(), tavily=tavily_reply())
    for name, value in KEYS.items():
        monkeypatch.setenv(name, value)

    def post(url, **kwargs):
        name = "exa" if "exa.ai" in url else "tavily"
        state.calls.append(SimpleNamespace(name=name, url=url, **kwargs))
        answer = getattr(state, name)
        answer = answer() if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(
        "deeptutor.services.search._get_web_search_config", lambda: {"enabled": True}
    )
    monkeypatch.setattr("deeptutor.services.search.load_system_settings", lambda: {})
    state.names = lambda: [call.name for call in state.calls]
    return state


def search(**kwargs):
    return web_search(QUERY, provider="auto", allow_fallback=False, max_results=10, **kwargs)


def used(provider, *, after: int = 0):
    """This month's use after any provider worker has finished its write."""
    wait_for_searches()
    month = quota.MonthlyUsage(quota.usage_file()).this_month(provider)
    assert month[0] >= after
    return month


def wait_for_searches() -> None:
    """Until the background threads have also written the file."""
    for thread in threading.enumerate():
        if thread.name == "web-search":
            thread.join(timeout=10)
            assert not thread.is_alive(), "web search worker did not finish"


def restart() -> None:
    """Forget what the process remembers."""
    quota._REMEMBERED.clear()


def test_exa_is_asked_first_with_nothing_but_the_query(net) -> None:
    result = search()
    [call] = net.calls
    assert call.json == {
        "query": QUERY,
        "type": "lite",
        "numResults": 10,
        "contents": {"highlights": {"maxCharacters": exa.EXCERPT_CHARS}},
    }
    assert call.headers == {"x-api-key": KEYS["EXA_API_KEY"]}
    assert call.allow_redirects is False
    [row] = result["search_results"]
    assert (row["content"], row["url"]) == ("Exa excerpt", "https://a.example/1")
    assert "*Page excerpt:* Exa excerpt" in result["answer"]
    assert result["search_chain"] == {"used": "exa", "skipped": []}
    assert used("exa", after=1) == (1, 0.004)
    assert used("tavily") == (0, 0.0)


@pytest.mark.parametrize(
    ("failure", "cause"),
    [
        (requests.ConnectionError("refused"), "ConnectionError"),
        (requests.ReadTimeout("slow"), "ReadTimeout"),
        (reply(402), "HTTP 402"),
        (reply(429), "HTTP 429"),
        (reply(500), "HTTP 500"),
        (reply(302), "HTTP 302"),
        (reply(unexpected=True), "ValueError"),
    ],
)
def test_tavily_answers_when_exa_fails(net, failure, cause) -> None:
    net.exa = failure
    result = search()
    assert net.names() == ["exa", "tavily"]
    assert result["search_chain"] == {"used": "tavily", "skipped": [f"exa: {cause}"]}
    [row] = result["search_results"]
    assert (row["snippet"], row["content"]) == ("Tavily summary", "")
    assert "*Search summary:* Tavily summary" in result["answer"]
    assert net.calls[-1].json["include_answer"] is False
    assert net.calls[-1].allow_redirects is False
    assert used("tavily", after=1) == (1, 1.0)


def test_exa_without_a_hit_is_an_answer(net) -> None:
    net.exa = reply(results=[], costDollars={"total": 0.004})
    assert search()["search_results"] == []
    assert net.names() == ["exa"]


def test_no_answer_from_either_is_an_error(net) -> None:
    net.exa, net.tavily = reply(402), reply(432)
    with pytest.raises(Exception, match="web search failed: auto: exa: HTTP 402; tavily: HTTP 432") as caught:
        search()
    assert type(caught.value) is Exception
    # Both now rest, and that is still an error: nobody looked at the web.
    with pytest.raises(Exception, match="web search failed: auto: exa: paused; tavily: paused") as caught:
        search()
    assert type(caught.value) is Exception
    assert net.names() == ["exa", "tavily"]


@pytest.mark.parametrize("name", ["exa", "tavily"])
def test_a_provider_without_a_key_is_left_out(net, monkeypatch, name) -> None:
    monkeypatch.delenv(f"{name.upper()}_API_KEY")
    search()
    assert net.names() == [{"exa": "tavily", "tavily": "exa"}[name]]


@pytest.fixture
def expired_exa(monkeypatch):
    """Expire the Exa queue deadline only after its HTTP call is blocked."""
    started, release = threading.Event(), threading.Event()
    now = [1000.0]
    queues = []

    class DeadlineQueue:
        def __init__(self):
            self.queue = queue.SimpleQueue()
            queues.append(self)

        def put(self, value):
            self.queue.put(value)

        def get(self, *, timeout):
            if self is queues[0]:
                assert started.wait(5), "Exa did not start"
                now[0] += timeout
                raise queue.Empty
            return self.queue.get(timeout=5)

    monkeypatch.setattr(auto, "queue", SimpleNamespace(SimpleQueue=DeadlineQueue, Empty=queue.Empty))
    monkeypatch.setattr(auto, "time", SimpleNamespace(monotonic=lambda: now[0]))
    try:
        yield started, release
    finally:
        release.set()
        wait_for_searches()


def test_a_slow_exa_leaves_time_for_tavily(net, expired_exa) -> None:
    started, release = expired_exa

    def slow():
        started.set()
        assert release.wait(30)
        return exa_reply()

    net.exa = slow
    try:
        assert search()["search_chain"] == {"used": "tavily", "skipped": ["exa: TimeoutError"]}
    finally:
        release.set()
        wait_for_searches()


def test_the_callers_time_limit_covers_the_whole_chain(net, expired_exa) -> None:
    started, release = expired_exa

    def slow():
        started.set()
        assert release.wait(30)
        return exa_reply()

    net.exa = slow
    try:
        with pytest.raises(
            Exception,
            match="web search failed: auto: exa: TimeoutError; tavily: no time left",
        ) as caught:
            search(time_limit=0.7)
        assert type(caught.value) is Exception
        assert not quota.PAUSES.active("exa")
    finally:
        release.set()
        wait_for_searches()


def test_a_late_answer_is_still_counted(net, expired_exa) -> None:
    started, release = expired_exa

    def slow():
        started.set()
        assert release.wait(30)
        return exa_reply(total=0.007)

    net.exa = slow
    try:
        with pytest.raises(
            Exception,
            match="web search failed: auto: exa: TimeoutError; tavily: no time left",
        ) as caught:
            search(time_limit=0.6)
        assert type(caught.value) is Exception
    finally:
        release.set()
        wait_for_searches()
    assert used("exa", after=1) == (1, 0.007)


def test_an_unknown_cost_is_counted_at_the_list_price(net) -> None:
    net.exa = exa_reply(total=None)
    search()
    assert used("exa", after=1) == (1, quota.QUOTAS["exa"].assumed_cost)
    net.exa = requests.ReadTimeout("slow")
    search()
    assert used("exa", after=2)[0] == 2


@pytest.mark.parametrize(
    ("failure", "counted"),
    [
        (reply(500), 1),
        (reply(429), 1),
        (requests.ConnectionError("lost while waiting"), 1),
        (requests.ConnectTimeout("no connection"), 0),
        (requests.exceptions.ProxyError("no proxy"), 0),
    ],
)
def test_only_a_request_that_was_surely_not_sent_is_free(net, failure, counted) -> None:
    net.exa = failure
    search()
    used("tavily", after=1)
    wait_for_searches()
    assert used("exa") == (counted, pytest.approx(0.004 * counted))


def test_a_refused_connection_is_recognised_as_not_sent() -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))  # bound, not listening: a connection is refused
        with pytest.raises(requests.ConnectionError) as refused:
            requests.post(
                f"http://127.0.0.1:{probe.getsockname()[1]}",
                timeout=5,
                proxies={"http": "", "https": ""},
            )
    assert auto._never_sent(refused.value)


@pytest.mark.parametrize("broken", ["write", "lock", "damaged file"])
def test_the_limit_holds_without_a_working_usage_file(net, monkeypatch, broken) -> None:
    monkeypatch.setenv("GRADUS_EXA_MONTHLY_USD", "0.012")
    search()
    used("exa", after=1)

    def full(*_args, **_kwargs):
        raise OSError(28, "disk full")

    if broken == "write":
        monkeypatch.setattr(quota, "atomic_write_json", full)
    elif broken == "lock":
        monkeypatch.setattr(quota, "shared_path_lock", full)
    for number in (2, 3):
        if broken == "damaged file":
            wait_for_searches()
            quota.usage_file().write_text("{broken", "utf-8")
        search()
        assert used("exa", after=number) == (number, pytest.approx(0.004 * number))
    assert search()["search_chain"]["skipped"] == ["exa: monthly quota used"]


def test_the_file_catches_up_after_failed_writes(net, monkeypatch) -> None:
    write = quota.atomic_write_json

    def full(*_args, **_kwargs):
        raise OSError(28, "disk full")

    monkeypatch.setattr(quota, "atomic_write_json", full)
    search()
    used("exa", after=1)
    wait_for_searches()
    monkeypatch.setattr(quota, "atomic_write_json", write)
    search()
    used("exa", after=2)
    wait_for_searches()
    restart()
    assert used("exa") == (2, 0.008)


def test_what_another_process_counted_is_kept(net) -> None:
    usage = quota.MonthlyUsage(quota.usage_file())
    usage.add("exa", 0.004)
    remembered = dict(quota._REMEMBERED)
    for _ in range(3):
        usage.add("exa", 0.004)
    quota._REMEMBERED.clear()
    quota._REMEMBERED.update(remembered)  # this process saw only the first search
    usage.add("exa", 0.004)
    assert usage.this_month("exa") == (5, 0.02)


def test_the_monthly_limit_stops_a_provider_until_the_next_month(net, monkeypatch) -> None:
    monkeypatch.setenv("GRADUS_EXA_MONTHLY_USD", "0.008")
    monkeypatch.setattr(quota, "current_month", lambda: "2026-12")
    for number in range(3):
        search()
        used("exa", after=min(number + 1, 2))
    used("tavily", after=1)
    assert net.names() == ["exa", "exa", "tavily"]
    monkeypatch.setenv("GRADUS_TAVILY_MONTHLY_CREDITS", "1")
    with pytest.raises(
        Exception,
        match="web search failed: auto: exa: monthly quota used; tavily: monthly quota used",
    ) as caught:
        search()
    assert type(caught.value) is Exception
    monkeypatch.setattr(quota, "current_month", lambda: "2027-01")
    assert search()["search_chain"]["used"] == "exa"


@pytest.mark.parametrize("raw", ["", "abc", "nan", "-1"])
def test_an_invalid_limit_falls_back_to_the_default(monkeypatch, raw) -> None:
    monkeypatch.setenv("GRADUS_EXA_MONTHLY_USD", raw)
    assert quota.QUOTAS["exa"].limit() == 9.5


@pytest.mark.parametrize(
    ("status", "seconds"),
    [(402, 6 * 3600), (432, 6 * 3600), (433, 6 * 3600), (401, 600), (403, 600), (429, 60)],
)
def test_a_refusal_pauses_the_provider(status, seconds) -> None:
    now = [0.0]
    pauses = quota.Pauses(clock=lambda: now[0])
    pauses.failed("exa", status)
    now[0] = seconds - 1
    assert pauses.active("exa") and not pauses.active("tavily")
    now[0] = seconds + 1
    assert not pauses.active("exa")


def test_two_faults_in_a_row_pause_the_provider() -> None:
    now = [0.0]
    pauses = quota.Pauses(clock=lambda: now[0])
    pauses.failed("exa", None)
    pauses.answered("exa")
    pauses.failed("exa", 503)
    pauses.failed("exa", 400)  # our own bad request is no fault of the provider
    assert not pauses.active("exa")
    pauses.failed("exa", None)
    assert pauses.active("exa")
    now[0] = 61
    assert not pauses.active("exa")
    pauses.failed("exa", None)  # still down: one is enough now
    assert pauses.active("exa")


def test_parallel_searches_are_all_counted_and_survive_a_restart(net) -> None:
    contexts = [copy_context() for _ in range(40)]
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda context: context.run(search), contexts))
    used("exa", after=40)
    wait_for_searches()
    restart()
    assert used("exa") == (40, pytest.approx(0.16))
    saved = json.loads(quota.usage_file().read_text("utf-8"))
    assert QUERY not in json.dumps(saved) and KEYS["EXA_API_KEY"] not in json.dumps(saved)


def test_an_unreadable_or_unwritable_usage_file_does_not_stop_the_search(net, monkeypatch) -> None:
    quota.usage_file().write_text("{broken", "utf-8")
    assert search()["search_chain"]["used"] == "exa"
    assert used("exa", after=1)[0] == 1

    def full(*_args, **_kwargs):
        raise OSError(28, "disk full")

    monkeypatch.setattr(quota, "atomic_write_json", full)
    assert search()["search_chain"]["used"] == "exa"


def test_query_and_keys_stay_out_of_log_and_errors(net, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    echo = {"error": f"{QUERY} {KEYS['EXA_API_KEY']} {KEYS['TAVILY_API_KEY']}"}
    search()
    net.exa, net.tavily = reply(500, **echo), reply(500, **echo)
    with pytest.raises(Exception, match="web search failed: auto: exa: HTTP 500; tavily: HTTP 500") as failed:
        search()
    assert type(failed.value) is Exception
    net.exa = requests.ConnectionError(echo["error"])
    net.tavily = requests.ConnectionError(echo["error"])
    with pytest.raises(Exception, match="web search failed: auto: exa: ConnectionError; tavily: ConnectionError") as lost:
        search()
    assert type(lost.value) is Exception
    shown = caplog.text + str(failed.value) + str(lost.value) + repr(default_search_chain())
    assert "search_step_failed provider=exa cause=HTTP 500" in caplog.text
    for secret in (QUERY, *KEYS.values()):
        assert secret not in shown


def test_an_excerpt_is_cut_and_a_missing_title_becomes_the_address(net) -> None:
    rows = [
        {"url": "https://a.example/1", "title": None, "highlights": ["word " * 900]},
        {"url": "https://a.example/2", "title": "No text", "highlights": []},
        {"title": "no address"},
    ]
    net.exa = exa_reply(*rows)
    long, bare = search()["search_results"]
    assert long["title"] == "https://a.example/1"
    assert exa.EXCERPT_CHARS * 0.7 < len(long["content"]) <= exa.EXCERPT_CHARS
    assert long["content"].endswith("word…")
    assert len(long["snippet"]) <= exa.SNIPPET_CHARS
    assert (bare["content"], bare["snippet"]) == ("", "")


def test_the_chain_is_the_default_only_while_nothing_is_chosen(monkeypatch) -> None:
    def resolve(provider: str | None):
        catalog = EMPTY_CATALOG
        if provider is not None:
            row = {"id": "p", "provider": provider, "api_key": "", "base_url": "", "models": []}
            catalog = {"services": {"search": {"active_profile_id": "p", "profiles": [row]}}}
        return resolve_search_runtime_config(catalog=catalog)

    assert resolve(None).provider == "none"
    assert resolve("auto").status == "missing_credentials"
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic")
    assert (resolve(None).provider, resolve(None).status) == ("auto", "ok")
    assert resolve("auto").status == "ok"
    assert resolve("none").provider == "none"
    assert resolve("brave").provider == "brave"


def test_readiness_counts_the_default_chain(monkeypatch) -> None:
    def row():
        rows = catalog_service_rows(EMPTY_CATALOG)
        return next(row for row in rows if row["id"] == "catalog.search")

    assert row()["configured"] is False
    monkeypatch.setenv("EXA_API_KEY", "synthetic")
    assert row()["configured"] is True


def test_the_settings_page_sees_use_and_state(net, monkeypatch) -> None:
    from fastapi import HTTPException

    from deeptutor.api.routers import settings

    search()
    used("exa", after=1)
    monkeypatch.delenv("TAVILY_API_KEY")
    monkeypatch.setattr(
        settings, "get_current_user", lambda: SimpleNamespace(is_admin=True), raising=True
    )
    status = asyncio.run(settings.get_search_usage())
    first, second = status["providers"]
    assert first == {
        "provider": "exa",
        "state": "ready",
        "requests": 1,
        "used": 0.004,
        "limit": 9.5,
        "unit": "usd",
    }
    assert (second["provider"], second["state"]) == ("tavily", "not_set_up")
    quota.PAUSES.failed("exa", 402)
    assert asyncio.run(settings.get_search_usage())["providers"][0]["state"] == "paused"
    monkeypatch.setenv("GRADUS_EXA_MONTHLY_USD", "0")
    assert asyncio.run(settings.get_search_usage())["providers"][0]["state"] == "quota_used"

    monkeypatch.setattr(settings, "get_current_user", lambda: SimpleNamespace(is_admin=False))
    with pytest.raises(HTTPException) as refused:
        asyncio.run(settings.get_search_usage())
    assert refused.value.status_code == 403


def test_tavily_reports_only_the_status_of_a_refusal(net) -> None:
    net.tavily = reply(432, error="echo of the request")
    with pytest.raises(exa.ProviderHTTPError, match=r"^Tavily API returned HTTP 432\.$"):
        tavily.TavilyProvider(api_key="k").search("q")
