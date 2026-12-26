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


def test_bootstrap_does_not_replace_a_hash_written_while_indexing(records, monkeypatch):
    class Service:
        def __init__(self, **kwargs):
            pass

        async def initialize(self, **kwargs):
            kwargs["indexed_file_callback"]([str(records.source)])
            return True

        def _resolve_provider(self, _name):
            return "tm_fts"

    monkeypatch.setattr(documents, "RAGService", Service)
    real_hashes = documents.hashes_for_indexed_files

    def write_concurrent_hash(paths, raw_dir):
        documents._write_metadata(records.path, {"file_hashes": {"notes.txt": "newer"}})
        return real_hashes(paths, raw_dir)

    monkeypatch.setattr(documents, "hashes_for_indexed_files", write_concurrent_hash)
    asyncio.run(
        documents._bootstrap_index_from_files(
            "kb", [str(records.source)], str(records.kb.parent), records.manager
        )
    )

    assert json.loads(records.path.read_text())["file_hashes"]["notes.txt"] == "newer"


def test_github_source_listing_skips_unreadable_library(records, caplog):
    (records.kb / "metadata.json").write_bytes(b"{")
    healthy = records.kb.parent / "healthy"
    healthy.mkdir()
    (healthy / "metadata.json").write_text(
        json.dumps({"github_sources": [{"repo": "healthy/repo"}]})
    )
    records.manager.list_knowledge_bases = lambda: ["kb", "healthy"]

    assert records.manager.get_all_github_sources() == [
        ("healthy", {"repo": "healthy/repo"})
    ]
    assert "kb" in caplog.text


def test_linked_folder_read_is_strict(records):
    from deeptutor.knowledge.metadata import MetadataReadError

    records.path.write_bytes(b"{")

    with pytest.raises(MetadataReadError):
        records.manager.get_linked_folders("kb")


def test_library_copy_state_treats_unreadable_metadata_as_kept(monkeypatch):
    from deeptutor.knowledge.metadata import MetadataReadError
    from deeptutor.services.rag import library_copies

    monkeypatch.setattr(library_copies, "library_copy", lambda *_: "account:kb:personal")
    monkeypatch.setattr(
        library_copies,
        "_find_copy",
        lambda *_: (_ for _ in ()).throw(MetadataReadError("metadata unavailable")),
    )

    assert library_copies.library_copy_state("session", "attachment") == "kept"


def test_unreadable_metadata_means_copy_was_not_confirmed_left(monkeypatch):
    from deeptutor.knowledge.metadata import MetadataReadError
    from deeptutor.services.rag import library_copies

    monkeypatch.setattr(library_copies, "library_copy", lambda *_: "account:kb:personal")
    monkeypatch.setattr(
        library_copies,
        "_find_copy",
        lambda *_: (_ for _ in ()).throw(MetadataReadError("metadata unavailable")),
    )

    assert not library_copies._was_left("session", "attachment")


def test_library_reading_marks_unreadable_copy_failed(monkeypatch):
    from deeptutor.knowledge.metadata import MetadataReadError
    from deeptutor.services.rag import library_copies

    monkeypatch.setattr(library_copies, "library_copy", lambda *_: "account:kb:personal")
    monkeypatch.setattr(
        library_copies,
        "_find_copy",
        lambda *_: (_ for _ in ()).throw(MetadataReadError("metadata unavailable")),
    )

    assert library_copies._library_reading("session", "attachment", "notes.pdf") == (
        library_copies._Reading("failed")
    )


def test_a_shared_book_stays_readable_when_its_library_has_damaged_records(records, monkeypatch):
    from deeptutor.services.rag import library_copies

    records.path.write_bytes(b'{"file_hashes":')
    monkeypatch.setattr(library_copies, "library_copy", lambda *_: "")
    monkeypatch.setattr(library_copies, "_shared_book", lambda *_: (records.kb, "notes.txt"))
    monkeypatch.setattr(library_copies, "recognition_of", lambda *_: None)
    monkeypatch.setattr(library_copies, "is_worked_on", lambda *_: False)
    monkeypatch.setattr(library_copies, "_searchable", lambda *_: {"notes.txt"})

    assert library_copies._library_reading("session", "attachment", "notes.txt") == (
        library_copies._Reading("done")
    )


@pytest.mark.parametrize("gone", [False, True])
def test_first_index_replaces_an_old_hash_only_of_a_present_file(records, monkeypatch, gone):
    documents._write_metadata(records.path, {"file_hashes": {"notes.txt": "old"}})

    class Service:
        def __init__(self, **_kwargs):
            pass

        async def initialize(self, **kwargs):
            kwargs["indexed_file_callback"]([str(records.source)])
            return True

        def _resolve_provider(self, _name):
            return "tm_fts"

    monkeypatch.setattr(documents, "RAGService", Service)
    real_hashes = documents.hashes_for_indexed_files

    def hash_then_delete(paths, raw_dir):
        hashes = real_hashes(paths, raw_dir)
        if gone:
            records.source.unlink()
        return hashes

    monkeypatch.setattr(documents, "hashes_for_indexed_files", hash_then_delete)
    asyncio.run(
        documents._bootstrap_index_from_files(
            "kb", [str(records.source)], str(records.kb.parent), records.manager
        )
    )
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
    from deeptutor.knowledge.metadata import MetadataReadError, read_library_metadata
    from deeptutor.services.i18n import turn_language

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
