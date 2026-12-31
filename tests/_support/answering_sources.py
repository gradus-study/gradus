# MIT-licensed project file (not derived from DeepTutor sources).
"""Outside servers that the product's own ``rag`` and ``web_search`` ask, answering from memory."""

from __future__ import annotations

import json
import re
from urllib.parse import unquote

import httpx
import pytest
import requests


class OutsideServers:
    """The servers of connected libraries and of the web search, and the libraries on them.

    Each library is the administrator's, and answers every query with all its rows.
    """

    def __init__(self) -> None:
        #: Raised in place of every answer, as when the network is down.
        self.failure: Exception | None = None
        self.arxiv_feed = ""
        self.web_results: list[dict[str, str]] = []
        #: What each server was asked: ``(server, query)``.
        self.asked: list[tuple[str, str]] = []
        self.unserved: list[str] = []

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.failure is not None:
            raise self.failure
        path = unquote(request.url.path)
        served = {
            "export.arxiv.org": self._arxiv,
        }.get(request.url.host)
        response = served(path, request) if served else None
        if response is None:
            self.unserved.append(str(request.url))
            return httpx.Response(404)
        return response

    def _arxiv(self, path: str, request: httpx.Request) -> httpx.Response | None:
        if path != "/api/query":
            return None
        self.asked.append(("arxiv", request.url.params["search_query"]))
        return httpx.Response(200, text=self.arxiv_feed)

    def _web(self, request: requests.PreparedRequest) -> requests.Response:
        assert request.url == "https://google.serper.dev/search"
        self.asked.append(("web", json.loads(request.body)["q"]))
        response = requests.Response()
        response.status_code = 200
        response._content = json.dumps({"organic": self.web_results}).encode()
        return response

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Answer below the HTTP clients, so that the product builds and uses its own."""

        async def answer(_transport, request):
            await request.aread()
            return self._answer(request)

        def answer_now(_transport, request):
            request.read()
            return self._answer(request)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", answer)
        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", answer_now)
        monkeypatch.setattr(
            requests.adapters.HTTPAdapter,
            "send",
            lambda _adapter, request, **_options: self._web(request),
        )


#: The number that a formatter writes in front of a row.
ROW_NUMBER = re.compile(r"(?m)^[ \t]*(?:[-*+][ \t]+)?(?:#{1,6}[ \t]*)?(?:\*\*)?\[(\d+)\]")


def number_shown_for(text: str, passage: str) -> int:
    """The citation number in front of the row that holds ``passage``."""
    before, found, _ = text.partition(passage)
    assert found, f"not shown to the model: {passage}"
    line_end = text.find("\n", len(before))
    numbers = ROW_NUMBER.findall(text[: line_end if line_end >= 0 else None])
    assert numbers, f"no citation number: {passage}"
    return int(numbers[-1])
