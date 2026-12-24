# Modified by the Gradus project, 2026.
"""A connected Kiwix KB searches its original ZIM without an ingest step."""

from __future__ import annotations

import importlib
from types import SimpleNamespace

from fastapi import HTTPException
import httpx
import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.learning.models import TopicSource, TopicSourceKind
from deeptutor.learning.topic_generation import _ground_knowledge_base_source
from deeptutor.services.rag.pipelines.kiwix.client import (
    KiwixClient,
    KiwixError,
    parse_catalog_xml,
    parse_search_xml,
)
from deeptutor.services.rag.pipelines.kiwix.pipeline import KiwixPipeline

SEARCH_XML = b"""<?xml version="1.0"?>
<rss version="2.0"><channel>
  <item><title>Jazz</title><link>/content/music/A/Jazz</link>
    <description>Music <b>jazz</b> history</description></item>
  <item><title>Other book</title><link>/content/private/A/Secret</link>
    <description>must never be read</description></item>
</channel></rss>"""


def _transport(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/raw/music/meta/Title":
        return httpx.Response(200, text="Music archive")
    if request.url.path == "/search":
        assert request.url.params["books.name"] == "music"
        assert request.url.params["format"] == "xml"
        return httpx.Response(200, content=SEARCH_XML, headers={"content-type": "application/xml"})
    if request.url.path == "/raw/music/content/A/Jazz":
        return httpx.Response(
            200,
            text="<html><nav>menu</nav><main><h1>Jazz</h1><p>Improvised music.</p>"
            "<script>secret()</script></main></html>",
            headers={"content-type": "text/html"},
        )
    raise AssertionError(f"Unexpected Kiwix request: {request.url}")


@pytest.mark.asyncio
async def test_connected_kb_search_returns_readable_archive_sources(tmp_path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.register_kiwix_kb(
        "offline-music", "http://kiwix.test", "music", zim_title="Music archive"
    )
    pipeline = KiwixPipeline(
        str(tmp_path),
        client_factory=lambda base, name: KiwixClient(
            base, name, transport=httpx.MockTransport(_transport)
        ),
    )
    result = await pipeline.search("jazz", "offline-music")

    assert result["provider"] == "kiwix"
    assert len(result["sources"]) == 1
    assert result["sources"][0]["article_path"] == "A/Jazz"
    assert result["sources"][0]["chunk_id"] == "music:A/Jazz"
    assert result["sources"][0]["id"] == "music:A/Jazz"
    assert result["sources"][0]["source"] == "Music archive / Jazz"
    assert "Improvised music." in result["content"]
    assert "secret" not in result["content"]
    assert not (tmp_path / "offline-music").exists()
    assert manager.get_metadata("offline-music")["zim_name"] == "music"
    assert manager.get_info("offline-music")["metadata"]["zim_title"] == "Music archive"


@pytest.mark.asyncio
async def test_probe_and_read_one_article_without_archive_copy() -> None:
    client = KiwixClient("http://kiwix.test", "music", transport=httpx.MockTransport(_transport))
    assert await client.probe() == "Music archive"
    assert "Improvised music." in await client.read_article("A/Jazz")


def test_search_xml_rejects_foreign_links_and_path_traversal() -> None:
    xml = b"""<rss><channel>
      <item><title>external</title><link>https://evil.test/content/music/A/X</link><description>x</description></item>
      <item><title>escape</title><link>/content/music/../private/X</link><description>x</description></item>
      <item><title>good</title><link>/content/music/A/Good</link><description>safe</description></item>
    </channel></rss>"""
    hits = parse_search_xml(xml, base_url="http://kiwix.test", zim_name="music")
    assert [hit.article_path for hit in hits] == ["A/Good"]


@pytest.mark.asyncio
async def test_legacy_opds_discovers_exact_loaded_zim_names() -> None:
    xml = b"""<feed xmlns="http://www.w3.org/2005/Atom">
      <entry><title>Music Encyclopedia</title><name>music_2026</name></entry>
      <entry><title>Python Docs</title><link type="text/html" href="/content/python_docs_2026" /></entry>
      <entry><title>Versioned Book</title><name>book_alias</name>
        <link type="text/html" href="/content/book_2026-09" /></entry>
      <entry><title>Foreign</title><link type="text/html" href="https://other.test/content/private" /></entry>
    </feed>"""

    def catalog(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/catalog/search"
        assert request.url.params["q"] == "docs"
        assert request.url.params["count"] == "50"
        return httpx.Response(200, content=xml)

    archives = await KiwixClient.list_archives(
        "http://kiwix.test", "docs", transport=httpx.MockTransport(catalog)
    )
    assert [(item.zim_name, item.title) for item in archives] == [
        ("music_2026", "Music Encyclopedia"),
        ("python_docs_2026", "Python Docs"),
        ("book_2026-09", "Versioned Book"),
    ]
    assert len(parse_catalog_xml(xml, base_url="http://kiwix.test")) == 3


@pytest.mark.asyncio
async def test_bad_server_response_has_no_citable_source(tmp_path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.register_kiwix_kb("offline-music", "http://kiwix.test", "music")
    transport = httpx.MockTransport(lambda _: httpx.Response(500, text="broken"))
    pipeline = KiwixPipeline(
        str(tmp_path),
        client_factory=lambda base, name: KiwixClient(base, name, transport=transport),
    )
    result = await pipeline.search("jazz", "offline-music")
    assert result["error_type"] == "retrieval_error"
    assert result["sources"] == []
    assert result["content"] == ""


@pytest.mark.asyncio
async def test_late_match_stays_visible_when_book_clips_long_article(tmp_path) -> None:
    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.register_kiwix_kb("long-book", "http://kiwix.test", "music", zim_title="Music archive")
    xml = b"""<rss><channel><item><title>Long article</title>
      <link>/content/music/A/Long</link>
      <description>Rare passage about quantum lattice harmony.</description>
    </item></channel></rss>"""

    def transport(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(200, content=xml)
        if request.url.path == "/raw/music/content/A/Long":
            return httpx.Response(
                200,
                text=f"<main><p>{'ordinary introduction ' * 1000}</p>"
                "<p>Rare passage about quantum lattice harmony.</p></main>",
                headers={"content-type": "text/html"},
            )
        raise AssertionError(request.url)

    pipeline = KiwixPipeline(
        str(tmp_path),
        client_factory=lambda base, name: KiwixClient(
            base, name, transport=httpx.MockTransport(transport)
        ),
    )
    result = await pipeline.search("quantum lattice", "long-book")
    source = result["sources"][0]
    assert source["id"] == source["chunk_id"] == "music:A/Long"
    assert source["content"].startswith("Search match: Rare passage about quantum lattice harmony.")
    assert "quantum lattice" in source["content"][:1200]
    assert "quantum lattice" not in source["content"][1200:]


def test_connection_rejects_invalid_names_and_urls() -> None:
    with pytest.raises(KiwixError):
        KiwixClient("file:///etc/passwd", "music")
    with pytest.raises(KiwixError):
        KiwixClient("http://kiwix.test", "../private")
    with pytest.raises(KiwixError):
        KiwixClient("http://kiwix.test:bad", "music")
    with pytest.raises(KiwixError):
        KiwixClient("http://kiwix.test/../admin", "music")


@pytest.mark.asyncio
async def test_article_fetch_rejects_redirects_and_unbounded_bodies() -> None:
    redirect = KiwixClient(
        "http://kiwix.test",
        "music",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(302, headers={"location": "http://other.test/"})
        ),
    )
    with pytest.raises(KiwixError, match="HTTP 302"):
        await redirect.read_article("A/Jazz")

    oversized = KiwixClient(
        "http://kiwix.test",
        "music",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, content=b"x" * 2_000_001, headers={"content-type": "text/plain"}
            )
        ),
    )
    with pytest.raises(KiwixError, match="size limit"):
        await oversized.read_article("A/Jazz")


@pytest.mark.asyncio
async def test_mastery_uses_access_checked_rag_search(tmp_path, monkeypatch) -> None:
    access = importlib.import_module("deeptutor.access.knowledge")
    from deeptutor.tools.rag_tool import rag_search

    manager = KnowledgeBaseManager(base_dir=str(tmp_path))
    manager.register_kiwix_kb(
        "offline-music", "http://kiwix.test", "music", zim_title="Music archive"
    )
    resource = SimpleNamespace(base_dir=tmp_path, name="offline-music", assigned=False)
    async def resolve(_ref, **_kwargs):
        return resource

    async def resolve_metadata(_ref):
        return manager.get_metadata("offline-music")

    monkeypatch.setattr(access, "aresolve_for_rag", resolve)
    monkeypatch.setattr(access, "aresolve_kb_metadata", resolve_metadata)
    monkeypatch.setattr(access, "resolve_kb", lambda _ref, **_kwargs: resource)
    monkeypatch.setattr(access, "resolve_for_rag", lambda _ref: resource)
    monkeypatch.setattr(access, "resolve_kb_metadata", lambda _ref: manager.get_metadata("offline-music"))
    monkeypatch.setattr(access, "resolve_kb_manifest", lambda *_args, **_kwargs: None)
    from deeptutor.evidence import catalog

    async def catalog_rag_search(query, kb_name, **kwargs):
        return await rag_search(query, kb_name, **kwargs)

    monkeypatch.setattr(catalog, "rag_search", catalog_rag_search)
    monkeypatch.setattr(
        KiwixClient,
        "_client",
        lambda _self: httpx.AsyncClient(transport=httpx.MockTransport(_transport)),
    )

    result = await rag_search("jazz", "offline-music")
    assert result["provider"] == "kiwix"
    assert result["sources"][0]["id"] == "music:A/Jazz"

    source = TopicSource(
        id="topic-source-1",
        kind=TopicSourceKind.KNOWLEDGE_BASE,
        source_id="offline-music",
        label="Music archive",
    )
    grounded = await _ground_knowledge_base_source(source, query="jazz")
    assert grounded.available
    assert grounded.metadata["retrieval_provider"] == "kiwix"
    assert "Improvised music" in grounded.excerpt

    def forbidden(_ref):
        raise HTTPException(status_code=403, detail="Not assigned")

    monkeypatch.setattr(access, "aresolve_for_rag", forbidden)
    monkeypatch.setattr(access, "resolve_for_rag", forbidden)
    with pytest.raises(HTTPException) as denied:
        await rag_search("jazz", "offline-music")
    assert denied.value.status_code == 403
