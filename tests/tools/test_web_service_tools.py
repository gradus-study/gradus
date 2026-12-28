"""The model tools that read the web, over the real web service and fake HTTP."""

from __future__ import annotations

import asyncio
from datetime import datetime
import importlib
import json
from types import SimpleNamespace

import httpx
import pytest

import deeptutor.services.config as config
from deeptutor.services.config.provider_runtime import ResolvedSearchConfig
import deeptutor.services.search as search_package
from deeptutor.services.search.sources import arxiv as arxiv_source
from deeptutor.services.search.web_service import ARXIV_MIN_INTERVAL_S
from deeptutor.tools import knowledge_frontier, paper_search, research_tools, web_fetch
from deeptutor.tools.builtin import (
    BUILTIN_TOOL_NAMES,
    USER_TOGGLEABLE_TOOL_NAMES,
    PaperSearchToolWrapper,
    WebFetchTool,
    WebSearchTool,
)
from tests._support.pdf_fixtures import PDFBuilder
from tests.services.search.conftest import clock, fake_time, web  # noqa: F401 - fixtures

# deeptutor.tools exports a function under the module's own name.
web_search = importlib.import_module("deeptutor.tools.web_search")
YEAR = 2026


@pytest.fixture(autouse=True)
def service(web, monkeypatch):  # noqa: F811
    for module in (paper_search, research_tools, web_fetch, web_search):
        monkeypatch.setattr(module, "WebServiceFacade", web.service)
    # The year filter counts back from today; pin today to the year the fixture papers carry.
    monkeypatch.setattr(paper_search, "datetime", _InYear)


class _InYear(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(YEAR, 6, 1, tzinfo=tz)


def run(tool, **kwargs):
    return asyncio.run(tool.execute(**kwargs))


def test_zotero_is_not_offered_to_models():
    assert "zotero_search" not in {*BUILTIN_TOOL_NAMES, *USER_TOGGLEABLE_TOOL_NAMES}


# --- web_search ------------------------------------------------------------


@pytest.fixture
def provider(monkeypatch):
    """Script the search package; the service, consolidation and tool are real."""
    state = SimpleNamespace(result={"search_results": []}, limits=[])
    state.resolved = ResolvedSearchConfig(
        "searxng", "searxng", base_url="http://searx.example", max_results=3
    )
    state.section = {"enabled": True}

    def search(_query, *, max_results):
        state.limits.append(max_results)
        if isinstance(state.result, Exception):
            raise state.result
        return state.result

    monkeypatch.setattr(search_package, "web_search", search)
    monkeypatch.setattr(search_package, "_get_web_search_config", lambda: state.section)
    for module in (search_package, web_search):
        monkeypatch.setattr(module, "resolve_search_runtime_config", lambda: state.resolved)
    monkeypatch.setattr(
        web_search,
        "load_config_with_main",
        lambda *_args: {"tools": {"web_search": state.section}},
    )
    return state


def row(number):
    return {
        "title": f"T{number}",
        "url": f"https://e{number}.example/p",
        "snippet": f"S{number}",
        "date": "2024",
    }


def test_web_search_numbers_the_same_hits_in_text_and_sources(provider, tmp_path):
    provider.result = {"search_results": [row(1), row(2)]}
    result = run(WebSearchTool(), query="q", output_dir=str(tmp_path / "out"))

    assert provider.limits == [3]
    assert "**[1] T1**\n*Search summary:* S1" in result.content and "**[2] T2**" in result.content
    assert "2 results via searxng" in result.content
    assert [source["url"] for source in result.sources] == [row(1)["url"], row(2)["url"]]
    assert [cite["reference"] for cite in result.metadata["citations"]] == ["[1]", "[2]"]
    assert result.metadata["search_results"][0]["date"] == "2024"
    saved = json.loads((tmp_path / "out").glob("*.json").__next__().read_text("utf-8"))
    assert saved["answer"] == result.content
    assert result.metadata["result_file"].startswith(str(tmp_path / "out" / "search_searxng_"))


def test_web_search_uses_the_configured_template(provider):
    provider.section["consolidation_template"] = "{% for r in results %}{{ r.title }};{% endfor %}"
    provider.result = {"search_results": [row(1), row(2)]}
    assert run(WebSearchTool(), query="q").content == "T1;T2;"


def test_web_search_without_hits_is_not_an_error(provider):
    assert "No results found" in run(WebSearchTool(), query="q").content
    provider.limits.clear()
    assert "No results found" in run(WebSearchTool(), query=" ").content
    assert provider.limits == []


def test_web_search_keeps_sources_that_come_only_as_citations(provider):
    provider.result = {"answer": "prose", "search_results": [], "citations": [row(1)]}
    assert "**[1] T1**" in run(WebSearchTool(), query="q").content


def test_web_search_shows_the_url_of_a_source_without_a_title(provider):
    url = "https://a.example/p"
    provider.result = {"citations": [{"url": url, "title": "", "snippet": ""}]}
    result = run(WebSearchTool(), query="q")
    assert f"**[1] {url}**" in result.content
    assert result.sources[0]["title"] == url


def test_web_search_says_which_setting_is_missing(provider):
    provider.section["enabled"] = False
    assert run(WebSearchTool(), query="q").metadata["error_code"] == "web_search_disabled"
    provider.section["enabled"] = True
    provider.resolved = ResolvedSearchConfig(config.NONE_SEARCH_PROVIDER, "none")
    assert "Settings > Search" in run(WebSearchTool(), query="q").content
    for resolved, message in [
        (ResolvedSearchConfig("brave", "brave", missing_credentials=True), "api_key is required"),
        (
            ResolvedSearchConfig(
                "unknown-search-engine", "unknown-search-engine", unsupported_provider=True
            ),
            "Unknown search provider",
        ),
        (ResolvedSearchConfig("zzz", "zzz", unsupported_provider=True), "Unknown search provider"),
    ]:
        provider.resolved = resolved
        with pytest.raises(ValueError, match=message):
            run(WebSearchTool(), query="q")
    assert provider.limits == []


def test_web_search_failure_does_not_repeat_the_provider_text(provider):
    provider.result = TimeoutError("key=SEKRET")
    with pytest.raises(RuntimeError, match="^web search failed: timeout$"):
        run(WebSearchTool(), query="q")


# --- web_fetch -------------------------------------------------------------


def test_web_fetch_returns_markdown_and_the_requested_url(web):  # noqa: F811
    web.answer(200, text="Title: Hi\n\nBody")
    result = run(WebFetchTool(), url=" `https://e.example/a?b=1` ")
    assert result.content == "Title: Hi\n\nBody"
    assert result.sources == [{"type": "web", "url": "https://e.example/a?b=1", "title": "Hi"}]
    assert result.metadata == {
        "url": "https://e.example/a?b=1",
        "title": "Hi",
        "char_count": 15,
        "truncated": False,
    }


def test_web_fetch_marks_a_cut_once(web):  # noqa: F811
    web.answer(200, text="x" * 100)
    result = run(WebFetchTool(), url="https://e.example/a", max_chars=10)
    assert result.content == "x" * 10 + "\n…[truncated]"
    assert result.metadata["truncated"] is True


@pytest.mark.parametrize(
    "status,text",
    [(404, "HTTP 404"), (429, "Rate limit"), (401, "refused"), (500, "upstream error")],
)
def test_web_fetch_status_messages(web, status, text):  # noqa: F811
    web.answer(status, headers={"Retry-After": "0"})
    result = run(WebFetchTool(), url="https://e.example/a")
    assert result.success is False and text in result.content
    assert result.metadata == {"url": "https://e.example/a"}


@pytest.mark.parametrize(
    "url,text",
    [
        ("ftp://e.example/a", "http:// or https://"),
        ("https://u:p@e.example/a", "user information"),
        ("http://127.0.0.1/", "Refusing to fetch private/loopback host: 127.0.0.1."),
    ],
)
def test_web_fetch_refuses_an_address_without_a_request(web, url, text):  # noqa: F811
    result = run(WebFetchTool(), url=url)
    assert result.success is False and text in result.content
    assert "u:p" not in result.content
    assert web.requests == []


def test_web_fetch_reads_repository_files(web):  # noqa: F811
    def handler(request):
        path = request.url.path
        if "/commits/" in path:
            return httpx.Response(200, json={"sha": "a" * 40})
        if "/git/trees/" in path:
            files = [{"type": "blob", "path": name} for name in ("README.md", "main.py")]
            return httpx.Response(200, json={"tree": files})
        if path.endswith("main.py"):
            return httpx.Response(500)
        return httpx.Response(200, content=b"# Hello")

    web.handler = handler
    result = run(WebFetchTool(), url="https://github.com/owner/repo")
    assert "## README.md\n\n# Hello" in result.content
    assert "main.py" not in result.content
    assert result.content.count("could not be read") == 1


@pytest.mark.parametrize(
    "url", ["https://github.com/owner/repo", "https://arxiv.org/abs/1706.03762"]
)
def test_web_fetch_blames_a_forbidden_redirect_on_the_redirect(web, url):  # noqa: F811
    web.answer(302, headers={"location": "https://evil.example/x"})
    result = run(WebFetchTool(), url=url)
    assert result.success is False and "redirects to a host that is not allowed" in result.content
    assert "private" not in result.content


def test_web_fetch_says_when_a_repository_readme_was_not_read(web):  # noqa: F811
    def handler(request):
        path = request.url.path
        if request.url.host == "r.jina.ai" or path.endswith("/README.rst"):
            return httpx.Response(500)
        if "/commits/" in path:
            return httpx.Response(200, json={"sha": "a" * 40})
        if "/git/trees/" in path:
            rows = [
                {"path": name, "type": "blob", "mode": "100644"}
                for name in ("README.rst", "PC/pyconfig.h")
            ]
            return httpx.Response(200, json={"tree": rows})
        return httpx.Response(200, text="#define X")

    web.handler = handler
    content = run(WebFetchTool(), url="https://github.com/owner/repo").content
    assert content.startswith("[This repository's README could not be read;")
    assert "#define X" in content


def test_web_fetch_says_when_only_the_abstract_was_read(web):  # noqa: F811
    web.handler = lambda request: (
        httpx.Response(200, content=feed(("1706.03762v3", 2017)))
        if request.url.path == "/api/query"
        else httpx.Response(404)
    )
    result = run(WebFetchTool(), url="https://arxiv.org/abs/1706.03762")
    assert result.success is True and result.metadata["truncated"] is True
    assert result.content == "[Only the abstract could be read, not the full text.]\n\nAbstract"


# --- paper_search ----------------------------------------------------------


def feed(*papers):
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/{identifier}</id><title>T {identifier}</title>"
        f"<summary>Abstract</summary><author><name>Ada</name></author>"
        f"<published>{year}-01-02T03:04:05Z</published></entry>"
        for identifier, year in papers
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{entries}</feed>'.encode()


def test_paper_search_keeps_its_row_shape(web):  # noqa: F811
    web.answer(200, content=feed(("2001.00001v2", YEAR), ("hep-th/9901001v1", YEAR - 9)))
    result = run(PaperSearchToolWrapper(), query="graph learning", max_results="2")
    assert result.metadata == {
        "provider": "arxiv",
        "papers": [
            {
                "title": "T 2001.00001v2",
                "authors": ["Ada"],
                "year": YEAR,
                "abstract": "Abstract",
                "url": "https://arxiv.org/abs/2001.00001v2",
                "arxiv_id": "2001.00001",
                "published": f"{YEAR}-01-02T03:04:05+00:00",
            }
        ],
    }
    assert result.sources[0]["arxiv_id"] == "2001.00001"

    every_year = run(PaperSearchToolWrapper(), query="graph learning", years_limit=0)
    assert [paper["arxiv_id"] for paper in every_year.metadata["papers"]] == [
        "2001.00001",
        "hep-th/9901001",
    ]


def test_paper_search_separates_no_papers_from_a_failed_search(web):  # noqa: F811
    web.answer(200, content=feed())
    empty = run(PaperSearchToolWrapper(), query="graph")
    assert "No arXiv preprints found" in empty.content and "error" not in empty.metadata
    web.fail(httpx.ReadTimeout("x"))
    failed = run(PaperSearchToolWrapper(), query="graph")
    assert "temporarily unavailable" in failed.content and failed.metadata["error"] is True
    assert "rejected this query" in run(PaperSearchToolWrapper(), query="a " * 600).content


# --- preprint --------------------------------------------------------------


def paper(web, texts):  # noqa: F811
    document = PDFBuilder()
    for text in texts:
        document.add_page().text((40, 802), text)
    raw = document.to_bytes()
    web.handler = lambda request: httpx.Response(
        200, content=feed(("1706.03762v3", 2017)) if request.url.path == "/api/query" else raw
    )


def preprint(**kwargs):
    return run(research_tools.PreprintTool(), paper="1706.03762", **kwargs)


def test_preprint_reports_how_figure_pages_were_chosen(web):  # noqa: F811
    paper(web, ["Intro.", "Figure 1: diagram."])
    found = json.loads(preprint(action="figures").content)
    assert (found["figure_discovery"], found["rendered_pages"]) == ("caption_candidate_pages", [2])
    chosen = json.loads(preprint(action="figures", pages=[2]).content)
    assert chosen["figure_discovery"] == "explicit_pages_or_page_fallback"
    read = json.loads(preprint().content)
    assert read["figure_discovery"] == "explicit_pages_or_page_fallback"
    assert read["evidence_level"] == "primary_pdf" and read["total_pages"] == 2


@pytest.mark.parametrize("pages", [[0], [1] * 21, "1", [True]])
def test_preprint_checks_pages_before_any_request(web, pages):  # noqa: F811
    result = preprint(pages=pages)
    assert result.success is False and "at most 20" in result.content
    assert web.requests == []


def test_preprint_failures_are_not_evidence(web):  # noqa: F811
    paper(web, ["One page."])
    assert "valid one-based" in preprint(pages=[9]).content
    web.answer(429)
    assert "rate-limited" in preprint().content
    web.fail(httpx.ConnectError("x"))
    failed = preprint()
    assert failed.success is False and "Do not treat unavailable evidence" in failed.content


def test_preprint_discussion_reads_the_community_page(web):  # noqa: F811
    web.answer(200, text="Community notes")
    data = json.loads(preprint(action="discussion").content)
    assert data["content"] == "Community notes" and data["error"] == ""
    assert "alphaxiv.org/abs/1706.03762" in str(web.requests[0].url)


# --- research_lit ---


def literature(*followups):
    return run(research_tools.ResearchLiteratureTool(), topic="a b", followups=list(followups))


def answers(web, *responses):  # noqa: F811
    queue = iter(responses)
    web.handler = lambda _request: next(queue)


def test_literature_keeps_one_row_per_paper_and_its_latest_version(web):  # noqa: F811
    answers(
        web,
        httpx.Response(200, content=feed(("2601.00001v1", YEAR), ("2601.00002v1", YEAR))),
        httpx.Response(200, content=feed(("2601.00003v1", YEAR), ("2601.00001v2", YEAR))),
    )
    result = literature("c d")
    data = json.loads(result.content)
    ids = ["2601.00001v2", "2601.00002v1", "2601.00003v1"]
    assert [paper["arxiv_id"] for paper in data["papers"]] == ids
    assert [row["source"] for row in data["comparative_matrix"]] == ids
    assert data["searches"] == [{"query": "a b", "count": 2}, {"query": "c d", "count": 2}]
    assert {row["evidence_level"] for row in result.sources} == {"primary_abstract"}
    assert {request.url.params["max_results"] for request in web.requests} == {"6"}


def test_literature_reports_a_failed_search_and_keeps_the_others(web):  # noqa: F811
    good = httpx.Response(200, content=feed(("2601.00001v1", YEAR)))
    answers(web, good, httpx.Response(429))
    result = literature("c d")
    data = json.loads(result.content)
    assert result.success is True and len(data["papers"]) == 1
    failed = data["searches"][1]
    assert failed["status"] == "unavailable" and "rate-limited" in failed["reason"]
    assert "count" not in failed
    assert "1 of 2 searches failed or were not run" in data["coverage"]


def test_literature_without_any_answer_is_a_failure(web):  # noqa: F811
    answers(web, httpx.Response(500), httpx.Response(429))
    result = literature("c d")
    assert result.success is False and result.sources == []
    assert "Do not treat unavailable evidence as an empty search" in result.content


@pytest.mark.parametrize("followups", [[""], ["x" * 1001], [5], ["a"] * 4])
def test_literature_checks_its_queries_before_any_request(web, followups):  # noqa: F811
    assert literature(*followups).success is False
    assert web.requests == []


def test_literature_stops_at_its_total_budget(web, clock, fake_time):  # noqa: F811
    async def stuck(_request):
        await asyncio.Future()

    web.handler = stuck
    tool = research_tools.ResearchLiteratureTool()
    result = fake_time.run(tool.execute(topic="a", followups=["b", "c", "d"]))
    assert result.success is False and "timed out" in result.content
    assert fake_time.get_loop().time() == pytest.approx(90)


def test_literature_does_not_start_a_search_after_its_budget(web, clock, fake_time, monkeypatch):  # noqa: F811
    async def simulated_delay(seconds):
        reached = asyncio.Event()
        asyncio.get_running_loop().call_later(seconds, reached.set)
        await reached.wait()

    async def slow(request):
        await simulated_delay(40 if request.url.params["search_query"] == "a" else 1000)
        return httpx.Response(200, content=feed(("2601.00001v1", YEAR)))

    web.handler = slow
    # The pacing clock has to move with the loop, or the third search looks queued.
    monkeypatch.setattr(arxiv_source, "time", SimpleNamespace(monotonic=fake_time.get_loop().time))
    tool = research_tools.ResearchLiteratureTool()
    result = fake_time.run(tool.execute(topic="a", followups=["b", "c", "d"]))
    searches = json.loads(result.content)["searches"]
    assert [row.get("status") for row in searches] == [
        None,
        "unavailable",
        "unavailable",
        "not_run",
    ]
    assert "timed out" in searches[2]["reason"] and "timed out" not in searches[3]["reason"]
    assert "time limit" in searches[3]["reason"]
    assert len(web.requests) == 3


@pytest.mark.parametrize("tool", ["literature", "frontier"])
def test_stuck_searches_leave_no_empty_arxiv_slots(web, clock, fake_time, monkeypatch, tool):  # noqa: F811
    async def stuck(_request):
        await asyncio.Future()

    loop = fake_time.get_loop()
    web.handler = stuck
    monkeypatch.setattr(arxiv_source, "asyncio", asyncio)
    monkeypatch.setattr(arxiv_source, "time", SimpleNamespace(monotonic=loop.time))

    def one():
        if tool == "frontier":
            return frontier_search(queries=["a b", "c d", "e f"])
        return research_tools.ResearchLiteratureTool().execute(topic="a", followups=["b", "c"])

    async def crowd():
        await asyncio.gather(*(one() for _ in range(10)))

    fake_time.run(crowd())
    assert loop.time() == pytest.approx(90)
    assert arxiv_source._NEXT_API <= loop.time()


@pytest.mark.parametrize("tool", ["literature", "frontier"])
def test_searches_do_not_queue_past_the_calls_own_budget(web, clock, fake_time, monkeypatch, tool):  # noqa: F811
    loop = fake_time.get_loop()
    monkeypatch.setattr(arxiv_source, "asyncio", asyncio)
    monkeypatch.setattr(arxiv_source, "time", SimpleNamespace(monotonic=loop.time))
    queue_end = 95

    async def simulated_delay(seconds):
        reached = asyncio.Event()
        asyncio.get_running_loop().call_later(seconds, reached.set)
        await reached.wait()

    async def slow(_request):
        await simulated_delay(35)
        if len(web.requests) == 2:  # 70 s used: others now fill the queue for 25 s more
            arxiv_source._NEXT_API = queue_end
        return httpx.Response(200, content=feed(("2601.00001v1", YEAR)))

    web.handler = slow
    if tool == "frontier":
        fake_time.run(frontier_search(queries=["a b", "c d", "e f"]))
    else:
        literature_tool = research_tools.ResearchLiteratureTool()
        fake_time.run(literature_tool.execute(topic="a", followups=["b", "c"]))
    assert arxiv_source._NEXT_API == queue_end
    assert loop.time() == pytest.approx(70)


# --- research_audit ---

REPO = "https://github.com/owner/repo"
SHA = "a" * 40


def audit(web, contents, *, truncated=False, **kwargs):  # noqa: F811
    paper(web, ["dropout = 0.1"])
    arxiv = web.handler

    def handler(request):
        path = request.url.path
        if request.url.host == "r.jina.ai":
            pytest.fail("an audit must not read a web page instead of the source")
        if request.url.host != "api.github.com":
            return arxiv(request)
        if "/commits/" in path:
            return httpx.Response(200, json={"sha": SHA})
        if "/git/trees/" in path:
            rows = [{"path": name, "type": "blob", "mode": "100644"} for name in contents]
            return httpx.Response(200, json={"tree": rows, "truncated": truncated})
        return contents[path.split("/contents/")[1]]

    web.handler = handler
    arguments = {"paper": "1706.03762", "repository": REPO, **kwargs}
    return run(research_tools.ResearchAuditTool(), **arguments)


def test_audit_compares_the_paper_with_pinned_files(web):  # noqa: F811
    check = {
        "paper_quote": "dropout = 0.1",
        "file": "a.py",
        "code_quote": "dropout = 0.2",
        "expected": "0.1",
        "implemented": "0.2",
    }
    result = audit(
        web,
        {"a.py": httpx.Response(200, text="dropout = 0.2"), "b.py": httpx.Response(429)},
        files=["a.py", "b.py", "gone.py"],
        checks=[check],
    )
    data = json.loads(result.content)
    code = data["implementation"]
    assert (code["commit"], code["requested_ref"]) == (SHA, "HEAD")
    assert [row["status"] for row in code["files"]] == ["read", "unverified", "unavailable"]
    assert "rate-limited" in code["files"][1]["reason"]
    assert data["checks"][0]["status"] == "candidate_discrepancy"
    assert data["paper"]["evidence_level"] == "primary_pdf"
    assert [source["type"] for source in result.sources] == ["paper", "code"]


def test_audit_does_not_call_an_unlisted_file_missing(web):  # noqa: F811
    result = audit(web, {}, truncated=True, files=["gone.py"])
    (row,) = json.loads(result.content)["implementation"]["files"]
    assert row["status"] == "unverified"


@pytest.mark.parametrize("path", ["/commits/", "/git/trees/", "/api/query", "/pdf/"])
def test_audit_fails_strictly_without_a_web_page(web, path):  # noqa: F811
    readable = {"README.md": httpx.Response(200, text="hi")}
    audit(web, readable)
    working = web.handler
    web.handler = lambda request: (
        httpx.Response(500) if path in request.url.path else working(request)
    )
    result = run(research_tools.ResearchAuditTool(), paper="1706.03762", repository=REPO)
    assert result.success is False
    assert {r.url.host for r in web.requests} <= {"export.arxiv.org", "arxiv.org", "api.github.com"}


@pytest.mark.parametrize(
    "change",
    [
        {"repository": "https://gitlab.com/owner/repo"},
        {"repository": "http://10.0.0.5/a/b"},
        {"repository": f"{REPO}/tree/main"},
        {"repository": "https://user:pass@github.com/owner/repo"},
        {"repository": "https://github.com/owner/re po"},
        {"repository": "https://github.com/topics/python"},
        {"repository": "https://github.com:8443/owner/repo"},
        {"repository": f"{REPO}?tab=readme"},
        {"repository": "https://[github.com/owner/repo"},
        {"files": [f"{number}.py" for number in range(9)]},
        {"files": ["../x"]},
        {"files": "a.py"},
        {"ref": "../x"},
        {"ref": ""},
    ],
)
def test_audit_rejects_a_bad_target_before_reading_code(web, change):  # noqa: F811
    assert audit(web, {}, **change).success is False
    assert {request.url.host for request in web.requests} <= {"export.arxiv.org", "arxiv.org"}


@pytest.mark.parametrize(
    "repository",
    [f"  {REPO}\n", "HTTPS://GitHub.com/owner/repo", "https://github.com:443/owner/repo.git/"],
)
def test_audit_accepts_equivalent_repository_addresses(web, repository):  # noqa: F811
    result = audit(web, {"a.py": httpx.Response(200, text="x")}, repository=repository)
    assert json.loads(result.content)["implementation"]["repository"] == REPO


# --- knowledge_frontier ---


def frontier_search(**kwargs):
    options = {"queries": ["a b", "c d"], "max_results": 3, "years_limit": 3, **kwargs}
    return knowledge_frontier._search_papers(**options)


def test_frontier_filters_years_and_names_the_failed_query(web):  # noqa: F811
    papers = feed(("2601.00001v1", YEAR), ("0101.00001v1", YEAR - 9))
    answers(web, httpx.Response(200, content=papers), httpx.Response(429))
    found, errors = asyncio.run(frontier_search())
    assert [(row["arxiv_id"], row["source_query"]) for row in found] == [("2601.00001", "a b")]
    assert errors == ["c d: arxiv: rate_limited"]
    assert web.requests[0].url.params["max_results"] == "6"


def test_frontier_searches_share_the_arxiv_interval(web, clock):  # noqa: F811
    web.answer(200, content=feed())
    asyncio.run(frontier_search())
    assert clock.sleeps == [ARXIV_MIN_INTERVAL_S]


def test_frontier_does_not_start_a_search_after_its_budget(web, clock, fake_time):  # noqa: F811
    async def stuck(_request):
        await asyncio.Future()

    web.handler = stuck
    _, errors = fake_time.run(frontier_search(queries=["a b", "c d", "e f"]))
    assert ["timeout" in error for error in errors] == [True, True, False]
    assert errors[2].startswith("e f: not searched")
    assert len(web.requests) == 2


def test_frontier_stops_at_its_total_budget(web, fake_time):  # noqa: F811
    async def stuck(_request):
        await asyncio.Future()

    web.handler = stuck
    _, errors = fake_time.run(frontier_search(queries=["a b", "c d", "e f"]))
    assert len(errors) == 3
    assert fake_time.get_loop().time() == pytest.approx(90)
