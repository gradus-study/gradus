# MIT-licensed project file (not derived from DeepTutor sources).
"""Renaming the library search's on-disk names in libraries an earlier release wrote."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import sys

import numpy as np
import pytest

from deeptutor.knowledge.manager import KnowledgeBaseManager
from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.index_probe import latest_ready_provider_version
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from scripts.migrate import library_search_names as migration

# What an earlier release wrote, spelled out rather than read from the script.
OLD_ENGINE = "cheap_first"
OLD_INDEX_NAME = "tm_fts"
OLD_FILE = OLD_INDEX_NAME + ".sqlite3"
NEW_FILE = "fulltext_index.sqlite3"
NEW_ENGINE = "library_search"


class Embedder:
    """Embeds ``synthetic vector <i>`` as the i-th unit vector and counts the calls."""

    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts, **_kwargs):
        self.calls += 1
        values = np.zeros((len(texts), 1024), dtype="float32")
        for row, text in enumerate(texts):
            values[row, int(text.rsplit(" ", 1)[1])] = 1
        return values


def _write_json(path: Path, payload: dict) -> None:
    """Write as the app does, so a run and its reverse can be compared byte for byte."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _old_library(
    root: Path,
    name: str = "books",
    *,
    pages: int = 3,
    entry: dict | None = None,
    folder: Path | None = None,
) -> Path:
    """A library as the earlier release left it, with a dense index over its text."""
    folder = folder or root / name
    version = folder / "version-1"
    version.mkdir(parents=True)
    connection = storage.create_database(storage.database_path(version))
    storage.replace_document(
        connection,
        document_key="guide.md",
        chunks=[
            {
                "document_key": "guide.md",
                "source_digest": "a" * 64,
                "file_name": "guide.md",
                "page_index": page,
                "page": page + 1,
                "locator_kind": "page",
                "content": f"synthetic vector {page}",
            }
            for page in range(pages)
        ],
    )
    connection.commit()
    connection.close()
    storage.LocatorSchema.write_metadata(version)
    asyncio.run(
        dense.build_index(
            version,
            Embedder(),
            batch_size=8,
            embed_url="http://embedder.invalid/embeddings",
            key_env="SYNTHETIC_EMBED_KEY",
        )
    )
    # Read-only readers leave the -wal and -shm behind; they carry the file's name.
    for suffix in ("", "-wal", "-shm"):
        if (version / f"{NEW_FILE}{suffix}").exists():
            (version / f"{NEW_FILE}{suffix}").rename(version / f"{OLD_FILE}{suffix}")
    meta = _read_json(version / "meta.json")
    _write_json(
        version / "meta.json", {**meta, "provider": OLD_INDEX_NAME, "signature": OLD_INDEX_NAME}
    )
    _write_json(
        folder / "metadata.json",
        {
            "name": name,
            "rag_provider": OLD_ENGINE,
            "update_history": [
                {
                    "timestamp": "2026-12-01 10:00:00",
                    "action": "initialize",
                    "provider": OLD_ENGINE,
                },
                {"timestamp": "2026-12-02 10:00:00", "action": "incremental_add", "count": 1},
            ],
        },
    )
    _write_json(
        folder / ".indexing-run.json",
        {"schema": 1, "task_id": "index_1", "provider": OLD_ENGINE, "state": "completed"},
    )
    config_path = root / "kb_config.json"
    config = _read_json(config_path) if config_path.exists() else {"knowledge_bases": {}}
    config["knowledge_bases"][name] = (
        {
            "path": name,
            "rag_provider": OLD_ENGINE,
            # The copy of the index versions the app keeps beside each library's settings.
            "index_versions": [
                {
                    "version": 1,
                    "provider": OLD_INDEX_NAME,
                    "signature": OLD_INDEX_NAME,
                    "ready": True,
                },
                {"version": 0, "provider": "other", "signature": "sha256:abc"},
            ],
        }
        if entry is None
        else entry
    )
    _write_json(config_path, config)
    return folder


def _old_names_left(directory: Path) -> list[str]:
    """Every JSON file under ``directory`` that still holds an old engine name."""
    return sorted(
        str(path.relative_to(directory))
        for path in directory.rglob("*.json")
        if OLD_ENGINE in path.read_text(encoding="utf-8")
        or OLD_INDEX_NAME in path.read_text(encoding="utf-8")
    )


def _snapshot(directory: Path, *, sidecars: bool = True) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and (sidecars or not path.name.endswith(("-wal", "-shm")))
    }


# The app, as a program of its own: SQLite's file locks are per program.
APP = """
import sqlite3, sys
app = sqlite3.connect(sys.argv[1], isolation_level=None)
app.execute("SELECT count(*) FROM chunks").fetchone()
if sys.argv[2] == "reading":
    app.execute("BEGIN")
    app.execute("SELECT count(*) FROM chunks").fetchone()
print("open", flush=True)
sys.stdin.readline()
"""


@contextmanager
def _app_holding(database: Path, *, reading: bool = False) -> Iterator[None]:
    app = subprocess.Popen(
        [sys.executable, "-c", APP, str(database), "reading" if reading else "idle"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert app.stdout.readline() == "open\n"
        yield
    finally:
        app.stdin.close()
        app.wait(timeout=30)


@pytest.fixture
def data(tmp_path: Path) -> Path:
    """An admin library root and one account's library root under one data directory."""
    data = tmp_path / "data"
    _old_library(data / "knowledge_bases", "books")
    _old_library(data / "user" / "u1" / "knowledge_bases", "notes")
    # A parse cache is never a library root, even if a file there has the same name.
    _write_json(data / "parse_cache" / "kb_config.json", {"knowledge_bases": {}})
    return data


@pytest.fixture(autouse=True)
def fresh_dense_caches():
    dense._load_numpy.cache_clear()
    dense._fingerprint.cache_clear()
    yield
    dense._load_numpy.cache_clear()
    dense._fingerprint.cache_clear()


def test_forward_run_renames_every_library_so_the_current_code_finds_its_index(data: Path) -> None:
    assert migration.main([str(data)]) == 0

    for root, name in (
        (data / "knowledge_bases", "books"),
        (data / "user/u1/knowledge_bases", "notes"),
    ):
        library = root / name
        entry = _read_json(root / "kb_config.json")["knowledge_bases"][name]
        assert entry["rag_provider"] == NEW_ENGINE
        assert entry["index_versions"] == [
            {"version": 1, "provider": NEW_ENGINE, "signature": NEW_ENGINE, "ready": True},
            {"version": 0, "provider": "other", "signature": "sha256:abc"},
        ]
        metadata = _read_json(library / "metadata.json")
        assert metadata["rag_provider"] == NEW_ENGINE
        assert [record.get("provider") for record in metadata["update_history"]] == [
            NEW_ENGINE,
            None,
        ]
        assert _read_json(library / ".indexing-run.json")["provider"] == NEW_ENGINE
        meta = _read_json(library / "version-1" / "meta.json")
        assert (meta["provider"], meta["signature"]) == ("library_search", "library_search")
        assert sorted(path.name for path in (library / "version-1").glob("*.sqlite3")) == [NEW_FILE]
        version = latest_ready_provider_version(library, "library_search")
        assert version is not None and version["doc_count"] == 1
        manager = KnowledgeBaseManager(base_dir=str(root))
        assert manager.config["knowledge_bases"][name].get("needs_reindex", False) is False
    assert _read_json(data / "parse_cache" / "kb_config.json") == {"knowledge_bases": {}}
    assert _old_names_left(data) == []


def test_a_library_already_on_the_new_engine_name_loses_the_old_names_it_still_has(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    library = _old_library(root, "books")
    # What an earlier version of this migration left: the engine renamed, the rest not.
    config = _read_json(root / "kb_config.json")
    config["knowledge_bases"]["books"]["rag_provider"] = NEW_ENGINE
    _write_json(root / "kb_config.json", config)
    metadata = _read_json(library / "metadata.json")
    _write_json(library / "metadata.json", {**metadata, "rag_provider": NEW_ENGINE})

    assert migration.main([str(tmp_path / "data")]) == 0

    assert _old_names_left(tmp_path / "data") == []
    printed = capsys.readouterr().out
    assert f"set provider names of books in {root / 'kb_config.json'}" in printed
    assert f"set update_history in {library / 'metadata.json'}" in printed


def test_the_dense_index_is_used_after_the_rename_without_embedding_again(data: Path) -> None:
    version = data / "knowledge_bases" / "books" / "version-1"
    manifest_before = (version / dense.NUMPY_MANIFEST).read_bytes()

    assert migration.main([str(data)]) == 0

    loaded = dense.load_index(version)
    query = np.zeros((1, 1024), dtype="float32")
    query[0, 2] = 1
    rows = loaded.search(query, keep=lambda _row: True, top_k=1)
    assert rows[0]["page_index"] == 2
    assert (version / dense.NUMPY_MANIFEST).read_bytes() == manifest_before
    embedder = Embedder()
    asyncio.run(
        dense.build_index(
            version,
            embedder,
            batch_size=8,
            embed_url="http://embedder.invalid/embeddings",
            key_env="SYNTHETIC_EMBED_KEY",
        )
    )
    assert embedder.calls == 0


def test_dry_run_lists_the_changes_and_leaves_every_file_alone(data: Path, capsys) -> None:
    before = _snapshot(data)

    assert migration.main([str(data), "--dry-run"]) == 0

    assert _snapshot(data) == before
    printed = capsys.readouterr().out
    old_index = data / "knowledge_bases/books/version-1" / OLD_FILE
    lines = printed.splitlines()
    assert f"would write back the -wal of {old_index}" in lines
    assert f"would rename {old_index} -> {NEW_FILE}" in lines
    assert any(line.startswith("would set provider names of notes in ") for line in lines)
    assert any(line.endswith(".indexing-run.json") for line in lines)
    # Nothing is changed, so nothing reads as done.
    assert lines[-1] == "2 library roots checked"
    assert all(line.startswith("would ") for line in lines[:-1]), lines


def test_reverse_run_restores_what_the_earlier_release_wrote(data: Path) -> None:
    before = _snapshot(data, sidecars=False)
    assert migration.main([str(data)]) == 0

    assert migration.main([str(data), "--reverse"]) == 0

    after = _snapshot(data)
    assert set(after) == set(before)
    for name in before:
        if name.endswith(".json"):
            assert json.loads(after[name]) == json.loads(before[name]), name
        else:
            assert after[name] == before[name], name


def test_a_second_run_changes_nothing(data: Path, capsys) -> None:
    assert migration.main([str(data)]) == 0
    after_first = _snapshot(data)
    capsys.readouterr()

    assert migration.main([str(data)]) == 0

    assert _snapshot(data) == after_first
    assert capsys.readouterr().out == "2 library roots migrated\n"


def test_a_wal_left_by_a_stopped_app_is_written_back_before_the_rename(tmp_path: Path) -> None:
    library = _old_library(tmp_path / "data", "books")
    version = library / "version-1"
    # Copy the files while a writer still holds unwritten pages in the -wal, as a crash leaves them.
    elsewhere = tmp_path / "live"
    elsewhere.mkdir()
    shutil.copy2(version / OLD_FILE, elsewhere / OLD_FILE)
    writer = sqlite3.connect(elsewhere / OLD_FILE)
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("UPDATE chunks SET section = 'Written to the wal' WHERE page_index = 0")
    writer.commit()
    shutil.copy2(elsewhere / OLD_FILE, version / OLD_FILE)
    shutil.copy2(elsewhere / f"{OLD_FILE}-wal", version / f"{OLD_FILE}-wal")
    writer.close()

    assert migration.main([str(tmp_path / "data")]) == 0

    assert sorted(path.name for path in version.iterdir() if "sqlite3" in path.name) == [NEW_FILE]
    reader = sqlite3.connect(version / NEW_FILE)
    try:
        row = reader.execute("SELECT section FROM chunks WHERE page_index = 0").fetchone()
    finally:
        reader.close()
    assert row == ("Written to the wal",)


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
@pytest.mark.parametrize("reading", [False, True], ids=["idle", "reading"])
def test_an_index_still_open_stops_the_run_before_anything_is_renamed(
    tmp_path: Path, capsys, reading: bool, dry_run: bool
) -> None:
    library = _old_library(tmp_path / "data", "books")
    version = library / "version-1"
    before = _read_json(tmp_path / "data" / "kb_config.json")
    with _app_holding(version / OLD_FILE, reading=reading):
        assert migration.main([str(tmp_path / "data"), *(["--dry-run"] if dry_run else [])]) == 1

        assert (version / OLD_FILE).exists() and not (version / NEW_FILE).exists()
        assert _read_json(tmp_path / "data" / "kb_config.json") == before
        assert _read_json(version / "meta.json")["provider"] == OLD_INDEX_NAME
        assert f"{version / OLD_FILE} is open; stop the app first" in capsys.readouterr().err


def test_an_index_under_both_names_is_refused(tmp_path: Path, capsys) -> None:
    library = _old_library(tmp_path / "data", "books")
    shutil.copy2(library / "version-1" / OLD_FILE, library / "version-1" / NEW_FILE)

    assert migration.main([str(tmp_path / "data")]) == 1

    assert "has both" in capsys.readouterr().err
    assert _read_json(library / "metadata.json")["rag_provider"] == OLD_ENGINE


def test_other_engines_and_a_missing_directory_are_left_alone(tmp_path: Path, capsys) -> None:
    data = tmp_path / "data"
    _write_json(
        data / "kb_config.json",
        {"knowledge_bases": {"remote": {"rag_provider": "kiwix"}, "broken": "not an entry"}},
    )
    _write_json(data / "remote" / "metadata.json", {"rag_provider": "kiwix"})

    assert migration.main([str(data)]) == 0
    assert _read_json(data / "remote" / "metadata.json") == {"rag_provider": "kiwix"}

    assert migration.main([str(tmp_path / "absent")]) == 1
    assert "is not a directory" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("damage", "message"),
    [
        ("index", "cannot write back the -wal"),
        ("meta", "cannot read"),
        ("run", "cannot read"),
        ("config", "is not a JSON object"),
    ],
)
def test_a_damaged_library_stops_the_run_with_the_file_named(
    tmp_path: Path, capsys, damage: str, message: str
) -> None:
    library = _old_library(tmp_path / "data", "books")
    version = library / "version-1"
    if damage == "index":
        (version / OLD_FILE).write_bytes(b"not a database" * 100)
    elif damage == "meta":
        (version / "meta.json").write_text("{", encoding="utf-8")
    elif damage == "run":
        (library / ".indexing-run.json").write_text("{", encoding="utf-8")
    else:
        (tmp_path / "data" / "kb_config.json").write_text("[]", encoding="utf-8")

    assert migration.main([str(tmp_path / "data")]) == 1

    error = capsys.readouterr().err
    assert message in error
    assert str(tmp_path / "data") in error


def test_an_open_index_in_the_last_library_stops_the_run_before_any_library_is_changed(
    tmp_path: Path, capsys
) -> None:
    data = tmp_path / "data"
    _old_library(data / "knowledge_bases", "first")
    _old_library(data / "knowledge_bases", "second")
    third = _old_library(data / "user" / "u1" / "knowledge_bases", "third")
    with _app_holding(third / "version-1" / OLD_FILE):
        before = _snapshot(data)

        assert migration.main([str(data)]) == 1

        assert _snapshot(data) == before
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "third/version-1" in captured.err and "is open" in captured.err


@pytest.mark.parametrize(
    "entry", [{"path": "books"}, {"path": "books", "rag_provider": " "}], ids=["missing", "blank"]
)
def test_a_library_without_an_engine_is_migrated_as_the_old_default(
    tmp_path: Path, entry: dict
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    library = _old_library(root, "books", entry=entry)

    assert migration.main([str(tmp_path / "data")]) == 0

    assert _read_json(root / "kb_config.json")["knowledge_bases"]["books"] == entry
    version = latest_ready_provider_version(library, "library_search")
    assert version is not None and version["doc_count"] == 1
    manager = KnowledgeBaseManager(base_dir=str(root))
    assert manager.config["knowledge_bases"]["books"].get("needs_reindex", False) is False


@pytest.mark.parametrize("linked", ["library", "version", "index"])
def test_a_symbolic_link_leaves_its_library_alone_with_a_warning(
    tmp_path: Path, capsys, linked: str
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    _old_library(root, "plain")
    elsewhere = _old_library(tmp_path / "elsewhere", "linked")
    library = root / "linked"
    if linked == "library":
        library.symlink_to(elsewhere)
    else:
        library.mkdir()
        if linked == "version":
            (library / "version-1").symlink_to(elsewhere / "version-1")
        else:
            (library / "version-1").mkdir()
            (library / "version-1" / OLD_FILE).symlink_to(elsewhere / "version-1" / OLD_FILE)
            shutil.copy2(elsewhere / "version-1" / "meta.json", library / "version-1" / "meta.json")
    config = _read_json(root / "kb_config.json")
    config["knowledge_bases"]["linked"] = {"path": "linked", "rag_provider": OLD_ENGINE}
    _write_json(root / "kb_config.json", config)
    library_before = _snapshot(library)
    elsewhere_before = _snapshot(elsewhere)

    assert migration.main([str(tmp_path / "data")]) == 0

    assert "is a symbolic link; linked in" in capsys.readouterr().err
    assert _snapshot(elsewhere) == elsewhere_before
    assert _snapshot(library) == library_before
    libraries = _read_json(root / "kb_config.json")["knowledge_bases"]
    assert libraries["linked"]["rag_provider"] == OLD_ENGINE
    assert libraries["plain"]["rag_provider"] == "library_search"


def test_a_symbolic_link_for_the_indexing_run_leaves_its_library_alone(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    library = _old_library(root, "books")
    shared = tmp_path / "shared-run.json"
    (library / ".indexing-run.json").rename(shared)
    (library / ".indexing-run.json").symlink_to(shared)
    shared_before = shared.read_bytes()
    library_before = _snapshot(library)

    assert migration.main([str(tmp_path / "data")]) == 0

    assert "is a symbolic link; books in" in capsys.readouterr().err
    assert shared.read_bytes() == shared_before
    assert _snapshot(library) == library_before
    assert _read_json(root / "kb_config.json")["knowledge_bases"]["books"]["rag_provider"] == (
        OLD_ENGINE
    )


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_only_values_that_are_exactly_an_engine_name_are_renamed(
    tmp_path: Path, reverse: bool
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    library = _old_library(root, "books")
    if reverse:
        assert migration.main([str(tmp_path / "data")]) == 0
    odd_versions = [
        {"version": 2, "provider": "TM_FTS", "signature": " library_search "},
        "not a record",
        {"version": 3, "provider": ["tm_fts"], "signature": None},
    ]
    config = _read_json(root / "kb_config.json")
    config["knowledge_bases"]["books"]["index_versions"] += odd_versions
    _write_json(root / "kb_config.json", config)
    metadata = _read_json(library / "metadata.json")
    metadata["update_history"] += [{"provider": "Cheap_First"}, {"provider": 5}, "a note"]
    _write_json(library / "metadata.json", metadata)
    _write_json(library / ".indexing-run.json", {"schema": 1, "provider": " library_search "})

    assert migration.main([str(tmp_path / "data"), *(["--reverse"] if reverse else [])]) == 0

    versions = _read_json(root / "kb_config.json")["knowledge_bases"]["books"]["index_versions"]
    assert versions[0]["provider"] == (OLD_INDEX_NAME if reverse else NEW_ENGINE)
    assert versions[2:] == odd_versions
    history = _read_json(library / "metadata.json")["update_history"]
    assert history[0]["provider"] == (OLD_ENGINE if reverse else NEW_ENGINE)
    assert history[2:] == [{"provider": "Cheap_First"}, {"provider": 5}, "a note"]
    assert _read_json(library / ".indexing-run.json") == {
        "schema": 1,
        "provider": " library_search ",
    }


def test_a_metadata_history_that_is_not_a_list_is_left_as_it_is(tmp_path: Path) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    library = _old_library(root, "books")
    metadata = _read_json(library / "metadata.json")
    _write_json(library / "metadata.json", {**metadata, "update_history": {"provider": OLD_ENGINE}})
    config = _read_json(root / "kb_config.json")
    config["knowledge_bases"]["books"]["index_versions"] = "unknown"
    _write_json(root / "kb_config.json", config)

    assert migration.main([str(tmp_path / "data")]) == 0

    metadata = _read_json(library / "metadata.json")
    assert metadata["rag_provider"] == NEW_ENGINE
    assert metadata["update_history"] == {"provider": OLD_ENGINE}
    entry = _read_json(root / "kb_config.json")["knowledge_bases"]["books"]
    assert (entry["rag_provider"], entry["index_versions"]) == (NEW_ENGINE, "unknown")


def test_a_library_of_another_engine_keeps_every_byte(tmp_path: Path) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    _old_library(root, "books")
    # Another engine's library that happens to hold files under the old names.
    _old_library(root, "wiki", entry={"path": "wiki", "rag_provider": "kiwix"})
    before = _snapshot(root / "wiki")

    assert migration.main([str(tmp_path / "data")]) == 0

    assert _snapshot(root / "wiki") == before
    libraries = _read_json(root / "kb_config.json")["knowledge_bases"]
    assert libraries["wiki"]["rag_provider"] == "kiwix"
    assert libraries["books"]["rag_provider"] == "library_search"


def _fail_on(monkeypatch, path: Path) -> None:
    """Make the write of ``path`` fail, as a full disk would."""
    real_replace = os.replace

    def replace(source, target, *args, **kwargs):
        if Path(target) == path:
            raise OSError(28, "No space left on device", str(target))
        real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)


def test_a_run_that_fails_half_way_has_printed_what_it_changed_and_reverses_byte_for_byte(
    data: Path, capsys, monkeypatch
) -> None:
    before = _snapshot(data, sidecars=False)
    notes = data / "user/u1/knowledge_bases/notes"
    _fail_on(monkeypatch, notes / "metadata.json")

    assert migration.main([str(data)]) == 1

    captured = capsys.readouterr()
    assert f"renamed {notes / 'version-1' / OLD_FILE} -> {NEW_FILE}" in captured.out
    assert (
        f"set provider names of books in {data / 'knowledge_bases/kb_config.json'}" in captured.out
    )
    assert "No space left on device" in captured.err
    assert (notes / "version-1" / NEW_FILE).exists()
    monkeypatch.undo()

    assert migration.main([str(data), "--reverse"]) == 0

    assert _snapshot(data) == before


def test_a_run_that_fails_half_way_finishes_when_repeated(
    data: Path, tmp_path: Path, monkeypatch
) -> None:
    clean = tmp_path / "clean"
    shutil.copytree(data, clean, symlinks=True)
    assert migration.main([str(clean)]) == 0
    _fail_on(monkeypatch, data / "user/u1/knowledge_bases/notes/metadata.json")
    assert migration.main([str(data)]) == 1
    monkeypatch.undo()

    assert migration.main([str(data)]) == 0

    assert _snapshot(data) == _snapshot(clean)


@pytest.mark.parametrize("suffix", ["-wal", "-shm", "-journal", "-wal link"])
@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_a_sidecar_left_under_the_new_name_stops_the_run(
    data: Path, capsys, suffix: str, reverse: bool
) -> None:
    if reverse:
        assert migration.main([str(data)]) == 0
    version = data / "knowledge_bases/books/version-1"
    target = version / ((OLD_FILE if reverse else NEW_FILE) + suffix.split()[0])
    if suffix.endswith("link"):
        target.symlink_to(version / "missing")
    else:
        # A -wal of some earlier index under that name would replace the renamed index's pages.
        target.write_bytes(b"stale sidecar")
    before = _snapshot(data)

    assert migration.main([str(data), *(["--reverse"] if reverse else [])]) == 1

    assert f"has a leftover {target.name}" in capsys.readouterr().err
    assert _snapshot(data) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any directory")
def test_a_directory_the_run_cannot_search_stops_it_before_anything_is_changed(
    data: Path, capsys
) -> None:
    before = _snapshot(data)
    unreadable = data / "user" / "u1"
    unreadable.chmod(0)
    try:
        assert migration.main([str(data)]) == 1
    finally:
        unreadable.chmod(0o755)

    assert f"cannot search {unreadable}" in capsys.readouterr().err
    assert _snapshot(data) == before


def test_a_kb_config_that_is_a_symbolic_link_stops_the_run(
    data: Path, tmp_path: Path, capsys
) -> None:
    config = data / "user/u1/knowledge_bases/kb_config.json"
    shared = tmp_path / "shared.json"
    config.rename(shared)
    config.symlink_to(shared)
    before = _snapshot(data)
    shared_before = shared.read_bytes()

    assert migration.main([str(data)]) == 1

    assert f"{config} is a symbolic link" in capsys.readouterr().err
    assert config.is_symlink() and shared.read_bytes() == shared_before
    assert _snapshot(data) == before


def test_a_rewritten_json_file_keeps_its_permissions_and_group(data: Path) -> None:
    files = [
        data / "knowledge_bases/kb_config.json",
        data / "knowledge_bases/books/metadata.json",
        data / "knowledge_bases/books/version-1/meta.json",
        data / "knowledge_bases/books/.indexing-run.json",
    ]
    # A group of the user other than the one new files get, when the user has one.
    other_groups = [group for group in os.getgroups() if group != os.getegid()]
    for path in files:
        path.chmod(0o640)
        if other_groups:
            os.chown(path, -1, other_groups[0])
    before = {path: (path.stat().st_mode, path.stat().st_uid, path.stat().st_gid) for path in files}

    assert migration.main([str(data)]) == 0

    for path in files:
        assert _read_json(path) != {}
        assert (path.stat().st_mode, path.stat().st_uid, path.stat().st_gid) == before[path], path


def test_the_renamed_index_is_flushed_to_its_directory(tmp_path: Path, monkeypatch) -> None:
    library = _old_library(tmp_path / "data", "books")
    version = library / "version-1"
    # Only the rename touches the version folder: its meta.json already has the new names.
    meta = _read_json(version / "meta.json")
    _write_json(
        version / "meta.json", {**meta, "provider": "library_search", "signature": "library_search"}
    )
    synced: list[int] = []
    real_fsync = os.fsync

    def fsync(handle: int) -> None:
        synced.append(os.fstat(handle).st_ino)
        real_fsync(handle)

    monkeypatch.setattr(os, "fsync", fsync)

    assert migration.main([str(tmp_path / "data")]) == 0

    assert (version / NEW_FILE).exists()
    assert version.stat().st_ino in synced


def test_a_failure_while_rewriting_leaves_the_file_as_it_was_and_a_rerun_finishes(
    data: Path, monkeypatch
) -> None:
    files = [
        data / "knowledge_bases/kb_config.json",
        data / "knowledge_bases/books/metadata.json",
        data / "knowledge_bases/books/version-1/meta.json",
    ]
    for path in files:
        path.chmod(0o640)
    before = {path: path.read_bytes() for path in files}
    real_fchmod = os.fchmod

    def fchmod(handle: int, mode: int) -> None:
        raise OSError("synthetic chmod failure")

    # The first JSON file the run rewrites fails, whichever of the three that is.
    monkeypatch.setattr(os, "fchmod", fchmod)
    assert migration.main([str(data)]) == 1

    for path in files:
        assert path.read_bytes() == before[path], path
        assert stat.S_IMODE(path.stat().st_mode) == 0o640, path
        assert not [p for p in path.parent.iterdir() if p.name.startswith(f".{path.name}.")]

    monkeypatch.setattr(os, "fchmod", real_fchmod)
    assert migration.main([str(data)]) == 0
    for path in files:
        assert path.read_bytes() != before[path], path
        assert stat.S_IMODE(path.stat().st_mode) == 0o640, path


def _set_defaults(root: Path, defaults: object) -> Path:
    config_path = root / "kb_config.json"
    config = _read_json(config_path) if config_path.exists() else {"knowledge_bases": {}}
    _write_json(config_path, {**config, "defaults": defaults})
    return config_path


def _defaults(config_path: Path) -> object:
    return _read_json(config_path)["defaults"]


@pytest.fixture
def old_defaults(data: Path) -> tuple[Path, Path, Path]:
    """Defaults as production holds them, plus a root whose default engine was never set."""
    admin = _set_defaults(
        data / "knowledge_bases",
        {
            "rag_provider": "llamaindex",
            "search_mode": "hybrid",
            "provider_modes": {"lightrag": "mix", "kiwix": "full", OLD_ENGINE: "hybrid"},
        },
    )
    user = _set_defaults(data / "user/u1/knowledge_bases", {"rag_provider": OLD_ENGINE})
    unset = _set_defaults(data / "user/u2/knowledge_bases", {"rag_provider": None})
    return admin, user, unset


def test_defaults_lose_the_old_and_the_unknown_engine_names(
    data: Path, old_defaults: tuple[Path, Path, Path], capsys
) -> None:
    admin, user, unset = old_defaults

    assert migration.main([str(data)]) == 0

    assert _defaults(admin) == {
        "rag_provider": NEW_ENGINE,
        "search_mode": "hybrid",
        "provider_modes": {"kiwix": "full", NEW_ENGINE: "hybrid"},
    }
    assert _defaults(user) == {"rag_provider": NEW_ENGINE}
    assert _defaults(unset) == {"rag_provider": None}
    lines = capsys.readouterr().out.splitlines()
    assert (
        f"replaced the unknown default engine llamaindex -> {NEW_ENGINE} in {admin}; "
        "--reverse does not restore it"
    ) in lines
    assert (
        f"removed the unknown engine lightrag (mode 'mix') from provider_modes in {admin}; "
        "--reverse does not restore it"
    ) in lines
    assert f"set the provider_modes key {OLD_ENGINE} -> {NEW_ENGINE} in {admin}" in lines
    assert f"set the default engine {OLD_ENGINE} -> {NEW_ENGINE} in {user}" in lines
    assert lines[-1] == "3 library roots migrated"
    assert _old_names_left(data) == []


def test_defaults_are_left_alone_by_a_second_run_and_a_dry_run(
    data: Path, old_defaults: tuple[Path, Path, Path], capsys
) -> None:
    before = _snapshot(data)
    assert migration.main([str(data), "--dry-run"]) == 0
    assert _snapshot(data) == before
    lines = capsys.readouterr().out.splitlines()
    assert any("would replace the unknown default engine llamaindex" in line for line in lines)
    assert all(line.startswith("would ") for line in lines[:-1]), lines

    assert migration.main([str(data)]) == 0
    after_first = _snapshot(data)
    capsys.readouterr()
    assert migration.main([str(data)]) == 0

    assert _snapshot(data) == after_first
    assert capsys.readouterr().out == "3 library roots migrated\n"


def test_reverse_restores_the_renamed_defaults_but_not_the_unknown_ones(
    data: Path, old_defaults: tuple[Path, Path, Path], capsys
) -> None:
    admin, user, unset = old_defaults
    assert migration.main([str(data)]) == 0
    capsys.readouterr()
    # An engine only the earlier release knew, written after the migration, is its to read.
    config = _read_json(admin)
    config["defaults"]["provider_modes"]["lightrag"] = "local"
    _write_json(admin, config)

    assert migration.main([str(data), "--reverse"]) == 0

    # The earlier release reads cheap_first as its default; llamaindex stays gone.
    assert _defaults(admin) == {
        "rag_provider": OLD_ENGINE,
        "search_mode": "hybrid",
        "provider_modes": {"kiwix": "full", OLD_ENGINE: "hybrid", "lightrag": "local"},
    }
    assert _defaults(user) == {"rag_provider": OLD_ENGINE}
    assert _defaults(unset) == {"rag_provider": None}
    printed = capsys.readouterr().out
    assert "unknown" not in printed
    assert f"set the default engine {NEW_ENGINE} -> {OLD_ENGINE} in {user}" in printed


@pytest.mark.parametrize(
    "defaults",
    [
        "not an object",
        {"rag_provider": 5, "provider_modes": ["lightrag"]},
        {"rag_provider": "  ", "provider_modes": {}},
        {"rag_provider": "lightrag-server", "provider_modes": {"weknora": "mix"}},
    ],
    ids=["not-an-object", "odd-values", "blank", "known-engines"],
)
def test_defaults_of_another_shape_or_a_known_engine_keep_every_byte(
    tmp_path: Path, defaults: object
) -> None:
    root = tmp_path / "data" / "knowledge_bases"
    config_path = _set_defaults(root, defaults)
    before = config_path.read_bytes()

    assert migration.main([str(tmp_path / "data")]) == 0
    assert migration.main([str(tmp_path / "data"), "--reverse"]) == 0

    assert config_path.read_bytes() == before


def test_a_root_without_libraries_still_has_its_defaults_renamed(tmp_path: Path) -> None:
    config_path = tmp_path / "data" / "kb_config.json"
    _write_json(config_path, {"defaults": {"rag_provider": OLD_ENGINE}})

    assert migration.main([str(tmp_path / "data")]) == 0

    assert _read_json(config_path) == {"defaults": {"rag_provider": NEW_ENGINE}}


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_modes_under_both_engine_names_stop_the_run_before_anything_is_changed(
    data: Path, capsys, reverse: bool
) -> None:
    config_path = _set_defaults(
        data / "knowledge_bases", {"provider_modes": {OLD_ENGINE: "hybrid", NEW_ENGINE: "mix"}}
    )
    before = _snapshot(data)

    assert migration.main([str(data), *(["--reverse"] if reverse else [])]) == 1

    assert _snapshot(data) == before
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"{config_path} has provider_modes for both" in captured.err
