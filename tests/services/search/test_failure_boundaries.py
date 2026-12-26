# MIT-licensed project file (not derived from DeepTutor sources).
"""Caller-visible failures using real providers over HTTP transport substitutes."""

import asyncio
import json
import socket

import httpx
import pytest
import requests

from deeptutor.services.search.providers.auto import AutoSearchProvider, SearchChainError
from deeptutor.services.search.source_filter import filter_web_search_response
from deeptutor.services.search.types import Citation, SearchResult, WebSearchResponse
from deeptutor.services.search.web_service import FetchQuery, WebServiceError
from deeptutor.services.search.web_service_impl import WebServiceFacade


@pytest.fixture
def chain(monkeypatch):
    monkeypatch.setenv("EXA_API_KEY", "synthetic-exa")
    monkeypatch.setenv("TAVILY_API_KEY", "synthetic-tavily")
    calls = []
    replies = {
        "exa": (200, {"results": []}),
        "tavily": (
            200,
            {
                "results": [
                    {"title": "Notes", "url": "https://notes.example/1", "content": "Summary"}
                ]
            },
        ),
    }

    def send(_self, request, **_options):
        name = "exa" if request.url.startswith("https://api.exa.ai/") else "tavily"
        calls.append(name)
        answer = replies[name]
        if isinstance(answer, Exception):
            raise answer
        status, payload = answer
        response = requests.Response()
        response.status_code = status
        response.url = request.url
        response.request = request
        response.headers["Content-Type"] = "application/json"
        response._content = json.dumps(payload).encode()
        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return AutoSearchProvider(), replies, calls


@pytest.mark.parametrize(
    "failure,cause,paused",
    [
        ((401, {"error": "synthetic-key-rejected"}), "HTTP 401", True),
        ((429, {}), "HTTP 429", True),
        ((402, {}), "HTTP 402", True),
        (requests.ReadTimeout("synthetic-timeout"), "ReadTimeout", False),
        ((200, {"results": None}), "ValueError", False),
    ],
    ids=["bad-key", "rate-limit", "no-credit", "timeout", "malformed"],
)
def test_chain_fallback_and_next_request_after_provider_failure(chain, failure, cause, paused):
    provider, replies, calls = chain
    replies["exa"] = failure
    first = provider.search("synthetic question")
    assert first.metadata["search_chain"] == {"used": "tavily", "skipped": [f"exa: {cause}"]}
    assert [(row.url, row.snippet) for row in first.search_results] == [
        ("https://notes.example/1", "Summary")
    ]
    replies["exa"] = (200, {"results": []})
    second = provider.search("another synthetic question")
    if paused:
        assert second.metadata["search_chain"] == {"used": "tavily", "skipped": ["exa: paused"]}
        assert calls == ["exa", "tavily", "tavily"]
    else:
        assert second.metadata["search_chain"] == {"used": "exa", "skipped": []}
        assert second.search_results == []
        assert calls == ["exa", "tavily", "exa"]


def test_both_monthly_budgets_exhausted_fail_without_sending_a_request(chain, monkeypatch):
    provider, _, calls = chain
    monkeypatch.setenv("GRADUS_EXA_MONTHLY_USD", "0")
    monkeypatch.setenv("GRADUS_TAVILY_MONTHLY_CREDITS", "0")
    with pytest.raises(
        SearchChainError, match=r"^exa: monthly quota used; tavily: monthly quota used$"
    ):
        provider.search("synthetic question")
    assert calls == []


@pytest.fixture
def reader_http(monkeypatch):
    monkeypatch.delenv("JINA_API_KEY", raising=False)
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))]
    )
    calls = []
    transport = httpx.MockTransport(lambda _request: httpx.Response(500))

    async def send(_self, request):
        calls.append(str(request.url))
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    return transport, calls


@pytest.mark.parametrize("url", ["http://127.0.0.1/", "http://[::1]/", "http://169.254.169.254/"])
def test_private_page_is_rejected_before_contacting_reader(reader_http, url):
    _, calls = reader_http
    with pytest.raises(WebServiceError) as caught:
        asyncio.run(WebServiceFacade().fetch(FetchQuery(url=url)))
    assert caught.value.source_status.error_code == "disallowed_host"
    assert calls == []


@pytest.mark.parametrize(
    "host,resolve",
    [
        ("unknown.example", "failure"),
        ("localhost", "success"),
        ("printer.local", "success"),
    ],
    ids=["dns-resolution-fails", "localhost", "local-domain"],
)
def test_unresolved_and_local_page_hosts_are_rejected(reader_http, monkeypatch, host, resolve):
    _, calls = reader_http

    def getaddrinfo(*_args, **_kwargs):
        if resolve == "failure":
            raise socket.gaierror("synthetic lookup failure")
        return [(2, 1, 6, "", ("93.184.216.34", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    with pytest.raises(WebServiceError) as caught:
        asyncio.run(WebServiceFacade().fetch(FetchQuery(url=f"https://{host}/")))
    assert caught.value.source_status.error_code == "disallowed_host"
    assert calls == []


def test_reader_redirect_to_private_host_is_not_followed(reader_http):
    transport, calls = reader_http
    transport.handler = lambda _request: httpx.Response(
        302, headers={"location": "http://169.254.169.254/latest/meta-data/"}
    )
    with pytest.raises(WebServiceError) as caught:
        asyncio.run(WebServiceFacade().fetch(FetchQuery(url="https://notes.example/")))
    assert caught.value.source_status.error_code == "upstream_error"
    assert calls == ["https://r.jina.ai/https://notes.example/"]


class Chunks(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield b"a" * (4 * 1024 * 1024)
        yield b"overflow"


@pytest.mark.parametrize("declared", [True, False], ids=["content-length", "streamed"])
def test_reader_rejects_oversized_page_instead_of_returning_partial_content(reader_http, declared):
    transport, _ = reader_http
    transport.handler = lambda _request: (
        httpx.Response(200, headers={"content-length": str(4 * 1024 * 1024 + 1)}, content=b"")
        if declared
        else httpx.Response(200, stream=Chunks())
    )
    with pytest.raises(WebServiceError) as caught:
        asyncio.run(WebServiceFacade().fetch(FetchQuery(url="https://notes.example/")))
    assert caught.value.source_status.error_code == "too_large"


@pytest.mark.parametrize(
    "body,charset,expected",
    [
        (b"caf\xe9", "iso-8859-1", "café"),
        (b"notes \xff end", "utf-8", "notes \ufffd end"),
        ("学习笔记".encode(), "invented-charset", "学习笔记"),
        (b"\xef\xbb\xbf" + "学习".encode(), "iso-8859-1", "学习"),
    ],
    ids=["declared-charset", "invalid-byte", "unknown-charset", "bom-overrides-header"],
)
def test_reader_decoding_keeps_citable_text_when_encoding_is_bad(
    reader_http, body, charset, expected
):
    transport, _ = reader_http
    transport.handler = lambda _request: httpx.Response(
        200, content=body, headers={"content-type": f"text/plain; charset={charset}"}
    )
    page = asyncio.run(WebServiceFacade().fetch(FetchQuery(url="https://notes.example/")))
    assert (page.text, page.url, page.truncated) == (expected, "https://notes.example/", False)


@pytest.mark.parametrize(
    "trusted,blocked,urls,kept",
    [
        (
            ["*.school.example"],
            [],
            [
                "https://school.example/notes",
                "https://dept.school.example/notes",
                "https://evilschool.example/notes",
                "https://school.example.attacker.example/notes",
                "https://school.example@attacker.example/notes",
            ],
            ["https://school.example/notes", "https://dept.school.example/notes"],
        ),
        (
            [],
            ["SCHOOL.EXAMPLE."],
            [
                "https://school.example/notes",
                "https://dept.school.example/notes",
                "https://evilschool.example/notes",
            ],
            ["https://evilschool.example/notes"],
        ),
    ],
    ids=["trusted-host-boundaries", "blocked-host-boundaries"],
)
def test_domain_policy_filters_results_and_citations_without_stale_answer(
    trusted, blocked, urls, kept
):
    response = WebSearchResponse(
        query="synthetic",
        provider="synthetic",
        answer="Provider answer using [1] and [3].",
        search_results=[SearchResult(title="Notes", url=url, snippet="Notes") for url in urls],
        citations=[
            Citation(id=index, reference=f"[{index}]", title="Notes", url=url)
            for index, url in enumerate(urls, 1)
        ],
    )
    result = filter_web_search_response(response, trusted_domains=trusted, blocked_domains=blocked)
    assert [row.url for row in result.search_results] == kept
    assert [(row.id, row.reference, row.url) for row in result.citations] == [
        (index, f"[{index}]", url) for index, url in enumerate(kept, 1)
    ]
    assert result.answer == ""
    assert result.metadata["source_filter"]["answer_invalidated"] is True
