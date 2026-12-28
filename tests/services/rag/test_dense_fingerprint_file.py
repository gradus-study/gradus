"""A new process uses the kept fingerprint of an unchanged database instead of reading it all."""

import json
import os

import pytest

from deeptutor.services.rag.hybrid import index as dense
from deeptutor.services.rag.hybrid.client import HybridUnavailable
from deeptutor.services.rag.pipelines.library_search.fulltext_index import storage
from tests.services.rag.hybrid_index_support import FakeEmbed, build, corpus, endpoint_settings

__all__ = ["corpus", "endpoint_settings"]


@pytest.fixture
def reads(monkeypatch):
    """Every read of all passages, while the in-process caches start empty."""
    calls = []
    real = dense.fingerprint

    def counted(connection):
        calls.append(1)
        return real(connection)

    monkeypatch.setattr(dense, "fingerprint", counted)
    restart()
    yield calls
    restart()


def restart():
    """What a new process has in memory: nothing."""
    dense._load_numpy.cache_clear()
    dense._fingerprint.cache_clear()


@pytest.fixture
def settled(monkeypatch):
    """Files written by the test count as settled at once."""
    monkeypatch.setattr(dense, "SETTLED_NS", 0)


async def _built(directory):
    manifest = await build(directory, FakeEmbed())
    restart()
    return manifest


@pytest.mark.asyncio
async def test_after_a_restart_an_unchanged_database_is_not_read_again(corpus, reads, settled):
    await _built(corpus)
    reads.clear()
    dense.load_index(corpus)
    restart()

    loaded = dense.load_index(corpus)

    assert len(reads) == 1
    assert loaded.index.ntotal == 5


@pytest.mark.asyncio
async def test_a_changed_database_is_read_again_and_found_stale(corpus, reads, settled):
    await _built(corpus)
    database = storage.database_path(corpus)
    files = (database, database.with_name(database.name + "-wal"))
    # The first read may open the log; once it is there, the next process keeps the fingerprint.
    dense.load_index(corpus)
    restart()
    dense.load_index(corpus)
    assert (corpus / dense.FINGERPRINT_FILE).exists()
    before = [path.stat() for path in files]
    # A reader keeps the log in place when the writer closes.
    reader = storage.connect_database(database, read_only=True)
    connection = storage.connect_database(database)
    # Same lengths, then the old times back: inode, size and modification time do not show it.
    connection.execute("UPDATE chunks SET content='synthetic vector 9' WHERE id=1")
    connection.commit()
    connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    connection.close()
    reader.close()
    for path, stat in zip(files, before, strict=True):
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    after = [path.stat() for path in files]
    assert [(s.st_ino, s.st_size, s.st_mtime_ns) for s in after] == [
        (s.st_ino, s.st_size, s.st_mtime_ns) for s in before
    ]
    restart()
    reads.clear()

    with pytest.raises(HybridUnavailable, match="dense_index_stale"):
        dense.load_index(corpus)
    assert len(reads) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["{not json", "[]", "typed"])
async def test_a_damaged_fingerprint_file_is_read_again_and_replaced(
    corpus, reads, settled, damage
):
    manifest = await _built(corpus)
    if damage == "typed":
        # The files match, but what is kept is no fingerprint.
        damage = json.dumps({"files": dense._file_state(corpus), "fingerprint": 1})
    (corpus / dense.FINGERPRINT_FILE).write_text(damage)
    reads.clear()

    loaded = dense.load_index(corpus)

    assert loaded.index.ntotal == 5
    assert len(reads) == 1
    kept = json.loads((corpus / dense.FINGERPRINT_FILE).read_text())
    assert kept["fingerprint"] == manifest["fingerprint"]


@pytest.mark.asyncio
async def test_a_database_written_just_before_is_not_kept(corpus, reads):
    await _built(corpus)
    reads.clear()

    dense.load_index(corpus)
    restart()
    dense.load_index(corpus)

    assert not (corpus / dense.FINGERPRINT_FILE).exists()
    assert len(reads) == 2


@pytest.mark.asyncio
async def test_a_fingerprint_that_cannot_be_kept_still_loads(corpus, reads, settled, monkeypatch):
    await _built(corpus)

    def refuse(*_args, **_kwargs):
        raise PermissionError("synthetic read-only folder")

    monkeypatch.setattr(dense, "atomic_write_json", refuse)
    reads.clear()

    loaded = dense.load_index(corpus)

    assert loaded.index.ntotal == 5
    assert not (corpus / dense.FINGERPRINT_FILE).exists()


@pytest.mark.asyncio
async def test_a_database_changed_while_it_is_read_is_not_kept(corpus, settled, monkeypatch):
    await _built(corpus)
    dense.load_index(corpus)
    restart()
    dense.load_index(corpus)
    (corpus / dense.FINGERPRINT_FILE).unlink()
    restart()
    real = dense.fingerprint

    def touched(connection):
        value = real(connection)
        os.utime(storage.database_path(corpus))
        return value

    monkeypatch.setattr(dense, "fingerprint", touched)

    dense.load_index(corpus)

    assert not (corpus / dense.FINGERPRINT_FILE).exists()


@pytest.mark.asyncio
async def test_a_write_just_before_the_kept_fingerprint_is_read_is_seen(
    corpus, reads, settled, monkeypatch
):
    await _built(corpus)
    dense.load_index(corpus)
    restart()
    dense.load_index(corpus)
    assert (corpus / dense.FINGERPRINT_FILE).exists()
    restart()
    real = dense._file_state
    looks = []

    def write_after_first_look(directory):
        state = real(directory)
        if not looks:
            connection = storage.connect_database(storage.database_path(corpus))
            connection.execute("UPDATE chunks SET content='synthetic vector 9' WHERE id=1")
            connection.commit()
            connection.close()
        looks.append(state)
        return state

    monkeypatch.setattr(dense, "_file_state", write_after_first_look)
    reads.clear()

    with pytest.raises(HybridUnavailable, match="dense_index_stale"):
        dense.load_index(corpus)
    assert len(reads) == 1
