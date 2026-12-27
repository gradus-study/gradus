# MIT-licensed project file (not derived from DeepTutor sources).
"""Unreadable library records must survive every metadata writer."""

import asyncio
import builtins
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import json
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from deeptutor.knowledge import add_documents as documents
from deeptutor.knowledge.initializer import KnowledgeBaseInitializer
from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
from deeptutor.services.i18n import turn_language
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
    set_provider(tmp_path, "tm_fts")
    return SimpleNamespace(
        kb=kb,
        path=path,
        source=source,
        manager=KnowledgeBaseManager(str(tmp_path)),
        adder=documents.DocumentAdder("kb", str(tmp_path), rag_provider="tm_fts"),
        initializer=KnowledgeBaseInitializer("kb", str(tmp_path), rag_provider="tm_fts"),
    )


def set_provider(base, provider, *names):
    libraries = {name: {"path": name, "rag_provider": provider} for name in names or ["kb"]}
    (base / "kb_config.json").write_text(json.dumps({"knowledge_bases": libraries}))


def start(pool, function, *args):
    """Run it in a thread under the current account, as the product does."""
    return pool.submit(copy_context().run, function, *args)


def bootstrap(records):
    """Build the first index of the library."""
    return asyncio.run(
        documents._bootstrap_index_from_files(
            "kb", [str(records.source)], str(records.kb.parent), records.manager
        )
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

    if entry == "bootstrap_lightrag":
        set_provider(r.kb.parent, "lightrag")
    if entry != "lightrag_hash":
        return bootstrap(r)

    async def indexed(*args, **kwargs):
        return True

    # This engine calls a language model for every file.
    monkeypatch.setattr(documents.RAGService, "add_documents", indexed)
    return asyncio.run(r.adder._process_lightrag_batch([r.source]))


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
        first = start(pool, records.manager.add_github_source, "kb", "first/repo")
        assert entered.wait(5)
        other = start(pool, add_second)
        assert second.wait(5)
        release.set()
        first.result(timeout=5)
        other.result(timeout=5)
    metadata = json.loads(records.path.read_text())
    assert {s["repo"] for s in metadata["github_sources"]} == {"first/repo", "second/repo"}
    assert metadata["adders"] == {"notes.txt": "student"}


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


def test_bootstrap_does_not_replace_a_hash_written_while_indexing(records, monkeypatch):
    real_hashes = documents.hashes_for_indexed_files

    def write_concurrent_hash(paths, raw_dir):
        documents._write_metadata(records.path, {"file_hashes": {"notes.txt": "newer"}})
        return real_hashes(paths, raw_dir)

    # Another process writes after the index was built and before the records are read again.
    monkeypatch.setattr(documents, "hashes_for_indexed_files", write_concurrent_hash)
    assert bootstrap(records) == 1

    assert json.loads(records.path.read_text())["file_hashes"]["notes.txt"] == "newer"


def test_records_damaged_while_indexing_are_not_replaced(records, monkeypatch):
    real_hashes = documents.hashes_for_indexed_files

    def damage(paths, raw_dir):
        records.path.write_bytes(b"{")
        return real_hashes(paths, raw_dir)

    # Another process is cut off between the two reads of the records.
    monkeypatch.setattr(documents, "hashes_for_indexed_files", damage)
    with pytest.raises(MetadataReadError):
        bootstrap(records)
    assert records.path.read_bytes() == b"{"
    # The library is not shown as ready.
    config = json.loads((records.kb.parent / "kb_config.json").read_text())
    assert config["knowledge_bases"]["kb"].get("status") != "ready"


def test_github_source_listing_skips_unreadable_library(records, caplog):
    (records.kb / "metadata.json").write_bytes(b"{")
    healthy = records.kb.parent / "healthy"
    healthy.mkdir()
    (healthy / "metadata.json").write_text(
        json.dumps({"github_sources": [{"repo": "healthy/repo"}]})
    )
    set_provider(records.kb.parent, "tm_fts", "kb", "healthy")

    assert records.manager.get_all_github_sources() == [("healthy", {"repo": "healthy/repo"})]
    assert "kb" in caplog.text


def test_linked_folder_read_is_strict(records):
    records.path.write_bytes(b"{")

    with pytest.raises(MetadataReadError):
        records.manager.get_linked_folders("kb")


@pytest.mark.parametrize("gone", [False, True])
def test_first_index_replaces_an_old_hash_only_of_a_present_file(records, monkeypatch, gone):
    documents._write_metadata(records.path, {"file_hashes": {"notes.txt": "old"}})

    real_hashes = documents.hashes_for_indexed_files

    def hash_then_delete(paths, raw_dir):
        hashes = real_hashes(paths, raw_dir)
        if gone:
            records.source.unlink()
        return hashes

    # The student deletes the file after it was indexed and before that is recorded.
    monkeypatch.setattr(documents, "hashes_for_indexed_files", hash_then_delete)
    assert bootstrap(records) == 1
    recorded = json.loads(records.path.read_text())["file_hashes"]["notes.txt"]
    assert (recorded == "old") is gone


@pytest.mark.parametrize(
    ("language", "message"),
    [
        ("zh", "资料库元数据读不出来"),
        ("en", "library metadata could not be read"),
        ("ja", "メタデータを読み取れませんでした"),
    ],
)
def test_metadata_read_error_uses_current_language(language, message, tmp_path):
    path = tmp_path / "metadata.json"
    path.write_bytes(b"{")
    with turn_language(language), pytest.raises(MetadataReadError) as error:
        read_library_metadata(path)
    assert message in str(error.value)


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
        a = start(pool, first)
        assert entered.wait(5)
        b = start(pool, other)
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
