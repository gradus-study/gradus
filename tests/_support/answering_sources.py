# MIT-licensed project file (not derived from DeepTutor sources).
"""Outside servers that the product's own ``rag`` and ``web_search`` ask, answering from memory."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote
from xml.sax.saxutils import escape

import httpx
import pytest
import requests

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.multi_user import paths

KIWIX = "http://kiwix.test"
WEKNORA = "http://127.0.0.1:8980"
LIGHTRAG_SERVER = "http://127.0.0.1:9621"
#: IMA downloads the document of a shorter passage.
IMA_FILLER = " It is explained at length in the text that follows." * 5


class OutsideServers:
    """The servers of connected libraries and of the web search, and the libraries on them.

    Each library is the administrator's, and answers every query with all its rows.
    """

    def __init__(self) -> None:
        self._rows: dict[str, list[tuple[str, str]]] = {}
        #: Raised in place of every answer, as when the network is down.
        self.failure: Exception | None = None
        self.lightrag_server_answer: dict[str, Any] = {}
        #: The body of each request to the LightRAG server.
        self.lightrag_server_requests: list[dict[str, Any]] = []
        self.arxiv_feed = ""
        self.web_results: list[dict[str, str]] = []
        #: What each server was asked: ``(server, query)``.
        self.asked: list[tuple[str, str]] = []
        self.unserved: list[str] = []

    @staticmethod
    def _manager() -> KnowledgeBaseManager:
        return KnowledgeBaseManager(base_dir=str(paths.ADMIN_WORKSPACE_ROOT / "knowledge_bases"))

    def kiwix(self, name: str, *articles: tuple[str, str]) -> None:
        self._rows[name] = list(articles)
        self._manager().register_kiwix_kb(name, KIWIX, name, zim_title="Archive")

    def ima(self, name: str, *documents: tuple[str, str]) -> None:
        self._rows[name] = list(documents)
        self._manager().register_ima_kb(name, "client", "key", name)

    def weknora(self, name: str, *chunks: tuple[str, str]) -> None:
        self._rows[name] = list(chunks)
        self._manager().register_weknora_kb(name, WEKNORA, "secret", name)

    def lightrag_server(self, name: str, answer: str, *files: str, search_mode: str = "") -> None:
        """A LightRAG server, whose answer names the files that it comes from."""
        self.lightrag_server_answer = {
            "response": answer,
            "references": [
                {"reference_id": str(number), "file_path": file}
                for number, file in enumerate(files, 1)
            ],
        }
        self._manager().register_lightrag_server_kb(name, LIGHTRAG_SERVER, search_mode=search_mode)

    def _answer(self, request: httpx.Request) -> httpx.Response:
        if self.failure is not None:
            raise self.failure
        path = unquote(request.url.path)
        served = {
            "export.arxiv.org": self._arxiv,
            "kiwix.test": self._kiwix,
            "ima.qq.com": self._ima,
            "127.0.0.1": self._local,
        }.get(request.url.host)
        response = served(path, request) if served else None
        if response is None:
            self.unserved.append(str(request.url))
            return httpx.Response(404)
        return response

    def _kiwix(self, path: str, request: httpx.Request) -> httpx.Response | None:
        if path == "/search":
            name = request.url.params["books.name"]
            self.asked.append((name, request.url.params["pattern"]))
            items = "".join(
                f"<item><title>{escape(title)}</title><link>/content/{name}/A/{index}</link></item>"
                for index, (title, _body) in enumerate(self._rows[name])
            )
            return httpx.Response(200, text=f"<rss><channel>{items}</channel></rss>")
        _, _, name, _, _, index = path.split("/")
        return httpx.Response(
            200, text=self._rows[name][int(index)][1], headers={"content-type": "text/plain"}
        )

    def _ima(self, path: str, request: httpx.Request) -> httpx.Response | None:
        body = json.loads(request.content)
        name = body["knowledge_base_id"]
        if path.endswith("/search_knowledge"):
            self.asked.append((name, body["query"]))
        elif not path.endswith("/get_knowledge_list"):
            return None
        rows = [
            {"media_id": f"{name}-{index}", "title": title, "highlight_content": text + IMA_FILLER}
            for index, (title, text) in enumerate(self._rows[name])
        ]
        return httpx.Response(200, json={"code": 0, "data": {"info_list": rows, "is_end": True}})

    def _arxiv(self, path: str, request: httpx.Request) -> httpx.Response | None:
        if path != "/api/query":
            return None
        self.asked.append(("arxiv", request.url.params["search_query"]))
        return httpx.Response(200, text=self.arxiv_feed)

    def _local(self, path: str, request: httpx.Request) -> httpx.Response | None:
        if request.url.port == 9621 and path == "/query":
            self.lightrag_server_requests.append(json.loads(request.content))
            return httpx.Response(200, json=self.lightrag_server_answer)
        if not path.endswith("/knowledge-search"):
            return None
        body = json.loads(request.content)
        self.asked.append((body["knowledge_base_id"], body["query"]))
        rows = [
            {"id": title, "content": text} for title, text in self._rows[body["knowledge_base_id"]]
        ]
        return httpx.Response(200, json={"data": rows})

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
