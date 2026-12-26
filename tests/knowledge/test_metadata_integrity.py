# MIT-licensed project file (not derived from DeepTutor sources).
"""Unreadable library records must survive every metadata writer."""

import asyncio
import builtins
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from deeptutor.knowledge import add_documents as documents
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.ocr_incremental.steps import KbOps
from deeptutor.services.rag import attachment_library


@pytest.fixture
def records(tmp_path):
    kb = tmp_path / "kb"
    raw = kb / "raw"
    raw.mkdir(parents=True)
    source = raw / "notes.txt"
    source.write_text("invented notes")
    path = kb / "metadata.json"
    path.write_text('{"adders": {"notes.txt": "student"}}')
    manager = object.__new__(KnowledgeBaseManager)
    manager.base_dir = tmp_path
    manager.list_knowledge_bases = lambda: ["kb"]
    manager.update_kb_status = lambda **kwargs: None
    adder = object.__new__(documents.DocumentAdder)
    adder.kb_dir, adder.raw_dir, adder.metadata_file = kb, raw, path
    adder.base_dir, adder.kb_name = tmp_path, "kb"
    adder.accepted_indexing_snapshot = None
    adder.rag_provider = "tm_fts"
    initializer = object.__new__(KnowledgeBaseInitializer)
    initializer.kb_dir, initializer.raw_dir, initializer.kb_name = kb, raw, "kb"
    return SimpleNamespace(
        kb=kb, path=path, source=source, manager=manager, adder=adder, initializer=initializer
    )


ENTRIES = [
    "read",
    "write",
    "remove",
    "hash",
    "update",
    "provider",
    "bootstrap",
    "bootstrap_lightrag",
    "lightrag_hash",
    "attachment",
    "link",
    "unlink",
    "folder_state",
    "github_add",
    "github_remove",
    "github_state",
    "ocr_absent",
]


def invoke(entry, records, monkeypatch):
    r = records
    calls = {
        "read": lambda: documents._read_metadata(r.path),
        "write": lambda: documents._write_metadata(r.path, {"rag_provider": "tm_fts"}),
        "remove": lambda: documents.remove_raw_document(r.kb, r.source),
        "hash": lambda: r.adder._record_successful_hash(r.source),
        "update": lambda: r.adder.update_metadata(1),
        "provider": lambda: r.initializer._update_metadata_with_provider("tm_fts"),
        "attachment": lambda: attachment_library._metadata(r.kb),
        "link": lambda: r.manager.link_folder("kb", str(r.source.parent)),
        "unlink": lambda: r.manager.unlink_folder("kb", "folder"),
        "folder_state": lambda: r.manager.update_folder_sync_state("kb", "folder", []),
        "github_add": lambda: r.manager.add_github_source("kb", "owner/repo"),
        "github_remove": lambda: r.manager.remove_github_source("kb", "source"),
        "github_state": lambda: r.manager.update_github_source_state("kb", "source", enabled=False),
        "ocr_absent": lambda: KbOps(SimpleNamespace(kb_dir=r.kb), "tm_fts").remove_raw(
            "missing.txt"
        ),
    }
    if entry not in {"bootstrap", "bootstrap_lightrag", "lightrag_hash"}:
        return calls[entry]()

    class Service:
        def __init__(self, **kwargs):
            pass

        async def initialize(self, **kwargs):
            kwargs["indexed_file_callback"]([str(r.source)])
            return True

        async def add_documents(self, *args, **kwargs):
            return True

        def _resolve_provider(self, name):
            return "lightrag" if entry == "bootstrap_lightrag" else "tm_fts"

    monkeypatch.setattr(documents, "RAGService", Service)
    if entry == "lightrag_hash":
        return asyncio.run(r.adder._process_lightrag_batch([r.source]))
    return asyncio.run(
        documents._bootstrap_index_from_files("kb", [str(r.source)], str(r.kb.parent), r.manager)
    )


@pytest.mark.parametrize("entry", ENTRIES)
@pytest.mark.parametrize("failure", ["truncated", "array", "null", "encoding", "io"])
def test_unreadable_metadata_is_unchanged(records, monkeypatch, entry, failure):
    content = {
        "truncated": b'{"adders":',
        "array": b"[]",
        "null": b"null",
        "encoding": b"\xff",
        "io": records.path.read_bytes(),
    }[failure]
    records.path.write_bytes(content)
    if failure == "io":
        real_open = builtins.open
        real_read = Path.read_text

        def refuse_open(file, *args, **kwargs):
            if Path(file) == records.path:
                raise OSError("private system details /secret/path")
            return real_open(file, *args, **kwargs)

        def refuse_read(path, *args, **kwargs):
            if path == records.path:
                raise OSError("private system details /secret/path")
            return real_read(path, *args, **kwargs)

        monkeypatch.setattr(builtins, "open", refuse_open)
        monkeypatch.setattr(Path, "read_text", refuse_read)
    with pytest.raises(RuntimeError) as error:
        invoke(entry, records, monkeypatch)
    assert "metadata" in str(error.value).lower()
    assert "private system details" not in str(error.value)
    assert str(records.path) not in str(error.value)
    assert records.path.read_bytes() == content
    assert records.source.read_text() == "invented notes"


def test_concurrent_sources_keep_both_updates(records, monkeypatch):
    real_open = builtins.open
    entered, release, second = threading.Event(), threading.Event(), threading.Event()

    def pause_first_read(file, *args, **kwargs):
        result = real_open(file, *args, **kwargs)
        if Path(file) == records.path and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return result

    monkeypatch.setattr(builtins, "open", pause_first_read)

    def add_second():
        second.set()
        return records.manager.add_github_source("kb", "second/repo")

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(records.manager.add_github_source, "kb", "first/repo")
        assert entered.wait(5)
        other = pool.submit(add_second)
        assert second.wait(5)
        release.set()
        first.result(timeout=5)
        other.result(timeout=5)
    metadata = json.loads(records.path.read_text())
    assert {s["repo"] for s in metadata["github_sources"]} == {"first/repo", "second/repo"}
    assert metadata["adders"] == {"notes.txt": "student"}


def test_failed_metadata_write_keeps_raw_file(records, monkeypatch):
    before = records.path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(documents, "atomic_write_json", fail)
    with pytest.raises(OSError):
        documents.remove_raw_document(records.kb, records.source)
    assert records.source.read_text() == "invented notes"
    assert records.path.read_bytes() == before


def test_missing_metadata_is_empty(records):
    records.path.unlink()
    assert documents._read_metadata(records.path) == {}
    assert not records.path.exists()


def test_failed_unlink_restores_records(records, monkeypatch):
    before = json.loads(records.path.read_text())
    real_unlink = Path.unlink

    def refuse(path, *args, **kwargs):
        if path == records.source:
            raise PermissionError("cannot delete")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse)
    with pytest.raises(PermissionError):
        documents.remove_raw_document(records.kb, records.source)
    assert json.loads(records.path.read_text()) == before
    assert records.source.read_text() == "invented notes"


def test_failed_atomic_replace_keeps_raw_and_metadata(records, monkeypatch):
    from deeptutor.services import file_io

    before = records.path.read_bytes()
    real_replace = file_io.os.replace

    def refuse(source, destination):
        if Path(destination) == records.path:
            raise OSError("replacement refused")
        return real_replace(source, destination)

    monkeypatch.setattr(file_io.os, "replace", refuse)
    with pytest.raises(OSError):
        documents.remove_raw_document(records.kb, records.source)
    assert records.path.read_bytes() == before
    assert records.source.read_text() == "invented notes"


@pytest.mark.parametrize(
    "entry",
    [
        "write",
        "remove",
        "hash",
        "update",
        "provider",
        "bootstrap",
        "link",
        "unlink",
        "folder_state",
        "github_add",
        "github_remove",
        "github_state",
        "ocr_absent",
    ],
)
def test_writers_hold_same_lock_through_write(records, monkeypatch, entry):
    records.path.write_text(
        json.dumps(
            {
                "linked_folders": [{"id": "folder"}],
                "github_sources": [{"id": "source"}],
                "file_hashes": {"notes.txt": "old", "missing.txt": "missing"},
                "adders": {"notes.txt": "student"},
            }
        )
    )
    real_open = builtins.open
    entered, release, second_read, second_started = (threading.Event() for _ in range(4))
    first_thread = None

    def pause_first_read(file, *args, **kwargs):
        result = real_open(file, *args, **kwargs)
        if Path(file) == records.path:
            if threading.get_ident() == first_thread and not entered.is_set():
                entered.set()
                assert release.wait(5)
            elif threading.get_ident() != first_thread:
                second_read.set()
        return result

    monkeypatch.setattr(builtins, "open", pause_first_read)

    def first():
        nonlocal first_thread
        first_thread = threading.get_ident()
        invoke(entry, records, monkeypatch)

    def other():
        second_started.set()
        return records.manager.add_github_source("kb", "concurrent/repo")

    with ThreadPoolExecutor(2) as pool:
        a = pool.submit(first)
        assert entered.wait(5)
        b = pool.submit(other)
        assert second_started.wait(5)
        try:
            assert not second_read.wait(0.1)
        finally:
            release.set()
        a.result(timeout=5)
        b.result(timeout=5)
    assert any(
        s.get("repo") == "concurrent/repo"
        for s in json.loads(records.path.read_text())["github_sources"]
    )
