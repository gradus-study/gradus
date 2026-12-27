# MIT-licensed project file (not derived from DeepTutor sources).
"""Renaming the library search's on-disk names in libraries an earlier release wrote."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import sqlite3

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
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _old_library(root: Path, name: str = "books", *, pages: int = 3) -> Path:
    """A library as the earlier release left it, with a dense index over its text."""
    version = root / name / "version-1"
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
    _write_json(version / "meta.json", {**meta, "provider": OLD_INDEX_NAME, "signature": OLD_INDEX_NAME})
    _write_json(root / name / "metadata.json", {"name": name, "rag_provider": OLD_ENGINE})
    config_path = root / "kb_config.json"
    config = _read_json(config_path) if config_path.exists() else {"knowledge_bases": {}}
    config["knowledge_bases"][name] = {"path": name, "rag_provider": OLD_ENGINE}
    _write_json(config_path, config)
    return root / name


def _snapshot(directory: Path, *, sidecars: bool = True) -> dict[str, bytes]:
    return {
        str(path.relative_to(directory)): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file() and (sidecars or not path.name.endswith(("-wal", "-shm")))
    }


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

    for root, name in ((data / "knowledge_bases", "books"), (data / "user/u1/knowledge_bases", "notes")):
        library = root / name
        assert _read_json(root / "kb_config.json")["knowledge_bases"][name]["rag_provider"] == "library_search"
        assert _read_json(library / "metadata.json") == {"name": name, "rag_provider": "library_search"}
        meta = _read_json(library / "version-1" / "meta.json")
        assert (meta["provider"], meta["signature"]) == ("library_search", "library_search")
        assert sorted(path.name for path in (library / "version-1").glob("*.sqlite3")) == [NEW_FILE]
        version = latest_ready_provider_version(library, "library_search")
        assert version is not None and version["doc_count"] == 1
        manager = KnowledgeBaseManager(base_dir=str(root))
        assert manager.config["knowledge_bases"][name].get("needs_reindex", False) is False
    assert _read_json(data / "parse_cache" / "kb_config.json") == {"knowledge_bases": {}}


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
    assert f"rename {data / 'knowledge_bases/books/version-1' / OLD_FILE} -> {NEW_FILE}" in printed
    assert "would set rag_provider of notes" in printed
    assert "2 library roots checked" in printed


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


@pytest.mark.parametrize("reading", [False, True], ids=["idle", "reading"])
def test_an_index_still_open_stops_the_run_before_anything_is_renamed(
    tmp_path: Path, capsys, reading: bool
) -> None:
    library = _old_library(tmp_path / "data", "books")
    version = library / "version-1"
    before = _read_json(tmp_path / "data" / "kb_config.json")
    app = sqlite3.connect(version / OLD_FILE, isolation_level=None)
    try:
        app.execute("SELECT count(*) FROM chunks").fetchone()
        if reading:
            app.execute("BEGIN")
            app.execute("SELECT count(*) FROM chunks").fetchone()

        assert migration.main([str(tmp_path / "data")]) == 1

        assert (version / OLD_FILE).exists() and not (version / NEW_FILE).exists()
        assert _read_json(tmp_path / "data" / "kb_config.json") == before
        assert _read_json(version / "meta.json")["provider"] == OLD_INDEX_NAME
        assert "stop the app first" in capsys.readouterr().err
    finally:
        app.close()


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
    else:
        (tmp_path / "data" / "kb_config.json").write_text("[]", encoding="utf-8")

    assert migration.main([str(tmp_path / "data")]) == 1

    error = capsys.readouterr().err
    assert message in error
    assert str(tmp_path / "data") in error
