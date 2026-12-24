from __future__ import annotations

import asyncio

from pydantic import SecretStr
import pytest

from deeptutor.services.search.web_service import (
    FetchQuery,
    FileRead,
    Hit,
    Limits,
    Page,
    SearchQuery,
    SourceSpec,
    WebServiceError,
)
from deeptutor.services.search.web_service_impl import WebServiceFacade


def test_search_isolates_source_failures_and_truncates_total_results():
    async def good(query, creds):
        return [
            Hit(source_id="one", url=f"https://x/{i}", title=str(i), snippet="") for i in range(4)
        ]

    async def bad(query, creds):
        raise WebServiceError("two", "rate_limited")

    service = WebServiceFacade(
        specs={
            "one": SourceSpec(
                "one", frozenset({"search"}), lambda: True, Limits(max_results=2), good
            ),
            "two": SourceSpec("two", frozenset({"search"}), lambda: True, Limits(), bad),
        }
    )
    response = asyncio.run(
        service.search(SearchQuery(query="test", sources=["one", "two"], limit=3))
    )
    assert len(response.results) == 2
    assert [(row.source_id, row.status, row.error_code) for row in response.per_source] == [
        ("one", "ok", None),
        ("two", "error", "rate_limited"),
    ]


def test_fetch_routes_and_preserves_source_status():
    async def fetch(target, opts, creds):
        return Page(
            url=target,
            title="repo",
            text="",
            content_type="text/plain",
            source_id="github",
            files=[FileRead(path="README.md", status="read", text="hi")],
        )

    service = WebServiceFacade(
        specs={
            "github": SourceSpec(
                "github", frozenset({"fetch"}), lambda: True, Limits(), None, fetch
            )
        }
    )
    page = asyncio.run(service.fetch(FetchQuery(url="https://github.com/a/b")))
    assert page.source_id == "github"


def test_zotero_credentials_are_resolved_internally():
    seen = {}

    async def resolver(source_id):
        assert source_id == "zotero"
        return {"user_id": SecretStr("account-42"), "api_key": SecretStr("secret")}

    async def search(query, creds):
        seen.update({key: value.get_secret_value() for key, value in creds.items()})
        return [Hit(source_id="zotero", url="https://item", title="paper", snippet="")]

    service = WebServiceFacade(
        credential_resolver=resolver,
        specs={
            "zotero": SourceSpec("zotero", frozenset({"search"}), lambda: True, Limits(), search)
        },
    )
    response = asyncio.run(service.search(SearchQuery(query="paper", sources=["zotero"])))
    assert response.results[0].title == "paper"
    assert seen == {"user_id": "account-42", "api_key": "secret"}


def test_unconfigured_zotero_is_reported_without_calling_source():
    async def search(query, creds):
        raise AssertionError("must not call")

    service = WebServiceFacade(
        specs={
            "zotero": SourceSpec("zotero", frozenset({"search"}), lambda: False, Limits(), search)
        }
    )
    response = asyncio.run(service.search(SearchQuery(query="paper", sources=["zotero"])))
    assert response.per_source[0].error_code == "unconfigured"


def _hits(source_id, count):
    async def search(query, creds):
        return [
            Hit(source_id=source_id, url=f"https://x/{i}", title=str(i), snippet="")
            for i in range(count)
        ]

    return SourceSpec(source_id, frozenset({"search"}), lambda: True, Limits(), search)


def test_search_takes_hits_from_each_source_in_turn():
    service = WebServiceFacade(specs={"a": _hits("a", 5), "b": _hits("b", 1), "c": _hits("c", 5)})
    response = asyncio.run(
        service.search(SearchQuery(query="test", sources=["a", "b", "c"], limit=6))
    )
    assert [hit.source_id for hit in response.results] == ["a", "b", "c", "a", "c", "a"]


def test_fetch_checks_configuration_before_calling_the_source():
    async def fetch(target, opts, creds):
        raise AssertionError("must not call")

    service = WebServiceFacade(
        specs={
            "github": SourceSpec(
                "github", frozenset({"fetch"}), lambda: False, Limits(), None, fetch
            )
        }
    )
    with pytest.raises(WebServiceError) as caught:
        asyncio.run(service.fetch(FetchQuery(url="https://github.com/a/b")))
    assert caught.value.source_status.error_code == "unconfigured"


def test_list_sources_survives_a_source_whose_settings_cannot_be_read(caplog):
    caplog.set_level("DEBUG")

    def broken():
        raise ValueError("bad catalog, api_key=SEKRET")

    good = _hits("good", 1)
    service = WebServiceFacade(
        specs={"bad": SourceSpec("bad", good.kinds, broken, Limits(), good.search), "good": good}
    )
    rows = asyncio.run(service.list_sources())
    assert [(row.source_id, row.configured) for row in rows] == [("bad", False), ("good", True)]
    assert "source=bad error=unconfigured type=ValueError" in caplog.text
    assert "SEKRET" not in caplog.text
