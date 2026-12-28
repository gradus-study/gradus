"""Each source's real handlers, driven through the facade over scripted HTTP."""

from __future__ import annotations

import asyncio
import hashlib
import socket
import traceback
from types import SimpleNamespace

import httpx
from pydantic import SecretStr
import pytest
import requests

import deeptutor.services.search as search_package
from deeptutor.services.search.providers import brave
from deeptutor.services.search.sources import _http, arxiv, source_for
from deeptutor.services.search.sources import zotero as zotero_source
from deeptutor.services.search.web_service import FetchQuery, SearchQuery, WebServiceError
from deeptutor.services.search.web_service_impl import WebServiceFacade
from tests._support.pdf_fixtures import PDFBuilder

REPO = "https://github.com/owner/repo"
SHA = "a" * 40
ZOTERO = {"zotero": {"user_id": SecretStr("42"), "api_key": SecretStr("SEKRET")}}
TIMEOUTS = [httpx.ReadTimeout("x"), httpx.ConnectTimeout("x"), TimeoutError()]


async def _fake_delay(seconds: float) -> None:
    loop = asyncio.get_running_loop()
    reached = loop.create_future()
    handle = loop.call_later(seconds, reached.set_result, None)
    try:
        await reached
    finally:
        handle.cancel()


def fetch(service, **query):
    return asyncio.run(service.fetch(FetchQuery(**query)))


def fetch_error(service, **query) -> WebServiceError:
    with pytest.raises(WebServiceError) as caught:
        fetch(service, **query)
    return caught.value


def fetch_code(service, **query):
    return fetch_error(service, **query).source_status.error_code


def search(service, source, **query):
    query.setdefault("query", "attention")
    return asyncio.run(service.search(SearchQuery(sources=[source], **query)))


def search_code(service, source, **query):
    response = search(service, source, **query)
    assert response.results == []
    return response.per_source[0].error_code


# --- arXiv -----------------------------------------------------------------


def entry(identifier, published="2020-01-01T00:00:00Z"):
    return (
        f"<entry><id>http://arxiv.org/abs/{identifier}</id><title>T {identifier}</title>"
        f"<summary>Abstract</summary><author><name>Ada</name></author>"
        f"<published>{published}</published><updated>{published}</updated></entry>"
    )


def feed(*entries):
    return ('<feed xmlns="http://www.w3.org/2005/Atom">' + "".join(entries) + "</feed>").encode()


@pytest.fixture(scope="module")
def pdf():
    document = PDFBuilder()
    for number in range(3):
        document.add_page().text((40, 802), f"Page {number + 1}. Figure {number + 1}: diagram.")
    return document.to_bytes()


def serve_paper(web, body, identifier="2001.00001v2"):
    def handler(request):
        if request.url.path == "/api/query":
            return httpx.Response(200, content=feed(entry(identifier)))
        return httpx.Response(200, content=body)

    web.handler = handler


def test_arxiv_hit_ref_fetches_the_same_paper(web, pdf, tmp_path):
    serve_paper(web, pdf)
    service = web.service()
    hit = search(service, "arxiv").results[0]
    assert hit.ref == "arxiv:2001.00001v2"

    page = fetch(service, ref=hit.ref, pages=[2], figures=True)

    assert web.requests[1].url.params["id_list"] == "2001.00001v2"
    assert page.meta == hit
    assert (page.source_id, page.content_type, page.total_pages) == ("arxiv", "application/pdf", 3)
    assert [row.page for row in page.pages] == [2] and "Page 2" in page.text
    assert [image.page for image in page.images] == [2]
    assert page.images[0].png.startswith(b"\x89PNG")
    digest = hashlib.sha256(pdf).hexdigest()
    assert page.sha256 == digest
    assert [p.name for p in (tmp_path / "research").iterdir()] == [f"{digest}.pdf"]
    assert (tmp_path / "research" / f"{digest}.pdf").read_bytes() == pdf


def test_arxiv_cache_failure_keeps_the_page(web, pdf, tmp_path):
    (tmp_path / "research").write_text("not a directory")
    serve_paper(web, pdf)
    assert fetch(web.service(), ref="arxiv:2001.00001").total_pages == 3


def test_arxiv_text_respects_max_chars(web, pdf):
    serve_paper(web, pdf)
    page = fetch(web.service(), ref="arxiv:2001.00001", max_chars=5)
    assert (len(page.text), page.truncated) == (5, True)


def test_arxiv_search_returns_twenty(web):
    web.handler = lambda request: httpx.Response(
        200,
        content=feed(
            *(entry(f"2001.{i:05d}v1") for i in range(int(request.url.params["max_results"])))
        ),
    )
    assert len(search(web.service(), "arxiv", limit=20).results) == 20
    assert web.requests[0].url.params["max_results"] == "20"


@pytest.mark.parametrize("limit, requested", [(4, "8"), (20, "30")])
def test_arxiv_year_filter_overfetches(web, limit, requested):
    web.handler = lambda request: httpx.Response(
        200,
        content=feed(
            *(
                entry(f"2001.{i:05d}v1", f"{2018 if i % 2 else 2022}-01-01T00:00:00Z")
                for i in range(int(request.url.params["max_results"]))
            )
        ),
    )
    results = search(web.service(), "arxiv", limit=limit, since_year=2020).results
    assert web.requests[0].url.params["max_results"] == requested
    assert len(results) == min(limit, int(requested) // 2)
    assert {hit.published[:4] for hit in results} == {"2022"}


def test_arxiv_sorts_by_date(web):
    web.answer(
        200, content=feed(entry("2001.00001v1", "2020-01-01"), entry("2101.00001v1", "2021-01-01"))
    )
    results = search(web.service(), "arxiv", sort="date").results
    params = web.requests[0].url.params
    assert (params["sortBy"], params["sortOrder"]) == ("submittedDate", "descending")
    assert [hit.published for hit in results] == ["2021-01-01", "2020-01-01"]


def test_arxiv_paces_sequential_and_concurrent_calls_of_every_service(web, pdf, clock):
    serve_paper(web, pdf)
    service = web.service()

    async def run():
        query = SearchQuery(query="x", sources=["arxiv"])
        await asyncio.gather(service.search(query), web.service().search(query))
        await web.service().fetch(FetchQuery(ref="arxiv:2001.00001"))

    asyncio.run(run())
    assert sorted(clock.sleeps) == [3.0, 6.0]
    clock.now += 7
    search(service, "arxiv")
    assert clock.sleeps[-1] == 2.0
    clock.now += 60
    search(service, "arxiv")
    assert len(clock.sleeps) == 3


STATUS_CODES = [
    (404, "not_found"),
    (429, "rate_limited"),
    (401, "invalid_credentials"),
    (403, "upstream_error"),
    (500, "upstream_error"),
    (503, "upstream_error"),
]


@pytest.mark.parametrize("status, code", STATUS_CODES)
def test_arxiv_status_codes(web, status, code):
    web.answer(status)
    assert search_code(web.service(), "arxiv") == code
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == code


@pytest.mark.parametrize("error", TIMEOUTS)
def test_arxiv_and_github_timeouts(web, error):
    web.fail(error)
    assert search_code(web.service(), "arxiv") == "timeout"
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == "timeout"
    assert fetch_code(web.service(), url=REPO) == "timeout"


@pytest.mark.parametrize(
    "body, code",
    [
        (b"<html>", "not_pdf"),
        (b"%PDF-" + b"0" * (32 * 1024 * 1024), "too_large"),
        (b"%PDF-junk", "unreadable"),
    ],
)
def test_arxiv_bad_documents(web, body, code):
    serve_paper(web, body)
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == code


@pytest.mark.parametrize(
    "error, code",
    [(RuntimeError("worker died"), "unreadable"), (TimeoutError("slow page"), "timeout")],
)
def test_arxiv_parse_failure_midway(web, pdf, monkeypatch, error, code):
    from deeptutor.utils import pdf_backend

    def broken(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(pdf_backend, "page_texts", broken)
    serve_paper(web, pdf)
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == code


ARXIV_URL = "https://arxiv.org/abs/2001.00001"


def arxiv_failure(web, kind, pdf):
    if kind == "no text":
        document = PDFBuilder()
        document.add_page()
        serve_paper(web, document.to_bytes())
    elif kind == "not a pdf":
        serve_paper(web, b"<html>withdrawn")
    elif kind == "pdf 404":
        serve_paper(web, pdf)
        paper = web.handler
        web.handler = lambda request: (
            paper(request) if request.url.path == "/api/query" else httpx.Response(404)
        )
    elif kind == "api 429":
        web.answer(429)
    elif kind == "unknown paper":
        web.answer(200, content=feed())
    else:
        web.fail(httpx.ReadTimeout("x"))


API_FAILURES = {"api 429": "rate_limited", "api timeout": "timeout", "unknown paper": "not_found"}
PDF_FAILURES = {"pdf 404": "not_found", "not a pdf": "not_pdf"}


@pytest.mark.parametrize("kind", [*API_FAILURES, *PDF_FAILURES, "no text"])
def test_arxiv_url_falls_back_to_the_web_page(web, pdf, kind):
    arxiv_failure(web, kind, pdf)
    add_jina(web)
    page = fetch(web.service(), url=ARXIV_URL)
    assert (page.source_id, page.url) == ("web", ARXIV_URL)


@pytest.mark.parametrize("kind", [*PDF_FAILURES, "no text"])
def test_arxiv_url_keeps_the_abstract_when_the_web_page_fails_too(web, pdf, kind):
    arxiv_failure(web, kind, pdf)
    add_jina(web, {"status_code": 500})
    page = fetch(web.service(), url=ARXIV_URL)
    assert (page.source_id, page.text, page.pages) == ("arxiv", "Abstract", None)
    assert page.partial is True


@pytest.mark.parametrize("kind, code", API_FAILURES.items())
def test_arxiv_url_reports_arxiv_when_nothing_was_read(web, pdf, kind, code):
    arxiv_failure(web, kind, pdf)
    add_jina(web, {"status_code": 500})
    error = fetch_error(web.service(), url=ARXIV_URL).source_status
    assert (error.source_id, error.error_code) == ("arxiv", code)


@pytest.mark.parametrize("kind, code", {**API_FAILURES, **PDF_FAILURES}.items())
@pytest.mark.parametrize("query", [{"ref": "arxiv:2001.00001"}, {"url": ARXIV_URL, "pages": [1]}])
def test_arxiv_explicit_reads_stay_strict(web, pdf, kind, code, query):
    arxiv_failure(web, kind, pdf)
    add_jina(web)
    assert fetch_code(web.service(), **query) == code
    assert not asked_jina(web)


def test_plain_urls_do_not_fall_back_past_a_forbidden_redirect(web):
    web.answer(302, headers={"location": "https://evil.test/x"})
    add_jina(web)
    for url in (REPO, ARXIV_URL):
        assert fetch_code(web.service(), url=url) == "disallowed_host"
    assert not asked_jina(web)


def test_arxiv_over_500_pages_is_unreadable(web, pdf, monkeypatch):
    from deeptutor.utils import pdf_backend

    monkeypatch.setattr(pdf_backend, "page_count", lambda _raw: 501)
    serve_paper(web, pdf)
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == "unreadable"


def test_arxiv_bad_requests(web, pdf):
    serve_paper(web, pdf)
    service = web.service()
    assert fetch_code(service, ref="arxiv:2001.00001", pages=[4]) == "bad_request"
    web.requests.clear()
    assert fetch_code(service, ref="arxiv:../etc") == "bad_request"
    assert search_code(service, "arxiv", query="x" * 1001) == "bad_request"
    assert web.requests == []
    error = "<entry><id>http://arxiv.org/api/errors#bad</id><title>Error</title></entry>"
    web.answer(200, content=feed(error))
    assert search_code(service, "arxiv") == "bad_request"


@pytest.mark.parametrize("returned", ["2001.00001v1", "2001.99999v2"])
def test_arxiv_other_version_or_paper_is_not_found(web, pdf, returned):
    serve_paper(web, pdf, returned)
    assert fetch_code(web.service(), ref="arxiv:2001.00001v2") == "not_found"


def test_arxiv_unknown_paper_is_not_found(web):
    web.answer(200, content=feed())
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == "not_found"


def test_arxiv_redirects(web, pdf):
    service = web.service()
    for location in (
        "https://evil.test/x",
        "http://169.254.169.254/metadata",
        "http://arxiv.org/x",
        "https://arxiv.org:8443/x",
    ):
        web.answer(302, headers={"location": location})
        assert fetch_code(service, ref="arxiv:2001.00001") == "disallowed_host"
        # disallowed_host is a fetch-only code.
        assert search_code(service, "arxiv") == "upstream_error"
    assert {str(request.url.host) for request in web.requests} == {"export.arxiv.org"}
    web.requests.clear()
    web.answer(302, headers={"location": "https://arxiv.org/loop"})
    assert fetch_code(service, ref="arxiv:2001.00001") == "upstream_error"
    assert len(web.requests) == 4


@pytest.mark.parametrize("resolves, code", [(True, "disallowed_host"), (False, "upstream_error")])
def test_arxiv_private_address_differs_from_dns_outage(web, monkeypatch, resolves, code):
    from deeptutor.services.mcp.network import validate_mcp_url_async

    monkeypatch.setattr(_http, "validate_mcp_url_async", validate_mcp_url_async)
    if not resolves:

        def lookup(*_args, **_kwargs):
            raise socket.gaierror

        monkeypatch.setattr(socket, "getaddrinfo", lookup)
    else:
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda *_args, **_kwargs: [(2, 1, 6, "", ("10.0.0.1", 0))],
        )
    web.answer(200, content=feed(entry("2001.00001")))
    assert fetch_code(web.service(), ref="arxiv:2001.00001") == code
    assert web.requests == []


ENTITY_FEED = (
    '<!DOCTYPE feed [<!ENTITY a "b">]><feed xmlns="http://www.w3.org/2005/Atom">&a;</feed>'
)


@pytest.mark.parametrize(
    "body",
    [b"not xml", b"<other/>", ENTITY_FEED.encode(), ENTITY_FEED.encode("utf-16")],
    ids=["not xml", "not atom", "entity utf-8", "entity utf-16"],
)
def test_arxiv_bad_feed_is_upstream_error(web, body):
    web.answer(200, content=body)
    assert search_code(web.service(), "arxiv") == "upstream_error"


@pytest.mark.parametrize(
    "target, requested",
    [
        ("https://arxiv.org/abs/math/0301001", "math/0301001"),
        ("https://arxiv.org/pdf/math/0301001v1.pdf", "math/0301001v1"),
        ("http://www.arxiv.org/abs/math.GT/0301001", "math/0301001"),
        ("https://export.arxiv.org/abs/math/0301001?context=x#s", "math/0301001"),
    ],
)
def test_arxiv_legacy_urls(web, pdf, target, requested):
    serve_paper(web, pdf, "math/0301001v1")
    page = fetch(web.service(), url=target)
    assert web.requests[0].url.params["id_list"] == requested
    assert page.meta.ref == "arxiv:math/0301001v1"


# --- routing ---------------------------------------------------------------


@pytest.mark.parametrize(
    "target, source",
    [
        ("arxiv:2001.00001", "arxiv"),
        ("ArXiv:2001.00001", "arxiv"),
        ("https://ARXIV.org/abs/2001.00001", "arxiv"),
        ("https://arxiv.org/list/cs.AI/recent", "web"),
        ("https://evil.test/arxiv.org/abs/2001.00001", "web"),
        ("https://arxiv.org.evil.test/abs/2001.00001", "web"),
        ("https://arxiv.org@evil.test/abs/2001.00001", "web"),
        ("https://notarxiv.org/abs/2001.00001", "web"),
        ("https://www.alphaxiv.org/abs/2001.00001", "web"),
        (REPO, "github"),
        (REPO + "/", "github"),
        (REPO + ".git", "github"),
        (REPO + "?tab=readme", "github"),
        (REPO + "/issues/1", "web"),
        ("https://github.com/owner", "web"),
        ("https://github.com/topics/python", "web"),
        ("https://gist.github.com/owner/repo", "web"),
        ("https://evil.test/github.com/owner/repo", "web"),
        ("https://github.com.evil.test/owner/repo", "web"),
        ("https://github.com:99999/owner/repo", "web"),
        ("https://[bad", "web"),
    ],
)
def test_routing_uses_the_parsed_host(target, source):
    assert source_for(target) == source


# --- GitHub ----------------------------------------------------------------


def serve_repo(web, contents, *, truncated=False):
    def handler(request):
        path = request.url.path
        if "/commits/" in path:
            return httpx.Response(200, json={"sha": SHA})
        if "/git/trees/" in path:
            rows = [{"path": p, "type": "blob", "mode": "100644"} for p in contents]
            rows.append({"path": "src", "type": "tree", "mode": "040000"})
            return httpx.Response(200, json={"truncated": truncated, "tree": rows})
        return contents[path.split("/contents/")[1]]

    web.handler = handler


def test_github_pins_the_commit_and_reads_files(web):
    serve_repo(web, {"a.py": httpx.Response(200, content=b"x" * 24_001)})
    page = fetch(web.service(), url=REPO, files=["./a.py"], revision="feature/x")
    assert web.requests[0].url.raw_path.endswith(b"/commits/feature%2Fx")
    assert web.requests[2].url.params["ref"] == SHA
    assert (page.commit, page.requested_ref, page.tree_truncated) == (SHA, "feature/x", False)
    (row,) = page.files
    assert (row.path, row.status, row.truncated, len(row.text)) == ("a.py", "read", True, 24_000)
    assert row.sha256 == hashlib.sha256(b"x" * 24_001).hexdigest()
    assert row.url == f"{REPO}/blob/{SHA}/a.py"


def test_github_chooses_files_when_none_are_named(web):
    serve_repo(
        web, {"README.md": httpx.Response(200, text="hi"), "x" * 301 + ".py": httpx.Response(500)}
    )
    assert [row.path for row in fetch(web.service(), url=REPO).files] == ["README.md"]


def test_github_file_failures_have_their_own_codes(web):
    serve_repo(
        web,
        {
            "big.py": httpx.Response(200, content=b"x" * (128 * 1024 + 1)),
            "limited.py": httpx.Response(429),
            "quota.py": httpx.Response(403, headers={"x-ratelimit-remaining": "0"}),
            "binary.py": httpx.Response(200, content=b"\xff\xfe"),
            "down.py": httpx.Response(502),
            "ok.py": httpx.Response(200, text="ok"),
        },
    )
    names = ["big.py", "limited.py", "quota.py", "binary.py", "down.py", "ok.py", "gone.py", "src"]
    rows = fetch(web.service(), url=REPO, files=names).files
    assert [(row.status, row.error_code) for row in rows] == [
        ("unverified", "too_large"),
        ("unverified", "rate_limited"),
        ("unverified", "rate_limited"),
        ("unverified", "unreadable"),
        ("unverified", "upstream_error"),
        ("read", None),
        ("unavailable", "not_found"),
        ("unavailable", "not_found"),
    ]


LIMITED = {"status_code": 403, "headers": {"x-ratelimit-remaining": "0"}}


def limit_github(web, *, readable=(), page=None):
    """Limit GitHub after the listing, except for ``readable``; Jina answers with ``page``."""
    contents = {
        name: httpx.Response(200, text=name) if name in readable else httpx.Response(**LIMITED)
        for name in ("README.md", "model.py", "a.py")
    }
    serve_repo(web, contents)
    github = web.handler
    jina = page or httpx.Response(200, text="Title: Repo\n\nHome page")
    web.handler = lambda request: jina if request.url.host == "r.jina.ai" else github(request)


def asked_jina(web):
    return any(request.url.host == "r.jina.ai" for request in web.requests)


JINA = {"status_code": 200, "text": "Title: Repo\n\nHome page"}


def add_jina(web, page=JINA):
    """Let Jina answer with ``page``; every other host keeps its handler."""
    source = web.handler

    def handler(request):
        if request.url.host == "r.jina.ai":
            return httpx.Response(**page)
        return source(request)

    web.handler = handler


@pytest.mark.parametrize("status", [401, 403, 409, 422, 429, 500])
def test_github_home_falls_back_to_the_web_page_when_the_api_fails(web, status):
    web.answer(status)
    add_jina(web)
    page = fetch(web.service(), url=REPO)
    assert (page.source_id, page.url, page.title, page.files) == ("web", REPO, "Repo", None)
    assert "Home page" in page.text


@pytest.mark.parametrize("query", [{"ref": REPO}, {"url": REPO, "revision": "main"}])
def test_github_explicit_repository_reads_stay_limited(web, query):
    web.answer(**LIMITED)
    error = fetch_error(web.service(), **query).source_status
    assert (error.source_id, error.error_code) == ("github", "rate_limited")
    assert not asked_jina(web)


def test_github_named_files_stay_limited(web):
    limit_github(web)
    page = fetch(web.service(), url=REPO, files=["README.md"])
    assert (page.source_id, page.files[0].error_code) == ("github", "rate_limited")
    web.answer(**LIMITED)
    assert fetch_code(web.service(), url=REPO, files=["README.md"]) == "rate_limited"
    assert not asked_jina(web)


def test_github_home_of_a_missing_repository_is_not_found(web):
    web.answer(404)
    assert fetch_code(web.service(), url=REPO) == "not_found"
    assert not asked_jina(web)


@pytest.mark.parametrize(
    "contents",
    [
        {},
        {"index.js": b"x"},
        {"docs/README.rst": b"RST", "a.py": b"code"},
        {"README.pdf": b"%PDF", "a.py": b"code"},
        {"README.md": b"x" * (128 * 1024 + 1), "a.py": b"code"},
        {"readme_tool.py": b"code"},
        {"README.md": b" ", "a.py": b"code"},
    ],
)
def test_github_home_without_its_readme_falls_back(web, contents):
    serve_repo(web, {name: httpx.Response(200, content=raw) for name, raw in contents.items()})
    add_jina(web)
    assert fetch(web.service(), url=REPO).source_id == "web"


@pytest.mark.parametrize("name", ["README.rst", "README", "Readme.RST", "README.md"])
def test_github_home_reads_every_text_readme(web, name):
    # As in python/cpython, where headers named "config" used to be all that was read.
    contents = {name: b"Main text", **{f"config{i}.h": b"x" for i in range(7)}}
    serve_repo(web, {path: httpx.Response(200, content=raw) for path, raw in contents.items()})
    page = fetch(web.service(), url=REPO)
    assert (page.source_id, page.files[0].path, page.files[0].text) == ("github", name, "Main text")
    assert len(page.files) == 6


def test_github_explicit_reads_choose_the_same_files_as_before(web):
    names = ["README.rst", "README", *(f"config{i}.py" for i in range(7))]
    serve_repo(web, {name: httpx.Response(200, text="x") for name in names})
    page = fetch(web.service(), ref=REPO)
    assert [row.path for row in page.files] == [f"config{i}.py" for i in range(6)]


def test_github_home_without_a_file_listing_falls_back(web):
    serve_repo(web, {})
    repo = web.handler
    web.handler = lambda request: (
        httpx.Response(404) if "/git/trees/" in request.url.path else repo(request)
    )
    add_jina(web)
    assert fetch(web.service(), url=REPO).source_id == "web"


def test_github_home_with_a_huge_listing_falls_back(web):
    serve_repo(web, {f"src/{'x' * 200}/{i}.py": httpx.Response(500) for i in range(12_000)})
    add_jina(web)
    assert fetch(web.service(), url=REPO).source_id == "web"


@pytest.mark.parametrize("contents", [{}, {"index.js": httpx.Response(200, text="x")}])
def test_github_home_without_files_is_never_not_found(web, contents):
    serve_repo(web, contents)
    add_jina(web, {"status_code": 404})
    assert fetch_code(web.service(), url=REPO) == "upstream_error"


def test_github_home_limited_midway_depends_on_the_readme(web):
    limit_github(web, readable=["README.md"])
    page = fetch(web.service(), url=REPO)
    assert [(row.path, row.status) for row in page.files] == [
        ("README.md", "read"),
        ("model.py", "unverified"),
        ("a.py", "unverified"),
    ]
    assert not asked_jina(web)

    limit_github(web, readable=["model.py"])
    assert fetch(web.service(), url=REPO).source_id == "web"


def test_github_home_when_the_web_page_fails_too(web):
    limit_github(web, page=httpx.Response(500))
    error = fetch_error(web.service(), url=REPO).source_status
    assert (error.source_id, error.error_code) == ("github", "rate_limited")
    assert asked_jina(web)

    limit_github(web, readable=["model.py"], page=httpx.Response(500))
    page = fetch(web.service(), url=REPO)
    assert page.source_id == "github"
    assert [row.path for row in page.files if row.status == "read"] == ["model.py"]


def test_github_truncated_tree_does_not_claim_a_file_is_missing(web):
    serve_repo(web, {}, truncated=True)
    page = fetch(web.service(), url=REPO, files=["gone.py", "src"])
    assert page.tree_truncated is True
    assert [(row.status, row.error_code) for row in page.files] == [
        ("unverified", "upstream_error"),
        ("unavailable", "not_found"),
    ]


@pytest.mark.parametrize(
    "status, headers, code",
    [
        (404, {}, "not_found"),
        (422, {}, "not_found"),
        (429, {}, "rate_limited"),
        (401, {}, "invalid_credentials"),
        (403, {}, "invalid_credentials"),
        (403, {"x-ratelimit-remaining": "17"}, "invalid_credentials"),
        (403, {"x-ratelimit-remaining": "0"}, "rate_limited"),
        (403, {"retry-after": "60"}, "rate_limited"),
        (500, {}, "upstream_error"),
    ],
)
def test_github_status_codes(web, status, headers, code):
    web.answer(status, headers=headers)
    assert fetch_code(web.service(), url=REPO, revision="main") == code


@pytest.mark.parametrize(
    "query",
    [{"files": ["../x"]}, {"files": ["a/../../x"]}, {"files": ["/etc/x"]}]
    + [{"revision": value} for value in ("..", "a/../b", ".", "a b", "main..dev")],
)
def test_github_rejects_unsafe_paths_before_any_request(web, query):
    assert fetch_code(web.service(), url=REPO, **query) == "bad_request"
    assert web.requests == []


@pytest.mark.parametrize("body", [b"nojson", b"[]", b"{}", b'{"sha": "short"}'])
def test_github_bad_json_is_upstream_error(web, body):
    web.answer(200, content=body)
    assert fetch_code(web.service(), ref=REPO) == "upstream_error"


def test_github_oversized_metadata_and_foreign_redirect(web):
    web.answer(200, content=b" " * (1024 * 1024 + 1))
    assert fetch_code(web.service(), ref=REPO) == "too_large"
    web.answer(302, headers={"location": "https://evil.test/"})
    assert fetch_code(web.service(), ref=REPO) == "disallowed_host"


@pytest.mark.no_account
@pytest.mark.parametrize("is_admin", [True, False, None])
def test_github_token_is_for_admins_only(web, monkeypatch, make_user, is_admin):
    monkeypatch.setenv("GITHUB_TOKEN", "SEKRET\n")
    serve_repo(web, {"a.py": httpx.Response(200, text="ok")})
    if is_admin is None:
        fetch(web.service(), url=REPO, files=["a.py"])
    else:
        from deeptutor.access.account import account_context

        user = make_user(f"github-{is_admin}", role="admin" if is_admin else "user")
        with account_context(user.id):
            fetch(web.service(), url=REPO, files=["a.py"])
    expected = "Bearer SEKRET" if is_admin else None
    assert {r.headers.get("authorization") for r in web.requests} == {expected}


def test_github_token_stays_on_the_api_host(web):
    def handler(request):
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://raw.githubusercontent.com/x"})
        return httpx.Response(200, json={})

    web.handler = handler
    service = web.service(credentials={"github": {"github_token": SecretStr("SEKRET")}})
    fetch_code(service, ref=REPO)
    assert [(r.url.host, r.headers.get("authorization")) for r in web.requests] == [
        ("api.github.com", "Bearer SEKRET"),
        ("raw.githubusercontent.com", None),
    ]
    web.requests.clear()
    web.answer(302, headers={"location": "https://arxiv.org/abs/1706.03762"})
    assert fetch_code(service, ref=REPO) == "disallowed_host"
    assert {request.url.host for request in web.requests} == {"api.github.com"}


# --- Zotero ----------------------------------------------------------------


def test_zotero_search_maps_items_and_survives_dirty_rows(web):
    good = {
        "data": {
            "title": "Paper",
            "abstractNote": "About",
            "creators": [{"firstName": "Ada", "lastName": "L"}, {"name": "Lab"}, None],
            "date": "2020",
            "DOI": "10/x",
            "itemType": "journalArticle",
        },
        "links": {"alternate": {"href": "https://zotero.org/i"}},
    }
    dirty = [
        {"data": {"title": "B", "abstractNote": None, "creators": None}},
        {"data": {"title": None, "date": 2020}, "links": {"alternate": None}},
        {"data": None},
        "junk",
    ]
    web.answer(200, json=[good, *dirty])
    hits = search(web.service(credentials=ZOTERO), "zotero", limit=7).results
    assert [hit.title for hit in hits] == ["Paper", "B", "Untitled"]
    first = hits[0]
    assert (first.url, first.alt_url) == ("https://zotero.org/i", "https://zotero.org/i")
    assert (first.authors, first.doi, first.item_type) == (
        ["Ada L", "Lab"],
        "10/x",
        "journalArticle",
    )
    request = web.requests[0]
    assert (request.url.host, request.url.path) == ("api.zotero.org", "/users/42/items/top")
    assert dict(request.url.params) == {
        "format": "json",
        "itemType": "-attachment",
        "limit": "7",
        "q": "attention",
        "qmode": "titleCreatorYear",
    }
    assert request.headers["authorization"] == "Bearer SEKRET"
    assert request.headers["zotero-api-version"] == "3"


@pytest.mark.parametrize(
    "status, code", [*STATUS_CODES[:3], (403, "invalid_credentials"), (500, "upstream_error")]
)
def test_zotero_status_codes(web, status, code):
    web.answer(status)
    assert search_code(web.service(credentials=ZOTERO), "zotero") == code


@pytest.mark.parametrize("error", TIMEOUTS)
def test_zotero_timeouts(web, error):
    web.fail(error)
    assert search_code(web.service(credentials=ZOTERO), "zotero") == "timeout"


@pytest.mark.parametrize("body", [b"nojson", b"{}"])
def test_zotero_bad_payload(web, body):
    web.answer(200, content=body)
    assert search_code(web.service(credentials=ZOTERO), "zotero") == "upstream_error"


def test_zotero_follows_redirects_with_its_own_client(web, monkeypatch):
    monkeypatch.setattr(zotero_source.httpx, "AsyncClient", web.client)
    web.handler = lambda request: (
        httpx.Response(200, json=[{"data": {"title": "moved"}}])
        if request.url.path == "/new"
        else httpx.Response(301, headers={"location": "https://api.zotero.org/new"})
    )
    hits = asyncio.run(
        zotero_source.ZoteroSource().search(SearchQuery(query="x"), ZOTERO["zotero"])
    )
    assert [hit.title for hit in hits] == ["moved"]


@pytest.mark.parametrize(
    "creds, code",
    [
        ({}, "unconfigured"),
        ({"user_id": "42"}, "unconfigured"),
        ({"api_key": "k"}, "unconfigured"),
        ({"user_id": "42", "api_key": " "}, "unconfigured"),
        ({"user_id": "../groups/9", "api_key": "k"}, "invalid_credentials"),
        ({"user_id": "42", "api_key": "SEK\nRET"}, "invalid_credentials"),
    ],
)
def test_zotero_incomplete_or_malformed_credentials_send_nothing(web, creds, code):
    service = web.service(credentials={"zotero": {k: SecretStr(v) for k, v in creds.items()}})
    assert search_code(service, "zotero") == code
    assert web.requests == []


def test_zotero_configured_follows_the_current_account():
    accounts = {"alice"}
    current = "alice"
    service = WebServiceFacade(account_configured=lambda _source: current in accounts)

    def configured():
        rows = asyncio.run(service.list_sources())
        return next(row.configured for row in rows if row.source_id == "zotero")

    assert configured() is True
    current = "bob"
    assert configured() is False
    assert search_code(service, "zotero") == "unconfigured"


# --- web search ------------------------------------------------------------


def configure_search(monkeypatch, *, provider="brave", api_key="k"):
    from deeptutor.services.config import get_model_catalog_service

    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    catalog_service = get_model_catalog_service()
    catalog = catalog_service.load()
    catalog["services"]["search"] = {
        "active_profile_id": "search-test",
        "profiles": [
            {
                "id": "search-test",
                "name": "Synthetic search",
                "provider": provider,
                "api_key": api_key,
                "base_url": "",
                "proxy": "",
                "models": [],
            }
        ],
    }
    catalog_service.save(catalog)


def switch_search_off(monkeypatch):
    # The switch lives in main.yaml under the installation, whose path is fixed at import.
    monkeypatch.setattr(search_package, "_get_web_search_config", lambda: {"enabled": False})


def brave_reply(monkeypatch, status=200, rows=(), error=None):
    calls = []

    def get(_url, **options):
        calls.append(options)
        if error:
            raise error
        return SimpleNamespace(
            status_code=status, text="body", json=lambda: {"web": {"results": list(rows)}}
        )

    monkeypatch.setattr(brave.requests, "get", get)
    return calls


@pytest.mark.parametrize("limit, requested", [(3, 3), (20, 10)])
def test_web_search_passes_the_limit_to_the_provider(web, monkeypatch, limit, requested):
    configure_search(monkeypatch)
    rows = [
        {"url": f"https://example.org/{i}", "title": "t", "description": "s"} for i in range(20)
    ]
    calls = brave_reply(monkeypatch, rows=rows)
    results = search(web.service(), "web", limit=limit).results
    assert calls[0]["params"]["count"] == requested
    assert len(results) == requested
    assert (results[0].url, results[0].snippet) == ("https://example.org/0", "s")


@pytest.mark.parametrize(
    "config",
    [{"provider": "none"}, {"api_key": "", "status": "missing_credentials"}, {"enabled": False}],
)
def test_web_search_unconfigured(web, monkeypatch, config):
    configure_search(
        monkeypatch,
        provider=config.get("provider", "brave"),
        api_key=config.get("api_key", "k"),
    )
    if config.get("enabled") is False:
        switch_search_off(monkeypatch)
    service = web.service()
    assert search_code(service, "web") == "unconfigured"
    rows = asyncio.run(service.list_sources())
    assert next(row.configured for row in rows if row.source_id == "web") is False


@pytest.mark.parametrize(
    "condition, code",
    [
        ("disabled", "unconfigured"),
        ("none", "unconfigured"),
        ("provider failure", "upstream_error"),
    ],
)
def test_web_search_error_code_is_not_an_empty_success(web, monkeypatch, condition, code):
    configure_search(monkeypatch, provider="none" if condition == "none" else "brave")
    if condition == "disabled":
        switch_search_off(monkeypatch)
    elif condition == "provider failure":
        brave_reply(monkeypatch, status=500)
    assert search_code(web.service(), "web") == code


def test_web_search_without_a_provider_after_the_check_is_not_an_empty_success(web, monkeypatch):
    configure_search(monkeypatch)
    brave_reply(monkeypatch)
    resolve = search_package.resolve_search_runtime_config

    def resolve_once():
        resolved = resolve()
        configure_search(monkeypatch, provider="none")
        return resolved

    monkeypatch.setattr(search_package, "resolve_search_runtime_config", resolve_once)
    assert search_code(web.service(), "web") == "unconfigured"


def test_web_search_switched_off_after_the_check_is_not_an_empty_success(web, monkeypatch):
    configure_search(monkeypatch)
    brave_reply(monkeypatch)
    switches = iter([{"enabled": True}, {"enabled": False}])
    monkeypatch.setattr(search_package, "_get_web_search_config", lambda: next(switches))
    assert search_code(web.service(), "web") == "unconfigured"


@pytest.mark.parametrize("status, code", STATUS_CODES)
def test_web_search_status_codes(web, monkeypatch, status, code):
    configure_search(monkeypatch)
    brave_reply(monkeypatch, status=status)
    assert search_code(web.service(), "web") == code


def test_web_search_timeout(web, monkeypatch):
    configure_search(monkeypatch)
    brave_reply(monkeypatch, error=requests.ReadTimeout("slow"))
    assert search_code(web.service(), "web") == "timeout"


# --- web fetch -------------------------------------------------------------

PAGE_URL = "https://host.example/private-url"


def test_web_fetch_reads_a_page_without_a_search_provider(web, monkeypatch):
    configure_search(monkeypatch, provider="none")
    web.answer(200, text="Title: Hello\n\nbody " + "x" * 50)
    page = fetch(web.service(), url=PAGE_URL, max_chars=20)
    assert str(web.requests[0].url) == "https://r.jina.ai/" + PAGE_URL
    assert (page.source_id, page.url, page.title) == ("web", PAGE_URL, "Hello")
    assert page.truncated is True


@pytest.mark.parametrize("status, code", STATUS_CODES)
def test_web_fetch_status_codes(web, status, code):
    # Retry-After beyond the budget, so a 429 is reported instead of retried.
    web.answer(status, headers={"Retry-After": "100"})
    assert fetch_code(web.service(), url=PAGE_URL) == code


@pytest.mark.parametrize(
    "error, code",
    [*((e, "timeout") for e in TIMEOUTS), (httpx.ConnectError("x"), "upstream_error")],
)
def test_web_fetch_network_failures(web, error, code):
    web.fail(error)
    assert fetch_code(web.service(), url=PAGE_URL) == code


def test_web_fetch_over_4_mib_is_too_large(web):
    web.answer(200, content=b"x" * (4 * 1024 * 1024 + 1))
    assert fetch_code(web.service(), url=PAGE_URL) == "too_large"


@pytest.mark.parametrize("address", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "224.0.0.1"])
def test_web_fetch_private_hosts(web, monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [(2, 1, 6, "", (address, 0))])
    assert fetch_code(web.service(), url=PAGE_URL) == "disallowed_host"
    assert web.requests == []


@pytest.mark.parametrize(
    "target",
    [
        {"url": "https://host.example/a/../b"},
        {"url": "https://user:pw@host.example/"},
        {"url": "ftp://host.example/"},
        {"url": "https://[bad"},
        {"url": "https://host.example:99999/"},
        {"ref": "zotero:ABC"},
    ],
)
def test_web_fetch_bad_requests(web, target):
    assert fetch_code(web.service(), **target) == "bad_request"
    assert web.requests == []


# --- whole-fetch budget -------------------------------------------------------


def slowly(respond, seconds):
    """Answer like ``respond`` after ``seconds(request)`` of fake time."""

    async def handler(request):
        await _fake_delay(seconds(request))
        return respond(request)

    return handler


def timed_fetch(runner, service, **query):
    """Return (page, error code, fake seconds spent)."""
    loop = runner.get_loop()
    started = loop.time()
    page = code = None
    try:
        page = runner.run(service.fetch(FetchQuery(**query)))
    except WebServiceError as exc:
        code = exc.source_status.error_code
    return page, code, loop.time() - started


def test_github_budget_keeps_the_files_already_read(web, fake_time):
    names = [f"{i}.py" for i in range(8)]
    serve_repo(web, {name: httpx.Response(200, text=name) for name in names})
    web.handler = slowly(web.handler, lambda _request: 10)
    page, _, spent = timed_fetch(fake_time, web.service(), url=REPO, files=[*names[:7], "gone.py"])
    # Commit and tree take 20 s, two files 20 s, and the third is cut off at 45 s.
    assert spent == pytest.approx(45)
    assert [(row.status, row.error_code, row.text) for row in page.files] == [
        ("read", None, "0.py"),
        ("read", None, "1.py"),
        *[("unverified", "timeout", None)] * 5,
        ("unavailable", "not_found", None),
    ]
    assert len(web.requests) == 5


def test_plain_urls_share_one_budget_with_their_fallback(web, pdf, fake_time):
    serve_repo(web, {"README.md": httpx.Response(200, text="hi")})
    web.handler = slowly(web.handler, lambda _request: 1000)
    _, code, spent = timed_fetch(fake_time, web.service(), url=REPO)
    assert (code, spent) == ("timeout", pytest.approx(45))
    web.requests.clear()

    # The source stops early enough to leave the web page its own 15 seconds.
    for url, serve in ((REPO, serve_repo), (ARXIV_URL, serve_paper)):
        serve(web, {} if url == REPO else pdf)
        add_jina(web)
        web.handler = slowly(
            web.handler, lambda request: 14 if request.url.host == "r.jina.ai" else 1000
        )
        page, _, spent = timed_fetch(fake_time, web.service(), url=url)
        assert (page.source_id, spent) == ("web", pytest.approx(44))


@pytest.fixture
def stuck_reader(monkeypatch):
    """A page reader that hangs outside its own request limit.

    Resolving a host is such a place; it blocks a thread, which fake time cannot pass.
    """
    from deeptutor.services.search import page_reader

    async def stuck(*_args, **_kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(page_reader, "fetch_url_as_markdown", stuck)


@pytest.mark.usefixtures("stuck_reader")
def test_plain_url_budget_covers_a_stuck_fallback(web, fake_time):
    web.handler = slowly(lambda _request: httpx.Response(500), lambda _request: 10)
    _, code, spent = timed_fetch(fake_time, web.service(), url=REPO)
    assert (code, spent) == ("upstream_error", pytest.approx(45))


def test_a_silent_page_ends_the_fallback_of_a_plain_url(web, fake_time):
    web.handler = slowly(
        lambda _request: httpx.Response(500),
        lambda request: 10 if request.url.host == "api.github.com" else 1000,
    )
    _, code, spent = timed_fetch(fake_time, web.service(), url=REPO)
    assert (code, spent) == ("upstream_error", pytest.approx(25))


def test_github_home_keeps_the_readme_when_time_runs_out(web, fake_time):
    serve_repo(web, {n: httpx.Response(200, text=n) for n in ("README.md", "a.py", "b.py")})
    web.handler = slowly(web.handler, lambda _request: 8)
    page, _, spent = timed_fetch(fake_time, web.service(), url=REPO)
    assert spent == pytest.approx(30)
    assert [row.status for row in page.files] == ["read", "unverified", "unverified"]


def test_arxiv_search_does_not_wait_past_its_budget(web, clock):
    web.answer(200, content=feed(entry("2001.00001v1")))
    service = web.service()

    async def run():
        query = SearchQuery(query="x", sources=["arxiv"])
        return await asyncio.gather(*(service.search(query) for _ in range(20)))

    codes = [response.per_source[0].error_code for response in asyncio.run(run())]
    assert max(clock.sleeps) <= 35
    assert codes.count(None) == len(web.requests) == 12
    assert codes.count("rate_limited") == 8
    # A refused search holds no place in the queue.
    assert arxiv._NEXT_API == clock.now + 36


def test_arxiv_search_queues_only_within_the_callers_deadline(web, clock, fake_time, monkeypatch):
    web.answer(200, content=feed())
    monkeypatch.setattr(arxiv, "_NEXT_API", clock.now + 20)
    query = SearchQuery(query="x", sources=["arxiv"])
    late = fake_time.run(web.service(deadline=25).search(query))
    assert late.per_source[0].error_code == "rate_limited"
    assert (web.requests, arxiv._NEXT_API) == ([], clock.now + 20)
    assert fake_time.run(web.service(deadline=31).search(query)).per_source[0].status == "ok"
    # An empty queue is used even when little time is left.
    monkeypatch.setattr(arxiv, "_NEXT_API", 0.0)
    assert fake_time.run(web.service(deadline=5).search(query)).per_source[0].status == "ok"


def test_arxiv_search_budget_covers_queue_and_request(web, clock, fake_time, monkeypatch):
    monkeypatch.setattr(arxiv, "asyncio", asyncio)
    monkeypatch.setattr(arxiv, "_NEXT_API", clock.now + 30)
    web.handler = slowly(lambda _request: httpx.Response(200), lambda _request: 1000)
    query = SearchQuery(query="x", sources=["arxiv"])
    response = fake_time.run(web.service().search(query))
    assert response.per_source[0].error_code == "timeout"
    assert fake_time.get_loop().time() == pytest.approx(45)


def test_github_budget_spent_on_metadata_is_a_timeout(web, fake_time):
    serve_repo(web, {})
    web.handler = slowly(web.handler, lambda _request: 30)
    _, code, spent = timed_fetch(fake_time, web.service(), url=REPO)
    assert (code, spent) == ("timeout", pytest.approx(45))


def test_arxiv_budget_covers_metadata_and_pdf_together(web, pdf, clock, fake_time, tmp_path):
    serve_paper(web, pdf)
    web.handler = slowly(web.handler, lambda _request: 30)
    service = web.service()
    _, code, spent = timed_fetch(fake_time, service, ref="arxiv:2001.00001")
    assert (code, spent) == ("timeout", pytest.approx(45))
    assert not (tmp_path / "research").exists()
    # The cut-off fetch still holds its slot in the 3 s interval.
    timed_fetch(fake_time, service, ref="arxiv:2001.00001")
    assert clock.sleeps == [3.0]


def test_arxiv_cache_write_is_outside_the_budget(web, pdf, fake_time, monkeypatch, tmp_path):
    store, loop = arxiv._store, fake_time.get_loop()

    def slow_store(*args):
        loop.now += 100
        store(*args)

    monkeypatch.setattr(arxiv, "_store", slow_store)
    serve_paper(web, pdf)
    web.handler = slowly(web.handler, lambda _request: 20)
    page, _, spent = timed_fetch(fake_time, web.service(), ref="arxiv:2001.00001")
    assert (page.total_pages, spent) == (3, pytest.approx(140))
    assert [p.name for p in (tmp_path / "research").iterdir()] == [f"{page.sha256}.pdf"]


@pytest.mark.usefixtures("stuck_reader")
def test_web_budget_covers_the_whole_read(web, fake_time):
    _, code, spent = timed_fetch(fake_time, web.service(), url=PAGE_URL)
    assert (code, spent) == ("timeout", pytest.approx(45))


def test_a_silent_page_is_given_up_after_its_own_limit(web, fake_time):
    web.handler = slowly(lambda _request: httpx.Response(200, text="Title: slow"), lambda _r: 1000)
    _, code, spent = timed_fetch(fake_time, web.service(), url=PAGE_URL)
    assert (code, spent) == ("timeout", pytest.approx(15))


def test_zotero_budget_covers_the_whole_search(web, fake_time):
    web.handler = slowly(lambda _request: httpx.Response(200, json=[]), lambda _request: 1000)
    query = SearchQuery(query="x", sources=["zotero"])
    response = fake_time.run(web.service(credentials=ZOTERO).search(query))
    assert response.per_source[0].error_code == "timeout"
    assert fake_time.get_loop().time() == pytest.approx(45)


# --- credentials in failures -------------------------------------------------


def assert_no_secret(error: BaseException):
    assert "SEK" not in "".join(traceback.format_exception(error))
    assert error.__cause__ is None and error.__context__ is None


@pytest.mark.parametrize("token", ["SEKRET", "SEK\nRET", "SEKRÉT"])
def test_failures_do_not_carry_the_token(web, caplog, token):
    caplog.set_level("DEBUG")

    def leak(request):
        raise httpx.ConnectError(f"sent {request.headers['authorization']}")

    web.handler = leak
    service = web.service(credentials={"github": {"github_token": SecretStr(token)}})
    error = fetch_error(service, ref=REPO)
    assert_no_secret(error)
    assert "SEK" not in caplog.text
    malformed = token != "SEKRET"
    assert error.source_status.error_code == (
        "invalid_credentials" if malformed else "upstream_error"
    )
    assert bool(web.requests) is not malformed


def test_zotero_failures_do_not_carry_the_key(web, caplog):
    caplog.set_level("DEBUG")
    web.fail(httpx.ConnectError("sent Bearer SEKRET"))
    response = search(web.service(credentials=ZOTERO), "zotero")
    assert response.per_source[0].error_code == "upstream_error"
    assert "SEK" not in caplog.text + response.model_dump_json()
