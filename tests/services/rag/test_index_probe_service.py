"""Readiness follows the real service even when no backend index files exist."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import socket
import sqlite3

import httpx
import pytest

from deeptutor.services.rag import index_probe
from deeptutor.services.rag.library_search_client import (
    LibrarySearchClient,
    LibrarySearchServiceError,
)
from deeptutor.services.rag.library_search_readers import read_library_statuses
from deeptutor.services.rag.service import RAGService
from tests._support.library_seed import seed_library


def test_new_library_is_usable_without_version_directory(tmp_path, library_search):
    label = library_search.fresh_label()
    library = tmp_path / "new-library"
    raw = library / "raw"
    raw.mkdir(parents=True)
    (library / "metadata.json").write_text(
        json.dumps({"library_search_label": label, "rag_provider": "library_search"}),
        encoding="utf-8",
    )
    first, second = raw / "first.md", raw / "second.md"
    first.write_text("# Alpha\n\nSynthetic alpha passage.", encoding="utf-8")
    second.write_text("# Beta\n\nSynthetic beta passage.", encoding="utf-8")
    service = RAGService(kb_base_dir=str(tmp_path), provider="library_search")
    assert asyncio.run(service.initialize("new-library", [str(first), str(second)]))

    assert not list(library.glob("version-*"))
    assert index_probe.has_ready_provider_index(library, "library_search")
    probe = index_probe.inspect_provider_index("library_search", library)
    assert probe.ready
    assert probe.doc_count == 2
    assert probe.failure_summary == ""
    status = read_library_statuses([library])[library]
    assert status["usable"] is True
    assert status["document_count"] == 2
    assert status["vector_state"] == "disabled"
    assert status["reason_code"] == "none"
    assert isinstance(status["fulltext_schema_version"], int)
    assert status["last_updated_at"] is None
    index_probe.require_index_for_adding(library, "library_search")
    entries = index_probe.inspect_kb_versions(library, "library_search")
    assert len(entries) == 1
    assert entries[0]["ready"] is True
    assert entries[0]["doc_count"] == 2
    assert index_probe.latest_ready_provider_version(library, "library_search") == entries[0]
    assert index_probe.latest_published_fulltext_index_version(library) == entries[0]


def test_never_seen_library_has_no_index_and_allows_adding(tmp_path, library_search):
    (tmp_path / "metadata.json").write_text(
        json.dumps({"library_search_label": library_search.fresh_label()}), encoding="utf-8"
    )
    status = read_library_statuses([tmp_path])[tmp_path]
    assert (status["usable"], status["document_count"], status["reason_code"]) == (
        False, 0, "vector_index_missing",
    )
    assert status["fulltext_schema_version"] is None
    assert index_probe.inspect_kb_versions(tmp_path, "library_search") == []
    assert not index_probe.has_ready_provider_index(tmp_path, "library_search")
    assert index_probe.latest_ready_provider_version(tmp_path, "library_search") is None
    assert index_probe.latest_published_fulltext_index_version(tmp_path) is None
    assert index_probe.provider_failure_summary(tmp_path, "library_search") == ""
    index_probe.require_index_for_adding(tmp_path, "library_search")


@pytest.mark.parametrize(
    "check",
    [
        index_probe.has_ready_provider_index,
        index_probe.require_index_for_adding,
        index_probe.inspect_kb_versions,
        index_probe.provider_failure_summary,
    ],
)
def test_unreachable_service_raises_instead_of_reporting_no_index(
    tmp_path, library_search, monkeypatch, check
):
    seed_library(tmp_path, library_search.fresh_label(), {"first.txt": "alpha"})
    with socket.socket() as port:
        port.bind(("127.0.0.1", 0))
        monkeypatch.setenv("LIBRARY_SEARCH_SERVICE_URL", f"http://127.0.0.1:{port.getsockname()[1]}")
        with pytest.raises(LibrarySearchServiceError, match="status_unavailable"):
            check(tmp_path, "library_search")


def test_multi_library_status_uses_one_real_request(tmp_path, library_search, monkeypatch):
    first, second = tmp_path / "first", tmp_path / "second"
    seed_library(first, library_search.fresh_label(), {"one.txt": "alpha"})
    seed_library(second, library_search.fresh_label(), {"two.txt": "beta", "three.txt": "gamma"})
    requests = []

    class CountingTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            requests.append(json.loads(request.content))
            return await super().handle_async_request(request)

    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_readers.from_env",
        lambda: LibrarySearchClient(
            library_search.url, library_search.token, transport=CountingTransport()
        ),
    )
    statuses = read_library_statuses([first, second, first])
    assert {directory: row["document_count"] for directory, row in statuses.items()} == {
        first: 1, second: 2,
    }
    assert all(row["usable"] for row in statuses.values())
    assert requests == [{
        "schema_version": "lib.status.v1",
        "library_ids": [statuses[first]["library_id"], statuses[second]["library_id"]],
    }]


@pytest.mark.parametrize("damage", ["field", "missing_library", "duplicate_library"])
def test_invalid_real_response_is_an_error(tmp_path, library_search, monkeypatch, damage):
    seed_library(tmp_path, library_search.fresh_label(), {"one.txt": "alpha"})

    class DamagingTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            response = await super().handle_async_request(request)
            body = json.loads(await response.aread())
            await response.aclose()
            if damage == "field":
                del body["libraries"][0]["document_count"]
            elif damage == "missing_library":
                body["libraries"].clear()
            else:
                body["libraries"] *= 2
            return httpx.Response(200, json=body)

    monkeypatch.setattr(
        "deeptutor.services.rag.library_search_readers.from_env",
        lambda: LibrarySearchClient(
            library_search.url, library_search.token, transport=DamagingTransport()
        ),
    )
    with pytest.raises(LibrarySearchServiceError, match="status_response_.*invalid"):
        index_probe.require_index_for_adding(tmp_path, "library_search")


def test_corrupt_service_index_rejects_adding_and_reports_reason(tmp_path, library_search):
    label = library_search.fresh_label()
    seed_library(tmp_path, label, {"one.txt": "alpha"})
    store = Path(library_search.environment["LIBRARY_SEARCH_DATA_DIR"]) / f"{label}.sqlite3"
    assert store.is_file()
    with closing(sqlite3.connect(store)) as connection:
        connection.execute("DROP TABLE chunks")
        connection.commit()
    assert not index_probe.has_ready_provider_index(tmp_path, "library_search")
    with pytest.raises(ValueError, match="reindex required: .*vector_index_corrupt"):
        index_probe.require_index_for_adding(tmp_path, "library_search")
    entries = index_probe.inspect_kb_versions(tmp_path, "library_search")
    assert entries[0]["doc_count"] == 0
    assert entries[0]["probe_diagnostics"]["reason_code"] == "vector_index_corrupt"
    assert index_probe.latest_published_fulltext_index_version(tmp_path) == entries[0]
    assert index_probe.provider_failure_summary(
        tmp_path, "library_search", versions=entries
    ) == "Full-text index unavailable: vector_index_corrupt."


def test_missing_library_identity_is_not_derived_from_directory(tmp_path, library_search):
    assert not index_probe.has_ready_provider_index(tmp_path, "library_search")
    with pytest.raises(ValueError, match="metadata.json was not found"):
        read_library_statuses([tmp_path])
    (tmp_path / "metadata.json").write_text("{}", encoding="utf-8")
    assert not index_probe.has_ready_provider_index(tmp_path, "library_search")
    with pytest.raises(ValueError, match="label is missing"):
        read_library_statuses([tmp_path])
